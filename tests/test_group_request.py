import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ehforwarderbot import coordinator
from ehforwarderbot.channel import SlaveChannel

from efb_qq_plugin_go_cqhttp.Exceptions import CoolQAPIFailureException
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp

GROUP = 1
UNKNOWN_GROUP = 2
FRIEND = 10001
FRIEND_WITHOUT_REMARK = 10002
STRANGER = 10003


class GroupRequestTest(unittest.IsolatedAsyncioTestCase):
    """A request to join a group arrives as one message that says who asks for which group."""

    def setUp(self):
        self.handlers = {}
        bot = MagicMock()
        bot.call_action = AsyncMock(return_value={"good": True, "online": True})
        bot.on_request = lambda name: lambda func: self.handlers.setdefault(name, func)
        config = {"GoCQHttp": {"api_root": "http://127.0.0.1:5700", "access_token": ""}}
        channel = MagicMock(spec=SlaveChannel, channel_id="test.qq", channel_name="QQ", channel_emoji="Q")
        with patch("efb_qq_plugin_go_cqhttp.GoCQHttp.CQHttp", return_value=bot):
            self.client = GoCQHttp("GoCQHttp", config, channel)
        channel.QQClient = self.client
        for cache in ("friend_dict", "stranger_dict", "group_dict"):
            setattr(self.client, cache, {})

    async def check(self, user, group, group_name, text):
        queries = []

        async def api(func_name, **params):
            queries.append(params)
            if func_name == "get_group_info":
                raise CoolQAPIFailureException("no such group")
            return {
                "get_friend_list": [
                    {"user_id": FRIEND, "nickname": "alice", "remark": "Alice from work"},
                    {"user_id": FRIEND_WITHOUT_REMARK, "nickname": "bob", "remark": ""},
                ],
                "get_group_list": [{"group_id": GROUP, "group_name": "group"}],
                "get_stranger_info": {"user_id": STRANGER, "nickname": "carol"},
            }[func_name]

        sent = []
        with (
            patch.object(self.client, "coolq_api_query", api),
            patch.object(coordinator, "master", MagicMock(), create=True),
            patch("efb_qq_plugin_go_cqhttp.GoCQHttp.async_send_messages_to_master", AsyncMock(side_effect=sent.append)),
        ):
            await self.handlers["group"](
                {"group_id": group, "user_id": user, "comment": "please", "flag": "9", "sub_type": "add"}
            )

        (message,) = sent
        self.assertEqual(message.text, f"{text}. \nHere is the comment: please")
        # The master knows a request by these ids.
        self.assertEqual((message.uid, message.chat.uid), (f"group_{group}_notification",) * 2)
        self.assertEqual(message.chat.name, group_name)
        self.assertEqual([command.name for command in message.commands], ["Accept", "Decline"])
        self.assertNotIn("_notification", str(queries))

    async def test_someone_with_a_remark(self):
        await self.check(
            FRIEND, GROUP, "[Request]group", "alice(Alice from work)[10001]  wants to join the group group(1)"
        )

    async def test_someone_without_a_remark(self):
        for user, name in ((FRIEND_WITHOUT_REMARK, "bob[10002]"), (STRANGER, "carol[10003]")):
            with self.subTest(name=name):
                await self.check(user, GROUP, "[Request]group", f"{name}  wants to join the group group(1)")

    async def test_unknown_group(self):
        await self.check(STRANGER, UNKNOWN_GROUP, "[Request]2", "carol[10003]  wants to join the group 2(2)")
