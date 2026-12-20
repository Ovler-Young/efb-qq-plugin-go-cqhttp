import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ehforwarderbot import Message, MsgType, coordinator
from ehforwarderbot.channel import SlaveChannel

from efb_qq_plugin_go_cqhttp.Exceptions import CoolQAPIFailureException
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.Utils import QQ_STICKER_VENDOR_KEY

NOTE = "[合并转发消息无法获取]"
FOOTER = "合并转发消息结束"


class ForwardRecordFailureTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.handlers = {}
        bot = MagicMock()
        bot.call_action = AsyncMock(return_value={"good": True, "online": True})
        bot.on_message = lambda func: self.handlers.setdefault("message", func)
        config = {"GoCQHttp": {"api_root": "http://127.0.0.1:5700", "access_token": ""}}
        channel = MagicMock(spec=SlaveChannel, channel_id="test.qq", channel_name="QQ", channel_emoji="Q")
        with patch("efb_qq_plugin_go_cqhttp.GoCQHttp.CQHttp", return_value=bot):
            self.client = GoCQHttp("GoCQHttp", config, channel)
        self.chat = MagicMock()
        self.chat.uid = "group_1"
        self.client.chat_manager = MagicMock()
        self.client.chat_manager.build_efb_chat_as_private = AsyncMock(return_value=self.chat)
        self.client.get_user_info = AsyncMock(return_value={"remark": "alice", "nickname": "alice"})
        self.sent = []

    async def deliver(self, elements, forward_result, image=None):
        context = {
            "message": elements,
            "user_id": 10001,
            "message_id": 7,
            "message_type": "private",
            "sub_type": "friend",
        }
        send = AsyncMock(side_effect=self.sent.append)
        outcome = forward_result if isinstance(forward_result, BaseException) else None
        query = AsyncMock(side_effect=outcome) if outcome else AsyncMock(return_value=forward_result)
        image = image or Message(type=MsgType.Image)
        with (
            patch.object(self.client, "coolq_api_query", query),
            patch.object(self.client.msg_decorator, "qq_image_wrapper", AsyncMock(return_value=[image])),
            patch.object(coordinator, "master", MagicMock(), create=True),
            patch("efb_qq_plugin_go_cqhttp.GoCQHttp.async_send_messages_to_master", send),
        ):
            await self.handlers["message"](context)
            await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not asyncio.current_task()))
        return image

    async def test_unfetchable_forward_keeps_rest_of_message(self):
        elements = [
            {"type": "text", "data": {"text": "look: "}},
            {"type": "forward", "data": {"id": "res-1"}},
            {"type": "image", "data": {"file": "a.image"}},
        ]
        for failure in (CoolQAPIFailureException("MSG_NOT_FOUND"), None):
            with self.subTest(failure=failure):
                self.sent.clear()
                image = await self.deliver(elements, failure)

                self.assertIn(image, self.sent)
                (text,) = [m for m in self.sent if m.type == MsgType.Text]
                self.assertEqual(text.text, f"look: {NOTE}")

    async def test_fetched_forward_keeps_header_and_footer(self):
        record = {
            "messages": [
                {"sender": {"nickname": "bob", "user_id": 2}, "message": [{"type": "text", "data": {"text": "hi"}}]}
            ]
        }
        await self.deliver([{"type": "forward", "data": {"id": "res-1"}}], record)

        (text,) = self.sent
        self.assertTrue(text.text.startswith("合并转发消息开始\n"))
        self.assertIn("bob（2）：\nhi", text.text)
        self.assertTrue(text.text.endswith(FOOTER))
        self.assertNotIn(NOTE, text.text)

    async def test_pictures_inside_a_forward_are_not_marked_as_stickers(self):
        record = {
            "messages": [
                {
                    "sender": {"nickname": "bob", "user_id": 2},
                    "message": [{"type": "image", "data": {"file": "a.image", "subType": 1}}],
                }
            ]
        }
        image = Message(type=MsgType.Image, vendor_specific={QQ_STICKER_VENDOR_KEY: True})
        await self.deliver([{"type": "forward", "data": {"id": "res-1"}}], record, image=image)

        self.assertIn(image, self.sent)
        self.assertNotIn(QQ_STICKER_VENDOR_KEY, image.vendor_specific)
