import asyncio
import io
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from ehforwarderbot import MsgType, coordinator
from ehforwarderbot.channel import SlaveChannel
from PIL import Image

from efb_qq_plugin_go_cqhttp import Utils
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.Utils import (
    CUSTOM_EMOJI_VENDOR_KEY,
    QQ_SHOP_STICKER_VENDOR_KEY,
    QQ_STICKER_VENDOR_KEY,
    qq_emoji_list,
    qq_face_names,
)

MARKET_URL = "https://gxh.vip.qq.com/club/item/parcel/item/ab/abcdef/raw300.gif"
MARKET_STILL_URL = "https://gxh.vip.qq.com/club/item/parcel/item/ab/abcdef/300x300.png"
MARKET_IDS = {"series": "204524", "sticker": "abcdef"}
BIG_FACE_ID = 5
APNG_URL = "https://koishi.js.org/QFace/assets/qq_emoji/5/apng/5.png"
PNG_URL = "https://koishi.js.org/QFace/assets/qq_emoji/5/png/5.png"


def picture_bytes(fmt, frames=1):
    images = [Image.new("RGBA", (8, 8), (255 * (i % 2), 0, 0, 255)) for i in range(frames)]
    out = io.BytesIO()
    images[0].save(out, format=fmt, save_all=frames > 1, append_images=images[1:], duration=50, loop=0)
    return out.getvalue()


def download_of(files):
    """A stand-in for cq_get_image serving `files` (url -> bytes); other URLs fail."""

    async def fetch(url, *args, **kwargs):
        if url not in files:
            return None
        temp = tempfile.NamedTemporaryFile()  # noqa: SIM115
        temp.write(files[url])
        temp.seek(0)
        return temp

    return fetch


@contextmanager
def serving(answers):
    """Answer the plugin's requests with `answers` in turn, None being no answer; gives the addresses asked for."""
    requested, answers = [], iter(answers)

    async def serve(request):
        requested.append(str(request.url))
        answer = next(answers)
        if answer is None:
            await asyncio.Event().wait()
        if isinstance(answer, Exception):
            raise answer
        return answer

    client_class = httpx.AsyncClient
    with patch.object(
        Utils.httpx, "AsyncClient", lambda **kw: client_class(transport=httpx.MockTransport(serve), **kw)
    ):
        yield requested


class FacePicturesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.handlers = {}
        bot = MagicMock()
        bot.call_action = AsyncMock(return_value={"good": True, "online": True})
        bot.on_message = lambda func: self.handlers.setdefault("message", func)
        config = {"GoCQHttp": {"api_root": "http://127.0.0.1:5700", "access_token": ""}}
        channel = MagicMock(spec=SlaveChannel, channel_id="test.qq", channel_name="QQ", channel_emoji="Q")
        with patch("efb_qq_plugin_go_cqhttp.GoCQHttp.CQHttp", return_value=bot):
            self.client = GoCQHttp("GoCQHttp", config, channel)
        chat = MagicMock()
        chat.uid = "group_1"
        self.client.chat_manager = MagicMock()
        self.client.chat_manager.build_efb_chat_as_private = AsyncMock(return_value=chat)
        self.client.get_user_info = AsyncMock(return_value={"remark": "alice", "nickname": "alice"})
        self.client._qq_face_map = {}
        self.saved_stickers = {}
        self.master = SimpleNamespace(db=SimpleNamespace(get_qq_sticker=self.saved_stickers.get))

    def context(self, elements, message_id=7):
        return {
            "message": elements,
            "user_id": 10001,
            "message_id": message_id,
            "message_type": "private",
            "sub_type": "friend",
        }

    async def deliver(self, elements, files):
        sent = []
        with (
            patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", download_of(files)),
            patch.object(coordinator, "master", self.master, create=True),
            patch("efb_qq_plugin_go_cqhttp.GoCQHttp.async_send_messages_to_master", AsyncMock(side_effect=sent.append)),
        ):
            await self.handlers["message"](self.context(elements))
            await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not asyncio.current_task()))
        return sent

    def market_face(self, sub_type):
        return {
            "type": "mface",
            "data": {
                "emoji_id": "abcdef",
                "emoji_package_id": "204524",
                "sub_type": str(sub_type),
                "summary": "[谢谢老板]",
                "url": MARKET_URL,
            },
        }

    def big_face(self):
        return {"type": "face", "data": {"id": str(BIG_FACE_ID), "type": "sticker"}}

    async def test_market_face_gif_arrives_as_animation_with_the_sticker_mark(self):
        (msg,) = await self.deliver([self.market_face(3)], {MARKET_URL: picture_bytes("GIF", frames=2)})

        self.assertEqual(msg.type, MsgType.Animation)
        self.assertEqual(msg.mime, "image/gif")
        self.assertIs(msg.vendor_specific[QQ_STICKER_VENDOR_KEY], True)
        self.assertEqual(msg.vendor_specific[QQ_SHOP_STICKER_VENDOR_KEY], MARKET_IDS)

    async def test_market_face_of_sub_type_2_is_read_from_the_still_picture(self):
        (msg,) = await self.deliver([self.market_face(2)], {MARKET_STILL_URL: picture_bytes("PNG")})

        self.assertEqual(msg.type, MsgType.Image)
        self.assertEqual(msg.mime, "image/png")
        self.assertIs(msg.vendor_specific[QQ_STICKER_VENDOR_KEY], True)
        self.assertEqual(msg.vendor_specific[QQ_SHOP_STICKER_VENDOR_KEY], MARKET_IDS)

    async def test_market_face_that_the_master_has_is_its_name_without_a_download(self):
        self.saved_stickers["abcdef"] = SimpleNamespace(file_id="file")
        with patch.object(self.client.msg_decorator, "qq_image_wrapper", AsyncMock()) as download:
            text, face = await self.deliver([{"type": "text", "data": {"text": "hi "}}, self.market_face(3)], {})

        download.assert_not_called()
        self.assertEqual((text.text, face.type, face.text), ("hi ", MsgType.Text, "[谢谢老板]"))
        self.assertEqual(face.vendor_specific[QQ_SHOP_STICKER_VENDOR_KEY], MARKET_IDS)
        self.assertNotIn("qq_image_url", face.vendor_specific)

    async def test_market_face_is_downloaded_when_the_master_has_no_sticker_to_send(self):
        self.saved_stickers["abcdef"] = SimpleNamespace(file_id=None)
        for master in (self.master, SimpleNamespace()):
            with self.subTest(master=master):
                self.master = master
                (msg,) = await self.deliver([self.market_face(3)], {MARKET_URL: picture_bytes("GIF", frames=2)})
                self.assertEqual(msg.type, MsgType.Animation)

    async def test_market_face_in_a_merged_forward_loses_the_sticker_mark(self):
        self.saved_stickers["abcdef"] = SimpleNamespace(file_id="file")
        record = {"messages": [{"sender": {"nickname": "bob", "user_id": 2}, "message": [self.market_face(3)]}]}
        with patch.object(self.client, "coolq_api_query", AsyncMock(return_value=record)):
            sent = await self.deliver(
                [{"type": "forward", "data": {"id": "res-1"}}], {MARKET_URL: picture_bytes("GIF", frames=2)}
            )

        (picture,) = [msg for msg in sent if msg.type == MsgType.Animation]
        self.assertNotIn(QQ_STICKER_VENDOR_KEY, picture.vendor_specific)

    async def test_market_face_is_marked_when_only_the_second_download_works(self):
        answers = [httpx.Response(503), httpx.Response(200, content=picture_bytes("GIF", frames=2))]
        transport = httpx.MockTransport(lambda request: answers.pop(0))
        client_class = httpx.AsyncClient
        with patch.object(Utils.httpx, "AsyncClient", lambda **kw: client_class(transport=transport, **kw)):
            (msg,) = await self.client.call_msg_decorator("mface", self.market_face(2)["data"])

        self.assertEqual(answers, [])
        self.assertIs(msg.vendor_specific[QQ_STICKER_VENDOR_KEY], True)

    async def test_market_face_is_the_still_picture_only_if_qq_redirects_the_gif(self):
        no_gif = httpx.Response(302, headers={"Location": "https://p.qpic.cn/raw300.gif"})
        gif = httpx.Response(200, content=picture_bytes("GIF", frames=2))
        still = httpx.Response(200, content=picture_bytes("PNG"))
        timeout = httpx.ConnectTimeout("handshake timed out")
        for answers, requests, mime in (
            ([no_gif, still], [MARKET_URL, MARKET_STILL_URL], "image/png"),
            ([timeout, no_gif, still], [MARKET_URL, MARKET_URL, MARKET_STILL_URL], "image/png"),
            ([timeout, gif], [MARKET_URL, MARKET_URL], "image/gif"),
        ):
            with self.subTest(requests=requests), serving(answers) as requested:
                (msg,) = await self.client.call_msg_decorator("mface", self.market_face(3)["data"])

                self.assertEqual((requested, msg.mime), (requests, mime))
                self.assertEqual(msg.vendor_specific["qq_image_url"], requests[-1])

    async def test_market_face_without_an_answer_is_its_name_after_one_try_and_delays_no_other_message(self):
        sent = []
        messages = [self.market_face(3)], [{"type": "text", "data": {"text": "hi"}}]
        with (
            serving([None]) as requested,
            patch("efb_qq_plugin_go_cqhttp.MsgDecorator.MARKET_FACE_TIMEOUT", 0.2),
            patch.object(coordinator, "master", self.master, create=True),
            patch("efb_qq_plugin_go_cqhttp.GoCQHttp.async_send_messages_to_master", AsyncMock(side_effect=sent.append)),
        ):
            handled = (self.handlers["message"](self.context(*message)) for message in zip(messages, (7, 8)))
            await asyncio.wait_for(asyncio.gather(*handled), 5)

        text, face = sent
        self.assertEqual((text.text, face.type, face.text), ("hi", MsgType.Text, "[谢谢老板]"))
        self.assertEqual(face.vendor_specific["qq_image_url"], MARKET_URL)
        self.assertEqual(face.vendor_specific[QQ_SHOP_STICKER_VENDOR_KEY], MARKET_IDS)
        self.assertEqual(requested, [MARKET_URL])

    async def test_forwarded_market_face_and_other_pictures_have_three_tries_without_that_limit(self):
        forwarded = {**self.market_face(3)["data"], "in_forward": True}
        for kind, data in (("mface", forwarded), ("image", {"url": "https://example.com/a.gif", "file": "a"})):
            gif = httpx.Response(200, content=picture_bytes("GIF", frames=2))
            answers = [httpx.ConnectTimeout("handshake timed out"), httpx.Response(503), gif]
            with (
                self.subTest(kind=kind),
                serving(answers) as requested,
                patch("efb_qq_plugin_go_cqhttp.MsgDecorator.MARKET_FACE_TIMEOUT", 0),
            ):
                (msg,) = await self.client.call_msg_decorator(kind, data)

                self.assertEqual((requested, msg.type), ([data["url"]] * 3, MsgType.Animation))

    async def test_failed_market_face_is_a_message_of_its_own_with_name_and_url(self):
        for sub_type, files, url in (
            (3, {}, MARKET_URL),
            (3, {MARKET_URL: b"<html>not found</html>"}, MARKET_URL),
            (2, {}, MARKET_STILL_URL),
        ):
            with self.subTest(sub_type=sub_type, files=files):
                text, face = await self.deliver(
                    [{"type": "text", "data": {"text": "hi "}}, self.market_face(sub_type)], files
                )

                self.assertEqual(text.text, "hi ")
                self.assertNotIn(QQ_SHOP_STICKER_VENDOR_KEY, text.vendor_specific)
                self.assertEqual((face.type, face.text, face.filename), (MsgType.Text, "[谢谢老板]", "abcdef"))
                self.assertEqual(face.vendor_specific["qq_image_url"], url)
                self.assertEqual(face.vendor_specific[QQ_SHOP_STICKER_VENDOR_KEY], MARKET_IDS)

    async def test_animated_big_face_arrives_as_animated_gif(self):
        (msg,) = await self.deliver([self.big_face()], {APNG_URL: picture_bytes("PNG", frames=3)})

        self.assertEqual(msg.type, MsgType.Animation)
        self.assertEqual(msg.mime, "image/gif")
        with Image.open(msg.path) as gif:
            self.assertEqual(gif.n_frames, 3)

    async def test_big_face_without_animation_uses_the_static_picture(self):
        (msg,) = await self.deliver([self.big_face()], {PNG_URL: picture_bytes("PNG")})

        self.assertEqual(msg.type, MsgType.Image)
        self.assertEqual(msg.mime, "image/png")

    async def test_big_face_failure_keeps_the_small_face_text(self):
        (msg,) = await self.deliver([self.big_face()], {})

        self.assertEqual(msg.type, MsgType.Text)
        self.assertEqual(msg.text, qq_emoji_list[BIG_FACE_ID])

    async def test_small_face_stays_text_without_downloading(self):
        element = {"type": "face", "data": {"id": str(BIG_FACE_ID)}}
        (msg,) = await self.deliver([element], {APNG_URL: picture_bytes("PNG", frames=3)})

        self.assertEqual(msg.type, MsgType.Text)
        self.assertEqual(msg.text, qq_emoji_list[BIG_FACE_ID])

    async def test_mapped_small_faces_carry_custom_emoji_ranges(self):
        # 126 shows as the text "[磕头]" today; both faces get their sticker's own emoji as the text underneath.
        self.client._qq_face_map = {
            5: {"custom_emoji_id": "111", "emoji": "😭"},
            126: {"custom_emoji_id": "222", "emoji": "🙂"},
        }
        elements = [
            {"type": "text", "data": {"text": "hi "}},
            {"type": "face", "data": {"id": "126"}},
            {"type": "face", "data": {"id": "6"}},
            {"type": "face", "data": {"id": "5"}},
        ]
        (msg,) = await self.deliver(elements, {})

        self.assertEqual(msg.type, MsgType.Text)
        self.assertEqual(msg.text, "hi 🙂" + qq_emoji_list[6] + "😭")
        spans = [(start, end, cid) for start, end, cid in msg.vendor_specific[CUSTOM_EMOJI_VENDOR_KEY]]
        self.assertEqual(spans, [(3, 4, "222"), (4 + len(qq_emoji_list[6]), 5 + len(qq_emoji_list[6]), "111")])
        for start, end, _ in spans:
            self.assertIn(msg.text[start:end], ("🙂", "😭"))

    async def test_small_face_without_map_entry_keeps_its_text(self):
        self.client._qq_face_map = {5: {"custom_emoji_id": "111", "emoji": "😭"}}
        elements = [{"type": "face", "data": {"id": str(i)}} for i in (6, 348, 999)]
        (msg,) = await self.deliver(elements, {})

        self.assertEqual(msg.text, qq_emoji_list[6] + qq_face_names[348] + "\u2753")
        self.assertNotIn(CUSTOM_EMOJI_VENDOR_KEY, msg.vendor_specific)

    async def test_big_face_fallback_text_has_no_custom_emoji(self):
        self.client._qq_face_map = {BIG_FACE_ID: {"custom_emoji_id": "111", "emoji": "😭"}}
        (msg,) = await self.deliver([self.big_face()], {})

        self.assertEqual(msg.text, qq_emoji_list[BIG_FACE_ID])
        self.assertNotIn(CUSTOM_EMOJI_VENDOR_KEY, msg.vendor_specific)

    def test_the_map_is_read_from_the_plugin_data_folder_once(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "qq_face_map.json").write_text(json.dumps({"5": {"custom_emoji_id": "111", "emoji": "😭"}}))
            self.client._qq_face_map = None
            with patch("efb_qq_plugin_go_cqhttp.GoCQHttp.get_data_path", return_value=Path(folder)) as data_path:
                self.assertEqual(self.client.qq_face_map(), {5: {"custom_emoji_id": "111", "emoji": "😭"}})
                self.client.qq_face_map()

        data_path.assert_called_once_with("test.qq")

    def test_a_missing_or_broken_map_gives_no_faces(self):
        with tempfile.TemporaryDirectory() as folder:
            broken = Path(folder) / "broken.json"
            broken.write_text("{not json")
            odd = Path(folder) / "odd.json"
            odd.write_text(json.dumps({"x": {"custom_emoji_id": "1", "emoji": "a"}, "6": {"emoji": "a"}, "7": "a"}))

            self.assertEqual(Utils.load_qq_face_map(Path(folder) / "missing.json"), {})
            self.assertEqual(Utils.load_qq_face_map(broken), {})
            self.assertEqual(Utils.load_qq_face_map(odd), {})


class MissingBigFaceTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_404_is_not_retried(self):
        requested = []

        def serve(request):
            requested.append(str(request.url))
            return httpx.Response(404)

        client_class = httpx.AsyncClient
        with patch.object(
            Utils.httpx, "AsyncClient", lambda **kw: client_class(transport=httpx.MockTransport(serve), **kw)
        ):
            self.assertIsNone(await Utils.cq_get_image(APNG_URL, max_bytes=10))

        self.assertEqual(requested, [APNG_URL])

    async def test_a_redirect_of_another_address_is_retried_there(self):
        url = "https://example.com/raw300.gif"
        with serving([httpx.Response(302)] * 3) as requested:
            self.assertIsNone(await Utils.cq_get_image(url, max_bytes=10))

        self.assertEqual(requested, [url] * 3)
