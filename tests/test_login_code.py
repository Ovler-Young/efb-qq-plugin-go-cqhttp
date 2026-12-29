import asyncio
import base64
import json
import tempfile
import time
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiocqhttp.exceptions import NetworkError
from ehforwarderbot import MsgType, coordinator
from ehforwarderbot.channel import MasterChannel, SlaveChannel
from ehforwarderbot.exceptions import EFBMessageError
from PIL import Image

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp

PLUGIN = "efb_qq_plugin_go_cqhttp.GoCQHttp"
ONLINE = {"good": True, "online": True}
CLOSED = NetworkError("connection refused")


class LoginTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.qrcode = Path(folder.name, "qrcode.png")
        self.login, self.answer = Path(folder.name, "login.json"), Path(folder.name, "login_answer.txt")
        self.status = CLOSED
        self.calls = []

    async def api(self, name, **_):
        self.calls.append(name)
        if isinstance(self.status, Exception):
            raise self.status
        return ONLINE if name == "get_status" else []

    def start(self, start_wait=0, **config):
        """Create the client as EFB does, which has no master channel yet at that time."""
        config = {"GoCQHttp": {"api_root": "http://127.0.0.1:5700", "access_token": "", **config}}
        channel = MagicMock(spec=SlaveChannel, channel_id="test.qq", channel_name="QQ", channel_emoji="Q")
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        asyncio.set_event_loop(loop)
        with (
            patch(f"{PLUGIN}.CQHttp", return_value=MagicMock(call_action=self.api)),
            patch(f"{PLUGIN}.START_WAIT", start_wait),
            patch(f"{PLUGIN}.LOGIN_LOOK_INTERVAL", 0.01),
        ):
            self.client = GoCQHttp("GoCQHttp", config, channel)

    def save_code(self, color, *before):
        """Let the login wait for the scan of a code, with one pixel per module like that of the QQ client."""
        image = Image.new("1", (33, 33), 1)
        image.putpixel((2, 2), color)
        image.putpixel((30, 2), 0)
        image.save(picture := BytesIO(), "PNG")
        code = {"id": 7, "text": "Scan", "picture": base64.b64encode(picture.getvalue()).decode(), "answer": False}
        self.login.write_text(json.dumps([*before, code]))
        return image.convert("L").tobytes()

    def run_loop(self, *steps):
        """Run the status loop and do one step in each of its pauses. Return the messages sent and the pauses."""
        sent, pauses, steps = [], [], iter(steps)

        def receive(msg):
            msg.verify()
            picture = msg.file and Image.open(msg.file).copy()
            sent.append((msg.uid, msg.type, msg.edit and msg.edit_media, picture or msg.text))

        async def pause(seconds):
            pauses.append(seconds)
            for step in steps:
                return step()
            raise asyncio.CancelledError

        with (
            patch.object(coordinator, "master", MagicMock(spec=MasterChannel, channel_id="test.master"), create=True),
            patch.object(coordinator, "send_message", receive),
            patch(f"{PLUGIN}.asyncio.sleep", pause),
            self.assertRaises(asyncio.CancelledError),
        ):
            asyncio.run(self.client.check_status_periodically())
        return sent, pauses

    def log_in(self):
        self.login.unlink(missing_ok=True)
        self.status = None

    def five_minutes_later(self):
        self.client._last_seen -= 300


class StartTest(LoginTestCase):
    def test_efb_starts_and_gets_no_chats_while_the_client_is_closed(self):
        self.start()

        self.assertFalse(self.client.is_logged_in)
        self.assertEqual(self.client.get_chats(), [])

    def test_a_client_that_is_still_starting_is_waited_for(self):
        self.api = AsyncMock(side_effect=[CLOSED, CLOSED, ONLINE])
        self.start(start_wait=60)

        self.assertTrue(self.client.is_logged_in)

    def test_a_client_that_needs_a_scan_is_not_waited_for(self):
        self.save_code(0)
        self.start(start_wait=60, qrcode_path=str(self.qrcode))

        self.assertEqual(self.calls, ["get_status"])


class LoginCodeTest(LoginTestCase):
    def test_the_code_is_shown_and_replaced_until_qq_is_back(self):
        self.start(qrcode_path=str(self.qrcode))
        first, second = self.save_code(0), None

        def next_code():
            nonlocal second
            second = self.save_code(1)

        sent, pauses = self.run_loop(lambda: None, next_code, self.log_in)

        (uid, _, is_edit, picture), (edited_uid, _, replaces, new_picture), line = sent
        # The master sends a new message as long as it has none to edit.
        self.assertEqual((is_edit, replaces, edited_uid), (True, True, uid))
        for shown, code in ((picture, first), (new_picture, second)):
            self.assertGreaterEqual(shown.width, 400)
            self.assertEqual(shown.resize((33, 33), Image.NEAREST).convert("L").tobytes(), code)
        self.assertEqual(line[1:], (MsgType.Text, False, "QQ is back online."))
        self.assertEqual(self.calls[-3:], ["get_status", "get_friend_list", "get_group_list"])
        self.assertEqual(pauses, [5] * 4)

    def test_a_login_while_qq_is_online_is_shown_within_seconds(self):
        self.status = None
        self.start(qrcode_path=str(self.qrcode))

        sent, pauses = self.run_loop(
            lambda: None,
            lambda: self.save_code(0),
            lambda: self.save_code(1),
            lambda: self.login.write_text("[]"),  # scanned
            lambda: None,
            self.log_in,
        )

        self.assertEqual([kind for _, kind, _, _ in sent], [MsgType.Image, MsgType.Image, MsgType.Text])
        self.assertEqual(sent[-1][-1], "QQ is back online.")
        self.assertNotIn("get_friend_list", self.calls)  # QQ was not away
        self.assertEqual(pauses, [5] * 7)

    def test_what_qq_wants_besides_the_scan_is_shown_once_and_answered(self):
        self.start(qrcode_path=str(self.qrcode))
        question = {"id": 8, "text": "Type the code sent to 138****00", "picture": None, "answer": True}
        chat = self.client.chat_manager.build_efb_chat_as_system_user(
            {"uid_prefix": "alert", "event_description": "CoolQ Alert"}
        )
        typed = SimpleNamespace(chat=chat, text="123456", uid="tg.1")

        def answer():
            self.assertIs(self.client.send_message(typed), typed)
            self.assertEqual(self.answer.read_text(), "123456")
            self.save_code(1)

        sent, _ = self.run_loop(
            lambda: self.save_code(0, question), lambda: self.save_code(1, question), answer, self.log_in
        )

        self.assertEqual([kind for _, kind, _, _ in sent], [MsgType.Text] + [MsgType.Image] * 2 + [MsgType.Text])
        self.assertEqual((sent[0][2], sent[0][3]), (False, question["text"]))
        self.assertEqual(len({uid for uid, _, _, _ in sent}), 3)
        self.answer.unlink()
        with self.assertRaises(EFBMessageError):
            self.client.send_message(typed)
        self.assertFalse(self.answer.exists())

    def test_a_picture_that_cannot_be_read_does_not_keep_the_code_back(self):
        self.start(qrcode_path=str(self.qrcode))
        captcha = {"id": 8, "text": "Captcha", "picture": base64.b64encode(b"broken").decode(), "answer": True}

        with self.assertLogs(PLUGIN, "ERROR"):
            sent, _ = self.run_loop(lambda: self.save_code(0, captcha), lambda: None)

        self.assertEqual([kind for _, kind, _, _ in sent], [MsgType.Text, MsgType.Image])
        self.assertEqual(sent[0][-1], "Captcha")

    def test_a_normal_start_sends_nothing(self):
        for late in (False, True):
            with self.subTest(late=late):
                self.status = CLOSED if late else None
                self.start(qrcode_path=str(self.qrcode))

                self.calls.clear()
                sent, _ = self.run_loop(*[self.log_in] * late, *[lambda: None] * 60)

                # While QQ is online, its status is asked for every five minutes.
                self.assertEqual((sent, self.calls.count("get_status")), ([], 2 + late))

    def test_no_code_is_looked_for_without_the_setting(self):
        self.start()
        self.save_code(0)

        sent, _ = self.run_loop(lambda: None)

        self.assertEqual(sent, [])

    def test_alerts_are_held_while_a_code_waits(self):
        self.start(qrcode_path=str(self.qrcode))
        self.save_code(0)
        answers = []

        def query():
            self.five_minutes_later()
            coroutine = self.client.coolq_api_query("get_group_list")
            with self.assertRaises(StopIteration) as end:
                coroutine.send(None)
            answers.append(end.exception.value)

        # The code is gone after the scan, and only a login that then does not come is told.
        sent, _ = self.run_loop(
            query, lambda: self.login.write_text("[]"), lambda: None, self.five_minutes_later, lambda: None, self.log_in
        )

        self.assertEqual(answers, [None])
        (_, kind, _, _), (_, _, _, alert), (_, _, _, line) = sent
        self.assertEqual(kind, MsgType.Image)
        self.assertIn("unable to communicate", alert)
        self.assertEqual(line, "QQ is back online.")

    def test_alerts_come_every_hour_and_three_times_at_most(self):
        self.start()
        due = []

        def later(seconds):
            def step():
                self.client._last_seen = time.monotonic() - seconds

            return step

        for seconds in (299, 301, 3899, 3901, 7501, 11101):
            sent, _ = self.run_loop(later(seconds))
            due += [seconds] * len(sent)

        self.assertEqual(due, [301, 3901, 7501])


if __name__ == "__main__":
    unittest.main()
