import json
import tempfile
import unittest
from unittest.mock import patch

from ehforwarderbot import MsgType
from PIL import Image

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor
from efb_qq_plugin_go_cqhttp.Utils import DownloadTooLargeError


class ChannelFeedShareTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = GoCQHttp.__new__(GoCQHttp)
        self.client.msg_decorator = QQMsgProcessor(self.client)
        self.cover = "https://channel.qpic.cn/psc?/channel/example/c=&bo=jAdABowHQAYWADA!&ek=1&tl=1"
        self.link = "https://pd.qq.com/qqweb/qunpro/share?_wv=3&contentID=23UMNp6&inviteCode=2T7Yhqf51Ku"
        feed = {
            "cover": self.cover,
            "title": "无敌的岁兽金刚！\n岁兽金刚那么勇敢那么的坚强",
            "tagName": "腾讯频道",
            "picNum": 1,
            "jumpUrl": self.link,
        }
        self.card = json.dumps(
            {
                "app": "com.tencent.feed.lua",
                "bizsrc": "pindao.picforum",
                "view": "feed",
                "prompt": "[分享帖子] 无敌的岁兽金刚！",
                "meta": {"feed": feed},
            }
        )

    async def test_post_forwards_cover_with_title_and_link(self):
        with tempfile.NamedTemporaryFile() as photo:
            Image.new("RGB", (2, 2)).save(photo, format="PNG")
            photo.seek(0)
            with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", return_value=photo):
                (message,) = await self.client.call_msg_decorator("json", {"data": self.card})

            self.assertEqual(message.type, MsgType.Image)
            self.assertIs(message.file, photo)
            self.assertIn("【频道帖子】", message.text)
            self.assertIn("无敌的岁兽金刚！", message.text)
            self.assertIn(self.link, message.text)
            self.assertNotIn(self.cover, message.text)

    async def test_oversized_cover_keeps_both_links(self):
        with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", side_effect=DownloadTooLargeError):
            (message,) = await self.client.call_msg_decorator("json", {"data": self.card})

        self.assertEqual(message.type, MsgType.Text)
        self.assertIn("无敌的岁兽金刚！", message.text)
        self.assertIn(self.cover, message.text)
        self.assertIn(self.link, message.text)
