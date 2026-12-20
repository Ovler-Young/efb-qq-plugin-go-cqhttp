import asyncio
import io
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from ehforwarderbot import MsgType, coordinator
from ehforwarderbot.channel import SlaveChannel
from PIL import Image

from efb_qq_plugin_go_cqhttp import Utils
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.Utils import qq_emoji_list

MARKET_URL = "https://gxh.vip.qq.com/club/item/parcel/item/ab/abcdef/raw300.gif"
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

    async def deliver(self, elements, files):
        sent = []
        context = {
            "message": elements,
            "user_id": 10001,
            "message_id": 7,
            "message_type": "private",
            "sub_type": "friend",
        }
        with (
            patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", download_of(files)),
            patch.object(coordinator, "master", MagicMock(), create=True),
            patch("efb_qq_plugin_go_cqhttp.GoCQHttp.async_send_messages_to_master", AsyncMock(side_effect=sent.append)),
        ):
            await self.handlers["message"](context)
            await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not asyncio.current_task()))
        return sent

    def market_face(self, sub_type):
        return {
            "type": "mface",
            "data": {
                "emoji_id": "abcdef",
                "emoji_package_id": "1",
                "sub_type": sub_type,
                "summary": "[谢谢老板]",
                "url": MARKET_URL,
            },
        }

    def big_face(self):
        return {"type": "face", "data": {"id": str(BIG_FACE_ID), "type": "sticker"}}

    async def test_market_face_gif_arrives_as_animation(self):
        (msg,) = await self.deliver([self.market_face(2)], {MARKET_URL: picture_bytes("GIF", frames=2)})

        self.assertEqual(msg.type, MsgType.Animation)
        self.assertEqual(msg.mime, "image/gif")

    async def test_market_face_png_arrives_as_image(self):
        (msg,) = await self.deliver([self.market_face(3)], {MARKET_URL: picture_bytes("PNG")})

        self.assertEqual(msg.type, MsgType.Image)
        self.assertEqual(msg.mime, "image/png")

    async def test_market_face_failures_keep_the_name_text(self):
        for files in ({}, {MARKET_URL: b"<html>not found</html>"}):
            with self.subTest(files=files):
                (msg,) = await self.deliver([{"type": "text", "data": {"text": "hi "}}, self.market_face(2)], files)

                self.assertEqual(msg.type, MsgType.Text)
                self.assertEqual(msg.text, "hi [谢谢老板]")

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
