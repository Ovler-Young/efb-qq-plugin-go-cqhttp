import asyncio
import copy
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiocqhttp import Event
from ehforwarderbot import MsgType, coordinator
from ehforwarderbot.channel import SlaveChannel

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp

ME = 10000
FRIEND = 10001
FRIEND_WITHOUT_REMARK = 10002
USERS = {
    ME: {"user_id": ME, "nickname": "alice", "remark": ""},
    FRIEND: {"user_id": FRIEND, "nickname": "bob", "remark": "Bobby"},
    FRIEND_WITHOUT_REMARK: {"user_id": FRIEND_WITHOUT_REMARK, "nickname": "carol", "remark": ""},
}
URL = "https://example.com/f"
TOO_LARGE = 51 * 1024 * 1024


class PrivateFileTest(unittest.IsolatedAsyncioTestCase):
    """A private file arrives in the chat with the other person, whoever of the two sent it."""

    def setUp(self):
        self.handlers = {}
        bot = MagicMock()
        bot.call_action = AsyncMock(return_value={"good": True, "online": True})
        bot.on_notice = lambda name: lambda func: self.handlers.setdefault(name, func)
        config = {"GoCQHttp": {"api_root": "http://127.0.0.1:5700", "access_token": ""}}
        channel = MagicMock(spec=SlaveChannel, channel_id="test.qq", channel_name="QQ", channel_emoji="Q")
        with patch("efb_qq_plugin_go_cqhttp.GoCQHttp.CQHttp", return_value=bot):
            self.client = GoCQHttp("GoCQHttp", config, channel)
        channel.QQClient = self.client
        for cache in ("friend_dict", "stranger_dict"):
            setattr(self.client, cache, {})
        self.file = tempfile.NamedTemporaryFile()  # noqa: SIM115 - closed by the cleanup below
        self.addCleanup(self.file.close)
        self.file.write(b"hello")
        self.file.seek(0)

    async def deliver(self, sender, download=None, size=5, **target):
        async def api(func_name, user_id=None, **_):
            # Copies, as the plugin fills empty remarks in what it gets.
            users = copy.deepcopy(USERS)
            return {"get_friend_list": list(users.values()), "get_stranger_info": users.get(user_id)}.get(func_name)

        event = {
            "post_type": "notice",
            "notice_type": "offline_file",
            "time": 1765877871,
            "self_id": ME,
            "user_id": sender,
            **target,
            "file": {"name": "a.txt", "size": size, "url": URL},
        }
        sent = []
        plugin = "efb_qq_plugin_go_cqhttp.GoCQHttp"
        with (
            patch.object(self.client, "coolq_api_query", api),
            patch.object(coordinator, "master", MagicMock(), create=True),
            patch(f"{plugin}.download_file_with_limit", AsyncMock(side_effect=[download or self.file])),
            patch(f"{plugin}.async_send_messages_to_master", AsyncMock(side_effect=sent.append)),
        ):
            await self.handlers["offline_file"](Event.from_payload(event))
            await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not asyncio.current_task()))
        return sent

    def check(self, sent, chat, author, notice):
        # Without the remark, the master channel renames the chat for every file.
        alias = USERS[chat]["remark"] or None
        self.assertEqual([(m.chat.uid, m.chat.alias) for m in sent], [(f"private_{chat}", alias)] * 2)
        author_alias = None if author == "__self__" else alias
        self.assertEqual([(m.author.uid, m.author.alias) for m in sent], [(author, author_alias)] * 2)
        self.assertIn(f"\n\n{notice}\nFilename: a.txt\nFile size: ", sent[0].text)

    def check_file(self, message):
        self.assertEqual((message.type, message.filename, message.file.read()), (MsgType.File, "a.txt", b"hello"))

    async def check_link(self, sender, *expected):
        """Files that are not attached, for their size or for a failed download, arrive as a link."""
        for reason, file in (
            ("exceeds size limit (50 MB)", {"size": TOO_LARGE}),
            ("download failed", {"download": OSError("gone")}),
        ):
            with self.subTest(reason):
                sent = await self.deliver(sender, target_id=ME if sender == FRIEND else FRIEND, **file)
                self.check(sent, *expected)
                self.assertEqual((sent[1].type, sent[1].text), (MsgType.Text, f"[File {reason}]\n{URL}"))

    async def test_own_file_from_another_device(self):
        sent = await self.deliver(ME, target_id=FRIEND)
        self.check(sent, FRIEND, "__self__", "You uploaded a file to Bobby(bob)")
        self.check_file(sent[1])

    async def test_link_to_an_own_file(self):
        await self.check_link(ME, FRIEND, "__self__", "You uploaded a file to Bobby(bob)")

    async def test_file_of_a_friend(self):
        sent = await self.deliver(FRIEND, target_id=ME)
        self.check(sent, FRIEND, str(FRIEND), "Bobby(bob) uploaded a file to you")
        self.check_file(sent[1])

    async def test_link_to_a_file_of_a_friend(self):
        await self.check_link(FRIEND, FRIEND, str(FRIEND), "Bobby(bob) uploaded a file to you")

    async def test_own_file_to_a_friend_without_a_remark(self):
        sent = await self.deliver(ME, target_id=FRIEND_WITHOUT_REMARK)
        self.check(sent, FRIEND_WITHOUT_REMARK, "__self__", "You uploaded a file to carol(carol)")

    async def test_file_of_a_friend_without_a_remark(self):
        sent = await self.deliver(FRIEND_WITHOUT_REMARK, target_id=ME)
        self.check(sent, FRIEND_WITHOUT_REMARK, str(FRIEND_WITHOUT_REMARK), "carol(carol) uploaded a file to you")

    async def test_own_file_from_a_client_that_does_not_name_the_recipient(self):
        self.check(await self.deliver(ME), ME, str(ME), "alice(alice) uploaded a file to you")

    async def test_file_to_oneself(self):
        sent = await self.deliver(ME, target_id=ME)
        self.check(sent, ME, "__self__", "You uploaded a file to alice(alice)")
