import asyncio
import threading
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiocqhttp import Event
from ehforwarderbot import Message, MsgType, coordinator
from ehforwarderbot.channel import SlaveChannel
from ehforwarderbot.chat import GroupChat, PrivateChat

from efb_qq_plugin_go_cqhttp.Exceptions import CoolQAPIFailureException
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp

ME, MEMBER = 10000, 10003
SENT_ID = 7


class OwnMessagesTest(unittest.IsolatedAsyncioTestCase):
    """The QQ client reports every own message, but one that was sent from the master channel is there already."""

    chat_type, kind, to, chat, other_chat = PrivateChat, "private", "target_id", 10001, 10002

    def setUp(self):
        self.handlers = {}
        bot = MagicMock()
        bot.call_action = AsyncMock(return_value={"good": True, "online": True})
        bot.on_message = lambda func: self.handlers.setdefault("message", func)
        bot.on = lambda name: lambda func: self.handlers.setdefault(name, func)
        config = {"GoCQHttp": {"api_root": "http://127.0.0.1:5700", "access_token": "", "handle_own_messages": True}}
        self.channel = MagicMock(spec=SlaveChannel, channel_id="test.qq", channel_name="QQ", channel_emoji="Q")
        with patch("efb_qq_plugin_go_cqhttp.GoCQHttp.CQHttp", return_value=bot):
            self.client = GoCQHttp("GoCQHttp", config, self.channel)
        self.channel.QQClient = self.client
        for cache in ("friend_dict", "stranger_dict", "group_member_dict"):
            setattr(self.client, cache, {})
        self.called, self.answer, self.send_error = threading.Event(), threading.Event(), None
        self.answer.set()
        self.posted = []
        for patcher in (
            patch.object(self.client, "coolq_api_query", self.api),
            patch.object(coordinator, "master", MagicMock(), create=True),
            patch("efb_qq_plugin_go_cqhttp.GoCQHttp.async_send_messages_to_master", self.post),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def api(self, func_name, user_id=None, **_):
        if func_name == "send_msg":
            self.called.set()
            self.answer.wait(5)  # Blocks the thread of the master channel only.
            if self.send_error:
                raise self.send_error
            return {"message_id": SENT_ID}
        return {
            "get_friend_list": [],
            "get_group_list": [{"group_id": 1, "group_name": "group"}, {"group_id": 2, "group_name": "other group"}],
            "get_group_member_list": [{"user_id": MEMBER, "nickname": "carol", "card": ""}],
            "get_stranger_info": {"user_id": user_id, "nickname": "bob"},
        }.get(func_name)

    async def post(self, message):
        self.posted.append(message.uid)

    async def send(self):
        chat = self.chat_type(channel=self.channel, uid=f"{self.kind}_{self.chat}")
        message = Message(type=MsgType.Text, chat=chat, text="hello")
        return (await asyncio.to_thread(self.client.send_message, message)).uid

    async def report(self, message_id=SENT_ID, chat=None, post_type="message_sent", user_id=ME):
        event = {
            "post_type": post_type,
            "message_type": self.kind,
            "sub_type": "normal",
            "self_id": ME,
            "user_id": user_id,
            self.to: chat or self.chat,
            "message_id": message_id,
            "message": [{"type": "text", "data": {"text": "hello"}}],
            "sender": {"user_id": user_id, "nickname": "alice"},
        }
        await self.handlers[post_type](Event.from_payload(event))

    async def start_the_send(self):
        self.answer.clear()
        sending = asyncio.create_task(self.send())
        await asyncio.to_thread(self.called.wait, 5)
        return sending

    async def report_during_the_send(self, *message_ids):
        sending = await self.start_the_send()
        reports = [asyncio.create_task(self.report(message_id)) for message_id in message_ids]
        await asyncio.sleep(0.1)
        self.assertFalse(sending.done())
        self.answer.set()
        await asyncio.gather(*reports)
        return sending

    async def test_reported_after_the_send_returns(self):
        self.assertEqual(await self.send(), f"{self.chat}_{SENT_ID}")
        await self.report()
        self.assertEqual(self.posted, [])

    async def test_reported_before_the_send_returns(self):
        await (await self.report_during_the_send(SENT_ID))
        self.assertEqual(self.posted, [])

    async def test_same_text_from_another_device(self):
        await (await self.report_during_the_send(8, SENT_ID))
        await self.report(9)
        self.assertEqual(self.posted, [f"{self.chat}_8", f"{self.chat}_9"])

    async def test_same_id_from_another_device(self):
        """Other devices number the messages of each friend themselves, so an ID can come again."""
        await (await self.report_during_the_send(SENT_ID, SENT_ID))
        self.assertEqual(self.posted, [f"{self.chat}_{SENT_ID}"])
        await self.send()
        await self.report(chat=self.other_chat)
        await self.report()
        self.assertEqual(self.posted[1:], [f"{self.other_chat}_{SENT_ID}"])

    async def test_reported_although_the_send_failed(self):
        self.send_error = CoolQAPIFailureException("timeout")
        sending = await self.report_during_the_send(SENT_ID)
        with self.assertRaises(CoolQAPIFailureException):
            await sending
        self.assertEqual(self.posted, [f"{self.chat}_{SENT_ID}"])


class OwnGroupMessagesTest(OwnMessagesTest):
    chat_type, kind, to, chat, other_chat = GroupChat, "group", "group_id", 1, 2

    async def test_message_of_another_member_during_a_send(self):
        sending = await self.start_the_send()
        await asyncio.wait_for(self.report(8, post_type="message", user_id=MEMBER), 2)  # The send runs for up to 5 s.
        self.assertEqual(self.posted, [f"{self.chat}_8"])
        self.answer.set()
        await sending
