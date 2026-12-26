import asyncio
import base64
import html
import json
import logging
import re
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from itertools import groupby
from urllib.parse import parse_qs, unquote, urlparse
from typing import IO, TYPE_CHECKING

import httpx
import magic
from ehforwarderbot import Chat, Message, MsgType, coordinator
from ehforwarderbot.message import LinkAttribute, LocationAttribute, Substitutions
from PIL import Image

from .image_cache import md5_of_file
from .Utils import (
    BROWSER_HEADERS,
    CUSTOM_EMOJI_VENDOR_KEY,
    QQ_SHOP_STICKER_VENDOR_KEY,
    QQ_STICKER_VENDOR_KEY,
    async_get_file_with_limit,
    cached_image,
    cq_get_image,
    download_error,
    download_file,
    download_headers,
    download_voice,
    download_file_with_limit,
    DownloadTooLargeError,
    qq_emoji_list,
    qq_face_names,
    retry_image_by_md5,
    without_rkey,
)

if TYPE_CHECKING:
    from .GoCQHttp import GoCQHttp


# Pictures of QQ's built-in faces (the animated APNG and the static PNG), mirrored from QQ's own assets.
QFACE_ASSET_URL = "https://koishi.js.org/QFace/assets/qq_emoji/{id}/{kind}/{id}.png"


# QQ image biz types (the picture's `subType`) that are stickers: saved custom face, hot, doutu, smart, sticker,
# sticker ad, related emotion, hot search. 0 is a plain picture and 8 a selfie.
QQ_STICKER_SUBTYPES = frozenset({1, 2, 3, 4, 7, 9, 10, 13})


# Seconds for reading a group album upload and downloading its pictures. The largest upload seen had 74 pictures. At up
# to 5 seconds each and four at once they take 95 seconds, and reading the list comes on top. The QQ client posts an
# event again when it is not answered within its own timeout (300 s in the setup measured), and the messages still have
# to be sent in what is left of that.
ALBUM_UPLOAD_TIMEOUT = 120

# Seconds for reading the list of an upload, which leaves the 95 for the pictures, and between two reads of it. The QQ
# client gives up a read after 20 seconds and then answers with what it has.
ALBUM_LIST_TIMEOUT = 25
ALBUM_LIST_PAUSE = 2

# Seconds for the whole download of a market face's picture. Of 40 that arrived, 24 were in Telegram within 8 seconds of
# coming in from QQ. The others took 11 to 91, most of them because a try had failed.
MARKET_FACE_TIMEOUT = 8

# Kept free for the sender and time the master puts above a text. The longest of 472 measured had 60 characters, and a
# message sent late gets 11 more for the date.
MASTER_HEADER_LENGTH = 100

# Seconds for reading a shared QQ Zone post and downloading its pictures and videos.
ZONE_POST_TIMEOUT = 60

# Seconds for looking such a post up in the store of the QQ Zone mirror or keeping it there, and for downloading the
# files of a stored one. If the lookup or the files take longer, the post is read from its page, with the whole time
# above.
ZONE_STORE_TIMEOUT = 5
ZONE_STORE_FILES_TIMEOUT = 30

# A call of the store that hangs keeps its thread, so it has one of its own. The shared ones are few, and all messages
# need them.
ZONE_STORE_THREAD = ThreadPoolExecutor(max_workers=1)

# What QQ Zone puts into the text of a post for a face, a mention and a link.
ZONE_TOKEN = re.compile(
    r"\[em\]e(?P<face>\d+)\[/em\]"
    r"|@\{uin:\d+,nick:(?P<nick>[^}]*?)(?:,who:\d+)?\}"
    r"|\{url:(?P<url>[^}]*?),text:(?P<label>[^}]*)\}"
)

# QQ Zone's face codes: the first and last of a range, and the QQ face id or the emoji of the first. The others follow
# in order.
# fmt: off
ZONE_FACES = (
    (100, 100, 14), (101, 113, 1), (115, 116, 15), (118, 139, 18), (140, 155, 97), (163, 164, 63), (166, 167, 66),
    (178, 178, 49), (179, 182, 76), (183, 189, 118), (241, 293, 171), (299, 311, 229), (10262, 10524, 262),
    (7023, 7023, "😭"), (400077, 400100, "🌂"), (400115, 400115, "🌸"), (400116, 400182, "🌹"),
    (400184, 400188, "🎀"), (400197, 400198, "🎈"), (400213, 400233, "🎤"), (400271, 400281, "🏠"),
    (400302, 400350, "🐎"), (400432, 400453, "👑"), (400610, 400644, "💈"), (400655, 400726, "💰"),
    (400748, 400790, "🔑"), (400823, 400873, "😁"), (400938, 400961, "🚀"), (400979, 400993, "🚤"),
    (401137, 401137, "✨"), (401148, 401148, "❤"), (401162, 401162, "⭐"), (402399, 402399, "🥰"),
    (402404, 402404, "🥺"), (402650, 402650, "♾"),
)
# fmt: on


def _apng_to_gif(path: str) -> "IO | None":
    """Return a looping GIF with the frames of the animated PNG at `path`, or None if it is not animated."""
    with Image.open(path) as apng:
        frame_count = getattr(apng, "n_frames", 1)
        if frame_count < 2:
            return None
        frames = []
        durations = []
        for index in range(frame_count):
            apng.seek(index)
            frames.append(apng.convert("RGBA"))
            durations.append(apng.info.get("duration", 40))
    gif = tempfile.NamedTemporaryFile()  # noqa: SIM115 - handed on to the message, which closes it
    try:
        frames[0].save(
            gif, format="GIF", save_all=True, append_images=frames[1:], duration=durations, loop=0, disposal=2
        )
        gif.seek(0)
    except Exception:
        gif.close()
        raise
    return gif


def _is_qq_url(url: str) -> bool:
    parts = urlparse(url)
    return parts.scheme in ("http", "https") and parts.netloc.lower().endswith((".qq.com", ".qpic.cn"))


def _zone_post_link(meta: dict) -> str:
    """The address of the public page of the post on a QQ Zone card."""
    query = parse_qs(urlparse(meta.get("pcJumpUrl") or meta["jumpUrl"]).query)
    post = query.get("i", [""])[0]  # not on every card; the page opens without it
    tag, uin = (query.get(key, query.get(other, [""]))[0] for key, other in (("sharetag", "ciphertext"), ("u", "uw")))
    # Card fields are supplied by the sender. Only values of the right form go into the address, which is always QQ's.
    if not re.fullmatch(r"([0-9a-f]{24})?/[0-9A-Fa-f-]{32,36}/[0-9]{5,11}", f"{post}/{tag}/{uin}"):
        raise ValueError("no link to a post on the card")
    return f"https://mobile.qzone.qq.com/l?a=311&i={post}&sharetag={tag}&u={uin}&sg=84&g=1502"


async def _read_zone_post(link: str) -> dict:
    """The post on the public page at `link`, read without a login."""
    accept = (  # what the same browser sends when it opens a page
        "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,"
        "application/signed-exchange;v=b3;q=0.7"
    )
    headers = {**BROWSER_HEADERS, "Accept": accept}
    async with httpx.AsyncClient(follow_redirects=True, timeout=ZONE_POST_TIMEOUT, headers=headers) as client:
        response = await client.get(link)
    page = response.text
    start = re.search(r"var FrontPage\s*=\s*\{.*?\bdata\s*:\s*(?=\{)", page, re.DOTALL)
    if not start:
        reason = "QQ asks for a login" if "登录" in page else "no post on the page"
        raise ValueError(f"{reason}, HTTP {response.status_code}")
    answer, _ = json.JSONDecoder().raw_decode(page, start.end())
    if answer.get("ret"):
        raise ValueError(f"QQ answers {answer['ret']} {answer.get('message')}")
    return answer["data"]


def _zone_token_text(token: "re.Match") -> str:
    """A face, mention or link of a QQ Zone post as plain text."""
    if token["face"]:
        code = int(token["face"])
        for first, last, face in ZONE_FACES:
            if first <= code <= last:
                if isinstance(face, str):
                    return chr(ord(face) + code - first)
                face_id = face + code - first
                return qq_emoji_list.get(face_id) or qq_face_names.get(face_id, "[表情]")
        return "[表情]"
    if token["nick"] is not None:
        return "@" + unquote(token["nick"])
    url, label = unquote(token["url"]), unquote(token["label"])
    if urlparse(url).netloc == "www.urlshare.cn":  # QQ's page for checking a link, which has the link in its address
        url = parse_qs(urlparse(url).query).get("url", [url])[0]
    return url if label == url else f"{label} {url}"


def _zone_post_content(post: dict) -> "tuple[str, list[dict]]":
    """The text of a QQ Zone post, and its pictures and videos. A repost is followed by the original."""
    time = datetime.fromtimestamp(post["cell_comm"]["time"], timezone(timedelta(hours=8)))
    texts, blocks, items = [], [], []
    for part in filter(None, (post, post.get("cell_original"))):
        name = ((part.get("cell_userinfo") or {}).get("user") or {}).get("nickname", "")
        texts.append(ZONE_TOKEN.sub(_zone_token_text, (part.get("cell_summary") or {}).get("summary") or ""))
        blocks += [f"【QQ空间】{name} {time:%Y-%m-%d %H:%M:%S}" if part is post else f"【转发】{name}", texts[-1]]
        if part.get("cell_video"):
            items.append({"type": "video", "url": part["cell_video"].get("videourl"), "id": "qzone"})
        for picture in (part.get("cell_pic") or {}).get("picdata") or []:
            video = (picture.get("videodata") or {}).get("videourl")
            # "1" is the full size, and the only one a GIF has
            url = video or picture["photourl"]["1"]["url"]
            items.append({"type": "video" if video else "image", "url": url, "id": "qzone"})
    if not items and not any(texts):
        raise ValueError("no text or pictures in the post")
    return "\n\n".join(filter(None, blocks)), items


def _zone_mirror():
    """The QQ Zone mirror, a middleware; None if this EFB does not have it."""
    return next((each for each in coordinator.middlewares if each.middleware_id == "qzone.mirror"), None)


def _stored_zone_post(uin: int, post_id: str) -> "tuple[str, list[dict]] | None":
    """Text and files of a QQ Zone post in the store of the QQ Zone mirror; None if it is not there.
    The `headers` of a file are those for reading it from the mirror's own server, or None if it is not on that."""
    mirror = _zone_mirror()
    post = mirror.shared_post(uin, post_id) if hasattr(mirror, "shared_post") else None
    if not post:
        return None
    text, items = _zone_post_content(post)
    for item in items:
        item["headers"] = mirror.saved_headers(item["url"])
    return text, items


class QQMsgProcessor:
    inst: "GoCQHttp"
    logger: logging.Logger = logging.getLogger(__name__)

    def __init__(self, instance: "GoCQHttp"):
        self.inst = instance

    async def qq_image_wrapper(self, data, _: Chat = None):
        efb_msg = Message()
        if "url" not in data:
            efb_msg.type = MsgType.Text
            efb_msg.text = "[Image Source missing]"
            return [efb_msg]

        # flash picture
        if data.get("type", "") == "flash":
            data["url"] = (
                f"https://gchat.qpic.cn/gchatpic_new/1/1-1-" f'{data["file"].replace(".image", "").upper()}/0?term=3%27'
            )
            efb_msg.text = "Send a flash picture."

        limit = getattr(self.inst, "file_size_limit_bytes", None)
        # A local cache hit is already the exact image (its content MD5 is checked), so try it first.
        efb_file = await cached_image(data["url"], data.get("file"), max_bytes=limit or None)
        try:
            if efb_file is None:
                efb_file = (
                    await cq_get_image(data["url"], max_bytes=limit) if limit else await cq_get_image(data["url"])
                )
            if efb_file is None:
                efb_file = await retry_image_by_md5(data["url"], data.get("file"), max_bytes=limit or None)
        except DownloadTooLargeError:
            # Over-limit: return a File-type message with link in text, no file
            placeholder = Message()
            placeholder.type = MsgType.Text
            placeholder.filename = data.get("file") or "image"
            limit = getattr(self.inst, "file_size_limit_bytes", 0)
            mb = int(limit / (1024 * 1024)) if limit else 0
            placeholder.text = f"[Image exceeds size limit ({mb} MB). Not auto-downloaded]\n{data.get('url','')}"
            return [placeholder]

        # A failed download is marked too: the image fallback middleware may still put the picture into its message.
        try:
            is_sticker = int(data.get("subType", 0)) in QQ_STICKER_SUBTYPES
        except (TypeError, ValueError):
            is_sticker = False
        if is_sticker and data.get("type", "") != "flash":
            efb_msg.vendor_specific[QQ_STICKER_VENDOR_KEY] = True

        if efb_file is None:
            efb_msg.type = MsgType.Text
            if data.get("file"):
                efb_msg.filename = data["file"]
            url = data.get("url", "")
            if "gchatpic_new" in url:
                efb_msg.text = "[Image download failed]"
            else:
                efb_msg.text = (
                    f"[Image download failed locally, but receiving platform may still be able to load it]\n{url}"
                )
            self.logger.warning(
                "Image download failed. URL: %s, File: %s",
                without_rkey(data.get("url", "N/A")),
                data.get("file", "N/A"),
            )
            return [efb_msg]

        efb_msg.type = MsgType.Image
        efb_msg.vendor_specific["qq_image_url"] = getattr(efb_file, "downloaded_url", data["url"])
        efb_msg.file = efb_file
        mime = await asyncio.to_thread(magic.from_file, efb_msg.file.name, mime=True)
        if isinstance(mime, bytes):
            mime = mime.decode()
        efb_msg.filename = data["file"] if "file" in data else efb_msg.file.name
        efb_msg.filename += "." + str(mime).split("/")[1]
        efb_msg.path = efb_msg.file.name
        efb_msg.mime = mime
        if "gif" in mime:
            efb_msg.type = MsgType.Animation
        return [efb_msg]

    async def _qq_picture(self, url: str, name: str, chat: Chat = None) -> "Message | None":
        """Download a picture through the image path; None unless it arrived as an Image or Animation."""
        messages = await self.qq_image_wrapper({"url": url, "file": name}, chat)
        if len(messages) != 1:
            return None
        picture = messages[0]
        if picture.type in (MsgType.Image, MsgType.Animation) and str(picture.mime).startswith("image/"):
            return picture
        if picture.file:
            picture.file.close()
        return None

    async def _is_saved_sticker(self, emoji_id: str) -> bool:
        """Whether the Telegram master has this market face as a sticker, which it then sends for the name alone."""
        try:
            row = await asyncio.to_thread(coordinator.master.db.get_qq_sticker, emoji_id)
        except Exception:  # also a master that saves no stickers
            self.logger.debug("Market face %s was not looked up", emoji_id, exc_info=True)
            return False
        return bool(row and row.file_id)

    async def qq_mface_wrapper(self, data, chat: Chat = None):
        """Market face as a marked picture, as its name and the picture's URL if that fails, or as a saved one's name."""
        emoji_id = str(data.get("emoji_id", "mface"))
        url = data.get("url", "")
        if str(data.get("sub_type")) == "2":  # QQ has only a still picture of these
            url = url.replace("raw300.gif", "300x300.png")
        saved = not data.get("in_forward") and await self._is_saved_sticker(emoji_id)
        limit = None if data.get("in_forward") else MARKET_FACE_TIMEOUT
        try:
            efb_msg = None if saved else await asyncio.wait_for(self._qq_picture(url, emoji_id, chat), limit)
        except asyncio.TimeoutError:
            self.logger.error("Market face not downloaded within %s seconds: %s", limit, url)
            efb_msg = None
        if efb_msg:
            efb_msg.vendor_specific[QQ_STICKER_VENDOR_KEY] = True
        else:
            efb_msg = Message(type=MsgType.Text, text=data.get("summary") or "[Market face]", filename=emoji_id)
            if not saved:
                efb_msg.vendor_specific["qq_image_url"] = url
        efb_msg.vendor_specific[QQ_SHOP_STICKER_VENDOR_KEY] = {
            "series": data.get("emoji_package_id"),
            "sticker": emoji_id,
        }
        return [efb_msg]

    async def qq_sticker_face_wrapper(self, data, chat: Chat = None):
        """Big face as an animation, or a picture when it has no animation; empty list when it cannot be had."""
        face_id = int(data["id"])
        for kind in ("apng", "png"):
            picture = await self._qq_picture(QFACE_ASSET_URL.format(id=face_id, kind=kind), f"qface_{face_id}", chat)
            if picture:
                break
        else:
            return []
        if picture.mime == "image/png":
            try:
                gif = await asyncio.to_thread(_apng_to_gif, picture.path)
            except Exception:
                self.logger.warning("Could not convert big face %s to a GIF", face_id, exc_info=True)
                gif = None
            if gif:
                picture.file.close()
                picture.file = gif
                picture.path = gif.name
                picture.mime = "image/gif"
                picture.filename = f"qface_{face_id}.gif"
                picture.type = MsgType.Animation
        return [picture]

    async def qq_record_wrapper(self, data, _: Chat = None):  # Experimental!
        no_sound = Message(type=MsgType.Text, text="[QQ did not provide the sound of this voice message]")
        url = data.get("url") or ""
        if not url.startswith(("http://", "https://")) or "." not in url:
            return [no_sound]
        try:
            file = await download_voice(url)
            mime = await asyncio.to_thread(magic.from_file, file.name, mime=True)
            if isinstance(mime, bytes):
                mime = mime.decode()
            if mime == "application/json" or mime.startswith("text/"):  # what QQ answers when it refuses a download
                raise ValueError(f"the address answered with {mime}")
        except Exception as e:
            logging.getLogger(__name__).warning("Failed to download voice: %s", without_rkey(e))
            return [no_sound]
        return [Message(type=MsgType.Audio, file=file, path=file.name, mime=mime)]

    def qq_share_wrapper(self, data, _: Chat = None):
        efb_msg = Message(
            type=MsgType.Link,
            text="",
            attributes=LinkAttribute(
                title="" if "title" not in data else data["title"],
                description="" if "content" not in data else data["content"],
                image="" if "image" not in data else data["image"],
                url=data["url"],
            ),
        )
        return [efb_msg]

    def qq_location_wrapper(self, data, _: Chat = None):
        efb_msg = Message(
            text=data["content"],
            type=MsgType.Location,
            attributes=LocationAttribute(longitude=float(data["lon"]), latitude=float(data["lat"])),
        )
        return [efb_msg]

    def qq_shake_wrapper(self, _, __: Chat = None):
        efb_msg = Message(type=MsgType.Text, text=("[Your friend shakes you!]"))
        return [efb_msg]

    def qq_contact_wrapper(self, data, _: Chat = None):
        uid = data["id"]
        contact_type = data["type"]
        efb_msg = Message(
            type=MsgType.Text,
            text=("Chat Recommendation Received\nID: {}\nType: {}").format(uid, contact_type),
        )
        return [efb_msg]

    def qq_bface_wrapper(self, _, __: Chat = None):
        efb_msg = Message(
            type=MsgType.Unsupported,
            text=("[Here comes the BigFace Emoji, please check it on your phone]"),
        )
        return [efb_msg]

    def qq_small_face_wrapper(self, data, chat: Chat = None):
        # todo this function's maybe not necessary?
        pass

    def qq_sign_wrapper(self, data, _: Chat = None):
        location = ("at {}").format(data["location"]) if "location" in data else ("at Unknown Place")
        title = "" if "title" not in data else (("with title {}").format(data["title"]))
        efb_msg = Message(
            type=MsgType.Text,
            text=("signed in {location} {title}").format(title=title, location=location),
        )
        return [efb_msg]

    async def qq_rich_wrapper(self, data: dict, chat: Chat = None):  # Buggy, Help needed
        efb_messages = list()
        efb_msg = Message(
            type=MsgType.Unsupported,
            text=("[Here comes the Rich Text, dumping...] \n"),
        )
        for key, value in data.items():
            efb_msg.text += key + ": " + value + "\n"
        efb_messages.append(efb_msg)
        # Optimizations for rich messages
        # Group Broadcast
        _ = await self.qq_group_broadcast_wrapper(data, chat)
        if _ is not None:
            efb_messages.append(_)

        return efb_messages

    def qq_music_wrapper(self, data, _: Chat = None):
        efb_msg = Message()
        if data["type"] == "163":  # Netease Cloud Music
            efb_msg.type = MsgType.Text
            efb_msg.text = "https://music.163.com/#/song?id=" + data["id"]
        else:
            efb_msg.type = MsgType.Text
            efb_msg.text = data["text"]
        return [efb_msg]  # todo Port for other music platform

    def qq_text_simple_wrapper(self, text: str, ats: dict, emoji_list=None):  # This cute function only accepts string!
        efb_msg = Message()
        efb_msg.type = MsgType.Text
        efb_msg.text = text
        if ats:  # This is used to replace specific text with @blahblah
            # And Milkice really requires a brain check
            efb_msg.substitutions = Substitutions(ats)
        if emoji_list:  # (start, end, custom emoji id) ranges the master shows as Telegram custom emoji
            efb_msg.vendor_specific[CUSTOM_EMOJI_VENDOR_KEY] = list(emoji_list)
        return efb_msg

    def qq_text_cut_wrapper(self, text: str, messages: list, ats: dict, emoji_list: list):
        """
        Cut `text` at the (position, message) pairs in `messages`, and return the pieces and the messages in order.

        A piece next to a message is left out if it is only white space.
        """
        parts = []
        start = 0
        for position, message in [*messages, (len(text), None)]:
            piece = text[start:position]
            if piece.strip() or (piece and not messages):
                piece_ats = {(a - start, b - start): chat for (a, b), chat in ats.items() if start <= a < position}
                piece_emoji = [(a - start, b - start, cid) for a, b, cid in emoji_list if start <= a < position]
                parts.append(self.qq_text_simple_wrapper(piece, piece_ats, piece_emoji))
            if isinstance(message, Message):
                parts.append(message)
            start = position
        return parts

    def fits_telegram(self, parts: list) -> bool:
        """
        Whether the master can show `parts` without splitting or shortening them because of their text.

        It puts texts and pictures that follow each other into one Telegram message. That holds 4096 characters without
        a picture, 1024 with one and 32768 with more. A picture with its own text is a message of its own. Telegram
        counts UTF-16 units. The master counts escaped HTML for some texts, and shortens those from 4096 characters on.
        """
        pictures = (MsgType.Image, MsgType.Animation, MsgType.Video)
        for together, run in groupby(
            parts, lambda part: part.type == MsgType.Text or (part.type in pictures and not part.text)
        ):
            run = list(run)
            count = sum(part.type in pictures for part in run)
            limit = 1024 if count == 1 else 32768 if count else 4096
            text = html.escape("\n".join(part.text or "" for part in run))
            if together and MASTER_HEADER_LENGTH + len(text.encode("utf-16-le")) // 2 >= limit:
                return False
        return True

    def coolq_code_at_wrapper(self, uid):
        return "[CQ:at,qq={}]".format(uid)

    def coolq_code_image_wrapper(self, file, file_path, sticker=False):
        if file.closed:
            file = open(file.name)
        encoded_string = base64.b64encode(file.read())
        # Since base64 doesn't contain characters which isn't allowed in CQ Code,
        # there's no need to escape the special characters
        mark = "subType=1," if sticker else ""  # 1 is a saved custom face, see QQ_STICKER_SUBTYPES
        return "[CQ:image,{}file=base64://{}]".format(mark, encoded_string.decode())

    def coolq_voice_image_wrapper(self, file, file_path):
        if file.closed:
            file = open(file.name)
        encoded_string = base64.b64encode(file.read())
        # Since base64 doesn't contain characters which isn't allowed in CQ Code,
        # there's no need to escape the special characters
        return "[CQ:record,file=base64://{}]".format(encoded_string.decode())

    async def qq_file_after_wrapper(self, data):
        efb_msg = Message()
        efb_msg.file = data["file"]
        efb_msg.type = MsgType.File
        mime = await asyncio.to_thread(magic.from_file, efb_msg.file.name, mime=True)
        if isinstance(mime, bytes):
            mime = mime.decode()
        efb_msg.path = efb_msg.file.name
        efb_msg.mime = mime
        efb_msg.filename = data["filename"]
        return efb_msg

    async def qq_group_broadcast_wrapper(self, data, chat: Chat):
        try:
            at_list = {}
            content_data = json.loads(data["content"])
            text_data = base64.b64decode(content_data["mannounce"]["text"]).decode("UTF-8")
            title_data = base64.b64decode(content_data["mannounce"]["title"]).decode("UTF-8")
            text = "［群公告］ 【{title}】\n{text}".format(title=title_data, text=text_data)

            substitution_begin = len(text) + 1
            substitution_end = len(text) + len("@all") + 2
            text += " @all "

            at_list[(substitution_begin, substitution_end)] = chat.self

            if "pic" in content_data["mannounce"]:  # Picture Attached
                # Assuming there's only one picture
                data["url"] = "http://gdynamic.qpic.cn/gdynamic/{}/628".format(
                    content_data["mannounce"]["pic"][0]["url"]
                )
                efb_message = (await self.qq_image_wrapper(data))[0]
                efb_message.text = text
                efb_message.substitutions = Substitutions(at_list)
                return [efb_message]
            else:
                return self.qq_text_simple_wrapper(text, at_list)
        except Exception:
            return await self.qq_group_broadcast_alternative_wrapper(data, chat)

    async def qq_group_broadcast_alternative_wrapper(self, data, chat: Chat):
        try:
            at_list = {}
            content_data = json.loads(data["content"])
            group_id = content_data["mannounce"]["gc"]
            notice_raw_data = await self.inst.coolq_api_query("_get_group_notice", group_id=group_id)
            notice_data = json.loads(notice_raw_data)
            title_data = html.unescape(notice_data[0]["msg"]["title"])
            text_data = html.unescape(notice_data[0]["msg"]["text"])
            text = "［群公告］ 【{title}】\n{text}".format(title=title_data, text=text_data)

            substitution_begin = len(text) + 1
            substitution_end = len(text) + len("@all") + 2
            text += " @all "

            at_list[(substitution_begin, substitution_end)] = chat.self

            if "pics" in html.unescape(notice_data[0]["msg"]):  # Picture Attached
                # Assuming there's only one picture
                data["url"] = "http://gdynamic.qpic.cn/gdynamic/{}/628".format(notice_data[0]["msg"]["pics"][0]["id"])
                efb_message = (await self.qq_image_wrapper(data))[0]
                efb_message.text = text
                efb_message.substitutions = Substitutions(at_list)
                return [efb_message]
            else:
                return self.qq_text_simple_wrapper(text, at_list)
        except Exception:
            return None

    def qq_xml_wrapper(self, data, _: Chat = None):
        efb_msg = Message()
        efb_msg.type = MsgType.Text
        efb_msg.text = data["data"]
        return [efb_msg]

    async def _album_upload_items(self, group, album, batch, count):
        """What QQ lists of a group album upload. Right after the card the last pictures can still be missing, so the list
        is read again until it has `count` of them (0 if that is not known) or the time is up."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + ALBUM_LIST_TIMEOUT
        items, error = [], None
        while True:
            try:
                query = self.inst.coolq_api_query(
                    "get_group_album_upload", group_id=int(group), album_id=album, batch_id=batch
                )
                upload = await asyncio.wait_for(query, deadline - loop.time())
                items = max(items, [item for item in upload["items"] if item.get("url")], key=len)
            except Exception as e:  # noqa: BLE001 - the next read may work, and what is there still has to be sent
                error = e
            if 0 < count <= len(items):
                return items
            if loop.time() + ALBUM_LIST_PAUSE >= deadline:
                # EFB prints only errors by default, and missing pictures have to leave a trace.
                self.logger.error(
                    "Group album upload %s: %d of %s pictures listed, last error: %r",
                    batch,
                    len(items),
                    count or "?",
                    error,
                )
                return items
            await asyncio.sleep(ALBUM_LIST_PAUSE)

    async def _download_media(self, items, pictures, reasons, headers=BROWSER_HEADERS):
        """Download pictures and videos, four at once. Each goes into `pictures` under its number as soon as it is
        there, so that it is not lost when the time is up. Why one failed goes into `reasons`. `headers` are those for
        QQ's servers; the QQ Zone mirror's own server does not get them."""
        slots = asyncio.Semaphore(4)

        async def fetch(number, item):
            download_headers.set(headers if item.get("headers") is None else None)
            async with slots:
                if "headers" in item:
                    picture = await self._stored_file(item)
                elif item["type"] == "video":
                    (picture,) = await self.qq_video_wrapper({"url": item["url"], "file": item["id"]})
                else:
                    picture = await self._qq_picture(item["url"], item["id"])
            if picture and picture.type != MsgType.Text:
                pictures[number] = picture
            else:
                reasons.add(download_error.get())

        fetches = (fetch(number, item) for number, item in enumerate(items))
        errors = [error for error in await asyncio.gather(*fetches, return_exceptions=True) if error]
        if errors:
            raise errors[0]

    async def _stored_file(self, item):
        """A picture or video of a stored QQ Zone post; None if it is not there at the first try."""
        limit = getattr(self.inst, "file_size_limit_bytes", None)
        try:
            file = await async_get_file_with_limit(
                item["url"], limit or None, headers=item["headers"], _normalize=False, _single=True
            )
        except Exception:  # noqa: BLE001 - download_error has the reason
            return None
        mime = await asyncio.to_thread(magic.from_file, file.name, mime=True)
        if not mime.startswith(f"{item['type']}/"):
            file.close()
            return None
        kind = MsgType.Video if item["type"] == "video" else MsgType.Animation if "gif" in mime else MsgType.Image
        return Message(type=kind, file=file, path=file.name, mime=mime, filename=f"{item['id']}.{mime.split('/')[1]}")

    async def _album_upload_pictures(self, feed, chat):
        """The pictures and videos of a group album upload in album order, as far as they can be had in time."""
        query = parse_qs(urlparse(feed.get("jumpUrl", "")).query)
        group, album, batch = (query.get(key, [""])[0] for key in ("groupid", "albumid", "batchid"))
        # Card fields are supplied by the sender. Only read the albums of the group the card is in.
        if chat is None or chat.uid != f"group_{group}":
            return []
        stated = re.search(r"\d+", feed.get("forwardMessage", ""))
        count = int(stated[0]) if stated else 0
        pictures = {}

        async def read():
            await self._download_media(await self._album_upload_items(group, album, batch, count), pictures, set())

        try:
            await asyncio.wait_for(read(), ALBUM_UPLOAD_TIMEOUT)
        except Exception as e:  # noqa: BLE001 - whatever goes wrong, the card itself still has to arrive
            self.logger.warning("Group album upload %s: %d pictures, then %r", batch, len(pictures), e)
        return [pictures[number] for number in sorted(pictures)]

    async def _group_album_messages(self, meta, pictures=None):
        title = meta["title"]
        if meta.get("desc"):
            title += "\n" + meta["desc"]
        messages = await self._preview_card_messages(
            "群相册", title, meta.get("preview", ""), meta.get("jumpUrl", ""), pictures
        )
        return await self._name_by_md5(messages)

    async def _name_by_md5(self, messages):
        for message in messages:
            if message.type in (MsgType.Image, MsgType.Animation):
                # The form QQ gives the pictures of a message. The image fallback middleware takes the MD5 from it.
                md5 = await asyncio.to_thread(md5_of_file, message.path)
                message.filename = f"{md5}.image.{message.mime.split('/')[1]}"
        return messages

    async def _zone_post_from_store(self, link):
        """The text of the post at `link`, and its pictures and videos by number, as the QQ Zone mirror has it stored.
        Both are empty if it is not there or one of its files cannot be had."""
        text, pictures, reasons = "", {}, set()
        query = parse_qs(urlparse(link).query)
        if "i" not in query:
            return text, pictures
        try:
            lookup = asyncio.get_running_loop().run_in_executor(
                ZONE_STORE_THREAD, _stored_zone_post, int(query["u"][0]), query["i"][0]
            )
            text, items = await asyncio.wait_for(lookup, ZONE_STORE_TIMEOUT) or ("", [])
            if all(item["headers"] is not None or _is_qq_url(item["url"]) for item in items):
                download = self._download_media(items, pictures, reasons, BROWSER_HEADERS)
                await asyncio.wait_for(download, ZONE_STORE_FILES_TIMEOUT)
            else:
                reasons.add("not on a QQ host")
        except Exception as e:  # noqa: BLE001 - whatever goes wrong, there still is the page
            reasons.add(type(e).__name__)  # not its text, which could have something of the login in it
        if not reasons:
            return text, pictures
        self.logger.warning("QQ Zone post not taken from the store, %s %s", ", ".join(sorted(reasons)), link)
        for picture in pictures.values():
            picture.file.close()
        return "", {}

    async def _keep_zone_post(self, page, link):
        """Give the post on the page at `link` to the QQ Zone mirror, which then has it stored for the next share."""
        try:
            if keep := getattr(_zone_mirror(), "keep_shared_post", None):
                kept = asyncio.get_running_loop().run_in_executor(ZONE_STORE_THREAD, keep, page)
                await asyncio.wait_for(kept, ZONE_STORE_TIMEOUT)
        except Exception as e:  # noqa: BLE001 - whatever goes wrong, this share has all it needs
            # Without the error's text, as a database error can have the whole post in it.
            self.logger.warning("QQ Zone post not kept in the store, %s %s", type(e).__name__, link)

    async def _zone_post_messages(self, meta):
        """The post on a QQ Zone card: its whole text, then its pictures and videos. Empty if it cannot be read."""
        link, page, text, items, pictures, reasons = "", None, "", [], {}, set()

        async def read():
            nonlocal page, text, items
            page = await _read_zone_post(link)
            text, items = _zone_post_content(page)
            on_qq = [item for item in items if _is_qq_url(item["url"])]
            if len(on_qq) < len(items):
                reasons.add("not on a QQ host")
            await self._download_media(on_qq, pictures, reasons, BROWSER_HEADERS)

        try:
            link = _zone_post_link(meta)
            text, pictures = await self._zone_post_from_store(link)
            if not text:
                await asyncio.wait_for(read(), ZONE_POST_TIMEOUT)
        except Exception as e:  # noqa: BLE001 - whatever goes wrong, the card itself still has to arrive
            reasons.add(repr(e))
        error = ", ".join(sorted(reasons))
        # EFB prints only errors by default, and what is missing has to leave a trace.
        if not text:
            self.logger.error("QQ Zone post not read, its card is sent as it is: %s %s", error, link)
            return []
        if page:
            await self._keep_zone_post(page, link)
        if len(pictures) < len(items):
            self.logger.error("QQ Zone post: %d of %d pictures, %s %s", len(pictures), len(items), error, link)
            text += f"\n\n[图片和视频共 {len(items)} 个，这里有 {len(pictures)} 个]"
        message = Message(type=MsgType.Text, text=f"{text}\n\n{link}")
        return await self._name_by_md5([message, *(pictures[number] for number in sorted(pictures))])

    async def _preview_card_messages(self, tag, title, preview, link, pictures=None):
        caption = f"【{tag}】\n\n{title}"
        text = "\n\n".join(filter(None, (caption, link)))
        if pictures:
            return [Message(type=MsgType.Text, text=text), *pictures]

        # Card fields are supplied by the sender. Only fetch QQ-hosted previews.
        if _is_qq_url(preview):
            image = (await self.qq_image_wrapper({"url": preview}))[0]
            if image.file:
                if image.mime.startswith("image/"):
                    image.text = text
                    return [image]
                image.file.close()

        urls = "\n".join(filter(None, (preview, link)))
        return [Message(type=MsgType.Text, text="\n\n".join(filter(None, (caption, urls))))]

    async def qq_json_wrapper(self, data, chat: Chat = None):
        efb_msg = Message()
        efb_msg.type = MsgType.Text
        efb_msg.text = data["data"]

        try:
            # In general, data['data'] is a JSON string
            dict_data = json.loads(efb_msg.text)
            if not isinstance(dict_data, dict) or "app" not in dict_data:
                return [efb_msg]

            # Group of announcement
            if dict_data["app"] == "com.tencent.mannounce":
                meta_mannounce = dict_data["meta"]["mannounce"]
                efb_msg.text = "[{prompt}]\n\n{text}".format(
                    prompt=str(base64.b64decode(meta_mannounce["title"]), "UTF-8"),
                    text=str(base64.b64decode(meta_mannounce["text"]), "UTF-8"),
                )

            # Watch, listen and play together
            elif dict_data["app"] == "com.tencent.together":
                meta_invite = dict_data["meta"]["invite"]
                efb_msg.text = "[{prompt}]\n\n{text}\n\n{cover}".format(
                    prompt=meta_invite["title"],
                    text=meta_invite["summary"],
                    cover=meta_invite["cover"],
                )

            # QQ vip card
            elif dict_data["app"] == "com.tencent.qqvip_singlepic":
                efb_msg.text = efb_msg.text

            # Tencent mini App (01 unknown)
            elif dict_data["app"] == "com.tencent.miniapp_01":
                meta_detail1 = dict_data["meta"]["detail_1"]
                url = meta_detail1["qqdocurl"] if "qqdocurl" in meta_detail1 else meta_detail1["url"]
                efb_msg.text = "{prompt}\n\n{desc}\n\n{url}\n\n{preview}".format(
                    prompt=dict_data["prompt"],
                    desc=meta_detail1["desc"],
                    url=url,
                    preview=meta_detail1["preview"],
                )

            # Tencent mini App (lua version)
            elif dict_data["app"] == "com.tencent.miniapp.lua":
                meta_miniapp = dict_data["meta"]["miniapp"]
                bizsrc = dict_data.get("bizsrc", "")

                if bizsrc == "groupalbum.upload":
                    return await self._group_album_messages(meta_miniapp)
                elif bizsrc == "qzone.shuoshuosharepicture":
                    # QQ空间说说分享
                    if messages := await self._zone_post_messages(meta_miniapp):
                        return messages
                    preview = meta_miniapp.get("preview", "")
                    jumpUrl = meta_miniapp.get("jumpUrl", meta_miniapp.get("legacyUrl", ""))
                    if jumpUrl.startswith("mqqapi://qzoneschema/"):
                        try:
                            schema = parse_qs(urlparse(jumpUrl).query).get("schema", [""])[0]
                            schema_url = base64.b64decode(schema, validate=True).decode("utf-8")
                            schema_params = parse_qs(urlparse(schema_url).query)
                            oldlink = schema_params.get("oldlink", [""])[0]
                            if oldlink:
                                link_parts = urlparse(oldlink)
                                link_params = parse_qs(link_parts.query)
                                for key in ("subid", "uin"):
                                    if key in schema_params and key not in link_params:
                                        link_params[key] = schema_params[key]
                                from urllib.parse import urlencode, urlunparse

                                jumpUrl = urlunparse(link_parts._replace(query=urlencode(link_params, doseq=True)))
                        except (ValueError, UnicodeDecodeError):
                            pass
                    urls = [preview, jumpUrl] if preview else [jumpUrl]
                    urls = [url for url in urls if url]  # Remove empty URLs
                    efb_msg.text = "【{tag}】\n\n{title}\n\n{urls}".format(
                        tag=meta_miniapp.get("tag", "QQ空间"), title=meta_miniapp["title"], urls="\n".join(urls)
                    )
                elif bizsrc == "qzone.albumshare":
                    # QQ空间相册分享
                    preview = meta_miniapp.get("preview", "")
                    jumpUrl = meta_miniapp.get("jumpUrl", "")
                    urls = [preview, jumpUrl] if preview else [jumpUrl]
                    urls = [url for url in urls if url]  # Remove empty URLs
                    efb_msg.text = "【{tag}】\n\n{title}\n\n{urls}".format(
                        tag=meta_miniapp.get("tag", "QQ空间相册"), title=meta_miniapp["title"], urls="\n".join(urls)
                    )
                elif bizsrc == "miniapp.nativeshare":
                    # 微信小程序
                    preview = meta_miniapp.get("preview", "")
                    jumpUrl = meta_miniapp.get("jumpUrl", "")
                    urls = [preview, jumpUrl] if preview else [jumpUrl]
                    urls = [url for url in urls if url]  # Remove empty URLs
                    efb_msg.text = "【{tag}】\n\n{title}\n来源：{source}\n\n{urls}".format(
                        tag=meta_miniapp["tag"],
                        title=meta_miniapp["title"],
                        source=meta_miniapp["source"],
                        urls="\n".join(urls),
                    )
                else:
                    # Generic mini app
                    preview = meta_miniapp.get("preview", "")
                    jumpUrl = meta_miniapp.get("jumpUrl", "")
                    urls = [preview, jumpUrl] if preview else [jumpUrl]
                    urls = [url for url in urls if url]  # Remove empty URLs
                    efb_msg.text = "【{tag}】\n\n{title}\n\n{urls}".format(
                        tag=meta_miniapp.get("tag", "小程序"), title=meta_miniapp["title"], urls="\n".join(urls)
                    )

            # 图文
            elif dict_data["app"] == "com.tencent.tuwen.lua":
                bizsrc = dict_data.get("bizsrc", "")
                meta_news = dict_data["meta"]["news"]

                if bizsrc == "groupalbum.interact":
                    return await self._group_album_messages(meta_news)
                elif bizsrc == "qzone.shuoshuoshareonlytext" and (
                    messages := await self._zone_post_messages(meta_news)
                ):
                    return messages
                else:
                    # 其他
                    tag = meta_news.get("tag", "链接")
                    title = meta_news["title"]
                    desc = meta_news.get("desc", "")
                    jumpUrl = meta_news["jumpUrl"]

                    urls = [jumpUrl]
                    urls = [url for url in urls if url]  # Remove empty URLs

                    efb_msg.text = "[分享] 【{tag}】\n\n{title}\n{desc}\n\n{urls}".format(
                        tag=tag, title=title, desc=desc, urls="\n".join(urls)
                    )

            # 音乐
            elif dict_data["app"] == "com.tencent.music.lua":
                meta_music = dict_data["meta"]["music"]
                musicUrl = meta_music.get("musicUrl", "")
                efb_msg.text = "[{tag}] {title} - {desc}\n{musicUrl}".format(
                    tag=meta_music.get("tag", "音乐"),
                    title=meta_music["title"],
                    desc=meta_music.get("desc", ""),
                    musicUrl=musicUrl,
                )

            # QQ频道
            elif dict_data["app"] == "com.tencent.forum":
                meta_detail = dict_data["meta"]["detail"]
                channel_info = meta_detail.get("channel_info", {})
                feed = meta_detail.get("feed", {})

                feed_text = ""
                if "contents" in feed and "contents" in feed["contents"]:
                    for content in feed["contents"]["contents"]:
                        if content["type"] == 1 and "text_content" in content:
                            feed_text += content["text_content"]["text"]

                efb_msg.text = (
                    "【频道帖子】\n\n频道：{channel_name}\n群组：{guild_name}\n\n{text}\n\n{jump_url}".format(
                        channel_name=channel_info.get("channel_name", ""),
                        guild_name=channel_info.get("guild_name", ""),
                        text=feed_text,
                        jump_url=meta_detail.get("jump_url", ""),
                    )
                )

            # QQ频道帖子分享、群相册上传
            elif dict_data["app"] == "com.tencent.feed.lua":
                meta_feed = dict_data["meta"]["feed"]
                if dict_data.get("bizsrc") == "group_album.upload":
                    count = meta_feed.get("forwardMessage", "")
                    album = {
                        "title": meta_feed["title"],
                        # QQ has sent 0 for an upload that did have a picture
                        "desc": "" if count.startswith("上传0") else count,
                        "preview": meta_feed.get("cover", ""),
                        # jumpUrl is an mqzone:// link for the QQ app, pcJumpUrl its web address
                        "jumpUrl": meta_feed.get("pcJumpUrl", ""),
                    }
                    # The card shows one picture, which is all there is to an upload of one, unless that is a video
                    single = count.startswith(("上传1张", "上传1个")) and "视频" not in count
                    pictures = [] if single else await self._album_upload_pictures(meta_feed, chat)
                    return await self._group_album_messages(album, pictures)
                return await self._preview_card_messages(
                    "频道帖子", meta_feed["title"], meta_feed.get("cover", ""), meta_feed.get("jumpUrl", "")
                )

            # 新建群相册 (its preview is only QQ's empty-album placeholder)
            elif dict_data["app"] == "com.tencent.activity.md" and dict_data.get("bizsrc") == "group_album.creatalbum":
                meta_activity = dict_data["meta"]["activity"]
                album = {"title": meta_activity["desc"], "jumpUrl": meta_activity["jumpUrl"]["pcJumpUrl"]}
                return await self._group_album_messages(album)

            # 邀请进群 (its buttons open the same link as the card)
            elif dict_data["app"] == "com.tencent.gamecenter.qqsy":
                meta_share = dict_data["meta"]["shareData"]
                return await self._preview_card_messages(
                    meta_share.get("appname") or "分享",
                    meta_share["title"],
                    meta_share.get("preview", ""),
                    meta_share.get("jumpURL", ""),
                )

            elif dict_data["app"] == "com.tencent.eventshare.lua":
                meta_eventshare = dict_data["meta"]["eventshare"]
                efb_msg.text = "【{tag}】\n\n{title}\n\n{jumpURL}".format(
                    tag=meta_eventshare.get("tag", "活动"),
                    title=meta_eventshare["title"],
                    jumpURL=meta_eventshare["jumpURL"],
                )

            elif dict_data["app"] == "com.tencent.contact.lua":
                meta_contact = dict_data["meta"]["contact"]
                efb_msg.text = "【{tag}】\n\n{nickname}\n{contact}\n\n{jumpUrl}".format(
                    tag=meta_contact.get("tag", "联系人"),
                    nickname=meta_contact["nickname"],
                    contact=meta_contact.get("contact", ""),
                    jumpUrl=meta_contact["jumpUrl"],
                )

            elif dict_data["app"] == "com.tencent.autoreply":
                meta_metadata = dict_data["meta"]["metadata"]
                buttons = "\n".join([button["name"] for button in meta_metadata["buttons"]])
                efb_msg.text = "【{title}】\n\n{buttons}".format(title=meta_metadata["title"], buttons=buttons)

            elif dict_data["app"] == "com.tencent.qun.pro":
                meta_contact = dict_data["meta"]["contact"]
                efb_msg.text = "【{tag}】\n\n{title}\n{desc}\n\n{jumpUrl}".format(
                    tag=meta_contact.get("tag", "频道"),
                    title=meta_contact["title"],
                    desc=meta_contact.get("desc", ""),
                    jumpUrl=meta_contact["jumpUrl"],
                )

            elif dict_data["app"] == "com.tencent.postguidance":
                meta_invite = dict_data["meta"]["invite"]
                efb_msg.text = "【{tag}】\n\n{title}".format(
                    tag=meta_invite.get("tag", "群帖子"), title=meta_invite["title"]
                )

            # Tencent group photo upload
            elif dict_data["app"] == "com.tencent.groupphoto":
                album_name = dict_data["meta"]["albumData"]["title"]
                photo_urls = ["https://" + i["url"] for i in dict_data["meta"]["albumData"]["pics"]]
                efb_msg.text = "【群相册】\n\n{}\n\n{}".format(album_name, "\n".join(photo_urls))

            # Tencent group photo album create
            elif dict_data["app"] == "com.tencent.qzone.albumShare":
                album_name = dict_data["meta"]["albumData"]["title"]
                efb_msg.text = "【群相册】\n\n{}".format(album_name)

            # Shared third-party Apps
            elif dict_data["app"] == "com.tencent.structmsg":
                meta_view = dict_data["meta"][dict_data["view"]]
                preview = meta_view.get("preview", "")
                jumpUrl = meta_view.get("jumpUrl", "")
                urls = [preview, jumpUrl] if preview else [jumpUrl]
                urls = [url for url in urls if url]  # Remove empty URLs
                efb_msg.text = "{prompt}\n\n{desc}\n\n{urls}".format(
                    prompt=dict_data["prompt"],
                    desc=meta_view["desc"],
                    urls="\n".join(urls),
                )

            elif dict_data["app"] == "com.tencent.map":
                efb_msg.text = "【位置消息】\n地址：{}\n点击导航（高德）： \
                    https://urljump.vercel.app/?query=amapuri://route/plan?dev=0&dlat={}&dlon={}".format(
                    dict_data["meta"]["Location.Search"]["address"],
                    dict_data["meta"]["Location.Search"]["lat"],
                    dict_data["meta"]["Location.Search"]["lng"],
                )

            elif dict_data["app"] == "com.tencent.qq.checkin":
                efb_msg.text = "【群签到】\n内容：{}\n图片：{}".format(
                    dict_data["meta"]["checkInData"]["desc"], dict_data["meta"]["checkInData"]["cover"]["url"]
                )

        except Exception:
            self.logger.error(f"json_wrapper_info: {data}\nexc_info:{sys.exc_info()[0]}")

        return [efb_msg]

    async def qq_video_wrapper(self, data, _: Chat = None):
        limit = getattr(self.inst, "file_size_limit_bytes", None)
        efb_msg = Message()
        try:
            if limit:
                efb_file = await download_file_with_limit(data["url"], max_bytes=limit)
            else:
                efb_file = await download_file(data["url"])

            if efb_file is None:
                efb_msg.type = MsgType.Text
                efb_msg.text = f"[Video download failed locally, but receiving platform may still be able to load it]\n{data.get('url', '')}"
                self.logger.warning("Failed to download video from URL: %s", without_rkey(data.get("url", "N/A")))
                return [efb_msg]

            efb_msg.type = MsgType.Video
            efb_msg.file = efb_file
            mime = await asyncio.to_thread(magic.from_file, efb_msg.file.name, mime=True)
            if isinstance(mime, bytes):
                mime = mime.decode()
            efb_msg.filename = data["file"] if "file" in data else efb_msg.file.name
            efb_msg.filename += "." + str(mime).split("/")[1]
            efb_msg.path = efb_msg.file.name
            efb_msg.mime = mime
        except DownloadTooLargeError:
            # Over-limit: return a File-type message with link in text, no file
            efb_msg.type = MsgType.Text
            efb_msg.filename = data.get("file") or "video"
            mb = int(limit / (1024 * 1024)) if limit else 0
            efb_msg.text = f"[Video exceeds size limit ({mb} MB). Not auto-downloaded]\n{data.get('url','')}"
        except Exception:
            efb_msg.type = MsgType.Text
            efb_msg.text = f"[Video download failed]\n{data.get('url', '')}"
            self.logger.warning("Failed to download video from URL: %s", without_rkey(data.get("url", "N/A")))
        return [efb_msg]

    def qq_redbag_wrapper(self, data, _: Chat = None):
        efb_msg = Message(type=MsgType.Text, text=f"QQ红包: {data['title']}")
        return [efb_msg]

    def qq_file_wrapper(self, data, _: Chat = None):
        # no need to return, the async_download_file and handle_group_file_upload_msg handle it
        return []

    def qq_unsupported_wrapper(self, data, _: Chat = None):
        efb_msg = Message(type=MsgType.Unsupported, text=data)
        return [efb_msg]
