import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ehforwarderbot import coordinator
from ehforwarderbot.channel import SlaveChannel

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp

GROUP = 1
MEMBER = {"user_id": 10001, "card": "bob in group", "nickname": "bob"}
LEFT = {"user_id": 20002, "nickname": "alice"}


class LeftMemberTest(unittest.IsolatedAsyncioTestCase):
    """Events about someone who is no longer in the group are still forwarded."""

    def setUp(self):
        self.handlers = {}
        bot = MagicMock()
        bot.call_action = AsyncMock(return_value={"good": True, "online": True})
        bot.on_message = lambda func: self.handlers.setdefault("message", func)
        bot.on_notice = lambda name: lambda func: self.handlers.setdefault(name, func)
        config = {"GoCQHttp": {"api_root": "http://127.0.0.1:5700", "access_token": ""}}
        channel = MagicMock(spec=SlaveChannel, channel_id="test.qq", channel_name="QQ", channel_emoji="Q")
        with patch("efb_qq_plugin_go_cqhttp.GoCQHttp.CQHttp", return_value=bot):
            self.client = GoCQHttp("GoCQHttp", config, channel)
        channel.QQClient = self.client
        self.client.get_qq_uid = AsyncMock(return_value=30003)
        self.client.async_download_group_file = AsyncMock()
        for cache in ("friend_dict", "stranger_dict", "group_member_dict"):
            setattr(self.client, cache, {})

    async def deliver(self, event, context):
        async def api(func_name, **_):
            return {
                "get_friend_list": [],
                "get_group_list": [{"group_id": GROUP, "group_name": "group"}],
                "get_group_member_list": [MEMBER],
                "get_stranger_info": LEFT,
            }.get(func_name)

        sent = []
        with (
            patch.object(self.client, "coolq_api_query", api),
            patch.object(coordinator, "master", MagicMock(), create=True),
            patch("efb_qq_plugin_go_cqhttp.GoCQHttp.async_send_messages_to_master", AsyncMock(side_effect=sent.append)),
        ):
            await self.handlers[event](context)
            await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not asyncio.current_task()))
        (message,) = sent
        return message.text

    async def test_mention_of_a_left_member(self):
        text = await self.deliver(
            "message",
            {
                "message": [
                    {"type": "at", "data": {"qq": "20002"}},
                    {"type": "at", "data": {"qq": "10001"}},
                    {"type": "text", "data": {"text": "hello"}},
                ],
                "user_id": 10001,
                "group_id": GROUP,
                "message_id": 7,
                "message_type": "group",
                "sub_type": "normal",
            },
        )
        self.assertEqual(text, "@alice @bob in group hello")

    async def test_file_uploaded_by_a_left_member(self):
        text = await self.deliver(
            "group_upload",
            {
                "user_id": 20002,
                "group_id": GROUP,
                "file": {"id": "/f", "name": "a.txt", "size": 1, "busid": 102},
            },
        )
        self.assertIn("alice(20002) uploaded a file to group(group)", text)
