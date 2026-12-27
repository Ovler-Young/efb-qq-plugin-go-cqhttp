import unittest
from unittest.mock import patch

import httpx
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

    async def test_the_log_has_one_line_with_the_reason_and_the_md5_but_not_the_address(self):
        plugin = "efb_qq_plugin_go_cqhttp"
        host = "multimedia.nt.qq.com.cn"
        usual = f"https://{host}/download?appid=1407&fileid=abc&rkey=KEY"
        for url, reason, outcome in (
            (usual, "HTTP 400", 400),
            (usual, "ReadTimeout('too slow')", httpx.ReadTimeout("too slow")),
            (usual, "EOFError('File downloaded is Empty')", 200),
            (f"https://{host}&rkey=KEY&spec=0", "ConnectError('no such host')", httpx.ConnectError("no such host")),
            (f"https://{host}:443&rkey=KEY&spec=0", "InvalidURL(\"Invalid port: '443'\")", None),  # not even asked
        ):

            async def answer(_, request, outcome=outcome):
                if request.url.host == "gchat.qpic.cn":  # the retry by MD5
                    return httpx.Response(404)
                if isinstance(outcome, Exception):
                    raise outcome
                return httpx.Response(outcome)

            for kind in ("image", "video"):
                with (
                    self.subTest(reason, kind=kind),
                    patch.object(httpx.AsyncHTTPTransport, "handle_async_request", answer),
                    self.assertNoLogs(f"{plugin}.Utils", "ERROR"),
                    self.assertLogs(f"{plugin}.MsgDecorator", "WARNING") as logs,
                ):
                    await getattr(self.processor, f"qq_{kind}_wrapper")({"file": MD5_FILE, "url": url})
                line = f"{kind.title()} download failed: {reason} at {host}, File: {MD5_FILE}"
                self.assertEqual([record.getMessage() for record in logs.records], [line])

    async def test_failure_without_file_field_sets_no_filename(self):
        message = await self.wrap({"url": "https://gchat.qpic.cn/gchatpic_new/1/1-1-ABC/0"})

        self.assertEqual(message.text, "[Image download failed]")
        self.assertIsNone(message.filename)
