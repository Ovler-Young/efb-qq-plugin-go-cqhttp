import unittest
from unittest.mock import patch

from ehforwarderbot import MsgType

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor

MD5_FILE = "0123456789abcdef0123456789abcdef.image"


class ImageDownloadFailureTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = GoCQHttp.__new__(GoCQHttp)
        self.processor = QQMsgProcessor(self.client)

    async def wrap(self, data):
        with (
            patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", return_value=None),
            patch("efb_qq_plugin_go_cqhttp.MsgDecorator.retry_image_by_md5", return_value=None),
        ):
            (message,) = await self.processor.qq_image_wrapper(data)
        return message

    async def test_failure_keeps_md5_in_filename_with_text_unchanged(self):
        message = await self.wrap({"file": MD5_FILE, "url": "https://gchat.qpic.cn/gchatpic_new/1/1-1-ABC/0"})

        self.assertEqual(message.type, MsgType.Text)
        self.assertEqual(message.text, "[Image download failed]")
        self.assertEqual(message.filename, MD5_FILE)

    async def test_failure_passes_its_address_on_without_showing_it(self):
        url = "https://multimedia.nt.qq.com.cn/download?fileid=abc"
        message = await self.wrap({"file": MD5_FILE, "url": url})

        self.assertEqual(message.filename, MD5_FILE)
        self.assertEqual(message.text, "[Image download failed]")
        self.assertEqual(message.vendor_specific["qq_image_url"], url)

    async def test_failed_video_shows_no_address(self):
        with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.download_file_with_limit", side_effect=OSError("gone")):
            (message,) = await self.processor.qq_video_wrapper({"file": "v", "url": "https://example.com/v"})

        self.assertEqual((message.type, message.text), (MsgType.Text, "[Video download failed]"))

    async def test_failure_without_file_field_sets_no_filename(self):
        message = await self.wrap({"url": "https://gchat.qpic.cn/gchatpic_new/1/1-1-ABC/0"})

        self.assertEqual(message.text, "[Image download failed]")
        self.assertIsNone(message.filename)
