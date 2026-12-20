import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from efb_qq_plugin_go_cqhttp import Utils
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor

URL = "https://multimedia.nt.qq.com.cn/download?appid=1407&fileid=abc&rkey=OLD"
MD5_FILE = "0123456789abcdef0123456789abcdef.image"


class FreshRkeyTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requested = []
        # These tests cover the pre-/get_rkey fallback path; keep another test's client from installing one.
        for target, value in (("_fresh_rkey", None), ("_rkey_fetcher", None), ("_rkey_fetch_lock", None)):
            patcher = patch.object(Utils, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
            if target == "_rkey_fetch_lock":
                self.addCleanup(Utils._rkey_cache.clear)
        client_class = httpx.AsyncClient

        def serve(request):
            self.requested.append(str(request.url))
            if "rkey=NEW" in str(request.url) or "rkey=OTHER" in str(request.url):
                return httpx.Response(200, content=b"image")
            return httpx.Response(400)

        def client(**kwargs):
            return client_class(transport=httpx.MockTransport(serve), **kwargs)

        patcher = patch.object(Utils.httpx, "AsyncClient", client)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_expired_rkey_is_retried_with_remembered_fresh_rkey(self):
        (await Utils.async_get_file_with_limit(URL.replace("OLD", "NEW"), max_bytes=10)).close()
        self.requested.clear()

        result = await Utils.async_get_file_with_limit(URL, max_bytes=10)

        self.assertEqual(result.read(), b"image")
        self.assertEqual(self.requested, [URL, URL.replace("OLD", "NEW")])
        self.assertEqual(result.downloaded_url, URL.replace("OLD", "NEW"))

    async def test_failing_fresh_rkey_retry_is_a_single_get_and_the_old_tree_is_unchanged(self):
        (await Utils.async_get_file_with_limit(URL.replace("OLD", "NEW"), max_bytes=10)).close()
        self.requested.clear()
        with patch.object(Utils, "_fresh_rkey", ("REVOKED", Utils._fresh_rkey[1])):
            self.assertIsNone(await Utils.cq_get_image(URL, max_bytes=10))
        with_fresh = list(self.requested)

        self.requested.clear()
        with patch.object(Utils, "_fresh_rkey", None), patch.object(Utils, "_FRESH_RKEY_WAIT", 0):
            self.assertIsNone(await Utils.cq_get_image(URL, max_bytes=10))

        self.assertEqual(with_fresh[0], URL)
        self.assertEqual(with_fresh[1], URL.replace("OLD", "REVOKED"))
        self.assertEqual(sum("rkey=REVOKED" in r for r in with_fresh), 1)
        self.assertEqual(with_fresh[2:], self.requested[1:])

    async def test_stale_remembered_rkey_is_not_used_and_failure_is_unchanged(self):
        (await Utils.async_get_file_with_limit(URL.replace("OLD", "NEW"), max_bytes=10)).close()
        Utils._fresh_rkey = ("NEW", Utils._fresh_rkey[1] - Utils._FRESH_RKEY_MAX_AGE - 1)
        self.requested.clear()

        with patch.object(Utils, "_FRESH_RKEY_WAIT", 0):
            self.assertIsNone(await Utils.cq_get_image(URL, max_bytes=10))

        self.assertNotIn("rkey=NEW", "".join(self.requested))

    async def test_without_any_fresh_rkey_waits_a_bounded_time_then_gives_up(self):
        with patch.object(Utils, "_FRESH_RKEY_WAIT", 0.2):
            started = asyncio.get_running_loop().time()
            self.assertIsNone(await Utils.cq_get_image(URL, max_bytes=10))
            elapsed = asyncio.get_running_loop().time() - started

        self.assertLess(elapsed, 2)
        self.assertEqual(self.requested[0], URL)

    async def test_rkey_arriving_during_the_wait_is_used(self):
        async def late_good_download():
            await asyncio.sleep(0.1)
            (await Utils.async_get_file_with_limit(URL.replace("OLD", "OTHER"), max_bytes=10)).close()

        with patch.object(Utils, "_FRESH_RKEY_WAIT", 5):
            result, _ = await asyncio.gather(Utils.async_get_file_with_limit(URL, max_bytes=10), late_good_download())

        self.assertEqual(result.read(), b"image")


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
