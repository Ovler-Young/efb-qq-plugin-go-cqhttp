import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from ehforwarderbot import MsgType
from PIL import Image

from efb_qq_plugin_go_cqhttp import Utils
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.image_cache import ImageCacheIndex
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor


def png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (2, 2)).save(buffer, format="PNG")
    return buffer.getvalue()


PNG = png_bytes()
MD5 = hashlib.md5(PNG).hexdigest().upper()
MD5_URL = f"https://gchat.qpic.cn/gchatpic_new/0/0-0-{MD5}/0?term=2"
LEGACY_URL = "https://gchat.qpic.cn/download?appid=1407&fileid=2854561972"


class RetryByMd5Test(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requested = []
        self.served = {MD5_URL: PNG}
        client_class = httpx.AsyncClient

        def serve(request):
            url = str(request.url)
            self.requested.append(url)
            if url in self.served:
                return httpx.Response(200, content=self.served[url])
            return httpx.Response(400 if "fileid=" in url else 404)

        def client(**kwargs):
            return client_class(transport=httpx.MockTransport(serve), **kwargs)

        patcher = patch.object(Utils.httpx, "AsyncClient", client)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_image_whose_url_answers_400_arrives_by_its_md5(self):
        client = GoCQHttp.__new__(GoCQHttp)
        client.file_size_limit_bytes = 1024 * 1024
        processor = QQMsgProcessor(client)

        (message,) = await processor.qq_image_wrapper({"file": MD5.lower() + ".image", "url": LEGACY_URL})

        self.assertEqual(message.type, MsgType.Image)
        self.assertEqual(message.file.read(), PNG)
        self.assertEqual(message.vendor_specific["qq_image_url"], MD5_URL)
        self.assertEqual(self.requested[-1], MD5_URL)
        message.file.close()

    async def test_image_over_the_limit_found_by_md5_gets_the_size_limit_placeholder(self):
        client = GoCQHttp.__new__(GoCQHttp)
        client.file_size_limit_bytes = len(PNG) - 1
        processor = QQMsgProcessor(client)

        (message,) = await processor.qq_image_wrapper({"file": MD5.lower() + ".image", "url": LEGACY_URL})

        self.assertEqual(message.type, MsgType.Text)
        self.assertTrue(message.text.startswith("[Image exceeds size limit"), message.text)
        self.assertEqual(self.requested[-1], MD5_URL)

    async def test_a_limit_of_0_downloads_pictures_and_videos_of_any_size(self):
        client = GoCQHttp.__new__(GoCQHttp)
        client.file_size_limit_bytes = 0
        processor = QQMsgProcessor(client)

        for download in (processor.qq_image_wrapper, processor.qq_video_wrapper):
            with self.subTest(download=download.__name__):
                (message,) = await download({"file": "media", "url": MD5_URL})

                self.assertEqual(message.file.read(), PNG)
                message.file.close()

    async def test_md5_is_taken_from_a_gchatpic_path_when_the_file_name_has_none(self):
        url = f"https://gchat.qpic.cn/gchatpic_new/12345/932978658-2854561972-{MD5}/0?term=2&is_origin=1"

        result = await Utils.retry_image_by_md5(url, None)

        self.assertEqual(self.requested, [MD5_URL])
        self.assertEqual(result.read(), PNG)
        result.close()

    async def test_a_body_with_another_md5_is_rejected(self):
        self.served[MD5_URL] = PNG + b"tail"

        self.assertIsNone(await Utils.retry_image_by_md5(LEGACY_URL, MD5 + ".image"))

    async def test_a_url_already_in_the_md5_form_is_not_fetched_again(self):
        self.assertIsNone(await Utils.retry_image_by_md5(MD5_URL.replace("gchat.qpic.cn", "x.cn"), MD5 + ".image"))
        self.assertEqual(self.requested, [])

    async def test_pictures_without_an_image_md5_are_not_retried(self):
        url = "https://gxh.vip.qq.com/club/item/parcel/item/ab/" + "ab" * 16 + "/raw300.gif"

        self.assertIsNone(await Utils.retry_image_by_md5(url, "12345"))
        self.assertIsNone(await Utils.retry_image_by_md5(LEGACY_URL, "data/cache/" + "b" * 32 + ".cache"))
        self.assertEqual(self.requested, [])


class CacheHitTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "cache"
        self.root.mkdir()
        (self.root / "arbitrary.cache").write_bytes(PNG)
        self.index = ImageCacheIndex(
            Path(self.tmp.name) / "index.sqlite3",
            roots=(str(self.root),),
            seed_tsv=None,
            seed_manifest=None,
            refresh_seconds=999,
        )
        self.index.scan()
        Utils.set_image_cache(self.index)
        self.addCleanup(Utils._reset_image_cache)
        self.addCleanup(self.tmp.cleanup)

    async def test_wrapper_checks_the_cache_before_the_original_url(self):
        processor = QQMsgProcessor(SimpleNamespace(file_size_limit_bytes=1024 * 1024))
        with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", side_effect=AssertionError("network used")):
            (message,) = await processor.qq_image_wrapper({"url": LEGACY_URL, "file": MD5.lower() + ".image"})

        self.assertEqual(message.type, MsgType.Image)
        self.assertEqual(message.file.read(), PNG)
        message.file.close()

    async def test_wrapper_downloads_when_the_cache_has_no_such_image(self):
        other = hashlib.md5(b"not cached").hexdigest()
        processor = QQMsgProcessor(SimpleNamespace(file_size_limit_bytes=1024 * 1024))
        with (
            patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", new=AsyncMock(return_value=None)) as download,
            patch("efb_qq_plugin_go_cqhttp.MsgDecorator.retry_image_by_md5", new=AsyncMock(return_value=None)),
        ):
            (message,) = await processor.qq_image_wrapper({"url": LEGACY_URL, "file": other + ".image"})

        download.assert_awaited_once()
        self.assertEqual(message.type, MsgType.Text)


if __name__ == "__main__":
    unittest.main()
