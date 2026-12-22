import copy
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ehforwarderbot import Message, MsgType, coordinator
from ehforwarderbot.channel import SlaveChannel
from ehforwarderbot.chat import GroupChat

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.Utils import CUSTOM_EMOJI_VENDOR_KEY

PART_KEY = "blueset.telegram.message_part"
SENT_KEY = "blueset.telegram.sent_time"
SENT_AT = 1765877871
SELF = 10
UNNAMED = 1094950020  # the account QQ gives for the senders inside a forwarded record
LINE = "- - - - - - - - - - - - - - -"
FAILED = "[Image download failed]"
PICTURE = {"type": "image", "data": {"file": "good.image"}}
BROKEN = {"type": "image", "data": {"file": "broken.image"}}
AT_SELF = {"type": "at", "data": {"qq": str(SELF)}}
FACE = {"type": "face", "data": {"id": "14"}}


def text(content):
    return {"type": "text", "data": {"text": content}}


def node(name, content, user_id=UNNAMED):
    return {"sender": {"nickname": name, "user_id": user_id}, "content": content}


async def image_wrapper(data, _=None):
    if data["file"] == "good.image":
        return [Message(type=MsgType.Image)]
    return [Message(type=MsgType.Text, text=FAILED)]


async def user_info(user_id, **_):
    name = {SELF: "me", UNNAMED: str(UNNAMED)}.get(int(user_id), "alice")
    return {"remark": name, "nickname": name, "is_in_group": True, "in_group_info": {"card": name}}


class MessagePartsTest(unittest.IsolatedAsyncioTestCase):
    """A QQ message with pictures arrives as its pieces, in QQ's order, each saying which piece it is."""

    def setUp(self):
        self.handlers = {}
        bot = MagicMock()
        bot.call_action = AsyncMock(return_value={"good": True, "online": True})
        bot.on_message = lambda func: self.handlers.setdefault("message", func)
        config = {"GoCQHttp": {"api_root": "http://127.0.0.1:5700", "access_token": ""}}
        channel = MagicMock(spec=SlaveChannel, channel_id="test.qq", channel_name="QQ", channel_emoji="Q")
        with patch("efb_qq_plugin_go_cqhttp.GoCQHttp.CQHttp", return_value=bot):
            self.client = GoCQHttp("GoCQHttp", config, channel)
        chat = GroupChat(channel=channel, uid="group_1", name="group")
        self.client.chat_manager = MagicMock()
        self.client.chat_manager.build_efb_chat_as_group = AsyncMock(return_value=chat)
        self.client.chat_manager.build_or_get_efb_member = AsyncMock(return_value=chat.self)
        self.client.get_user_info = user_info
        self.client.get_qq_uid = AsyncMock(return_value=SELF)
        self.client.qq_face_map = lambda: {14: {"custom_emoji_id": "5", "emoji": "🙂"}}

    async def deliver(self, elements, record=()):
        context = {
            "message": copy.deepcopy(elements),
            "message_type": "group",
            "sub_type": "normal",
            "group_id": 1,
            "user_id": 2,
            "message_id": 7,
            "time": SENT_AT,
        }
        sent = []
        plugin = "efb_qq_plugin_go_cqhttp.GoCQHttp"
        with (
            patch.object(self.client, "coolq_api_query", AsyncMock(return_value={"messages": copy.deepcopy(record)})),
            patch.object(self.client.msg_decorator, "qq_image_wrapper", image_wrapper),
            patch.object(coordinator, "master", MagicMock(), create=True),
            patch(f"{plugin}.async_send_messages_to_master", AsyncMock(side_effect=sent.append)),
        ):
            await self.handlers["message"](context)
        return sent

    async def test_text_is_cut_at_the_pictures(self):
        quote = {"type": "reply", "data": {"id": "1", "qq": "3", "text": "hi"}}
        parts = await self.deliver(
            [quote, AT_SELF, text("one"), PICTURE, text("\r\n"), BROKEN, text("two"), FACE, AT_SELF, PICTURE]
        )

        self.assertEqual(
            [(part.uid, part.type, part.text) for part in parts],
            [
                ("1_7", MsgType.Text, f"「alice（alice）：hi」\n{LINE}\n@me one"),
                ("1_7_1", MsgType.Image, ""),
                ("1_7_2", MsgType.Text, FAILED),
                ("1_7_3", MsgType.Text, "two🙂@me "),
                ("1_7_4", MsgType.Image, ""),
            ],
        )
        self.assertEqual(
            [(part.vendor_specific[SENT_KEY], part.vendor_specific[PART_KEY]) for part in parts],
            [(SENT_AT, {"id": 7, "number": number, "total": 5}) for number in range(1, 6)],
        )
        for piece in (parts[0], parts[3]):
            self.assertEqual([piece.text[start:end] for start, end in piece.substitutions], ["@me"])
        ((start, end, emoji),) = parts[3].vendor_specific[CUSTOM_EMOJI_VENDOR_KEY]
        self.assertEqual((parts[3].text[start:end], emoji), ("🙂", "5"))
        self.assertNotIn(CUSTOM_EMOJI_VENDOR_KEY, parts[0].vendor_specific)

    async def test_forwarded_pictures_follow_the_line_of_their_sender(self):
        nested = node("outer", [node("carol", [text("look"), BROKEN]), node("dave", [PICTURE], user_id=5)])
        parts = await self.deliver([{"type": "forward", "data": {"id": "res"}}], [node("bob", [PICTURE]), nested])

        self.assertEqual(
            [part.text or part.type for part in parts],
            [
                f"合并转发消息开始\n{LINE}\nbob：\n",
                MsgType.Image,
                f"\n{LINE}\ncarol：\nlook",
                FAILED,
                f"\n{LINE}\nalice（alice）：\n",
                MsgType.Image,
                f"\n{LINE}\n合并转发消息结束",
            ],
        )

    async def test_a_message_that_stays_whole_only_gets_its_time(self):
        for element in (PICTURE, text(" ")):
            with self.subTest(element=element):
                (whole,) = await self.deliver([element])
                self.assertEqual((whole.uid, whole.vendor_specific), ("1_7", {SENT_KEY: SENT_AT}))


if __name__ == "__main__":
    unittest.main()
