import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image

from ehforwarderbot import MsgType

from efb_qq_plugin_go_cqhttp import Utils
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor
from efb_qq_plugin_go_cqhttp.image_cache import ImageCacheIndex


def fileid_with_sha1(sha1_hex: str) -> str:
    """A minimal fileid protobuf with field 2 holding the given SHA-1."""
    raw = b"\x08\x01\x12\x14" + bytes.fromhex(sha1_hex)
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def temp_with(data: bytes):
    handle = tempfile.NamedTemporaryFile()
    handle.write(data)
    handle.flush()
    handle.seek(0)
    return handle


def fake_fetcher(records):
    calls = []

    async def fetcher():
        calls.append(1)
        return {"data": records}

    fetcher.calls = calls
    return fetcher


class UrlRecipeTest(unittest.TestCase):
    def test_b2_keeps_numeric_fileid_and_uppercases_md5(self):
        self.assertEqual(
            Utils.build_gchatpic_url("932978658", "9bf2560d1228212aff955f711691e38b", "2854561972"),
            "https://gchat.qpic.cn/gchatpic_new/0/932978658-2854561972-9BF2560D1228212AFF955F711691E38B/0?term=2",
        )

    def test_b2_uses_zero_when_the_fileid_is_not_numeric(self):
        self.assertEqual(
            Utils.build_gchatpic_url("421755997", "dd9a7323ee4004fc0a4ebbd38dcbdf9d", "EhRV1234"),
            "https://gchat.qpic.cn/gchatpic_new/0/421755997-0-DD9A7323EE4004FC0A4EBBD38DCBDF9D/0?term=2",
        )

    def test_b2_needs_both_group_and_md5(self):
        self.assertIsNone(Utils.build_gchatpic_url(None, "d" * 32))
        self.assertIsNone(Utils.build_gchatpic_url("123", None))
        self.assertIsNone(Utils.build_gchatpic_url("private_1", "d" * 32))

    def test_download_url_carries_fresh_key(self):
        self.assertEqual(
            Utils.build_download_url(1407, "EhRV1234", "NEWKEY"),
            "https://gchat.qpic.cn/download?appid=1407&fileid=EhRV1234&rkey=NEWKEY&spec=0",
        )

    def test_md5_comes_from_file_name_first(self):
        url = "https://gchat.qpic.cn/gchatpic_new/0/1-0-" + "A" * 32 + "/0?term=2"
        self.assertEqual(Utils.image_md5(url, "b" * 32 + ".image"), "b" * 32)

    def test_base64_fileid_is_not_scanned_for_an_md5(self):
        url = (
            "https://gchat.qpic.cn/download?appid=1407&fileid=EhShwYAuqcDd95s0UR5DYcz9sDuE8xjQ"
            "-Ckg_wooosbZ9ObhmAMyBHByb2RQgL2jAVoQLmI&rkey=CAI&spec=0"
        )
        self.assertIsNone(Utils.image_md5(url, "data/cache/" + "d" * 32 + ".cache"))
        self.assertEqual(
            Utils.image_md5("https://gchat.qpic.cn/download?file=ABCDEF0123456789ABCDEF0123456789.image"),
            "abcdef0123456789abcdef0123456789",
        )

    def test_cache_file_name_is_not_mistaken_for_the_image_md5(self):
        url = "https://gchat.qpic.cn/gchatpic_new/0/0-0-" + "A" * 32 + "/0?term=2"
        self.assertEqual(Utils.image_md5(url, "data/cache/" + "b" * 32 + ".cache"), "a" * 32)
        self.assertIsNone(Utils.image_md5("https://gchat.qpic.cn/download?fileid=1", "data/cache/" + "b" * 32 + ".cache"))

    def test_group_id_only_from_group_uids(self):
        self.assertEqual(Utils.group_id_of("group_336064183"), "336064183")
        self.assertIsNone(Utils.group_id_of("group_1_notification"))
        self.assertIsNone(Utils.group_id_of("private_123"))

    def test_numeric_fileid_is_taken_from_either_url_shape(self):
        self.assertEqual(
            Utils.numeric_fileid_of("https://gchat.qpic.cn/download?appid=1407&fileid=2854561972"), "2854561972"
        )
        self.assertEqual(
            Utils.numeric_fileid_of(
                "https://gchat.qpic.cn/gchatpic_new/0/932978658-2854561972-9BF2560D1228212AFF955F711691E38B/0?term=2"
            ),
            "2854561972",
        )
        self.assertIsNone(Utils.numeric_fileid_of("https://gchat.qpic.cn/download?appid=1407&fileid=EhRV1234"))

    def test_base64_fileid_is_distinguished_from_numeric(self):
        self.assertTrue(Utils.fileid_is_base64("EhRV1Q0WhYlEc7msRdq6kyGfIJ_IwBi9ywMg_woo"))
        self.assertFalse(Utils.fileid_is_base64("2854561972"))
        self.assertFalse(Utils.fileid_is_base64(None))

    def test_fileid_field2_sha1(self):
        sha1 = "55d50d1685894473b9ac45daba93219f209fc8c0"
        self.assertEqual(Utils._fileid_field2_sha1(fileid_with_sha1(sha1)), sha1)


class FreshRkeyTest(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        Utils._reset_rkey_state()

    async def test_one_fetch_serves_both_types_and_is_cached(self):
        fetcher = fake_fetcher([{"type": 20, "rkey": "GROUP"}, {"type": 10, "rkey": "C2C"}])
        Utils.set_rkey_fetcher(fetcher)

        self.assertEqual(await Utils.get_fresh_rkey(1407), "GROUP")
        self.assertEqual(await Utils.get_fresh_rkey(1406), "C2C")
        self.assertEqual(await Utils.get_fresh_rkey(1407), "GROUP")
        self.assertEqual(len(fetcher.calls), 1)

    async def test_envelope_and_bare_list_are_both_understood(self):
        self.assertEqual(Utils._rkey_records({"data": [{"type": 20, "rkey": "A"}]}), {20: "A"})
        self.assertEqual(Utils._rkey_records([{"type": "10", "rkey": "B"}]), {10: "B"})
        self.assertEqual(Utils._rkey_records({"retcode": 1}), {})

    async def test_unknown_appid_is_not_fetched(self):
        fetcher = fake_fetcher([{"type": 20, "rkey": "GROUP"}])
        Utils.set_rkey_fetcher(fetcher)
        self.assertIsNone(await Utils.get_fresh_rkey(1415))
        self.assertEqual(len(fetcher.calls), 0)

    async def test_a_failing_fetcher_is_not_fatal(self):
        async def boom():
            raise RuntimeError("offline")

        Utils.set_rkey_fetcher(boom)
        self.assertIsNone(await Utils.get_fresh_rkey(1407))


class RetryImageTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        Utils._reset_rkey_state()
        self.body = b"\xff\xd8\xff" + b"jpeg payload"
        self.sha1 = hashlib.sha1(self.body).hexdigest()
        self.md5 = hashlib.md5(self.body).hexdigest()

    def tearDown(self):
        Utils._reset_rkey_state()

    async def test_a_url_with_expired_key_is_rebuilt_with_a_fresh_one(self):
        fileid = fileid_with_sha1(self.sha1)
        url = "https://gchat.qpic.cn/download?appid=1407&fileid=%s&rkey=EXPIRED&spec=0" % fileid
        Utils.set_rkey_fetcher(fake_fetcher([{"type": 20, "rkey": "FRESH20"}]))

        async def download(target, **_kwargs):
            self.assertIn("rkey=FRESH20", target)
            self.assertIn("fileid=" + fileid, target)
            return temp_with(self.body)

        with patch.object(Utils, "async_get_file_with_limit", side_effect=download):
            handle = await Utils.retry_qq_image(url, "x.image", "group_932978658")

        self.assertIsNotNone(handle)
        self.assertEqual(handle.read(), self.body)
        handle.close()

    async def test_b2_url_recovers_when_the_stored_url_has_no_fileid(self):
        url = "https://gchat.qpic.cn&rkey=OLD&spec=0"
        file_name = self.md5 + ".image"

        async def download(target, **_kwargs):
            self.assertEqual(
                target,
                "https://gchat.qpic.cn/gchatpic_new/0/932978658-0-%s/0?term=2" % self.md5.upper(),
            )
            return temp_with(self.body)

        with patch.object(Utils, "async_get_file_with_limit", side_effect=download):
            handle = await Utils.retry_qq_image(url, file_name, "group_932978658")

        self.assertIsNotNone(handle)
        handle.close()

    async def test_b2_keeps_the_numeric_fileid_in_the_path(self):
        url = "https://gchat.qpic.cn/download?appid=1407&fileid=2854561972"

        async def download(target, **_kwargs):
            self.assertIn("932978658-2854561972-", target)
            return temp_with(self.body)

        with patch.object(Utils, "async_get_file_with_limit", side_effect=download):
            handle = await Utils.retry_qq_image(url, self.md5 + ".image", "group_932978658")

        self.assertIsNotNone(handle)
        handle.close()

    async def test_a_wrong_body_is_rejected(self):
        url = "https://gchat.qpic.cn&rkey=OLD&spec=0"
        wrong = b"\xff\xd8\xff" + b"not the same"

        async def download(_target, **_kwargs):
            return temp_with(wrong)

        with patch.object(Utils, "async_get_file_with_limit", side_effect=download):
            handle = await Utils.retry_qq_image(url, self.md5 + ".image", "group_932978658")

        self.assertIsNone(handle)

    async def test_html_error_page_is_rejected_even_without_a_usable_fileid(self):
        url = "https://gchat.qpic.cn&rkey=OLD&spec=0"
        file_name = hashlib.md5(b"expected image").hexdigest() + ".image"

        async def download(_target, **_kwargs):
            return temp_with(b"<html>error</html>")

        with patch.object(Utils, "async_get_file_with_limit", side_effect=download):
            handle = await Utils.retry_qq_image(url, file_name, "group_932978658")

        self.assertIsNone(handle)


class ImageWrapperTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.inst = SimpleNamespace(file_size_limit_bytes=1024 * 1024)
        self.processor = QQMsgProcessor(self.inst)
        self.photo = tempfile.NamedTemporaryFile()
        Image.new("RGB", (2, 2)).save(self.photo, format="PNG")
        self.photo.seek(0)
        self.chat = SimpleNamespace(uid="group_932978658")

    def tearDown(self):
        self.photo.close()

    async def test_failed_download_is_retried_with_the_chat_group(self):
        with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", return_value=None), patch(
            "efb_qq_plugin_go_cqhttp.MsgDecorator.retry_qq_image", new=AsyncMock(return_value=self.photo)
        ) as retry:
            (message,) = await self.processor.qq_image_wrapper(
                {"url": "https://gchat.qpic.cn&rkey=OLD", "file": "x.image"}, self.chat
            )

        self.assertEqual(message.type, MsgType.Image)
        self.assertIs(message.file, self.photo)
        retry.assert_awaited_once()
        self.assertEqual(retry.await_args.args[2], "group_932978658")

    async def test_get_msg_fills_the_numeric_fileid_used_by_b2(self):
        self.inst.coolq_api_query = AsyncMock(
            return_value={
                "message": [
                    {
                        "type": "image",
                        "data": {"file": "x.image", "url": "https://gchat.qpic.cn/download?appid=1407&fileid=2879596660"},
                    }
                ]
            }
        )
        data = {
            "url": "https://gchat.qpic.cn/gchatpic_new/0/0-0-ABCDEF0123456789ABCDEF0123456789/0?term=2",
            "file": "x.image",
            "_message_id": 42,
        }
        with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", return_value=None), patch(
            "efb_qq_plugin_go_cqhttp.MsgDecorator.retry_qq_image", new=AsyncMock(return_value=self.photo)
        ) as retry:
            await self.processor.qq_image_wrapper(data, self.chat)

        self.inst.coolq_api_query.assert_awaited_once_with("get_msg", message_id=42)
        self.assertIn("fileid=2879596660", retry.await_args.args[0])

    async def test_get_msg_index_fallback_finds_the_base64_fileid(self):
        self.inst.coolq_api_query = AsyncMock(
            return_value={
                "message": [
                    {
                        "type": "image",
                        "data": {
                            "file": "data/cache/one.cache",
                            "url": "https://gchat.qpic.cn/download?appid=1407&fileid=EhRVFILEID&rkey=OLD&spec=0",
                        },
                    }
                ]
            }
        )
        data = {"url": "https://gchat.qpic.cn&rkey=OLD&spec=0", "file": "data/cache/two.cache", "_message_id": 7}
        enriched = await self.processor._image_data_with_message(data)

        self.assertIn("fileid=EhRVFILEID", enriched["url"])

    async def test_get_msg_picks_the_image_at_the_event_position(self):
        self.inst.coolq_api_query = AsyncMock(
            return_value={
                "message": [
                    {"type": "image", "data": {"file": "a.image", "url": "https://gchat.qpic.cn/download?fileid=ONE"}},
                    {"type": "image", "data": {"file": "b.image", "url": "https://gchat.qpic.cn/download?fileid=TWO"}},
                ]
            }
        )
        data = {"url": "https://gchat.qpic.cn&rkey=OLD", "file": "data/cache/x.cache", "_message_id": 8, "_image_index": 1}
        enriched = await self.processor._image_data_with_message(data)

        self.assertIn("fileid=TWO", enriched["url"])

    async def test_failure_text_is_kept_when_every_recipe_fails(self):
        with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", return_value=None), patch(
            "efb_qq_plugin_go_cqhttp.MsgDecorator.retry_qq_image", new=AsyncMock(return_value=None)
        ):
            (message,) = await self.processor.qq_image_wrapper(
                {"url": "https://gchat.qpic.cn&rkey=OLD", "file": "x.image"}, self.chat
            )

        self.assertIn("[Image download failed", message.text)


class CacheHitTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "cache"
        self.root.mkdir()
        self.body = b"\xff\xd8\xff" + b"cached image"
        self.md5 = hashlib.md5(self.body).hexdigest()
        (self.root / "arbitrary.cache").write_bytes(self.body)
        self.index = ImageCacheIndex(
            Path(self.tmp.name) / "index.sqlite3",
            roots=(str(self.root),),
            seed_tsv=None,
            refresh_seconds=999,
        )
        self.index.scan()
        Utils._reset_image_cache()

    def tearDown(self):
        Utils._reset_image_cache()
        self.tmp.cleanup()

    async def test_retry_returns_a_cache_hit_without_network(self):
        Utils.set_image_cache(self.index)
        with patch.object(Utils, "async_get_file_with_limit", side_effect=AssertionError("network used")):
            handle = await Utils.retry_qq_image(
                "https://gchat.qpic.cn&rkey=OLD", self.md5 + ".image", "group_905955207"
            )

        self.assertIsNotNone(handle)
        self.assertEqual(handle.read(), self.body)
        handle.close()

    async def test_wrapper_checks_the_cache_before_the_original_url(self):
        Utils.set_image_cache(self.index)
        processor = QQMsgProcessor(SimpleNamespace(file_size_limit_bytes=1024 * 1024))
        with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", side_effect=AssertionError("network used")):
            (message,) = await processor.qq_image_wrapper(
                {"url": "https://gchat.qpic.cn&rkey=OLD", "file": self.md5 + ".image"},
                SimpleNamespace(uid="group_905955207"),
            )

        self.assertEqual(message.type, MsgType.Image)
        self.assertEqual(message.file.read(), self.body)
        message.file.close()
