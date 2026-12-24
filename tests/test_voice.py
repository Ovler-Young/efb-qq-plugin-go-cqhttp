import array
import math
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


class VoiceMessageTest(unittest.IsolatedAsyncioTestCase):
    async def receive(self, data, answer=None):
        """The message for a voice whose address gives `answer`, a response or an error."""
        client = httpx.AsyncClient(transport=httpx.MockTransport(Mock(side_effect=[answer])))
        with patch.object(Utils.httpx, "AsyncClient", return_value=client):
            (message,) = await QQMsgProcessor(GoCQHttp.__new__(GoCQHttp)).qq_record_wrapper(data)
        return message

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
                message = await self.receive(data, answer)
                self.assertEqual(message.type, MsgType.Text)
                self.assertEqual(message.text, "[QQ did not provide the sound of this voice message]")
                self.assertIsNone(message.file)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    async def test_silk_becomes_opus_of_the_same_length(self):
        rate, seconds = 24000, 3
        tone = array.array("h", (int(8000 * math.sin(i * 0.1)) for i in range(rate * seconds)))
        with tempfile.TemporaryDirectory() as folder:
            pcm, silk = Path(folder, "pcm"), Path(folder, "silk")
            pcm.write_bytes(tone.tobytes())
            pilk.encode(str(pcm), str(silk), pcm_rate=rate, tencent=True)
            message = await self.receive({"url": URL}, httpx.Response(200, content=silk.read_bytes()))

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
