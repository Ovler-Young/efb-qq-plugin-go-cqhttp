import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ehforwarderbot import coordinator
from ehforwarderbot.channel import SlaveChannel

from efb_qq_plugin_go_cqhttp.Exceptions import (
    CoolQAPIFailureException,
    CoolQDisconnectedException,
)
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp

GROUP = 1
API = {
    "get_friend_list": [{"user_id": 10003, "nickname": "carol", "remark": "my friend"}],
    "get_group_list": [{"group_id": GROUP, "group_name": "group"}],
    "get_group_member_list": [
        {"user_id": 10001, "nickname": "alice", "card": "alice in group"},
        {"user_id": 10002, "nickname": "bob", "card": ""},
        {"user_id": 10003, "nickname": "carol", "card": "carol in group"},
    ],
}
NAMES = {"10001": "alice in group (alice)", "10002": "bob", "10003": "carol in group (my friend)"}


class MemberNamesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        bot = MagicMock()
        bot.call_action = AsyncMock(return_value={"good": True, "online": True})
        bot.on_message = lambda func: setattr(self, "handle_message", func)
        config = {"GoCQHttp": {"api_root": "http://127.0.0.1:5700", "access_token": ""}}
        channel = MagicMock(spec=SlaveChannel, channel_id="test.qq", channel_name="QQ", channel_emoji="Q")
        with patch("efb_qq_plugin_go_cqhttp.GoCQHttp.CQHttp", return_value=bot):
            self.client = channel.QQClient = GoCQHttp("GoCQHttp", config, channel)
        for cache in ("friend_dict", "stranger_dict", "group_member_dict"):
            setattr(self.client, cache, {})

    async def test_member_list_and_message_show_the_same_name(self):
        async def api(func_name, user_id=None, **_):
            if func_name == "get_stranger_info":
                return next(member for member in API["get_group_member_list"] if member["user_id"] == user_id)
            return API.get(func_name)

        sent = []
        with (
            patch.object(self.client, "coolq_api_query", api),
            patch.object(coordinator, "master", MagicMock(), create=True),
            patch("efb_qq_plugin_go_cqhttp.GoCQHttp.async_send_messages_to_master", AsyncMock(side_effect=sent.append)),
        ):
            group = {"message_type": "group", "group_id": GROUP}
            chat = await self.client.chat_manager.build_efb_chat_as_group(group, update_member=True)
            for uid in NAMES:
                text = [{"type": "text", "data": {"text": "hello"}}]
                await self.handle_message(
                    {**group, "sub_type": "normal", "message_id": 7, "user_id": int(uid), "message": text}
                )

        self.assertEqual({uid: chat.get_member(uid).long_name for uid in NAMES}, NAMES)
        self.assertEqual({message.author.uid: message.author.long_name for message in sent}, NAMES)

    async def test_member_list_shows_nicknames_when_the_friend_list_cannot_be_loaded(self):
        group = {"message_type": "group", "group_id": GROUP}
        api = AsyncMock(side_effect=lambda func_name, **_: API[func_name])
        for error in (CoolQAPIFailureException, CoolQDisconnectedException):
            with (
                self.subTest(error=error.__name__),
                patch.object(self.client, "coolq_api_query", api),
                patch.object(self.client, "update_friend_list", AsyncMock(side_effect=error)),
            ):
                chat = await self.client.chat_manager.build_efb_chat_as_group(group, update_member=True)
                names = {uid: chat.get_member(uid).long_name for uid in NAMES}
                self.assertEqual(names, {**NAMES, "10003": "carol in group (carol)"})
