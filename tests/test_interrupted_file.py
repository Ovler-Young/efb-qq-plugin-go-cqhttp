import asyncio
import random
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from aiocqhttp import Event
from ehforwarderbot import MsgType, coordinator
from ehforwarderbot.__main__ import exit_event
from ehforwarderbot.channel import SlaveChannel

from efb_qq_plugin_go_cqhttp.Exceptions import CoolQAPIFailureException
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp

MODULE = "efb_qq_plugin_go_cqhttp.GoCQHttp"
MEMBER = {"user_id": 10001, "card": "", "nickname": "bob", "remark": ""}
PIECE = 65536  # The plugin writes a file in pieces of this size.
FILE = random.Random(1).randbytes(4 * PIECE + 1000)
OTHER_FILE = random.Random(2).randbytes(3 * PIECE)


class InterruptedFileTest(unittest.IsolatedAsyncioTestCase):
    """A file that QQ announces is fetched on from where the download was cut."""

    def setUp(self):
        self.handlers = {}
        bot = MagicMock()
        bot.call_action = AsyncMock(return_value={"good": True, "online": True})
        bot.on_notice = lambda name: lambda func: self.handlers.setdefault(name, func)
        config = {"GoCQHttp": {"api_root": "http://127.0.0.1:5700", "access_token": ""}}
        channel = MagicMock(spec=SlaveChannel, channel_id="test.qq", channel_name="QQ", channel_emoji="Q")
        with patch(f"{MODULE}.CQHttp", return_value=bot):
            self.client = channel.QQClient = GoCQHttp("GoCQHttp", config, channel)
        for cache in ("friend_dict", "stranger_dict", "group_member_dict"):
            setattr(self.client, cache, {})
        self.client.coolq_api_query = self.query

    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        self.addCleanup(server.close)
        self.host = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        for patcher in (
            patch(f"{MODULE}.get_data_path", return_value=self.folder),
            patch.object(coordinator, "master", MagicMock(), create=True),
            patch.object(coordinator, "send_message", self.receive),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(exit_event.clear)
        self.reset()

    def reset(self, *answers):
        """Forget what happened. The file server gives `answers` first, and after them the whole of `FILE`."""
        self.answers, self.asked, self.arrived = list(answers), [], {}
        self.new_link = {"url": f"{self.host}/ftn_handler/new"}
        self.client._file_tasks.clear()

    async def query(self, func_name, **_):
        if func_name == "get_group_file_url" and self.new_link is None:
            raise CoolQAPIFailureException("FILE_SYSTEM_API_ERROR")
        return {
            "get_friend_list": [],
            "get_group_list": [{"group_id": 1, "group_name": "group"}],
            "get_group_member_list": [MEMBER],
            "get_stranger_info": MEMBER,
            "get_group_file_url": self.new_link,
        }[func_name]

    def receive(self, message):
        """The master delivers a uid once, and drops what comes while EFB exits."""
        if not exit_event.is_set():
            content = message.file.read() if message.type == MsgType.File else message.text
            self.arrived.setdefault(message.uid, content)

    async def serve(self, reader, writer):
        request = (await reader.readuntil(b"\r\n\r\n")).decode()
        wanted = re.search(r"\r\nRange: bytes=(\d+)-", request)
        start = int(wanted[1]) if wanted else 0
        self.asked.append((re.search(r"/ftn_handler/(\w+)", request)[1], start))
        answer = self.answers.pop(0) if self.answers else {}
        content, status, about = answer.get("content", FILE), answer.get("status", "206 Partial Content"), ""
        if start and status.startswith("206"):
            about = f"Content-Range: bytes {start}-{len(content) - 1}/{len(content)}\r\n"
        elif status.startswith("206"):
            status = "200 OK"
        body = content[start:] if about else content
        writer.write(f"HTTP/1.1 {status}\r\n{about}Content-Length: {len(body)}\r\n\r\n".encode())
        writer.write(body[: answer.get("cut")])
        await writer.drain()
        if answer.get("hang"):
            await reader.read()
        writer.close()

    async def post(self, kind="group_upload"):
        file = {"name": "a.bin", "size": len(FILE), "url": f"{self.host}/ftn_handler/old"}
        about = {"group_id": 1} if kind == "group_upload" else {"target_id": 10000}
        notice = {"post_type": "notice", "notice_type": kind, "time": 1, "self_id": 10000, "user_id": 10001, **about}
        await self.handlers[kind](Event.from_payload({**notice, "file": {**file, "id": "/f", "busid": 102}}))

    async def post_and_stop_efb(self, done, kind="group_upload"):
        """Post the notice and stop EFB as soon as `done` tells so. The next run knows nothing of this one."""

        async def wait():
            while not done():
                await asyncio.sleep(0.01)

        request = asyncio.create_task(self.post(kind))
        await asyncio.wait_for(wait(), 5)
        tasks = [request, *self.client._file_tasks.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.client._file_tasks.clear()

    def fetched(self):
        return sum(path.stat().st_size for path in self.folder.iterdir())

    def check(self, starts, content=FILE):
        self.assertEqual([start for _, start in self.asked], starts)
        self.assertEqual(len(self.arrived), 2)
        self.assertTrue(list(self.arrived.values())[1] == content, "The file is not the one of the server")
        self.assertEqual(list(self.folder.iterdir()), [])

    async def test_a_file_cut_three_times_arrives_whole_and_once(self):
        for kind in ("group_upload", "offline_file"):
            with self.subTest(kind, cut_by="a stop of EFB"):
                self.reset(*[{"cut": PIECE, "hang": True}] * 3)
                for number in (1, 2, 3):
                    await self.post_and_stop_efb(lambda size=number * PIECE: self.fetched() == size, kind)
                await self.post(kind)
                self.check([0, PIECE, 2 * PIECE, 3 * PIECE])
            with self.subTest(kind, cut_by="the server"):
                self.reset(*[{"cut": PIECE}] * 3)
                await self.post(kind)
                self.check([0, PIECE, 2 * PIECE, 3 * PIECE])

    async def test_a_file_is_fetched_from_its_start_if_the_server_does_not_go_on(self):
        for name, answers, starts, content in (
            ("ignores the range", [{"status": "200 OK"}], [0, PIECE], FILE),
            ("refuses the range", [{"status": "416 Range Not Satisfiable"}], [0, PIECE, 0], FILE),
            ("has another file", [{"content": OTHER_FILE}] * 2, [0, PIECE, 0], OTHER_FILE),
        ):
            with self.subTest(name):
                self.reset({"cut": PIECE, "hang": True}, *answers)
                await self.post_and_stop_efb(lambda: self.fetched() == PIECE)
                await self.post()
                self.check(starts, content)

    async def test_a_server_that_always_starts_over_and_cuts_is_given_up(self):
        self.reset(*[{"status": "200 OK", "cut": PIECE}] * 9)
        with self.assertLogs("efb_qq_plugin_go_cqhttp", "ERROR") as logs:
            await self.post()
        self.check([0, PIECE, PIECE], f"[File download failed]\n{self.host}/ftn_handler/new")
        (line,) = logs.output
        self.assertRegex(line, r"File download failed: RemoteProtocolError\(.*\) at 127\.0\.0\.1, Notice: ")
        self.assertIn(line.split("Notice: ")[1], list(self.arrived)[1])
        self.assertNotIn("ftn_handler", line)

    async def test_a_file_that_efb_could_not_hand_over_is_not_fetched_again(self):
        self.reset()
        exit_event.set()
        await self.post_and_stop_efb(lambda: any(task.done() for task in self.client._file_tasks.values()))
        self.assertEqual((self.arrived, self.fetched()), ({}, len(FILE)))
        exit_event.clear()
        await self.post()
        self.check([0])

    async def test_the_link_in_the_notice_is_used_if_qq_gives_no_new_one(self):
        for name, answers, content in (
            ("works", [], FILE),
            ("is dead", [{"status": "404 Not Found"}], "[File download failed]\n{}/ftn_handler/old"),
        ):
            with self.subTest(name):
                self.reset({"cut": PIECE, "hang": True}, *answers)
                await self.post_and_stop_efb(lambda: self.fetched() == PIECE)
                self.new_link = None
                await self.post()
                self.assertEqual(self.asked[1:], [("old", PIECE)])
                self.check([0, PIECE], content if content is FILE else content.format(self.host))
