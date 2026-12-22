import json
import tempfile
import unittest
from unittest.mock import patch

from ehforwarderbot import MsgType
from PIL import Image

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor
from efb_qq_plugin_go_cqhttp.Utils import DownloadTooLargeError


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

    async def test_oversized_upload_keeps_both_links(self):
        album = {"title": "新照片", "preview": self.preview, "jumpUrl": self.link}
        card = {"app": "com.tencent.miniapp.lua", "bizsrc": "groupalbum.upload", "meta": {"miniapp": album}}
        with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", side_effect=DownloadTooLargeError):
            (message,) = await self.client.call_msg_decorator("json", {"data": json.dumps(card)})

        self.assertEqual(message.type, MsgType.Text)
        self.assertIn("新照片", message.text)
        self.assertIn(self.preview, message.text)
        self.assertIn(self.link, message.text)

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
                (message,) = await self.client.call_msg_decorator("json", {"data": json.dumps(card)})
        return message

    async def test_upload_forwards_cover_with_count_and_web_link(self):
        message = await self._upload_card_message("上传12张图片")

        self.assertEqual(message.type, MsgType.Image)
        self.assertEqual(message.text, f"【群相册】\n\n群相册《春游》\n上传12张图片\n\n{self.link}")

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
