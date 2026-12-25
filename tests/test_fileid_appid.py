import base64
import unittest
from unittest.mock import patch

import httpx

from efb_qq_plugin_go_cqhttp import Utils


def fileid(appid):
    # protobuf: field 2 = 20-byte hash, field 4 = appid (varint)
    data = b"\x12\x14" + bytes(range(20)) + b"\x20" + bytes([appid & 0x7F | 0x80, appid >> 7])
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class FileidAppidTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requested = []
        self.calls = 0
        for patcher in (
            patch.object(Utils, "_rkey_fetcher", None),
            patch.dict(Utils._rkey_cache, clear=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        client_class = httpx.AsyncClient

        def serve(request):
            url = str(request.url)
            self.requested.append(url)
            # QQ refuses a wrong label whatever the key.
            good = "rkey=GOOD" in url and f"appid=1406&fileid={fileid(1407)}" not in url
            return httpx.Response(200, content=b"image") if good else httpx.Response(400)

        patcher = patch.object(
            Utils.httpx, "AsyncClient", lambda **kw: client_class(transport=httpx.MockTransport(serve), **kw)
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def use_keys(self, **keys):
        async def fetcher():
            self.calls += 1
            return [{"type": 10, "rkey": keys["t10"]}, {"type": 20, "rkey": keys["t20"]}]

        Utils.set_rkey_fetcher(fetcher)

    def url(self, label, fid):
        return f"https://multimedia.nt.qq.com.cn/download?appid={label}&fileid={fid}&rkey=OLD"

    def test_appid_is_read_from_field_4_and_only_for_base64_fileids(self):
        def of(fid):
            return Utils._fileid_appid(f"https://multimedia.nt.qq.com.cn/download?appid=1407&fileid={fid}&rkey=K")

        self.assertEqual(of(fileid(1407)), 1407)
        self.assertEqual(of(fileid(1406)), 1406)
        self.assertIsNone(of("2854561972"))
        self.assertIsNone(of("EhRV1234"))

    async def test_1407_fileid_labelled_1406_is_retried_as_1407_with_a_type_20_key(self):
        fid = fileid(1407)
        self.use_keys(t10="BAD10", t20="GOOD20")

        result = await Utils.async_get_file_with_limit(self.url(1406, fid), max_bytes=10)

        self.assertEqual(result.read(), b"image")
        self.assertEqual(self.calls, 1)
        self.assertEqual(
            self.requested,
            [self.url(1406, fid), f"https://multimedia.nt.qq.com.cn/download?appid=1407&fileid={fid}&rkey=GOOD20"],
        )

    async def test_1406_fileid_is_retried_with_a_type_10_key(self):
        fid = fileid(1406)
        self.use_keys(t10="GOOD10", t20="BAD20")

        result = await Utils.async_get_file_with_limit(self.url(1406, fid), max_bytes=10)

        self.assertEqual(result.read(), b"image")
        self.assertEqual(self.calls, 1)
        self.assertIn("rkey=GOOD10", self.requested[-1])

    async def test_a_failing_retry_asks_get_rkey_once(self):
        self.use_keys(t10="BAD10", t20="BAD20")

        self.assertIsNone(await Utils.cq_get_image(self.url(1406, fileid(1407)), max_bytes=10))

        self.assertEqual(self.calls, 1)
        self.assertEqual(sum("rkey=BAD20" in r for r in self.requested), 1)

    async def test_a_wrong_label_is_corrected_when_get_rkey_has_no_other_key(self):
        url = self.url(1406, fileid(1407)).replace("OLD", "GOOD")

        async def same_key():
            return [{"type": 20, "rkey": "GOOD"}]

        async def broken():
            raise RuntimeError("unknown action")

        for fetcher in (broken, same_key):
            with self.subTest(fetcher=fetcher.__name__):
                self.requested.clear()
                Utils.set_rkey_fetcher(fetcher)

                result = await Utils.async_get_file_with_limit(url, max_bytes=10)

                self.assertEqual(result.read(), b"image")
                self.assertEqual(self.requested, [url, url.replace("appid=1406", "appid=1407")])


if __name__ == "__main__":
    unittest.main()
