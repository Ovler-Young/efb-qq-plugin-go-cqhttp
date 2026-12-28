import asyncio
import hashlib
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from ehforwarderbot import MsgType, coordinator
from ehforwarderbot.channel import SlaveChannel
from PIL import Image

from efb_qq_plugin_go_cqhttp.Exceptions import CoolQAPIFailureException
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor
from efb_qq_plugin_go_cqhttp.Utils import DownloadTooLargeError

MODULE = "efb_qq_plugin_go_cqhttp.MsgDecorator"
CLIENT = "efb_qq_plugin_go_cqhttp.GoCQHttp"
PART_KEY = "blueset.telegram.message_part"


def picture_file(url):
    """A picture of its own for each address."""
    photo = tempfile.NamedTemporaryFile()  # noqa: SIM115 - the message keeps it
    Image.new("RGB", (2, 2), tuple(url[-3:].encode())).save(photo, format="PNG")
    photo.seek(0)
    return photo


class GroupAlbumTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = GoCQHttp.__new__(GoCQHttp)
        self.client.msg_decorator = QQMsgProcessor(self.client)
        self.preview = "http://qungz.photo.store.qq.com/qun-qungz/example/800?w5=1080&h5=3362"
        self.link = "https://h5.qzone.qq.com/groupphoto/inqq/detail/example"

    async def test_reply_forwards_photo_with_comment_and_album_link(self):
        news = {"title": "回复了小明", "desc": "好看", "preview": self.preview, "jumpUrl": self.link}
        card = {"app": "com.tencent.tuwen.lua", "bizsrc": "groupalbum.interact", "meta": {"news": news}}

        with tempfile.NamedTemporaryFile() as photo:
            Image.new("RGB", (2, 2)).save(photo, format="PNG")
            photo.seek(0)
            with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", return_value=photo):
                (message,) = await self.client.call_msg_decorator("json", {"data": json.dumps(card)})

            self.assertEqual(message.type, MsgType.Image)
            self.assertIs(message.file, photo)
            self.assertIn("回复了小明", message.text)
            self.assertIn("好看", message.text)
            self.assertIn(self.link, message.text)
            self.assertNotIn(self.preview, message.text)
            self.assertNotIn(PART_KEY, message.vendor_specific)

    async def test_oversized_upload_keeps_both_links(self):
        album = {"title": "新照片", "preview": self.preview, "jumpUrl": self.link}
        card = {"app": "com.tencent.miniapp.lua", "bizsrc": "groupalbum.upload", "meta": {"miniapp": album}}
        with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", side_effect=DownloadTooLargeError):
            (message,) = await self.client.call_msg_decorator("json", {"data": json.dumps(card)})

        self.assertEqual(message.type, MsgType.Text)
        self.assertIn("新照片", message.text)
        self.assertIn(self.preview, message.text)
        self.assertIn(self.link, message.text)
        self.assertNotIn(PART_KEY, message.vendor_specific)

    async def _upload_card_message(self, count_text):
        feed = {
            "title": "群相册《春游》",
            "forwardMessage": count_text,
            "cover": self.preview,
            "jumpUrl": "mqzone://arouse/groupalbum/feeddetail?groupid=1&albumid=example",
            "pcJumpUrl": self.link,
            "picNum": 1,
        }
        card = {"app": "com.tencent.feed.lua", "bizsrc": "group_album.upload", "meta": {"feed": feed}}
        with tempfile.NamedTemporaryFile() as photo:
            Image.new("RGB", (2, 2)).save(photo, format="PNG")
            photo.seek(0)
            with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", return_value=photo):
                message, _ = await self.client.call_msg_decorator("json", {"data": json.dumps(card)})
        return message

    async def test_upload_of_unknown_size_shows_no_count(self):
        message = await self._upload_card_message("上传0张图片")

        self.assertEqual(message.text, f"【群相册】\n\n群相册《春游》\n\n{self.link}")

    async def test_new_album_forwards_text_and_link_without_placeholder(self):
        activity = {
            "desc": "创建了群相册《春游》",
            "preview": "https://qzonestyle.gtimg.cn/qzone/client/mqq/photo-album/groupphoto-empty.png",
            "jumpUrl": {"jumpUrl": self.link, "pcJumpUrl": self.link, "harmonyJumpUrl": "mqzone://arouse/example"},
        }
        card = {"app": "com.tencent.activity.md", "bizsrc": "group_album.creatalbum", "meta": {"activity": activity}}
        (message,) = await self.client.call_msg_decorator("json", {"data": json.dumps(card)})

        self.assertEqual(message.type, MsgType.Text)
        self.assertEqual(message.text, f"【群相册】\n\n创建了群相册《春游》\n\n{self.link}")


class GroupAlbumUploadTest(unittest.IsolatedAsyncioTestCase):
    """The card about an upload shows one picture; the QQ client can list all of them."""

    link = "https://h5.qzone.qq.com/groupphoto/inqq/detail/example"
    text = f"【群相册】\n\n群相册《春游》\n上传4张图片\n\n{link}"

    def setUp(self):
        bot = MagicMock(call_action=AsyncMock(return_value={"good": True, "online": True}))
        bot.on_message = lambda handler: setattr(self, "handle", handler)
        config = {"GoCQHttp": {"api_root": "http://127.0.0.1:5700", "access_token": ""}}
        channel = MagicMock(spec=SlaveChannel, channel_id="test.qq", channel_name="QQ", channel_emoji="Q")
        with patch(f"{CLIENT}.CQHttp", return_value=bot):
            self.client = GoCQHttp("GoCQHttp", config, channel)
        self.client.chat_manager = AsyncMock()
        self.client.get_user_info = AsyncMock(return_value={"remark": "小明", "is_in_group": False})
        self.client.coolq_api_query = AsyncMock(return_value={"items": [self.item(n) for n in range(4)]})
        self.download = AsyncMock(side_effect=picture_file)
        for name, seconds in (("ALBUM_LIST_TIMEOUT", 0.2), ("ALBUM_LIST_PAUSE", 0.01)):
            patcher = patch(f"{MODULE}.{name}", seconds)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def item(number, kind="image"):
        return {"id": f"item{number}", "type": kind, "url": f"http://qungz.photo.store.qq.com/{number}"}

    async def deliver(self, count_text="上传4张图片", chat="group_1"):
        feed = {
            "title": "群相册《春游》",
            "forwardMessage": count_text,
            "cover": "http://qungz.photo.store.qq.com/cover",
            "jumpUrl": "mqzone://arouse/groupalbum/feeddetail?groupid=1&albumid=V6*a.b!&batchid=2147483671",
            "pcJumpUrl": self.link,
            "picNum": 1,
        }
        card = {"app": "com.tencent.feed.lua", "bizsrc": "group_album.upload", "meta": {"feed": feed}}
        return await self.deliver_card(card, chat)

    async def deliver_card(self, card, chat="group_1"):
        def fetch(url, max_bytes):
            return self.download(url)

        self.client.chat_manager.build_efb_chat_as_group.return_value = SimpleNamespace(uid=chat)
        event = {"message_type": "group", "sub_type": "normal", "group_id": 1, "user_id": 2, "message_id": 7}
        messages = []
        with (
            patch(f"{MODULE}.cq_get_image", fetch),
            patch(f"{MODULE}.download_file_with_limit", fetch),
            patch.object(coordinator, "master", MagicMock(), create=True),
            patch(f"{CLIENT}.async_send_messages_to_master", AsyncMock(side_effect=messages.append)),
        ):
            await self.handle({**event, "message": [{"type": "json", "data": {"data": json.dumps(card)}}]})
        for message in messages:
            if message.file:
                self.addCleanup(message.file.close)
        return messages

    @staticmethod
    def names(*paths):
        """The names by which the image backup knows these pictures: the MD5 of their bytes, then .image."""
        names = []
        for path in paths:
            with picture_file(f"http://qungz.photo.store.qq.com/{path}") as photo:
                names.append(f"{hashlib.md5(photo.read()).hexdigest()}.image.png")
        return names

    def assert_marked(self, messages):
        """Every part says which one it is, and that the Telegram master is to send a rich message."""
        self.assertEqual(
            [message.vendor_specific[PART_KEY] for message in messages],
            [{"rich": True, "id": 7, "number": n, "total": len(messages)} for n in range(1, len(messages) + 1)],
        )

    def downloaded(self):
        return [call.args[0].rpartition("/")[2] for call in self.download.await_args_list]

    async def test_all_pictures_arrive_in_album_order_after_the_text(self):
        async def slower_first(url):
            await asyncio.sleep(0.05 * (3 - int(url[-1])))
            return picture_file(url)

        self.download.side_effect = slower_first
        for count_text in ("上传4张图片", "上传0张图片"):
            with self.subTest(count_text=count_text):
                messages = await self.deliver(count_text)

                self.assertEqual([message.type for message in messages], [MsgType.Text] + [MsgType.Image] * 4)
                self.assertEqual([m.filename for m in messages[1:]], self.names(0, 1, 2, 3))
                self.assertIn(self.link, messages[0].text)
                self.assertEqual([message.text for message in messages[1:]], [""] * 4)
                self.assert_marked(messages)
                self.client.coolq_api_query.assert_awaited_with(
                    "get_group_album_upload", group_id=1, album_id="V6*a.b!", batch_id="2147483671"
                )

    async def test_the_list_is_read_until_it_has_as_many_pictures_as_the_card_says(self):
        short, whole = ({"items": [self.item(n) for n in range(count)]} for count in (3, 4))
        no_address = {"items": [*short["items"], {**self.item(3), "url": ""}]}
        failure = CoolQAPIFailureException("GET_GROUP_ALBUM_UPLOAD_ERROR")
        answers = {
            "complete at once": [whole],
            "complete at the second read": [short, whole],
            "last one without an address at first": [no_address, whole],
            "nothing at first": [failure, whole],
            "a read fails in between": [short, failure, whole],
        }
        for name, answer in answers.items():
            with self.subTest(name):
                self.client.coolq_api_query = AsyncMock(side_effect=answer)
                messages = await self.deliver()

                self.assertEqual([m.filename for m in messages[1:]], self.names(0, 1, 2, 3))
                self.assertEqual(self.client.coolq_api_query.await_count, len(answer))

    async def test_a_list_that_stays_short_is_sent_when_the_time_is_up(self):
        short = {"items": [self.item(n) for n in range(3)]}

        async def hangs_after_the_first(*_, **__):
            if self.client.coolq_api_query.await_count > 1:
                await asyncio.Event().wait()
            return short

        for name, answer in {"three for good": lambda *_, **__: short, "then no answer": hangs_after_the_first}.items():
            with self.subTest(name), self.assertLogs(level="ERROR") as logs:
                self.client.coolq_api_query = AsyncMock(side_effect=answer)
                messages = await self.deliver()

                self.assertEqual([m.filename for m in messages[1:]], self.names(0, 1, 2))
                self.assertEqual(messages[0].text, self.text)
                self.assertIn("3 of 4 pictures", logs.output[0])
                self.assertGreater(self.client.coolq_api_query.await_count, 1)

    async def test_a_failed_download_leaves_the_others_with_count_and_link(self):
        for failure in (None, RuntimeError("unexpected")):
            with self.subTest(failure=failure):

                async def first_fails(url, failure=failure):
                    if not url.endswith("/0"):
                        await asyncio.sleep(0.02)
                        return picture_file(url)
                    if failure:
                        raise failure

                self.download.side_effect = first_fails
                messages = await self.deliver()

                self.assertEqual([m.filename for m in messages[1:]], self.names(1, 2, 3))
                self.assertEqual([m.text for m in messages], [self.text, "", "", ""])

    async def test_pictures_not_there_in_time_are_left_out(self):
        async def third_hangs(url):
            if url.endswith("/2"):
                await asyncio.Event().wait()
            return picture_file(url)

        self.download.side_effect = third_hangs
        with patch(f"{MODULE}.ALBUM_UPLOAD_TIMEOUT", 0.3):
            messages = await self.deliver()

        self.assertEqual([m.filename for m in messages[1:]], self.names(0, 1, 3))
        self.assertEqual(messages[0].text, self.text)

    async def test_the_card_arrives_as_it_is_when_the_album_cannot_be_read(self):
        async def hang(*_, **__):
            await asyncio.Event().wait()

        answers = {
            "action missing": CoolQAPIFailureException("API_NOT_FOUND"),
            "client offline": lambda *_, **__: None,
            "empty list": lambda *_, **__: {"items": []},
            "no answer": hang,
        }
        for name, answer in answers.items():
            with self.subTest(name):
                self.download.reset_mock()
                self.client.coolq_api_query = AsyncMock(side_effect=answer)
                message, cover = await self.deliver()

                self.assertEqual((message.type, message.text), (MsgType.Text, self.text))
                self.assertEqual((cover.type, cover.text), (MsgType.Image, ""))
                self.assertEqual(self.downloaded(), ["cover"])
                self.assert_marked([message, cover])

    async def test_the_older_card_gives_its_text_and_cover_too(self):
        miniapp = {"title": "新照片", "preview": "http://qungz.photo.store.qq.com/cover", "jumpUrl": self.link}
        card = {"app": "com.tencent.miniapp.lua", "bizsrc": "groupalbum.upload", "meta": {"miniapp": miniapp}}
        message, cover = await self.deliver_card(card)

        self.assertEqual((message.type, message.text), (MsgType.Text, f"【群相册】\n\n新照片\n\n{self.link}"))
        self.assertEqual((cover.type, cover.text, cover.filename), (MsgType.Image, "", *self.names("cover")))
        self.assert_marked([message, cover])

    async def test_no_album_is_read_for_another_group_or_a_single_picture(self):
        for count_text, chat in (("上传4张图片", "group_2"), ("上传4张图片", "private_1"), ("上传1张图片", "group_1")):
            with self.subTest(count_text=count_text, chat=chat):
                self.download.reset_mock()
                message, cover = await self.deliver(count_text, chat)

                self.assertEqual(self.downloaded(), ["cover"])
                self.assertEqual([cover.filename], self.names("cover"))
                self.assertIn(count_text, message.text)
                self.client.coolq_api_query.assert_not_awaited()

    async def test_a_video_is_sent_when_it_has_an_address(self):
        without_address = {**self.item(2, "video"), "url": ""}
        items = [self.item(0), self.item(1, "video"), without_address]
        self.client.coolq_api_query.return_value = {"items": items}
        messages = await self.deliver("上传3个图片/视频")

        self.assertEqual([message.type for message in messages], [MsgType.Text, MsgType.Image, MsgType.Video])
        self.assertIn("上传3个图片/视频", messages[0].text)

    async def test_one_video_is_sent_instead_of_its_cover_if_it_can_be_had(self):
        self.client.coolq_api_query.return_value = {"items": [self.item(0, "video")]}
        messages = await self.deliver("上传1个视频")

        self.assertEqual([message.type for message in messages], [MsgType.Text, MsgType.Video])
        self.assertIn("上传1个视频", messages[0].text)
        self.assert_marked(messages)

        self.download.side_effect = lambda url: picture_file(url) if url.endswith("cover") else None
        message, cover = await self.deliver("上传1个视频")

        self.assertEqual([cover.filename], self.names("cover"))
        self.assertIn("上传1个视频", message.text)
