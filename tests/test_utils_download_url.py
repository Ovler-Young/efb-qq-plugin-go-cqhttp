import unittest
from unittest.mock import AsyncMock, patch

import httpx

from efb_qq_plugin_go_cqhttp import Utils
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor


class NormalizeQQDownloadURLTest(unittest.TestCase):
    def test_preserves_signed_group_file_endpoint(self):
        url = "http://1.71.18.206/ftn_handler/signed-token/?fname=encoded-name"

        self.assertEqual(Utils.normalize_qq_download_url(url), url)

    def test_normalizes_regular_ip_download_endpoint(self):
        url = "https://43.128.17.103/download?appid=1407"

        self.assertEqual(
            Utils.normalize_qq_download_url(url),
            "https://multimedia.nt.qq.com.cn/download?appid=1407",
        )

    def test_downloads_from_supplied_https_node_using_qq_hostname(self):
        url = "https://192.0.2.1:443/download?appid=1415&rkey=example"
        client_class = httpx.AsyncClient

        def serve_media(request):
            self.assertEqual(request.url, httpx.URL(url))
            self.assertEqual(request.headers["Host"], "multimedia.nt.qq.com.cn")
            self.assertEqual(request.extensions["sni_hostname"], "multimedia.nt.qq.com.cn")
            return httpx.Response(200, content=b"file")

        def client(**kwargs):
            return client_class(transport=httpx.MockTransport(serve_media), **kwargs)

        with patch.object(Utils.httpx, "AsyncClient", client):
            with self.run_async(Utils.async_get_file_with_limit(url, max_bytes=10)) as result:
                self.assertEqual(result.read(), b"file")

    def test_retries_original_url_after_normalized_request_fails(self):
        original_url = "http://43.128.17.103/download?appid=1407"
        normalized_url = "https://multimedia.nt.qq.com.cn/download?appid=1407"
        requested_urls = []

        class Stream:
            def __init__(self, url):
                self.url = url

            async def __aenter__(self):
                requested_urls.append(self.url)
                return self

            async def __aexit__(self, *args):
                return None

            def raise_for_status(self):
                if self.url == normalized_url:
                    request = httpx.Request("GET", self.url)
                    response = httpx.Response(502, request=request)
                    raise httpx.HTTPStatusError("normalized URL failed", request=request, response=response)

            @property
            def headers(self):
                return {"Content-Length": "4"}

            async def aiter_bytes(self, chunk_size):
                yield b"file"

        class Client:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            def stream(self, method, url, **kwargs):
                return Stream(url)

        with patch.object(Utils.httpx, "AsyncClient", Client):
            result = self.run_async(Utils.async_get_file_with_limit(original_url, max_bytes=10))

        self.assertEqual(requested_urls, [normalized_url, original_url])
        self.assertEqual(result.read(), b"file")
        result.close()

    def run_async(self, coroutine):
        return __import__("asyncio").run(coroutine)


class BrowserHeadersTest(unittest.IsolatedAsyncioTestCase):
    async def test_every_download_and_every_retry_has_the_headers_of_a_browser(self):
        requests = []

        def answer(_, request):
            requests.append(request)
            status = 400 if "rkey=" in str(request.url) else 503 if request.url.host == "192.0.2.1" else 200
            return httpx.Response(status, content=b"file")

        async def answer_async(_, request):
            return answer(_, request)

        for transport, name, handler in (
            (httpx.HTTPTransport, "handle_request", answer),
            (httpx.AsyncHTTPTransport, "handle_async_request", answer_async),
        ):
            patcher = patch.object(transport, name, handler)
            patcher.start()
            self.addCleanup(patcher.stop)

        node = "https://192.0.2.1/download?appid=1407"
        with patch.object(Utils, "_rkey_fetcher", AsyncMock(return_value=[{"type": 20, "rkey": "NEW"}])):
            self.assertIsNone(await Utils.cq_get_image(f"{node}&fileid=1&rkey=OLD", max_bytes=10))
        (await Utils.download_file_with_limit(node, max_bytes=10)).close()
        self.assertIsNone(await Utils.retry_image_by_md5("", "0" * 32 + ".image"))
        album = [{"type": "image", "url": "https://m.qpic.cn/1", "id": "1"}]
        await QQMsgProcessor(GoCQHttp.__new__(GoCQHttp))._download_media(album, {}, set())
        (await Utils.download_voice("https://grouptalk.c2c.qq.com/1")).close()
        Utils.download_user_avatar("1").close()
        Utils.download_group_avatar("1").close()

        self.assertIn("rkey=NEW", str(requests[1].url))
        hosts = ["192.0.2.1", "multimedia.nt.qq.com.cn", "gchat.qpic.cn", "m.qpic.cn", "grouptalk.c2c.qq.com"]
        hosts += ["q1.qlogo.cn", "p.qlogo.cn"]
        self.assertEqual(list(dict.fromkeys(request.url.host for request in requests)), hosts)
        for request in requests:
            with self.subTest(str(request.url)):
                sent = {name: request.headers.get(name) for name in Utils.BROWSER_HEADERS}
                self.assertEqual(sent, Utils.BROWSER_HEADERS)


if __name__ == "__main__":
    unittest.main()
