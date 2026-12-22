import asyncio
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiocqhttp import Event
from ehforwarderbot import MsgType, coordinator
from ehforwarderbot.channel import SlaveChannel
from PIL import Image

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp

KEY = "blueset.telegram.source_time"
SENT_AT = 1765877871
GROUP = 1
MEMBER = {"user_id": 10001, "card": "", "nickname": "bob"}
PICTURE_AND_TEXT = {
    "post_type": "message",
    "message_type": "group",
    "sub_type": "normal",
    "message_id": 7,
    "group_id": GROUP,
    "user_id": 10001,
    "message": [
        {"type": "image", "data": {"file": "a.image", "url": "https://gchat.qpic.cn/gchatpic_new/1/1-1-A/0"}},
        {"type": "text", "data": {"text": "hello"}},
    ],
}
FILE_UPLOAD = {
    "post_type": "notice",
    "notice_type": "group_upload",
    "group_id": GROUP,
    "user_id": 10001,
    "file": {"id": "/f", "name": "a.txt", "size": 1, "busid": 102},
}


class SourceTimeTest(unittest.IsolatedAsyncioTestCase):
    """Every message made from an event says when the event was originally sent, if the event does."""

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
        for cache in ("friend_dict", "stranger_dict", "group_member_dict"):
            setattr(self.client, cache, {})
        self.picture = tempfile.NamedTemporaryFile()  # noqa: SIM115 - closed by the cleanup below
        self.addCleanup(self.picture.close)
        Image.new("RGB", (2, 2)).save(self.picture, format="PNG")
        self.picture.flush()

    async def deliver(self, event, download=None, **extra):
        async def api(func_name, **_):
            return {
                "get_friend_list": [],
                "get_group_list": [{"group_id": GROUP, "group_name": "group"}],
                "get_group_member_list": [MEMBER],
                "get_stranger_info": MEMBER,
                "get_group_file_url": {"url": "https://example.com/f"},
            }.get(func_name)

        sent = []
        plugin = "efb_qq_plugin_go_cqhttp"
        with (
            patch.object(self.client, "coolq_api_query", api),
            patch.object(coordinator, "master", MagicMock(), create=True),
            patch(f"{plugin}.MsgDecorator.cq_get_image", return_value=self.picture),
            patch(f"{plugin}.GoCQHttp.download_file_with_limit", AsyncMock(side_effect=[download])),
            patch(f"{plugin}.GoCQHttp.async_send_messages_to_master", AsyncMock(side_effect=sent.append)),
        ):
            context = Event.from_payload({**event, **extra})
            await self.handlers[context.detail_type if context.type == "notice" else "message"](context)
            await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not asyncio.current_task()))
        return sent

    async def check(self, types, event, download=None):
        dated = await self.deliver(event, download, source_time=SENT_AT)
        self.assertEqual([(m.type, m.vendor_specific.get(KEY)) for m in dated], [(t, SENT_AT) for t in types])
        live = await self.deliver(event, download)
        self.assertEqual([(m.type, KEY in m.vendor_specific) for m in live], [(t, False) for t in types])

    async def test_picture_and_text(self):
        await self.check([MsgType.Image, MsgType.Text], PICTURE_AND_TEXT)

    async def test_group_file(self):
        await self.check([MsgType.Text, MsgType.File], FILE_UPLOAD, download=self.picture)

    async def test_group_file_that_cannot_be_downloaded(self):
        await self.check([MsgType.Text, MsgType.Text], FILE_UPLOAD, download=OSError("gone"))
