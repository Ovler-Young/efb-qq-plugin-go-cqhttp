import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ehforwarderbot import MsgType

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor
from efb_qq_plugin_go_cqhttp.Utils import QQ_STICKER_VENDOR_KEY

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

    async def test_plain_selfie_unmarked_and_failed_downloads_are_not_marked(self):
        for extra in ({}, {"subType": 0}, {"subType": "0"}, {"subType": 8}, {"subType": "x"}):
            with self.subTest(extra=extra):
                message = await self.wrap(extra)
                self.assertNotIn(QQ_STICKER_VENDOR_KEY, message.vendor_specific)
        failed = await self.wrap({"subType": 1}, downloaded=False)
        self.assertEqual(failed.type, MsgType.Text)
        self.assertNotIn(QQ_STICKER_VENDOR_KEY, failed.vendor_specific)


if __name__ == "__main__":
    unittest.main()
