import base64
import io
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ehforwarderbot import Message, MsgType
from PIL import Image

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor
from efb_qq_plugin_go_cqhttp.Utils import QQ_STICKER_VENDOR_KEY, TELEGRAM_STICKER_VENDOR_KEY

MD5_FILE = "0123456789abcdef0123456789abcdef.image"
URL = "https://multimedia.nt.qq.com.cn/download?fileid=abc"


class StickerMarkTest(unittest.IsolatedAsyncioTestCase):
    async def wrap(self, extra, downloaded=True):
        processor = QQMsgProcessor(GoCQHttp.__new__(GoCQHttp))
        image = SimpleNamespace(name="image.gif") if downloaded else None
        with (
            patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", return_value=image),
            patch("efb_qq_plugin_go_cqhttp.MsgDecorator.retry_image_by_md5", return_value=None),
            patch("efb_qq_plugin_go_cqhttp.MsgDecorator.magic.from_file", return_value="image/gif"),
        ):
            (message,) = await processor.qq_image_wrapper({"file": MD5_FILE, "url": URL, **extra})
        return message

    async def test_sticker_sub_types_are_marked_and_keep_their_type(self):
        for sub_type in (1, "1", 7):
            with self.subTest(sub_type=sub_type):
                message = await self.wrap({"subType": sub_type})
                self.assertIs(message.vendor_specific[QQ_STICKER_VENDOR_KEY], True)
                self.assertEqual(message.type, MsgType.Animation)

    async def test_a_failed_download_keeps_the_mark(self):
        message = await self.wrap({"subType": 1}, downloaded=False)
        self.assertEqual(message.type, MsgType.Text)
        self.assertIs(message.vendor_specific[QQ_STICKER_VENDOR_KEY], True)

    async def test_plain_pictures_and_selfies_are_not_marked(self):
        for extra in ({}, {"subType": 0}, {"subType": "0"}, {"subType": 8}, {"subType": "x"}):
            for downloaded in (True, False):
                with self.subTest(extra=extra, downloaded=downloaded):
                    message = await self.wrap(extra, downloaded)
                    self.assertNotIn(QQ_STICKER_VENDOR_KEY, message.vendor_specific)


class SentStickerMarkTest(unittest.TestCase):
    def send(self, msg_type, content, vendor_specific=None):
        client = GoCQHttp.__new__(GoCQHttp)
        chat = SimpleNamespace(uid="private_10001")
        message = Message(type=msg_type, chat=chat, file=io.BytesIO(content), vendor_specific=vendor_specific)
        with patch.object(client, "coolq_send_message", AsyncMock(return_value="10001_7")) as send:
            client.send_message(message)
        return send.await_args.args[2]

    def test_a_still_sticker_is_marked_and_stays_transparent(self):
        picture = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        picture.paste((200, 30, 30, 255), (2, 2, 6, 6))
        png = io.BytesIO()
        picture.save(png, "PNG")
        code = self.send(MsgType.Sticker, png.getvalue())
        self.assertRegex(code, r"^\[CQ:image,subType=1,file=base64://[A-Za-z0-9+/=]+\]$")
        sent = Image.open(io.BytesIO(base64.b64decode(code[:-1].partition("base64://")[2])))
        self.assertEqual(sent.format, "GIF")
        sent = sent.convert("RGBA")
        self.assertEqual([sent.getpixel(spot)[3] for spot in ((0, 0), (4, 4))], [0, 255])

    def test_only_an_animation_that_is_a_sticker_is_marked(self):
        sticker = {TELEGRAM_STICKER_VENDOR_KEY: True}
        for msg_type, vendor_specific, code in (
            (MsgType.Animation, sticker, "[CQ:image,subType=1,file=base64://R0lG]"),
            (MsgType.Animation, None, "[CQ:image,file=base64://R0lG]"),
            (MsgType.Image, sticker, "[CQ:image,file=base64://R0lG]"),
        ):
            with self.subTest(type=msg_type, vendor_specific=vendor_specific):
                self.assertEqual(self.send(msg_type, b"GIF", vendor_specific), code)


class ClosedFileTest(unittest.TestCase):
    def test_a_closed_file_is_opened_again_as_bytes(self):
        processor = QQMsgProcessor(GoCQHttp.__new__(GoCQHttp))
        content = b"\x89PNG\r\n\x1a\n\xff"  # not UTF-8, like any picture or sound
        with tempfile.NamedTemporaryFile() as kept:
            kept.write(content)
            kept.flush()
            for wrapper in (processor.coolq_code_image_wrapper, processor.coolq_voice_image_wrapper):
                with self.subTest(wrapper.__name__):
                    file = open(kept.name, "rb")
                    file.close()
                    self.assertIn(base64.b64encode(content).decode(), wrapper(file, kept.name))


if __name__ == "__main__":
    unittest.main()
