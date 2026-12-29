import copy
import os
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ehforwarderbot import Message, MsgType, coordinator
from ehforwarderbot.channel import SlaveChannel
from ehforwarderbot.chat import GroupChat

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.MsgDecorator import MASTER_HEADER_LENGTH
from efb_qq_plugin_go_cqhttp.Utils import CUSTOM_EMOJI_VENDOR_KEY

PART_KEY = "blueset.telegram.message_part"
REPLY_KEY = "blueset.telegram.reply_to"
QUOTE_KEY = "blueset.telegram.quote"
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
FORWARD = {"type": "forward", "data": {"id": "res"}}
MIDNIGHT = 1766505600  # 2025-12-24 00:00:00 in Beijing, still the 23rd in UTC


def text(content):
    return {"type": "text", "data": {"text": content}}


def node(name, content, user_id=UNNAMED, key="content", **times):
    return {"sender": {"nickname": name, "user_id": user_id}, key: content, **times}


def shown(parts):
    return [part.text or part.type for part in parts]


async def image_wrapper(data, _=None):
    if data["file"] == "good.image":
        return [Message(type=MsgType.Image)]
    return [Message(type=MsgType.Text, text=FAILED)]


async def captioned_card(data, _=None):
    return [Message(type=MsgType.Image, text="card")]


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

    async def deliver(self, elements, record=(), **original):
        context = {
            "message": copy.deepcopy(elements),
            "message_type": "group",
            "sub_type": "normal",
            "group_id": 1,
            "user_id": 2,
            "message_id": 7,
            "time": SENT_AT,
        }
        answer = {"messages": copy.deepcopy(record), **original}
        sent = []
        plugin = "efb_qq_plugin_go_cqhttp.GoCQHttp"
        with (
            patch.object(self.client, "coolq_api_query", AsyncMock(return_value=answer)),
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
                ("1_7", MsgType.Text, "@me one"),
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

    async def test_every_part_of_a_reply_names_the_answered_message_and_the_first_has_the_quote(self):
        # Without "qq" and "text", the client is asked for the answered message.
        for data in ({"id": "-5"}, {"id": "-5", "qq": "3", "text": "hi"}):
            with self.subTest(data=data):
                parts = await self.deliver(
                    [{"type": "reply", "data": data}, text("yes"), PICTURE], sender={"user_id": 3}, raw_message="hi"
                )
                self.assertEqual(shown(parts), ["yes", MsgType.Image])
                self.assertEqual(
                    [part.vendor_specific.get(QUOTE_KEY) for part in parts], [f"「alice（alice）：hi」\n{LINE}\n", None]
                )
                self.assertEqual(
                    [(part.vendor_specific[REPLY_KEY], part.target) for part in parts], [("1_-5", None)] * 2
                )

    async def test_a_reply_that_says_nothing_shows_the_quote(self):
        (part,) = await self.deliver([{"type": "reply", "data": {"id": "1", "qq": "3", "text": "hi"}}])

        self.assertEqual(part.text, f"「alice（alice）：hi」\n{LINE}\n")
        self.assertNotIn(QUOTE_KEY, part.vendor_specific)

    async def test_a_mention_of_everyone_in_a_reply_mentions_the_user(self):
        quote = {"type": "reply", "data": {"id": "1", "qq": "3", "text": "hi"}}
        (part,) = await self.deliver([quote, {"type": "at", "data": {"qq": "all"}}])

        self.assertEqual([part.text[start:end] for start, end in part.substitutions], ["@all"])

    async def test_a_reply_inside_a_forward_does_not_make_the_forward_a_reply(self):
        inner = {"type": "reply", "data": {"id": "-5", "qq": "3", "text": "hi"}}
        (forward,) = await self.deliver([FORWARD], [node("bob", [inner, text("yes")])])
        self.assertIn(f"「alice（alice）：hi」\n{LINE}\nyes", forward.text)
        self.assertNotIn(REPLY_KEY, forward.vendor_specific)

    async def test_forwarded_pictures_follow_the_line_of_their_sender(self):
        nested = node("outer", [node("carol", [text("look"), BROKEN]), node("dave", [PICTURE], user_id=5)])
        parts = await self.deliver([FORWARD], [node("bob", [PICTURE]), nested])

        self.assertEqual(
            shown(parts),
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

    async def test_what_a_forward_cannot_show_leaves_no_empty_place(self):
        empty_forward = {"type": "forward", "data": {"id": "inner", "content": []}}
        unread_forward = {"type": "forward", "data": {"id": "inner"}}
        record = [
            node("bob", []),
            node("carol", [empty_forward]),
            node("dave", [text("see "), unread_forward]),
            node("outer", [node("eve", [], time=MIDNIGHT)]),
            node("frank", [{"type": "dice", "data": {"value": 1}}]),
            node("grace", [PICTURE]),
        ]
        parts = await self.deliver([FORWARD], record)

        self.assertEqual(
            shown(parts),
            [
                (
                    f"合并转发消息开始\n{LINE}\nbob：\n[消息无法读取]\n{LINE}\ncarol：\n[嵌套转发无法读取]\n{LINE}\n"
                    f"dave：\nsee [嵌套转发无法读取]\n{LINE}\neve [2025-12-24 00:00:00]：\n[消息无法读取]\n{LINE}\n"
                    "frank：\n"
                ),
                "[骰子] 1",
                f"\n{LINE}\ngrace：\n",
                MsgType.Image,
                f"\n{LINE}\n合并转发消息结束",
            ],
        )

    async def test_dice_and_rock_paper_scissors_show_their_result(self):
        for kind, value, result in (
            ("dice", "4", "[骰子] 4"),
            ("rps", "0", "[猜拳] 石头"),
            ("rps", "1", "[猜拳] 剪刀"),
            ("rps", "2", "[猜拳] 布"),
            ("rps", "7", "[猜拳] 7"),  # not a value QQ is known to use, but the message still has to arrive
        ):
            with self.subTest(kind=kind, value=value):
                (message,) = await self.deliver([{"type": kind, "data": {"value": value}}])
                self.assertEqual((message.type, message.text), (MsgType.Text, result))

    async def test_inner_messages_show_when_they_were_sent(self):
        inner = node("eve", [text("deep"), FACE], time=MIDNIGHT + 3)
        nested = node("outer", [node("dave", [text("in")], time=MIDNIGHT + 2), node("outer", [inner], time=1)], time=1)
        record = [
            node("bob", [text("hi"), FACE, AT_SELF], time=MIDNIGHT - 1),
            node("carol", [PICTURE, PICTURE, FACE], user_id=5, time=MIDNIGHT),
            node("carl", [{"type": "file", "data": {"name": "a.txt"}}], user_id=6, key="message", time=MIDNIGHT + 1),
            nested,
            node("frank", [text("no time")]),
            node("grace", [text("zero")], time=0),
        ]
        self.addCleanup(time.tzset)
        for zone in ("UTC", "America/New_York"):
            with self.subTest(zone=zone), patch.dict(os.environ, TZ=zone):
                time.tzset()
                parts = await self.deliver([FORWARD], record)

                self.assertEqual(
                    shown(parts),
                    [
                        (
                            f"合并转发消息开始\n{LINE}\nbob [2025-12-23 23:59:59]：\nhi🙂@me \n{LINE}\n"
                            "alice（alice） [2025-12-24 00:00:00]：\n"
                        ),
                        MsgType.Image,
                        MsgType.Image,
                        (
                            f"🙂\n{LINE}\ncarl（6） [2025-12-24 00:00:01]：\n[文件] a.txt\n{LINE}\n"
                            f"dave [2025-12-24 00:00:02]：\nin\n{LINE}\neve [2025-12-24 00:00:03]：\ndeep🙂\n{LINE}\n"
                            f"frank：\nno time\n{LINE}\ngrace：\nzero\n{LINE}\n合并转发消息结束"
                        ),
                    ],
                )
                for part in (parts[0], parts[3]):
                    self.assertFalse(part.substitutions)  # an @ inside the record notifies nobody
                    emoji = part.vendor_specific[CUSTOM_EMOJI_VENDOR_KEY]
                    self.assertEqual({part.text[start:end] for start, end, _ in emoji}, {"🙂"})

    async def test_times_that_would_make_a_forward_too_long_are_left_out(self):
        def record(filler, **times):
            return [node("bob", [text(filler), *pictures], **times), node("carol", [text("&🙂")], **times)]

        times = len(" [2025-12-24 00:00:00]") * 2
        for pictures, limit in (([], 4096), ([PICTURE], 32768), ([PICTURE, PICTURE], 32768)):
            empty = "\n".join(part.text for part in await self.deliver([FORWARD], record("")))
            # "&" is escaped as "&amp;" and the emoji counts twice.
            room = limit - 1 - MASTER_HEADER_LENGTH - times - len(empty) - 5
            for filler, timed in (("x" * room, True), ("x" * (room + 1), False)):
                with self.subTest(limit=limit, timed=timed):
                    without = shown(await self.deliver([FORWARD], record(filler)))
                    parts = shown(await self.deliver([FORWARD], record(filler, time=MIDNIGHT)))
                    self.assertEqual("2025-12-24" in parts[0], timed)
                    self.assertEqual(
                        [str(part).replace(" [2025-12-24 00:00:00]", "") for part in parts], [*map(str, without)]
                    )

    async def test_only_the_pictures_of_a_forward_are_marked_as_rich(self):
        dice = {"type": "dice", "data": {"value": 1}}
        for length in (1, 2000):
            with self.subTest(length=length):
                content = [text("x" * length), PICTURE, dice]
                parts = await self.deliver([FORWARD], [node("bob", content, time=MIDNIGHT)])
                self.assertIn("bob [2025-12-24 00:00:00]", parts[0].text)
                self.assertEqual(
                    [part.vendor_specific[PART_KEY] for part in parts],
                    [
                        {"id": 7, "number": 1, "total": 4},
                        {"rich": True, "id": 7, "number": 2, "total": 4},
                        {"id": 7, "number": 3, "total": 4},
                        {"id": 7, "number": 4, "total": 4},
                    ],
                )

    async def test_text_apart_from_the_picture_has_the_room_of_a_text(self):
        card = {"type": "share", "data": {"url": "https://example.com"}}
        for between, timed in (([], True), ([card], False)):
            with self.subTest(between=between):
                content = [PICTURE, *between, text("x" * 4000)]
                parts = await self.deliver([FORWARD], [node("bob", content, time=MIDNIGHT)])
                self.assertEqual("2025-12-24" in parts[0].text, timed)

    async def test_a_picture_with_its_own_text_does_not_count_for_the_others(self):
        card = {"type": "json", "data": {}}
        cases = (([card], 1000, True), ([PICTURE, card], 4000, True), ([card, card], 4000, False))
        with patch.object(self.client.msg_decorator, "qq_json_wrapper", captioned_card):
            for pictures, length, timed in cases:
                with self.subTest(pictures=pictures):
                    content = [text("x" * length), *pictures]
                    parts = await self.deliver([FORWARD], [node("bob", content, time=MIDNIGHT)])
                    self.assertEqual("2025-12-24" in parts[0].text, timed)

    async def test_a_message_that_stays_whole_only_gets_its_time(self):
        for element in (PICTURE, text(" ")):
            with self.subTest(element=element):
                (whole,) = await self.deliver([element])
                self.assertEqual((whole.uid, whole.vendor_specific), ("1_7", {SENT_KEY: SENT_AT}))


if __name__ == "__main__":
    unittest.main()
