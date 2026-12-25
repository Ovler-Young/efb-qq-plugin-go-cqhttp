import asyncio
import json
import socket
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from ehforwarderbot import MsgType, coordinator
from ehforwarderbot.__main__ import exit_event
from ehforwarderbot.channel import SlaveChannel
from hypercorn.asyncio import serve
from hypercorn.config import Config

from efb_qq_plugin_go_cqhttp.Exceptions import (
    CoolQAPIFailureException,
    CoolQDisconnectedException,
)
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp

GROUP = 1
MEMBER = {"user_id": 10001, "card": "", "nickname": "bob"}
EVENT = {
    "post_type": "message",
    "message_type": "group",
    "sub_type": "normal",
    "message_id": 7,
    "group_id": GROUP,
    "user_id": 10001,
    "message": [{"type": "text", "data": {"text": "hello"}}],
    "sender": {"user_id": 10001, "nickname": "bob"},
}
MODULE = "efb_qq_plugin_go_cqhttp.GoCQHttp"
NOTICE = "[暂不支持该消息类型，请用手机QQ查看]"


def text(content):
    return {"type": "text", "data": {"text": content}}


def quote(content):
    return {"type": "reply", "data": {"id": "1", "qq": "10001", "text": content}}


class AnswerAfterDeliveryTest(unittest.IsolatedAsyncioTestCase):
    """The QQ client posts an event until it is answered, so the answer has to wait for the delivery."""

    def setUp(self):
        config = {"GoCQHttp": {"api_root": "http://127.0.0.1:5700", "access_token": ""}}
        channel = MagicMock(spec=SlaveChannel, channel_id="test.qq", channel_name="QQ", channel_emoji="Q")
        with patch(f"{MODULE}.CQHttp.call_action", AsyncMock(return_value={"good": True, "online": True})):
            self.client = GoCQHttp("GoCQHttp", config, channel)
        channel.QQClient = self.client
        for cache in ("friend_dict", "stranger_dict", "group_member_dict"):
            setattr(self.client, cache, {})
        self.api = {
            "get_friend_list": [],
            "get_group_list": [{"group_id": GROUP, "group_name": "group"}],
            "get_group_member_list": [MEMBER],
            "get_stranger_info": MEMBER,
        }

    async def asyncSetUp(self):
        self.delivering, self.release, self.delivered = asyncio.Event(), asyncio.Event(), []
        for patcher in (
            patch.object(self.client, "coolq_api_query", self.query),
            patch.object(coordinator, "master", MagicMock(), create=True),
            patch(f"{MODULE}.async_send_messages_to_master", self.deliver),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(exit_event.clear)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            address = f"127.0.0.1:{s.getsockname()[1]}"
        self.url = f"http://{address}/"
        config = Config()
        config.bind = [address]
        server = asyncio.create_task(
            serve(self.client.coolq_bot.server_app, config, shutdown_trigger=asyncio.Event().wait)
        )
        self.addCleanup(server.cancel)
        async with httpx.AsyncClient(trust_env=False) as http:
            while not server.done():
                try:
                    await http.get(self.url)
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.05)

    async def query(self, func_name, **_):
        answer = self.api.get(func_name)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def deliver(self, message):
        self.delivering.set()
        await self.release.wait()
        self.delivered.append(message)

    async def post(self, timeout=5, **changes):
        async with httpx.AsyncClient(trust_env=False, timeout=timeout) as http:
            return (await http.post(self.url, json=EVENT | changes, headers={"X-Self-ID": "1"})).status_code

    async def test_answers_once_the_message_is_delivered(self):
        request = asyncio.create_task(self.post())
        await asyncio.wait_for(self.delivering.wait(), 5)
        await asyncio.sleep(0.3)
        self.assertFalse(request.done())
        self.release.set()
        self.assertEqual(await request, 204)
        self.assertEqual(len(self.delivered), 1)

    async def test_no_answer_when_efb_exits_during_the_delivery(self):
        request = asyncio.create_task(self.post(timeout=1.5))
        await asyncio.wait_for(self.delivering.wait(), 5)
        exit_event.set()
        self.release.set()
        with self.assertRaises(httpx.ReadTimeout):
            await request
        self.assertEqual(len(self.delivered), 1)

    async def test_message_of_a_client_that_disconnects_is_still_delivered(self):
        with self.assertRaises(httpx.ReadTimeout):
            await self.post(timeout=0.5)
        await asyncio.sleep(0.3)
        self.release.set()
        await asyncio.sleep(0.3)
        self.assertEqual(len(self.delivered), 1)

    async def test_a_crash_is_logged_and_answered(self):
        self.api["get_stranger_info"] = CoolQDisconnectedException("gone")
        with self.assertLogs(MODULE, "ERROR") as logs:
            self.assertEqual(await self.post(), 204)
        self.assertIn("CoolQDisconnectedException: gone", logs.output[0])
        self.assertEqual(self.delivered, [])

    async def test_a_message_that_is_only_qqs_unsupported_notice_is_answered_and_held_back(self):
        self.release.set()
        mention = {"type": "at", "data": {"qq": "10001"}}
        seq = {"message_seq": 6969}
        for elements, changes, logged in (
            ([text(NOTICE)], seq, "group_1/6969"),
            ([quote("hi"), text(NOTICE)], seq, "group_1/6969"),
            ([mention, text(" "), text(NOTICE)], seq, "group_1/6969"),
            ([text(NOTICE)], {"message_type": "private", "sub_type": "friend"}, "private_10001/7"),
            # A message fetched later is posted with the time it was sent at.
            ([text(NOTICE)], {**seq, "time": 1765877871, "source_time": 1765877871}, "group_1/6969"),
        ):
            with self.subTest(elements=elements, changes=changes), self.assertLogs(MODULE, "ERROR") as logs:
                self.assertEqual(await self.post(message=elements, **changes), 204)
                self.assertEqual(self.delivered, [])
                self.assertEqual(
                    [record.getMessage() for record in logs.records],
                    [f"Not forwarded, only QQ's unsupported-message notice: {logged}"],
                )

    async def test_the_unsupported_notice_with_anything_else_is_delivered(self):
        self.release.set()
        picture = {"type": "image", "data": {"file": "a.image"}}
        for elements, delivered in (
            ([text(f"look: {NOTICE}")], [f"look: {NOTICE}"]),
            ([text(NOTICE), picture], [NOTICE, "[Image Source missing]"]),
            ([quote(NOTICE), text("what?")], [f"「bob（bob）：{NOTICE}」\n- - - - - - - - - - - - - - -\nwhat?"]),
        ):
            with self.subTest(elements=elements):
                self.delivered.clear()
                self.assertEqual(await self.post(message=elements), 204)
                self.assertEqual([message.text for message in self.delivered], delivered)

    async def test_a_picture_qq_refuses_is_tried_by_its_md5_and_then_delivered_as_a_text_with_the_md5(self):
        self.release.set()
        md5 = "0123456789abcdef0123456789abcdef"
        url = "https://gchat.qpic.cn/download?appid=1407&fileid=2854561972"
        picture = {"type": "image", "data": {"file": f"{md5}.image", "url": url}}
        refused = AsyncMock(side_effect=httpx.HTTPError("refused"))
        with patch("efb_qq_plugin_go_cqhttp.Utils.async_get_file_with_limit", refused):
            self.assertEqual(await self.post(message=[picture]), 204)
        by_md5 = f"https://gchat.qpic.cn/gchatpic_new/0/0-0-{md5.upper()}/0?term=2"
        self.assertEqual([call.args[0] for call in refused.await_args_list], [url, by_md5])
        (message,) = self.delivered
        # The image fallback middleware goes by this text and takes the MD5 from the file name.
        self.assertEqual(message.type, MsgType.Text)
        self.assertIn("[Image download failed", message.text)
        self.assertEqual(message.filename, f"{md5}.image")

    async def test_a_name_qq_does_not_tell_is_taken_from_the_group_or_the_event(self):
        self.release.set()
        failure = CoolQAPIFailureException("no such user")
        for stranger, members in ((failure, [MEMBER]), (None, [MEMBER]), (failure, []), (None, None)):
            with self.subTest(stranger=stranger, members=members):
                self.client.group_member_dict.clear()
                self.api.update(get_stranger_info=stranger, get_group_member_list=members)
                self.delivered.clear()
                self.assertEqual(await self.post(), 204)
                self.assertEqual([(m.text, m.author.display_name) for m in self.delivered], [("hello", "bob")])
                self.assertEqual(self.client.stranger_dict, {})

    async def test_only_private_messages_are_marked_as_read_and_only_if_that_is_set(self):
        self.release.set()
        for enabled, kind, marked in ((True, "group", []), (True, "private", [7]), (False, "private", [])):
            api = AsyncMock(side_effect=self.query)
            self.client.auto_mark_as_read = enabled
            with self.subTest(enabled=enabled, kind=kind), patch.object(self.client, "coolq_api_query", api):
                self.assertEqual(await self.post(message_type=kind), 204)
                calls = [call.kwargs["message_id"] for call in api.call_args_list if call.args == ("mark_msg_as_read",)]
                self.assertEqual(calls, marked)

    async def test_an_album_read_that_hangs_does_not_delay_other_messages(self):
        self.release.set()
        self.api["get_group_list"].append({"group_id": 2, "group_name": "other"})
        reading, answer = asyncio.Event(), asyncio.Event()

        async def query(func_name, **params):
            if func_name == "get_group_album_upload":
                reading.set()
                await answer.wait()
            return await self.query(func_name, **params)

        feed = {
            "title": "album",
            "forwardMessage": "上传4张图片",
            "jumpUrl": f"mqzone://arouse/groupalbum/feeddetail?groupid={GROUP}&albumid=a&batchid=1",
        }
        card = {"app": "com.tencent.feed.lua", "bizsrc": "group_album.upload", "meta": {"feed": feed}}
        only_one_read = patch("efb_qq_plugin_go_cqhttp.MsgDecorator.ALBUM_LIST_PAUSE", 60)
        with patch.object(self.client, "coolq_api_query", query), only_one_read:
            album = asyncio.create_task(self.post(message=[{"type": "json", "data": {"data": json.dumps(card)}}]))
            await asyncio.wait_for(reading.wait(), 5)
            for group in (2, GROUP):
                self.assertEqual(await self.post(timeout=2, group_id=group, message_id=8), 204)
            self.assertEqual(
                [(m.chat.uid, m.text) for m in self.delivered], [("group_2", "hello"), ("group_1", "hello")]
            )
            answer.set()
            self.assertEqual(await album, 204)
        self.assertEqual([m.chat.uid for m in self.delivered], ["group_2", "group_1", "group_1"])
