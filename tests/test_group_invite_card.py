import json
import tempfile
import unittest
from unittest.mock import patch

from ehforwarderbot import MsgType
from PIL import Image

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor


class GroupInviteCardTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = GoCQHttp.__new__(GoCQHttp)
        self.client.msg_decorator = QQMsgProcessor(self.client)
        self.link = "https://qm.qq.com/q/example"

    def card(self, preview):
        share = {
            "appicon": "http://qungz.photo.store.qq.com/qun-qungz/icon/800",
            "appname": "邀你进群",
            "button1URL": self.link,
            "button1title": "点我进入群聊",
            "button2URL": self.link,
            "button2title": "点我进入群聊",
            "jumpURL": self.link,
            "preview": preview,
            "previewType": "video",
            "title": "邀请您加入示例群",
        }
        card = {
            "app": "com.tencent.gamecenter.qqsy",
            "bizsrc": "adelie.agent_list",
            "meta": {"shareData": share},
            "prompt": "点我进入群聊",
            "view": "picView2",
        }
        return {"data": json.dumps(card)}

    async def test_preview_outside_qq_is_a_link(self):
        preview = "https://example.com/invite.gif"
        with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image") as download:
            (message,) = await self.client.call_msg_decorator("json", self.card(preview))

        download.assert_not_called()
        self.assertEqual(message.type, MsgType.Text)
        self.assertEqual(message.text, f"【邀你进群】\n\n邀请您加入示例群\n\n{preview}\n{self.link}")

    async def test_preview_on_qq_is_the_picture(self):
        with tempfile.NamedTemporaryFile() as photo:
            Image.new("RGB", (2, 2)).save(photo, format="PNG")
            photo.seek(0)
            with patch("efb_qq_plugin_go_cqhttp.MsgDecorator.cq_get_image", return_value=photo):
                (message,) = await self.client.call_msg_decorator(
                    "json", self.card("http://qungz.photo.store.qq.com/qun-qungz/preview/800")
                )

            self.assertEqual(message.type, MsgType.Image)
            self.assertIs(message.file, photo)
            self.assertEqual(message.text, f"【邀你进群】\n\n邀请您加入示例群\n\n{self.link}")
