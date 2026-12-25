import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from ehforwarderbot import MsgType

from efb_qq_plugin_go_cqhttp import Utils
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor

URL = "https://multimedia.nt.qq.com.cn/download?appid=1407&fileid=abc&rkey=OLD"
MD5_FILE = "0123456789abcdef0123456789abcdef.image"


class GetRkeyTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requested = []
        self.fetches = 0

        async def fetch_rkeys():
            self.fetches += 1
            return [{"type": 20, "rkey": "GROUPKEY"}, {"type": 10, "rkey": "PRIVATEKEY"}]

        for patcher in (
            patch.object(Utils, "_rkey_fetcher", fetch_rkeys),
            patch.object(Utils, "_rkey_fetch_lock", None),
            patch.dict(Utils._rkey_cache, clear=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        client_class = httpx.AsyncClient

        def serve(request):
            self.requested.append(str(request.url))
            if "rkey=GROUPKEY" in str(request.url) or "rkey=PRIVATEKEY" in str(request.url):
                return httpx.Response(200, content=b"image")
            return httpx.Response(400)

        def client(**kwargs):
            return client_class(transport=httpx.MockTransport(serve), **kwargs)

        patcher = patch.object(Utils.httpx, "AsyncClient", client)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_expired_rkey_is_retried_with_the_key_from_get_rkey(self):
        result = await Utils.async_get_file_with_limit(URL, max_bytes=10)

        self.assertEqual(result.read(), b"image")
        self.assertEqual(self.requested, [URL, URL.replace("OLD", "GROUPKEY")])
        self.assertEqual(result.downloaded_url, URL.replace("OLD", "GROUPKEY"))

    async def test_private_image_gets_the_private_key_and_one_fetch_serves_both(self):
        private_url = URL.replace("appid=1407", "appid=1406")
        (await Utils.async_get_file_with_limit(URL, max_bytes=10)).close()

        result = await Utils.async_get_file_with_limit(private_url, max_bytes=10)

        self.assertEqual(result.read(), b"image")
        self.assertEqual(self.requested[-1], private_url.replace("OLD", "PRIVATEKEY"))
        self.assertEqual(self.fetches, 1)

    async def test_a_cached_key_is_fetched_again_after_five_minutes(self):
        self.assertEqual(await Utils.get_fresh_rkey(1407), "GROUPKEY")
        key, stamp = Utils._rkey_cache[20]
        Utils._rkey_cache[20] = (key, stamp - 4 * 60)
        self.assertEqual(await Utils.get_fresh_rkey(1407), "GROUPKEY")
        self.assertEqual(self.fetches, 1)

        Utils._rkey_cache[20] = (key, stamp - 5 * 60 - 1)
        self.assertEqual(await Utils.get_fresh_rkey(1407), "GROUPKEY")
        self.assertEqual(self.fetches, 2)

    async def test_failing_get_rkey_leads_to_the_md5_retry_and_then_to_the_failure_text(self):
        async def offline():
            raise RuntimeError("offline")

        processor = QQMsgProcessor(GoCQHttp.__new__(GoCQHttp))
        with patch.object(Utils, "_rkey_fetcher", offline):
            (message,) = await processor.qq_image_wrapper({"file": MD5_FILE, "url": URL})

        md5 = MD5_FILE.split(".")[0].upper()
        self.assertEqual(set(self.requested[:-1]), {URL})
        self.assertEqual(self.requested[-1], f"https://gchat.qpic.cn/gchatpic_new/0/0-0-{md5}/0?term=2")
        self.assertEqual(message.type, MsgType.Text)
        self.assertEqual(message.filename, MD5_FILE)

    def test_get_rkey_envelope_and_bare_list_are_both_read(self):
        self.assertEqual(Utils._rkey_records({"data": [{"type": 20, "rkey": "A"}]}), {20: "A"})
        self.assertEqual(Utils._rkey_records([{"type": "10", "rkey": "B"}]), {10: "B"})
        self.assertEqual(Utils._rkey_records({"retcode": 1}), {})

    async def test_no_rkey_reaches_the_logs(self):
        url = URL.replace("OLD", "OLDKEY") + "&spec=0"

        async def revoked_key():
            return [{"type": 20, "rkey": "REVOKEDKEY"}]

        with (
            patch.object(Utils, "_rkey_fetcher", revoked_key),
            patch("efb_qq_plugin_go_cqhttp.MsgDecorator.retry_image_by_md5", return_value=None),
        ):
            processor = QQMsgProcessor(GoCQHttp.__new__(GoCQHttp))
            processor.inst.file_size_limit_bytes = 10
            with self.assertLogs("efb_qq_plugin_go_cqhttp", level="WARNING") as logs:
                (message,) = await processor.qq_image_wrapper({"file": MD5_FILE, "url": url})

        self.assertEqual(message.type, MsgType.Text)
        self.assertIn("rkey=REVOKEDKEY", "".join(self.requested))
        output = "\n".join(logs.output)
        self.assertIn("with a fresh rkey", output)
        self.assertIn("fileid=abc", output)
        self.assertNotIn("OLDKEY", output)
        self.assertNotIn("REVOKEDKEY", output)


class ImageSourceUrlTest(unittest.IsolatedAsyncioTestCase):
    async def test_good_image_carries_its_source_url(self):
        processor = QQMsgProcessor(GoCQHttp.__new__(GoCQHttp))
        with open(__file__, "rb") as image:
            with (
                patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", return_value=image),
                patch("efb_qq_plugin_go_cqhttp.MsgDecorator.magic.from_file", return_value="image/png"),
            ):
                (message,) = await processor.qq_image_wrapper({"file": MD5_FILE, "url": URL})

        self.assertEqual(message.vendor_specific["qq_image_url"], URL)

    async def test_retried_image_carries_the_url_that_downloaded(self):
        retried = URL.replace("OLD", "NEW")
        processor = QQMsgProcessor(GoCQHttp.__new__(GoCQHttp))
        image = SimpleNamespace(name="image.png", downloaded_url=retried)
        with (
            patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", return_value=image),
            patch("efb_qq_plugin_go_cqhttp.MsgDecorator.magic.from_file", return_value="image/png"),
        ):
            (message,) = await processor.qq_image_wrapper({"file": MD5_FILE, "url": URL})

        self.assertEqual(message.vendor_specific["qq_image_url"], retried)


if __name__ == "__main__":
    unittest.main()
