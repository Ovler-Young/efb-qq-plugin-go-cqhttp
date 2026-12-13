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
