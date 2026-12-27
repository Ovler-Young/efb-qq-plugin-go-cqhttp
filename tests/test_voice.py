import array
import math
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import pilk
from ehforwarderbot import MsgType

from efb_qq_plugin_go_cqhttp import Utils
from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor

URL = "https://multimedia.nt.qq.com.cn/download?appid=1403&fileid=abc&rkey=KEY"
HANGING_PILK = """
import os, pathlib, time
def decode(*_):
    pathlib.Path(__file__).with_name("pid").write_text(str(os.getpid()))
    time.sleep(60)
"""


def silk_voice(seconds):
    rate = 24000
    tone = array.array("h", (int(8000 * math.sin(i * 0.1)) for i in range(rate * seconds)))
    with tempfile.TemporaryDirectory() as folder:
        pcm, silk = Path(folder, "pcm"), Path(folder, "silk")
        pcm.write_bytes(tone.tobytes())
        pilk.encode(str(pcm), str(silk), pcm_rate=rate, tencent=True)
        return silk.read_bytes()


class VoiceMessageTest(unittest.IsolatedAsyncioTestCase):
    async def receive(self, data, answer=None):
        """The message for a voice whose address gives `answer`, a response or an error."""
        client = httpx.AsyncClient(transport=httpx.MockTransport(Mock(side_effect=[answer])))
        with patch.object(Utils.httpx, "AsyncClient", return_value=client):
            (message,) = await QQMsgProcessor(GoCQHttp.__new__(GoCQHttp)).qq_record_wrapper(data)
        return message

    def assert_no_sound(self, message):
        self.assertEqual(message.type, MsgType.Text)
        self.assertEqual(message.text, "[QQ did not provide the sound of this voice message]")
        self.assertIsNone(message.file)

    async def test_no_sound_is_said_in_a_text(self):
        refusal = httpx.Response(400, text='{"retcode":-5503001,"retmsg":"illegal request","retryflag":1}')
        for data, answer in (
            ({"url": ""}, None),
            ({"url": "http://"}, None),
            ({"file": "abc.amr"}, None),
            ({"url": URL}, httpx.ConnectTimeout("too slow")),
            ({"url": URL}, refusal),
        ):
            with self.subTest(data=data, answer=answer):
                self.assert_no_sound(await self.receive(data, answer))

    async def test_the_log_has_the_reason_but_not_the_address(self):
        line = "Voice download failed: ConnectTimeout('too slow') at multimedia.nt.qq.com.cn, File: abc.amr"
        for url in (URL, "https://multimedia.nt.qq.com.cn&rkey=KEY&spec=0"):
            with self.subTest(url), self.assertLogs("efb_qq_plugin_go_cqhttp.MsgDecorator", "WARNING") as logs:
                await self.receive({"file": "abc.amr", "url": url}, httpx.ConnectTimeout("too slow"))
            self.assertEqual([record.getMessage() for record in logs.records], [line])

    async def test_damaged_silk_does_not_end_this_process(self):
        voice = bytearray(silk_voice(3))
        voice[10:12] = b"ju"  # the length of the first block, now larger than the decoder's buffer
        self.assert_no_sound(await self.receive({"url": URL}, httpx.Response(200, content=bytes(voice))))

    @patch.object(Utils, "_SILK_DECODE_SECONDS", 2)
    async def test_decoder_that_hangs_is_ended_at_the_limit(self):
        voice = httpx.Response(200, content=silk_voice(1))
        with tempfile.TemporaryDirectory() as modules, tempfile.TemporaryDirectory() as temp:
            Path(modules, "pilk.py").write_text(HANGING_PILK)
            with patch.dict(os.environ, PYTHONPATH=modules), patch.object(tempfile, "tempdir", temp):
                self.assert_no_sound(await self.receive({"url": URL}, voice))
            with self.assertRaises(ProcessLookupError):
                os.kill(int(Path(modules, "pid").read_text()), 0)
            self.assertEqual(os.listdir(temp), [])

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    async def test_silk_becomes_opus_of_the_same_length(self):
        seconds = 3
        message = await self.receive({"url": URL}, httpx.Response(200, content=silk_voice(seconds)))

        self.assertEqual((message.type, message.mime), (MsgType.Audio, "audio/ogg"))
        sound = Path(message.path).read_bytes()
        self.assertIn(b"OpusHead", sound)
        # The last Ogg page holds the number of samples up to its end, and Opus always counts 48000 a second.
        end = sound.rindex(b"OggS") + 6
        self.assertAlmostEqual(int.from_bytes(sound[end:][:8], "little") / 48000, seconds, delta=0.1)

    async def test_amr_is_passed_on_as_it_is(self):
        amr = b"#!AMR\n" + (b"\x04" + bytes(12)) * 50
        message = await self.receive({"url": URL}, httpx.Response(200, content=amr))

        self.assertEqual(message.type, MsgType.Audio)
        self.assertEqual(message.file.read(), amr)
