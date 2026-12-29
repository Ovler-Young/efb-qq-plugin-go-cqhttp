import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ehforwarderbot import MsgType, coordinator
from ehforwarderbot.channel import SlaveChannel

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp

IMAGE_CODE = (
    "[CQ:image,file=0123456789ABCDEF.image,"
    "url=https://multimedia.nt.qq.com.cn/download?appid=1407&fileid=abc&rkey=SECRET123&spec=0,sub_type=0]"
)


class QuotedImageTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.handlers = {}
        bot = MagicMock()
        bot.call_action = AsyncMock(return_value={"good": True, "online": True})
        bot.on_message = lambda func: self.handlers.setdefault("message", func)
        config = {"GoCQHttp": {"api_root": "http://127.0.0.1:5700", "access_token": ""}}
        channel = MagicMock(spec=SlaveChannel, channel_id="test.qq", channel_name="QQ", channel_emoji="Q")
        with patch("efb_qq_plugin_go_cqhttp.GoCQHttp.CQHttp", return_value=bot):
            self.client = GoCQHttp("GoCQHttp", config, channel)
        chat = MagicMock()
        chat.uid = "group_1"
        self.client.chat_manager = MagicMock()
        self.client.chat_manager.build_efb_chat_as_private = AsyncMock(return_value=chat)
        self.client.get_user_info = AsyncMock(return_value={"remark": "alice", "nickname": "alice"})
        self.sent = []

    async def deliver(self, reply_data, get_msg_result=None):
        context = {
            "message": [{"type": "reply", "data": reply_data}, {"type": "text", "data": {"text": "seen"}}],
            "user_id": 10001,
            "message_id": 7,
            "message_type": "private",
            "sub_type": "friend",
        }
        send = AsyncMock(side_effect=self.sent.append)
        with (
            patch.object(self.client, "coolq_api_query", AsyncMock(return_value=get_msg_result)),
            patch.object(coordinator, "master", MagicMock(), create=True),
            patch("efb_qq_plugin_go_cqhttp.GoCQHttp.async_send_messages_to_master", send),
        ):
            await self.handlers["message"](context)
            await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not asyncio.current_task()))
        (text,) = [m for m in self.sent if m.type == MsgType.Text]
        return text.text

    def assert_quote_has_placeholder(self, text):
        self.assertIn("「alice（alice）：look [Image] here」", text)
        self.assertNotIn("rkey", text)
        self.assertNotIn("[CQ:image", text)

    async def test_quote_with_inline_text(self):
        text = await self.deliver({"qq": 20002, "text": f"look {IMAGE_CODE} here"})
        self.assert_quote_has_placeholder(text)

    async def test_quoted_picture_is_named_and_counted(self):
        original = {
            "sender": {"user_id": 20002},
            "message": [{"type": "reply", "data": {"id": "1"}}, {"type": "image", "data": {"file": "a.image"}}],
        }
        text = await self.deliver({"id": "99"}, original)
        head = "「alice（alice）：[Image]」\n- - - - - - - - - - - - - - -\n"
        self.assertEqual(text, head + "seen")
        self.assertEqual(self.sent[0].vendor_specific["blueset.telegram.quoted_head"], len(head))

    async def test_quote_fetched_by_message_id(self):
        original = {"sender": {"user_id": 20002}, "raw_message": f"look {IMAGE_CODE} here"}
        text = await self.deliver({"id": "99"}, original)
        self.assert_quote_has_placeholder(text)
