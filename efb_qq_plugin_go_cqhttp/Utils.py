import asyncio
import base64
import hashlib
import json
import logging
import re
import subprocess
import sys
import tempfile
import urllib.parse
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from pathlib import Path
from typing import Any, BinaryIO, Dict, Optional, Union, cast

import httpx
import pydub
from ehforwarderbot import Message, coordinator

logger = logging.getLogger(__name__)
_QQ_MEDIA_HOST = "multimedia.nt.qq.com.cn"
_SILK_DECODE_SECONDS = 30

# created by JogleLew and jqqqqqqqqqq, optimized based on Tim's emoji support, updated by xzsk2 to mobileqq v8.8.11
qq_emoji_list = {
    0: "😮",
    1: "😣",
    2: "😍",
    3: "😳",
    4: "😎",
    5: "😭",
    6: "☺️",
    7: "😷",
    8: "😴",
    9: "😭",
    10: "😰",
    11: "😡",
    12: "😝",
    13: "😃",
    14: "🙂",
    15: "🙁",
    16: "🤓",
    17: "[Empty]",
    18: "😤",
    19: "😨",
    20: "😏",
    21: "😊",
    22: "🙄",
    23: "😕",
    24: "🤤",
    25: "😪",
    26: "😨",
    27: "😓",
    28: "😬",
    29: "🤑",
    30: "✊",
    31: "😤",
    32: "🤔",
    33: "🤐",
    34: "😵",
    35: "😩",
    36: "💣",
    37: "💀",
    38: "🔨",
    39: "👋",
    40: "[Empty]",
    41: "😮",
    42: "💑",
    43: "🕺",
    44: "[Empty]",
    45: "[Empty]",
    46: "🐷",
    47: "[Empty]",
    48: "[Empty]",
    49: "🤷",
    50: "[Empty]",
    51: "[Empty]",
    52: "[Empty]",
    53: "🎂",
    54: "⚡",
    55: "💣",
    56: "🔪",
    57: "⚽️",
    58: "[Empty]",
    59: "💩",
    60: "☕️",
    61: "🍚",
    62: "[Empty]",
    63: "🌹",
    64: "🥀",
    65: "[Empty]",
    66: "❤️",
    67: "💔️",
    68: "[Empty]",
    69: "🎁",
    70: "[Empty]",
    71: "[Empty]",
    72: "[Empty]",
    73: "[Empty]",
    74: "🌞️",
    75: "🌃",
    76: "👍",
    77: "👎",
    78: "🤝",
    79: "✌️",
    80: "[Empty]",
    81: "[Empty]",
    82: "[Empty]",
    83: "[Empty]",
    84: "[Empty]",
    85: "🥰",
    86: "[怄火]",
    87: "[Empty]",
    88: "[Empty]",
    89: "🍉",
    90: "[Empty]",
    91: "[Empty]",
    92: "[Empty]",
    93: "[Empty]",
    94: "[Empty]",
    95: "[Empty]",
    96: "😅",
    97: "[擦汗]",
    98: "[抠鼻]",
    99: "👏",
    100: "[糗大了]",
    101: "😏",
    102: "😏",
    103: "😏",
    104: "🥱",
    105: "[鄙视]",
    106: "😭",
    107: "😭",
    108: "[阴险]",
    109: "😚",
    110: "🙀",
    111: "[可怜]",
    112: "🔪",
    113: "🍺",
    114: "🏀",
    115: "🏓",
    116: "❤️",
    117: "🐞",
    118: "[抱拳]",
    119: "[勾引]",
    120: "✊",
    121: "[差劲]",
    122: "🤟",
    123: "🚫",
    124: "👌",
    125: "[转圈]",
    126: "[磕头]",
    127: "[回头]",
    128: "[跳绳]",
    129: "👋",
    130: "[激动]",
    131: "[街舞]",
    132: "😘",
    133: "[左太极]",
    134: "[右太极]",
    135: "[Empty]",
    136: "[双喜]",
    137: "🧨",
    138: "🏮",
    139: "💰",
    140: "[K歌]",
    141: "🛍️",
    142: "📧",
    143: "[帅]",
    144: "👏",
    145: "🙏",
    146: "[爆筋]",
    147: "🍭",
    148: "🍼",
    149: "[下面]",
    150: "🍌",
    151: "🛩",
    152: "🚗",
    153: "🚅",
    154: "[车厢]",
    155: "[高铁右车头]",
    156: "🌥",
    157: "下雨",
    158: "💵",
    159: "🐼",
    160: "💡",
    161: "[风车]",
    162: "⏰",
    163: "🌂",
    164: "[彩球]",
    165: "💍",
    166: "🛋",
    167: "[纸巾]",
    168: "💊",
    169: "🔫",
    170: "🐸",
    171: "🍵",
    172: "[眨眼睛]",
    173: "😭",
    174: "[无奈]",
    175: "[卖萌]",
    176: "[小纠结]",
    177: "[喷血]",
    178: "[斜眼笑]",
    179: "[doge]",
    180: "[惊喜]",
    181: "[骚扰]",
    182: "😹",
    183: "[我最美]",
    184: "🦀",
    185: "[羊驼]",
    186: "[Empty]",
    187: "👻",
    188: "🥚",
    189: "[Empty]",
    190: "🌼",
    191: "[Empty]",
    192: "🧧",
    193: "😄",
    194: "😞",
    195: "[Empty]",
    196: "[Empty]",
    197: "[冷漠]",
    198: "[呃]",
    199: "👍",
    200: "👋",
    201: "👍",
    202: "[无聊]",
    203: "[托脸]",
    204: "[吃]",
    205: "💐",
    206: "😨",
    207: "[花痴]",
    208: "[小样儿]",
    209: "[Empty]",
    210: "😭",
    211: "[我不看]",
    212: "[托腮]",
    213: "[Empty]",
    214: "😙",
    215: "[糊脸]",
    216: "[拍头]",
    217: "[扯一扯]",
    218: "[舔一舔]",
    219: "[蹭一蹭]",
    220: "[拽炸天]",
    221: "[顶呱呱]",
    222: "🤗",
    223: "[暴击]",
    224: "🔫",
    225: "[撩一撩]",
    226: "[拍桌]",
    227: "👏",
    228: "[恭喜]",
    229: "🍻",
    230: "[嘲讽]",
    231: "[哼]",
    232: "[佛系]",
    233: "[掐一掐]",
    234: "😮",
    235: "[颤抖]",
    236: "[啃头]",
    237: "[偷看]",
    238: "[扇脸]",
    239: "[原谅]",
    240: "[喷脸]",
    241: "🎂",
    242: "[头撞击]",
    243: "[甩头]",
    244: "[扔狗]",
    245: "[加油必胜]",
    246: "[加油抱抱]",
    247: "[口罩护体]",
    248: "[Empty]",
    249: "[Empty]",
    250: "[Empty]",
    251: "[Empty]",
    252: "[Empty]",
    253: "[Empty]",
    254: "[Empty]",
    255: "[Empty]",
    256: "😲",
    257: "😟",
    258: "😍",
    259: "😳",
    260: "[搬砖中]",
    261: "[忙到飞起]",
    262: "[脑阔疼]",
    263: "[沧桑]",
    264: "[捂脸]",
    265: "[辣眼睛]",
    266: "[哦哟]",
    267: "[头秃]",
    268: "[问号脸]",
    269: "[暗中观察]",
    270: "[emm]",
    271: "[吃瓜]",
    272: "[呵呵哒]",
    273: "[我酸了]",
    274: "[太南了]",
    275: "[Empty]",
    276: "[辣椒酱]",
    277: "[汪汪]",
    278: "[汗]",
    279: "[打脸]",
    280: "[击掌]",
    281: "[无眼笑]",
    282: "[敬礼]",
    283: "[狂笑]",
    284: "[面无表情]",
    285: "[摸鱼]",
    286: "[魔鬼笑]",
    287: "[哦]",
    288: "[请]",
    289: "[睁眼]",
    290: "[敲开心]",
    291: "[震惊]",
    292: "[让我康康]",
    293: "[摸锦鲤]",
    294: "[期待]",
    295: "[拿到红包]",
    296: "[真好]",
    297: "[拜谢]",
    298: "[元宝]",
    299: "[牛啊]",
    300: "[胖三斤]",
    301: "[好闪]",
    302: "[左拜年]",
    303: "[右拜年]",
    304: "[红包包]",
    305: "[右亲亲]",
    306: "[牛气冲天]",
    307: "[喵喵]",
    308: "[求红包]",
    309: "[谢红包]",
    310: "[新年烟花]",
    311: "[打call]",
    312: "[变形]",
    313: "[嗑到了]",
    314: "[仔细分析]",
    315: "[加油]",
    316: "[我没事]",
    317: "[菜狗]",
    318: "[崇拜]",
    319: "[比心]",
    320: "[庆祝]",
    321: "[老色痞]",
    322: "[拒绝]",
    323: "[嫌弃]",
}


# Where the Telegram master reads custom emoji inside a message text: [(start, end, custom_emoji_id), ...].
CUSTOM_EMOJI_VENDOR_KEY = "blueset.telegram.custom_emoji"

# Set to True on the message of a picture that QQ marks as a sticker; the Telegram master then sends the picture as one.
QQ_STICKER_VENDOR_KEY = "blueset.telegram.qq_sticker"

# The Telegram master sets it to True on an animation that is a sticker in Telegram.
TELEGRAM_STICKER_VENDOR_KEY = "blueset.telegram.sticker"

# Which sticker of QQ's shop the message is: {"series": id of its series, "sticker": its own id}.
QQ_SHOP_STICKER_VENDOR_KEY = "blueset.telegram.qq_shop_sticker"

# When the message was originally sent (Unix time), if it is delivered late; the Telegram master then shows it.
SOURCE_TIME_VENDOR_KEY = "blueset.telegram.source_time"

# When the event says the message was sent (Unix time), late or not; unlike the source time it is not for display.
SENT_TIME_VENDOR_KEY = "blueset.telegram.sent_time"

# On each message made from a QQ message that became several, in QQ's order:
# {"id": the QQ message id, "number": 1 to total, "total": how many there are}. Those of a group album upload and the
# pictures of a forward also have "rich": True. The Telegram master then sends a rich message even for one picture,
# which can be replaced later and holds more text than a caption.
MESSAGE_PART_VENDOR_KEY = "blueset.telegram.message_part"

# On each message made from a QQ message that answers another one: the uid of the answered message, for the log of the
# Telegram master. The reply is quoted by hand; with a `target`, Telegram would show it a second time.
REPLY_TO_VENDOR_KEY = "blueset.telegram.reply_to"

# On the first message of a reply: the quote of the answered message, which is not in its text. The master replies
# in Telegram, and puts the quote in front of the text where the reply alone would not show what it answers.
QUOTE_VENDOR_KEY = "blueset.telegram.quote"

# What a quoted message shows in the place of each segment that is not text, face or mention.
_QUOTED_SEGMENTS = {
    "image": "[Image]",
    "record": "[Voice]",
    "video": "[Video]",
    "file": "[File]",
    "forward": "[Forwarded messages]",
    "mface": "[Sticker]",
    "json": "[Card]",
    "xml": "[Card]",
}


def quoted_segment(kind: str, data: dict[str, Any]) -> str:
    """The placeholder for a segment of a quoted message."""
    if kind == "face" and data.get("type") == "sticker":
        return "[Sticker]"
    if kind == "face":
        return qq_emoji_list.get(int(data["id"]), "\u2753")  # ❓
    return _QUOTED_SEGMENTS.get(kind, f"[{kind}]")


def set_source_time(msg: Message, context: dict[str, Any]) -> None:
    """Pass on the `source_time` of the event `msg` was made from; events that arrive live have none."""
    if "source_time" in context:
        msg.vendor_specific[SOURCE_TIME_VENDOR_KEY] = context["source_time"]


def load_qq_face_map(path: Path) -> Dict[int, Dict[str, str]]:
    """
    Read the QQ face -> Telegram custom emoji map: `{"<face id>": {"custom_emoji_id": ..., "emoji": ...}}`.

    Returns `{face id: {"custom_emoji_id", "emoji"}}`; a missing or unreadable file, or an entry that is not
    well formed, is left out so that the face keeps its text.
    """
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.warning("Could not read the QQ face map %s", path, exc_info=True)
        return {}
    faces: Dict[int, Dict[str, str]] = {}
    for key, entry in raw.items() if isinstance(raw, dict) else ():
        try:
            face_id = int(key)
            custom_emoji_id, emoji = entry["custom_emoji_id"], entry["emoji"]
        except (ValueError, TypeError, KeyError):
            continue
        if isinstance(custom_emoji_id, str) and custom_emoji_id and isinstance(emoji, str) and emoji:
            faces[face_id] = {"custom_emoji_id": custom_emoji_id, "emoji": emoji}
    return faces


class DownloadTooLargeError(Exception):
    """Raised when a download exceeds the configured size limit."""


# Why the last download of the running task failed, and at which host. The message wrappers only tell that it did.
# This goes to the log, so never the whole address, which can have a key in it.
download_error: ContextVar[str] = ContextVar("download_error", default="no picture or video at the address")


def failure_reason(error: str, url: str) -> str:
    """The error and the host of a failed download, without the parameters of its address, which can be keys. The QQ
    client has given addresses without a path: there they are part of the host, and httpx's error can quote them."""
    return re.sub(r"[?&][^\s'\"]*", "", f"{error} at {urllib.parse.urlparse(url).hostname}")


# What Chrome on an Android phone sends with every web request. The "Not)A;Brand" part and the order of the three names
# go with the version: Chromium computes them from it (GenerateBrandVersionList in user_agent_utils.cc).
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/160.0.0.0 Mobile Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "sec-ch-ua": '"Chromium";v="160", "Google Chrome";v="160", "Not)A;Brand";v="99"',
    "sec-ch-ua-mobile": "?1",
    "sec-ch-ua-platform": '"Android"',
}

# Headers for all downloads of the running task and their retries. None, for our own server, leaves httpx's own.
download_headers: ContextVar[Optional[Dict[str, str]]] = ContextVar("download_headers", default=BROWSER_HEADERS)


def normalize_qq_download_url(url: str) -> str:
    """
    Normalize QQ download URLs by replacing IP addresses with multimedia.nt.qq.com.cn domain.
    This improves connectivity and fixes SSL certificate validation issues.

    Examples:
    - https://43.128.17.103/download?... -> https://multimedia.nt.qq.com.cn/download?...
    - https://c2cpicdw.qpic.cn/download?... -> https://multimedia.nt.qq.com.cn/download?...
    """
    # Group-file URLs use a signed ftn_handler endpoint whose host must remain intact.
    if "/ftn_handler/" in url:
        return url

    # Replace IP addresses (with or without port) with NTQQ domain
    url = re.sub(r"https?://\d+\.\d+\.\d+\.\d+(:\d+)?/", f"https://{_QQ_MEDIA_HOST}/", url)

    # Also replace problematic qpic.cn domains with better NTQQ domain
    url = url.replace("c2cpicdw.qpic.cn", _QQ_MEDIA_HOST)
    url = url.replace("gchat.qpic.cn", _QQ_MEDIA_HOST)

    return url


async def async_get_file(url: str) -> BinaryIO:
    # Normalize URL to use NTQQ domain for better connectivity
    url = normalize_qq_download_url(url)

    temp_file = cast(BinaryIO, tempfile.NamedTemporaryFile())  # the wrapper passes everything on to a binary file
    try:
        async with httpx.AsyncClient(headers=download_headers.get()) as client:
            resp = await client.get(url)
            temp_file.write(resp.content)
            if temp_file.seek(0, 2) <= 0:
                raise EOFError("File downloaded is Empty")
            temp_file.seek(0)
    except Exception as e:
        temp_file.close()
        raise e
    return temp_file


_RKEY_PARAM = re.compile(r"(?<=[?&])rkey=([^&]*)")
_RKEY_IN_TEXT = re.compile(r"([?&])rkey=[^&\s'\"]*(&?)")


def without_rkey(text: object) -> str:
    """Drop rkey parameters from a URL or message, so keys never reach the logs."""
    return _RKEY_IN_TEXT.sub(lambda match: match.group(1) if match.group(2) else "", str(text))


_IMAGE_CQ_CODE = re.compile(r"\[CQ:image(?:,[^\]]*)?\]")


def image_cq_codes_to_placeholder(text: str) -> str:
    """Replace image CQ codes in quoted text, which carry the image URL and its rkey."""
    return _IMAGE_CQ_CODE.sub("[Image]", text)


# Fresh rkeys from the QQ client's /get_rkey, by rkey type (20 for group images, 10 for private ones).
# The client keeps the keys itself and fetches new ones 5 minutes before they expire.
_RKEY_TYPES = {1407: 20, 1406: 10}
_RKEY_FETCH_TIMEOUT = 10.0
_rkey_fetcher: Optional[Callable[[], Awaitable[Any]]] = None


def set_rkey_fetcher(fetcher: Optional[Callable[[], Awaitable[Any]]]) -> None:
    """Install the coroutine that returns the QQ client's /get_rkey payload."""
    global _rkey_fetcher
    _rkey_fetcher = fetcher


async def get_fresh_rkey(appid: Optional[int]) -> Optional[str]:
    """Return the QQ client's current rkey of the type <appid> uses."""
    key_type = _RKEY_TYPES.get(appid)  # type: ignore[arg-type]
    if key_type is None or _rkey_fetcher is None:
        return None
    try:
        records = await asyncio.wait_for(_rkey_fetcher(), timeout=_RKEY_FETCH_TIMEOUT)
        return next((record["rkey"] for record in records if record["type"] == key_type), None)
    except Exception as e:
        logger.warning("Could not fetch a fresh rkey: %s", e)
        return None


def _appid_of(url: str) -> Optional[int]:
    values = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("appid")
    try:
        return int(values[0]) if values else None
    except (TypeError, ValueError):
        return None


def _fileid_appid(url: str) -> Optional[int]:
    """Return the appid in field 4 of the URL's base64 fileid; the URL's own appid label can disagree."""
    values = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("fileid")
    fileid = values[0] if values else ""
    if not fileid or fileid.isdigit():
        return None
    try:
        data = base64.urlsafe_b64decode(fileid + "=" * (-len(fileid) % 4))
    except ValueError:
        return None
    pos = 0

    def varint() -> int:
        nonlocal pos
        number = shift = 0
        while True:
            byte = data[pos]
            pos += 1
            number |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                return number

    try:
        while pos < len(data):
            tag = varint()
            if tag & 7 == 0:
                value = varint()
                if tag >> 3 == 4:
                    return value if value in _RKEY_TYPES else None
            elif tag & 7 == 2:
                length = varint()
                pos += length
            else:
                return None
    except IndexError:
        pass
    return None


async def async_get_file_with_limit(
    url: str,
    max_bytes: Optional[int] = None,
    errcount: int = 0,
    *,
    headers: Optional[Dict[str, str]] = None,
    part: Optional[Path] = None,
    size: Optional[int] = None,
    _normalize: bool = True,
    _single: bool = False,
) -> BinaryIO:
    """
    Stream download a file with an optional byte ceiling.
    Raises DownloadTooLargeError if Content-Length > max_bytes or streamed bytes exceed max_bytes.

    Retry strategy:
    HTTPS /download links with a supplied IP try that CDN node first, then the hostname.
    Other links try the normalized URL first, then the original. A first-attempt 400 on a URL with an rkey
    is also tried once with a fresh rkey from /get_rkey and the appid of its fileid; that retry (`_single`)
    is one GET and does not retry on failure.

    `headers` go with the first GET only. No retry and no redirect takes a login in them to another address.

    With `part`, the file is fetched to that path and stays there, whole or not, until the caller deletes it.
    A retry or a later call goes on after the bytes that are there, if the server still has `size` bytes in all.
    With any other answer the file is fetched from its start.
    """
    use_cdn_ip = bool(re.match(r"https://(?:\d+\.){3}\d+(?::\d+)?/download(?:\?|$)", url))
    retry_url = url
    if _normalize:
        normalized_url = normalize_qq_download_url(url)
        if use_cdn_ip:
            retry_url = normalized_url
        else:
            url = normalized_url

    try:
        temp_file = (
            open(part, "ab+") if part else cast(BinaryIO, tempfile.NamedTemporaryFile())
        )  # noqa: ASYNC230, SIM115 - returned
    except OSError as e:  # a full disk, for example
        download_error.set(repr(e))
        raise
    if errcount > 2:
        logger.debug(f"Max retries exceeded for {without_rkey(url)}")
        temp_file.close()
        raise httpx.HTTPError("Max retries exceeded")
    kept = temp_file.seek(0, 2)
    if kept and kept == size:
        temp_file.seek(0)
        return temp_file
    try:
        timeout = httpx.Timeout(30.0, connect=10.0)
        headers = {"Host": _QQ_MEDIA_HOST} if use_cdn_ip else headers
        if kept:
            headers = {**(headers or {}), "Range": f"bytes={kept}-"}
        extensions = {"sni_hostname": _QQ_MEDIA_HOST} if use_cdn_ip else None
        async with httpx.AsyncClient(timeout=timeout, headers=download_headers.get()) as client:
            async with client.stream("GET", url, headers=headers, extensions=extensions) as resp:
                # pyrefly: ignore[unsupported-operation]  # only a part keeps bytes, and its caller gives the size
                if kept and resp.headers.get("Content-Range") != f"bytes {kept}-{size - 1}/{size}":
                    # Not the rest of this file: the server starts over, has another file or refuses to go on.
                    temp_file.truncate(0)
                    kept = 0
                    if resp.status_code == 206:
                        raise httpx.HTTPError("The server has another file now")
                resp.raise_for_status()
                cl = resp.headers.get("Content-Length")
                if max_bytes is not None and cl is not None:
                    try:
                        if int(cl) > max_bytes:
                            raise DownloadTooLargeError(f"Content-Length {cl} exceeds limit {max_bytes}")
                    except ValueError:
                        pass  # malformed header; ignore and stream-check

                total = kept
                async for chunk in resp.aiter_bytes(chunk_size=65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if max_bytes is not None and total > max_bytes:
                        raise DownloadTooLargeError(f"Downloaded {total} exceeds limit {max_bytes}")
                    temp_file.write(chunk)
                    if kept:
                        errcount = 0  # The tries are counted from the last one that got further.

                if temp_file.seek(0, 2) <= 0:
                    raise EOFError("File downloaded is Empty")
                temp_file.seek(0)
        temp_file.downloaded_url = url  # pyrefly: ignore[missing-attribute]  # read by qq_image_wrapper with getattr
    except httpx.HTTPStatusError as e:
        download_error.set(failure_reason(f"HTTP {e.response.status_code}", url))
        if _single or (e.response.status_code == 404 and retry_url == url):
            # A missing file stays missing; with no other URL to try, retrying only repeats the 404.
            temp_file.close()
            raise
        own_rkey = _RKEY_PARAM.search(url)
        if e.response.status_code == 400 and errcount == 0 and own_rkey:
            # The fileid's own appid decides the key type and the retry URL; the URL's label may be wrong.
            fileid_appid = _fileid_appid(url)
            fresh_rkey = await get_fresh_rkey(fileid_appid or _appid_of(url)) or own_rkey.group(1)
            fresh_url = _RKEY_PARAM.sub(f"rkey={fresh_rkey}", url)
            if fileid_appid:
                fresh_url = re.sub(r"(?<=[?&])appid=\d*", f"appid={fileid_appid}", fresh_url)
            # With the current key and the right label already in the URL, the 400 has another cause.
            if fresh_url != url:
                logger.warning(f"Retrying {without_rkey(url)} with a fresh rkey or the fileid's appid.")
                try:
                    temp_file.close()
                    return await async_get_file_with_limit(
                        fresh_url,
                        max_bytes=max_bytes,
                        errcount=errcount + 1,
                        part=part,
                        size=size,
                        _normalize=False,
                        _single=True,
                    )
                except DownloadTooLargeError:
                    raise
                except Exception as retry_error:
                    logger.debug(
                        f"Failed to download image with a fresh rkey or the fileid's appid: {without_rkey(retry_error)}"
                    )
        if e.response.status_code == 302 and "/club/item/parcel/item/" in url:
            # QQ has only the still picture of this shop sticker.
            retry_url = url.replace("/raw300.gif", "/300x300.png")
        # For other HTTP errors, fall through to retry logic below
        temp_file.close()
        temp_file = await async_get_file_with_limit(
            retry_url,
            max_bytes=max_bytes,
            errcount=errcount + 1,
            part=part,
            size=size,
            _normalize=_normalize and retry_url == url,
        )
    except Exception as e:
        download_error.set(failure_reason(repr(e), url))
        if _single:
            temp_file.close()
            raise
        logger.debug(f"Unexpected error for {without_rkey(url)}: {without_rkey(e)}")
        temp_file.close()
        # Retry with incremented error count
        temp_file = await async_get_file_with_limit(
            retry_url,
            max_bytes=max_bytes,
            errcount=errcount + 1,
            part=part,
            size=size,
            _normalize=_normalize and retry_url == url,
        )
    return temp_file


_IMAGE_FILE_MD5 = re.compile(r"([0-9A-Fa-f]{32})\.image", re.IGNORECASE)
_GCHATPIC_MD5 = re.compile(r"/gchatpic_new/[^/]+/[^/]*-([0-9A-Fa-f]{32})/")


def image_md5(url: str, file_name: Optional[str] = None) -> Optional[str]:
    """The image MD5 from an <md5>.image file name, else from a gchatpic_new URL path."""
    match = _IMAGE_FILE_MD5.fullmatch(file_name or "") or _GCHATPIC_MD5.search(url or "")
    return match.group(1).upper() if match else None


def _file_md5(file_obj: BinaryIO) -> str:
    digest = hashlib.md5()
    file_obj.seek(0)
    for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
        digest.update(chunk)
    file_obj.seek(0)
    return digest.hexdigest().upper()


def md5_of_file(path: Union[str, Path]) -> str:
    with open(path, "rb") as file_obj:
        return _file_md5(file_obj).lower()


async def retry_image_by_md5(
    url: str, file_name: Optional[str] = None, max_bytes: Optional[int] = None
) -> Optional[BinaryIO]:
    """Try a failed image once more at gchatpic_new/0/0-0-<MD5>, which needs only the image MD5.

    Older group images whose own URL answers 400 (download?appid=1407&fileid=<number>) still download there.
    Returns the file only when its MD5 matches, else None so the caller keeps its failure text.
    Raises DownloadTooLargeError when the image is over max_bytes.
    """
    md5 = image_md5(url, file_name)
    if md5 is None or f"/GCHATPIC_NEW/0/0-0-{md5}/" in url.upper():
        return None
    md5_url = f"https://gchat.qpic.cn/gchatpic_new/0/0-0-{md5}/0?term=2"
    try:
        file_obj = await async_get_file_with_limit(md5_url, max_bytes=max_bytes, _normalize=False, _single=True)
    except DownloadTooLargeError:
        raise
    except Exception as e:
        logger.warning("Image retry by MD5 failed for %s: %s", md5_url, e)
        return None
    if await asyncio.to_thread(_file_md5, file_obj) == md5:
        logger.info("Recovered image by MD5: %s", md5_url)
        return file_obj
    logger.warning("Image retry by MD5 returned a different file: %s", md5_url)
    file_obj.close()
    return None


def sync_get_file(url: str) -> BinaryIO:
    url = normalize_qq_download_url(url)

    temp_file = cast(BinaryIO, tempfile.NamedTemporaryFile())
    try:
        resp = httpx.get(url, headers=BROWSER_HEADERS)
        temp_file.write(resp.content)
        if temp_file.seek(0, 2) <= 0:
            raise EOFError("File downloaded is Empty")
        temp_file.seek(0)
    except Exception as e:
        temp_file.close()
        raise e
    return temp_file


async def cq_get_image(image_link: str, max_bytes: Optional[int] = None) -> Optional[BinaryIO]:
    """
    Download image from QQ with optional size limit.
    """

    try:
        return await async_get_file_with_limit(image_link, max_bytes=max_bytes)
    except DownloadTooLargeError:
        # Caller will handle over-limit by sending a placeholder message
        raise
    except Exception:  # noqa: BLE001 - download_error has the reason
        return None


async def async_send_messages_to_master(msg: Message):
    """
    Send message to master, if the message contains a file, the file will
    be closed after sending NO MATTER WHAT.
    """

    try:
        await asyncio.to_thread(coordinator.send_message, msg)
    finally:
        if msg.file:
            msg.file.close()


def process_quote_text(text: str, max_length: int):
    """
    Simple wrapper for processing quoted text
    """

    qt_txt = "%s" % text
    if max_length > 0:
        tgt_text = qt_txt[:max_length]
        if len(qt_txt) >= max_length:
            tgt_text += "…"
        tgt_text = "「%s」" % tgt_text
    elif max_length < 0:
        tgt_text = "「%s」" % qt_txt
    else:
        tgt_text = ""
    return tgt_text


def coolq_text_encode(text: str) -> str:
    """
    Escape special characters for CQ Code text
    """

    expr = (("&", "&amp;"), ("[", "&#91;"), ("]", "&#93;"))
    for r in expr:
        text = text.replace(*r)
    return text


async def download_file_with_limit(
    download_url: str, max_bytes: Optional[int], part: Optional[Path] = None, size: Optional[int] = None
) -> BinaryIO:
    """
    Download with size ceiling; raises DownloadTooLargeError on exceed, or other exceptions on error.
    """
    return await async_get_file_with_limit(download_url, max_bytes=max_bytes, part=part, size=size)


def download_user_avatar(uid: str) -> BinaryIO:
    url = "https://q1.qlogo.cn/g?b=qq&nk={}&s=0".format(uid)
    try:
        return sync_get_file(url)
    except Exception as e:
        logger.warning("Error occurs when downloading files: " + str(e))
        raise


def download_group_avatar(uid: str) -> BinaryIO:
    url = "https://p.qlogo.cn/gh/{}/{}/".format(uid, uid)
    try:
        return sync_get_file(url)
    except Exception as e:
        logger.warning("Error occurs when downloading files: " + str(e))
        raise


async def download_voice(voice_url: str):
    origin_file, audio_file = None, None
    try:
        origin_file = await async_get_file(voice_url)
        silk_header = origin_file.read(10)
        origin_file.seek(0)
        if b"#!SILK_V3" in silk_header:
            with tempfile.NamedTemporaryFile() as pcm_file:
                # pilk aborts its whole process on a damaged file, so it gets one of its own.
                decode = "import sys, pilk; pilk.decode(*sys.argv[1:])"
                await asyncio.to_thread(
                    subprocess.run,
                    [sys.executable, "-c", decode, origin_file.name, pcm_file.name],
                    check=True,
                    timeout=_SILK_DECODE_SECONDS,
                )
                audio_file = cast(BinaryIO, tempfile.NamedTemporaryFile())
                # pydub has no types, and from what it decorates from_raw with a generator is inferred.
                audio_segment = cast(
                    pydub.AudioSegment,
                    await asyncio.to_thread(
                        pydub.AudioSegment.from_raw,
                        file=pcm_file,
                        sample_width=2,
                        frame_rate=24000,
                        channels=1,
                    ),
                )
                await asyncio.to_thread(
                    audio_segment.export,
                    audio_file,
                    format="ogg",
                    codec="libopus",
                    parameters=["-vbr", "on"],
                )
        else:
            audio_file = origin_file
    except Exception as e:
        if origin_file:
            origin_file.close()
        if audio_file:
            audio_file.close()
        logger.warning("Error occurs when downloading files: " + without_rkey(e))
        raise
    return audio_file


def strf_time(seconds: int) -> str:
    """
    Convert seconds to human readable string format: 1d2h3m4s
    """

    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    text = ""
    text += f"{days}d" if days else ""
    text += f"{hours}h" if hours else ""
    text += f"{minutes}m" if minutes else ""
    text += f"{seconds}s" if seconds else ""
    return text
