import asyncio
import base64
import copy
import inspect
import json
import logging
import tempfile
import threading
import time
import uuid
from collections import deque
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import (
    Any,
    Awaitable,
    BinaryIO,
    Callable,
    Dict,
    List,
    Optional,
    Tuple,
    Union,
    cast,
)

import aiocqhttp
from aiocqhttp import CQHttp, Event
from aiocqhttp.exceptions import ActionFailed, NetworkError
from efb_qq_slave import BaseClient, QQMessengerChannel
from ehforwarderbot import Chat, Message, MsgType, Status, coordinator
from ehforwarderbot.chat import (
    ChatMember,
    GroupChat,
    PrivateChat,
    SelfChatMember,
    SystemChatMember,
)
from ehforwarderbot.exceptions import (
    EFBChatNotFound,
    EFBMessageError,
    EFBOperationNotSupported,
)
from ehforwarderbot.message import MessageCommand, MessageCommands
from ehforwarderbot.status import MessageRemoval
from ehforwarderbot.types import ChatID, MessageID
from ehforwarderbot.utils import extra, get_data_path
from hypercorn.asyncio import serve
from hypercorn.config import Config as HyperConfig
from PIL import Image
from quart.logging import create_logger
from quart.app import Quart

from .ChatMgr import ChatManager
from .Exceptions import (
    CoolQAPIFailureException,
    CoolQClientException,
    CoolQDisconnectedException,
    CoolQOfflineException,
)
from .MsgDecorator import QQMsgProcessor
from .Utils import (
    MESSAGE_PART_VENDOR_KEY,
    QUOTE_VENDOR_KEY,
    QQ_STICKER_VENDOR_KEY,
    REPLY_TO_VENDOR_KEY,
    SENT_TIME_VENDOR_KEY,
    TELEGRAM_STICKER_VENDOR_KEY,
    load_qq_face_map,
    async_send_messages_to_master,
    coolq_text_encode,
    download_error,
    download_file_with_limit,
    download_group_avatar,
    download_user_avatar,
    image_cq_codes_to_placeholder,
    process_quote_text,
    qq_emoji_list,
    quoted_segment,
    set_rkey_fetcher,
    set_source_time,
    strf_time,
    DownloadTooLargeError,
)

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("aiocqhttp").setLevel(logging.WARNING)

# What QQ sends in place of a message that this client cannot show.
UNSUPPORTED_NOTICE = "[暂不支持该消息类型，请用手机QQ查看]"

# The quote of a reply whose answered message the client cannot give.
UNREADABLE_QUOTE = "「[Message unavailable]」\n- - - - - - - - - - - - - - -\n"

BEIJING_TIME = timezone(timedelta(hours=8))

# Seconds that the start of EFB waits for a QQ client that is still starting.
START_WAIT = 90
# Seconds between two looks at a QQ client that is not logged in.
LOGIN_LOOK_INTERVAL = 5

# What one element of a QQ message gives: its text, the messages at positions in it, the chats mentioned in ranges of it
# and its custom emoji ranges.
ElementResult = Tuple[
    str,
    List[Tuple[int, Message]],
    List[Tuple[Tuple[int, int], Union[Chat, ChatMember]]],
    List[Tuple[int, int, str]],
]


class GoCQHttp(BaseClient):
    """
    GoCQHttp inherits ebf-slave-qq's BaseClient.

    :attr client_name: Name of the client.
    :attr client_id: ID of the client.
    :attr client_config: Config of the client.
    :attr coolq_bot: aiocqhttp Bot instance
    :attr coolq_api_timeout: Timeout of CoolQ API
    :attr logger: Logger instance
    :attr channel: Channel instance
    :attr friend_list: List of friends
    :attr friend_dict: mapping from friend id to friend info
    :attr stranger_dict: mapping from stranger id to stranger info
    :attr group_list: List of groups
    :attr group_dict: mapping from group id to group info
    :attr group_member_dict: mapping from group id to a dict ["members, "time]
    :attr extra_group_list: List of extra groups
    """

    client_name: str = "GoCQHttp Client"
    client_id: str = "GoCQHttp"
    client_config: Dict[str, Any]

    coolq_bot: CQHttp
    coolq_api_timeout: float
    logger: logging.Logger = logging.getLogger(__name__)
    channel: QQMessengerChannel

    friend_list: List[Dict[str, Any]] = []
    friend_dict: Dict[int, Dict[str, Any]] = {}
    stranger_dict: Dict[int, Dict[str, Any]] = {}
    group_list: List[Dict[str, Any]] = []
    group_dict: Dict[int, Dict[str, Any]] = {}
    group_member_dict: Dict[int, Dict[str, Any]] = {}
    extra_group_list: List[Dict[str, Any]] = []
    repeat_counter = 0
    update_repeat_counter = 0
    _patch_lock = threading.Lock()

    def __init__(self, client_id: str, config: Dict[str, Any], channel: QQMessengerChannel) -> None:
        super().__init__(client_id, config)
        self.client_config = config[self.client_id]

        # To keep the compatibility for old config
        self.coolq_api_timeout = self.client_config.get("api_timeout", 60)
        self.auto_mark_as_read = self.client_config.get("auto_mark_as_read", False)
        self.handle_own_messages = self.client_config.get("handle_own_messages", False)

        # File size limit with default 50 MB
        self.file_size_limit_bytes: int = int(self.client_config.get("file_size_limit_mb", 50)) * 1024 * 1024

        # Apply monkey patch for message_sent events if enabled
        if self.handle_own_messages:
            self.logger.info("Own message handling enabled - will receive messages sent from other devices")
            self._apply_message_sent_patch()
        else:
            self.logger.info("Own message handling disabled - messages from other devices will be ignored")

        self.coolq_bot = CQHttp(
            api_root=self.client_config["api_root"],
            access_token=self.client_config["access_token"],
            api_timeout_sec=self.coolq_api_timeout,
        )
        # An image URL whose rkey expired is retried with a fresh key from /get_rkey.
        set_rkey_fetcher(self._fetch_rkeys)
        self.channel = channel
        self.chat_manager = ChatManager(channel)

        self.is_connected = False
        self.is_logged_in = False
        # While a login waits for the user, the QQ client says in login.json, beside its qrcode.png, what they have to
        # scan or type, and reads what they type from login_answer.txt.
        path = self.client_config.get("qrcode_path")
        self._login_file = path and Path(path).with_name("login.json")
        self._login_shown: Dict[int, Optional[str]] = {}  # by the id of each prompt in it, the picture shown last
        # When QQ was last logged in or waiting for the user, or else the start of EFB.
        self._last_seen = time.monotonic()
        self._friend_list_loaded = False
        self._group_list_loaded = False
        self.msg_decorator = QQMsgProcessor(instance=self)
        self._qq_face_map: Optional[Dict[int, Dict[str, str]]] = None
        self._message_tasks: set[asyncio.Task[None]] = set()
        self._file_tasks: dict[str, asyncio.Task[None]] = {}
        # The latest messages sent from here that the QQ client has not reported yet:
        # the UID of the chat, and the ID of the message, which is None if the call failed.
        self._sends: deque[tuple[str, Future[Optional[int]]]] = deque(maxlen=100)

        self.loop = asyncio.get_event_loop()
        self.shutdown_event = asyncio.Event()

        asyncio.set_event_loop(self.loop)

        async def _prepare_forward_message_header(msg: Dict[str, Any], content_list_key: str) -> Dict[str, Any]:
            """准备消息头部"""
            if content_list_key == "content":
                from_user = await self.get_user_info(msg["sender"]["user_id"])
                remark = str(from_user.get("remark", ""))
                nickname = str(from_user.get("nickname", ""))

                # QQ gives this account for a sender it does not identify; their name is only in the bundle.
                if remark == nickname == "1094950020":
                    return {"data": {"text": f"{msg['sender']['nickname']}：\n"}, "type": "text"}

                return {"data": {"text": f"{remark}（{nickname}）：\n"}, "type": "text"}
            else:
                remark = msg["sender"]["nickname"]
                nickname = msg["sender"]["user_id"]
                return {"data": {"text": f"{remark}（{nickname}）：\n"}, "type": "text"}

        def _text_if_not_shown(element: dict[str, Any]) -> dict[str, Any]:
            """The element of a forwarded message, or a text that names it if nothing would be shown for it."""
            if element.get("type") == "file":
                text = f"[文件] {element['data'].get('name', '')}"
            elif element.get("type") == "forward" and not element["data"].get("content"):
                text = "[嵌套转发无法读取]"
            else:
                return element
            return {"data": {"text": text}, "type": "text"}

        async def text_of_answered(context: Dict[str, Any], original_msg: Dict[str, Any]) -> str:
            """The answered message as the quote in a reply shows it."""
            segments = original_msg.get("message")
            if not isinstance(segments, list):
                return image_cq_codes_to_placeholder(original_msg.get("raw_message") or "")
            pieces = []
            for segment in segments:
                kind, data = segment["type"], segment["data"]
                if kind == "text":
                    pieces.append(data["text"])
                elif kind == "at" and str(data["qq"]) != "all" and "group_id" in context:
                    member = (await self.get_user_info(data["qq"], group_id=context["group_id"]))["in_group_info"]
                    pieces.append(f"@{member['card'] or member['nickname']} ")
                elif kind == "at":
                    pieces.append(f"@{data['qq']} ")
                elif kind != "reply":
                    pieces.append(quoted_segment(kind, data))
            return "".join(pieces)

        async def forward_msgs_wrapper(msg_elements: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            fmt_msgs: List[Dict[str, Any]] = []
            for msg in msg_elements:
                content_list_key = "content" if "content" in msg else "message"
                content_list: list[dict[str, Any]] = [
                    _text_if_not_shown(element) for element in msg.get(content_list_key) or []
                ]
                if not content_list:
                    content_list = [{"data": {"text": "[消息无法读取]"}, "type": "text"}]
                header_text = await _prepare_forward_message_header(msg, content_list_key)
                if msg.get("time"):
                    untimed = header_text["data"]["text"]
                    sent = datetime.fromtimestamp(msg["time"], BEIJING_TIME)
                    header_text["data"] = {"text": f"{untimed[:-2]} [{sent:%Y-%m-%d %H:%M:%S}]：\n", "untimed": untimed}
                footer_text = {"data": {"text": "\n- - - - - - - - - - - - - - -\n"}, "type": "text"}
                content_list.insert(0, header_text)
                content_list.append(footer_text)
                content_list_len = len(content_list)
                skip_footer = False
                for i, inner_msg in enumerate(content_list):
                    if i == content_list_len - 1 and skip_footer:
                        break
                    elif "content" in inner_msg or inner_msg["type"] == "forward":
                        if i == 1:
                            fmt_msgs.pop()
                            skip_footer = True
                        if "content" in inner_msg:
                            fmt_msgs += await forward_msgs_wrapper([inner_msg])
                        else:
                            fmt_msgs += await forward_msgs_wrapper(inner_msg["data"]["content"])
                    else:
                        fmt_msgs.append(inner_msg)
            return fmt_msgs

        async def message_element_wrapper(
            context: Dict[str, Any], msg_element: Dict[str, Any], chat: Chat
        ) -> ElementResult:
            """
            Handle a single `msg_element` from CoolQ.

            For the different types of messages, the `data` field is different.

            + `text`: Just set `main_text` to the `msg_data["text"]
            + `face`: Set `main_text` to the corresponding emoji; a big face (`type=sticker`) becomes a picture.
                    A small face that has a Telegram custom emoji gets that sticker's own emoji as `main_text`
                    and its range goes to `emoji_list`
            + `at`: get the card name of the user in the group, and set `main_text` to `@card_name`
                    Store the dict ((startPosition, endPosition), chat) to `at_list`
            + `reply`: Set `main_text` with the customized information
            + `forward`: recursively called `message_elements_wrapper`
            + other: call `call_msg_decorator`.

            Each message is returned with its position in `main_text`.
            """

            msg_type = msg_element["type"]
            msg_data = msg_element["data"]
            main_text: str = ""
            messages: List[Message] = []
            at_list: List[Tuple[Tuple[int, int], Union[Chat, ChatMember]]] = []
            emoji_list: List[Tuple[int, int, str]] = []
            if msg_type == "text":
                main_text = msg_data["text"]
            elif msg_type == "face":
                if msg_data.get("type") == "sticker":
                    messages.extend(await self.call_msg_decorator("sticker_face", msg_data, chat))
                if not messages:
                    qq_face = int(msg_data["id"])
                    sticker = None if msg_data.get("type") == "sticker" else self.qq_face_map().get(qq_face)
                    if sticker:
                        main_text = sticker["emoji"]
                        emoji_list.append((0, len(main_text), sticker["custom_emoji_id"]))
                    else:
                        main_text = qq_emoji_list.get(qq_face, "\u2753")  # ❓
            elif msg_type == "at":
                # todo Recheck if bug exists
                g_id = context["group_id"]
                my_uid = await self.get_qq_uid()
                self.logger.debug("My QQ uid: %s\n" "QQ mentioned: %s\n", my_uid, msg_data["qq"])
                if str(msg_data["qq"]) == "all":
                    group_card = "all"
                else:
                    member_info = (await self.get_user_info(msg_data["qq"], group_id=g_id))["in_group_info"]
                    group_card = member_info["card"] if member_info["card"] != "" else member_info["nickname"]
                self.logger.debug("Group card: {}".format(group_card))
                substitution_begin = len(main_text)
                substitution_end = len(main_text) + len(group_card) + 1
                main_text = "@{} ".format(group_card)
                if str(my_uid) == str(msg_data["qq"]) or str(msg_data["qq"]) == "all":
                    assert chat.self is not None  # every chat built here has the user in it
                    at_dict = ((substitution_begin, substitution_end), chat.self)
                    at_list.append(at_dict)
            elif msg_type == "reply":
                # TODO: FIX, KeyError "qq", can't receive reply message
                try:
                    if "qq" in msg_data:
                        # 如果 msg_data 中有 'qq' 字段，直接使用
                        ref_user = await self.get_user_info(msg_data["qq"])
                        quoted_text = image_cq_codes_to_placeholder(str(msg_data.get("text", msg_data)))
                        main_text = (
                            f'「{ref_user["remark"]}（{ref_user["nickname"]}）：{quoted_text}」\n'
                            "- - - - - - - - - - - - - - -\n"
                        )
                    else:
                        # 如果没有 'qq'，通过 'id' 调用 get_msg 获取完整消息
                        original_msg = await self.coolq_api_query("get_msg", message_id=msg_data["id"])
                        ref_user = await self.get_user_info(original_msg["sender"]["user_id"])
                        original_text = await text_of_answered(context, original_msg)
                        main_text = (
                            f'「{ref_user["remark"]}（{ref_user["nickname"]}）：{original_text or "[Message]"}」\n'
                            "- - - - - - - - - - - - - - -\n"
                        )
                except KeyError as e:
                    self.logger.error(f"KeyError occurred: {e}")
                    self.logger.debug(f"Failed to process reply message with msg_data: {msg_data}")
                    main_text = UNREADABLE_QUOTE
                except Exception as e:
                    self.logger.error(f"An unexpected error occurred: {e}")
                    self.logger.debug(f"Failed to process reply message with msg_data: {msg_data}")
                    main_text = UNREADABLE_QUOTE
            elif msg_type == "forward":
                try:
                    forward_msgs = (await self.coolq_api_query("get_forward_msg", message_id=msg_data["id"]))[
                        "messages"
                    ]
                    logging.debug(f"Forwarded message: {forward_msgs}")
                    fmt_forward_msgs = await forward_msgs_wrapper(forward_msgs)
                    logging.debug(f"Formated forwarded message: {forward_msgs}")
                    header_msg = {"data": {"text": "合并转发消息开始\n- - - - - - - - - - - - - - -\n"}, "type": "text"}
                    footer_msg = {"data": {"text": "合并转发消息结束"}, "type": "text"}
                    fmt_forward_msgs.insert(0, header_msg)
                    fmt_forward_msgs.append(footer_msg)
                    for element in fmt_forward_msgs:
                        if element["type"] == "mface":
                            element["data"]["in_forward"] = True
                    wrapped: List[ElementResult] = [
                        await message_element_wrapper(context, element, chat) for element in fmt_forward_msgs
                    ]
                    main_text, forwarded_parts, _, emoji_list = join_elements(wrapped)
                    parts = self.msg_decorator.qq_text_cut_wrapper(main_text, forwarded_parts, {}, emoji_list)
                    if not self.msg_decorator.fits_telegram(parts):
                        # The times are too much for the message, so it goes without them.
                        wrapped = [
                            (element["data"]["untimed"], [], [], []) if "untimed" in element["data"] else result
                            for element, result in zip(fmt_forward_msgs, wrapped)
                        ]
                        main_text, forwarded_parts, _, emoji_list = join_elements(wrapped)
                    for _, forwarded in forwarded_parts:
                        forwarded.vendor_specific.pop(QQ_STICKER_VENDOR_KEY, None)
                        if forwarded.type in (MsgType.Image, MsgType.Animation, MsgType.Video):
                            forwarded.vendor_specific[MESSAGE_PART_VENDOR_KEY] = {"rich": True}
                except Exception as e:
                    self.logger.warning(f"Failed to fetch forwarded message {msg_data.get('id')}: {e!r}")
                    return "[合并转发消息无法获取]", [], [], []
                return main_text, forwarded_parts, [], emoji_list
            else:
                messages.extend(await self.call_msg_decorator(msg_type, msg_data, chat))
            return main_text, [(0, message) for message in messages], at_list, emoji_list

        async def message_elements_wrapper(
            context: Dict[str, Any], msg_elements: List[Dict[str, Any]], chat: Chat
        ) -> Tuple[
            str, List[tuple[int, Message]], Dict[Tuple[int, int], Union[Chat, ChatMember]], List[Tuple[int, int, str]]
        ]:
            """
            Iterate through `msg_elements` and call `message_element_wrapper` for each element.
            """

            wrapped = [await message_element_wrapper(context, element, chat) for element in msg_elements]
            context["quote"] = ""
            # The client puts a message's own reply first. Its quote is handed over apart from what the reply says,
            # unless it says nothing.
            if msg_elements and msg_elements[0]["type"] == "reply":
                own = join_elements(wrapped[1:])
                if own[0].strip() or own[1]:
                    context["quote"] = wrapped[0][0]
                    return own
            return join_elements(wrapped)

        def join_elements(
            wrapped: List[ElementResult],
        ) -> Tuple[
            str, List[Tuple[int, Message]], Dict[Tuple[int, int], Union[Chat, ChatMember]], List[Tuple[int, int, str]]
        ]:
            """
            Put the results of `message_element_wrapper` together, with their positions in the whole text.
            """

            messages: List[tuple[int, Message]] = []
            main_text: str = ""
            at_dict: Dict[Tuple[int, int], Union[Chat, ChatMember]] = {}
            emoji_list: List[Tuple[int, int, str]] = []
            for sub_main_text, sub_messages, sub_at_list, sub_emoji_list in wrapped:
                main_text_len = len(main_text)
                for at_tuple in sub_at_list:
                    pos = (
                        at_tuple[0][0] + main_text_len,
                        at_tuple[0][1] + main_text_len,
                    )
                    at_dict[pos] = at_tuple[1]
                emoji_list.extend(
                    (start + main_text_len, end + main_text_len, cid) for start, end, cid in sub_emoji_list
                )
                main_text += sub_main_text
                messages.extend((position + main_text_len, message) for position, message in sub_messages)
            return main_text, messages, at_dict, emoji_list

        @self.coolq_bot.on_message
        async def handle_msg(context: Event):
            """
            Handle the coming message with `_handle_msg`, and answer only when that is done:
            the QQ client posts an event again until it is answered.

            :param event: the event object of CQHTTP, see
            https://aiocqhttp.nonebot.dev/module/aiocqhttp/#aiocqhttp.Event
            """

            async def _handle_msg():
                """
                Handle the coming message. There are three types of message: private,
                group and guild:

                + private: the message is sent to the bot privately, and should
                call `build_efb_chat_as_private` to build the chat object.
                + group: the message is sent to the bot in a group, and should
                call `build_efb_chat_as_group` to build the chat object.
                + guild: the message is sent to the bot in a guild, and should
                be ignored at present.

                Next, we need to create the author object. There are three types:

                + normal: the author is a normal user, and should call
                `build_or_get_efb_member` to build the member object.
                + anonymous: the author is an anonymous user, and should call
                `build_efb_chat_as_anonymous_user` to build the member object.
                + system: the author is a system user, and should call
                `build_efb_chat_as_system_user` to build the member object (
                For the group message, if it is not anonymous, and its subtype
                is `notice`).

                Then, we call `message_elements_wrapper` to wrap the message
                elements, and get the main text, messages and at list.

                Finally, we call `async_send_messages_to_master` to send the message.
                """

                self.logger.debug(repr(context))
                msg_elements = context["message"]
                qq_uid = context["user_id"]
                chat: Chat
                author: ChatMember

                # ignore qq guild message
                if context["message_type"] == "guild":
                    return

                coolq_msg_id = context["message_id"]
                # The client marks group messages as read itself, when they arrive.
                if self.auto_mark_as_read and context["message_type"] == "private":
                    asyncio.create_task(self._mark_msg_as_read(coolq_msg_id))

                # Check if this is a self-sent message
                is_self_sent = getattr(context, "_is_self_sent", False)
                if is_self_sent and context["message_type"] == "private":
                    qq_uid = context["target_id"]
                    context["user_id"] = qq_uid
                    context.pop("sender")

                if context["message_type"] == "private":
                    user = await self.get_user_info(qq_uid, sender=context.get("sender"))
                    context["alias"] = user["remark"]
                    chat = await self.chat_manager.build_efb_chat_as_private(context)
                else:
                    chat = await self.chat_manager.build_efb_chat_as_group(context)

                if is_self_sent and await self._is_sent_from_here(chat.uid, coolq_msg_id):
                    return

                text = "".join(element["data"]["text"] for element in msg_elements if element["type"] == "text")
                kinds = {element["type"] for element in msg_elements}
                if text.strip() == UNSUPPORTED_NOTICE and kinds <= {"text", "reply", "at"}:
                    # EFB prints only errors by default, and a message that is held back has to leave a trace.
                    number = context.get("message_seq", coolq_msg_id)
                    self.logger.error("Not forwarded, only QQ's unsupported-message notice: %s/%s", chat.uid, number)
                    return

                # Handle author assignment - self-sent messages always use chat.self
                if is_self_sent:
                    assert chat.self is not None  # every chat built here has the user in it
                    author = chat.self
                elif "anonymous" not in context or context["anonymous"] is None:
                    if context["message_type"] == "group":
                        if context["sub_type"] == "notice":
                            context["event_description"] = "System Notification"
                            context["uid_prefix"] = "group_notification"
                            author = chat.add_system_member(
                                name=context["event_description"],
                                uid=ChatID("__{context[uid_prefix]}__".format(context=context)),
                            )
                        else:
                            user = await self.get_user_info(
                                qq_uid, group_id=context["group_id"], sender=context.get("sender")
                            )
                            context["nickname"] = user["remark"]
                            if user["is_in_group"]:
                                context["alias"] = user["in_group_info"]["card"]
                            else:
                                context["alias"] = user["remark"]
                            author = await self.chat_manager.build_or_get_efb_member(chat, context)
                    else:
                        # What is not a group message is a private one, whose chat was built above.
                        author = cast(PrivateChat, chat).other
                else:  # anonymous user in group
                    author = self.chat_manager.build_efb_chat_as_anonymous_user(chat, context)

                main_text, messages, at_dict, emoji_list = await message_elements_wrapper(context, msg_elements, chat)

                # Only the message's own reply counts: the messages inside a forward can be replies as well.
                answered = next(
                    (element["data"].get("id") for element in msg_elements if element["type"] == "reply"), None
                )
                parts = self.msg_decorator.qq_text_cut_wrapper(main_text, messages, at_dict, emoji_list)
                for i, efb_msg in enumerate(parts):
                    efb_msg.uid = MessageID(
                        f"{chat.uid.split('_')[-1]}_{coolq_msg_id}_{i}"
                        if i > 0
                        else f"{chat.uid.split('_')[-1]}_{coolq_msg_id}"
                    )
                    efb_msg.chat = chat
                    efb_msg.author = author
                    set_source_time(efb_msg, context)
                    if "time" in context:
                        efb_msg.vendor_specific[SENT_TIME_VENDOR_KEY] = context["time"]
                    if len(parts) > 1:
                        efb_msg.vendor_specific[MESSAGE_PART_VENDOR_KEY] = {
                            **efb_msg.vendor_specific.get(MESSAGE_PART_VENDOR_KEY, {}),
                            "id": coolq_msg_id,
                            "number": i + 1,
                            "total": len(parts),
                        }
                    if i == 0 and context["quote"]:
                        efb_msg.vendor_specific[QUOTE_VENDOR_KEY] = context["quote"]
                    if answered:
                        efb_msg.vendor_specific[REPLY_TO_VENDOR_KEY] = f"{chat.uid.split('_')[-1]}_{answered}"
                    # if qq_uid != '80000000':

                    efb_msg.deliver_to = coordinator.master
                    await async_send_messages_to_master(efb_msg)

            async def _handle_msg_logged():
                try:
                    await _handle_msg()
                except Exception:
                    self.logger.exception("Failed to handle message %s", context.get("message_id"))

            # A client that disconnects ends this request, but not the task.
            task = asyncio.create_task(_handle_msg_logged())
            self._message_tasks.add(task)
            task.add_done_callback(self._message_tasks.discard)
            await asyncio.shield(task)
            # The master drops messages while EFB exits, so this one may not have been delivered.
            await self._hold_request_on_exit()

        @self.coolq_bot.on_notice("group_increase")
        async def handle_group_increase_msg(context: Event):
            """
            Handle the group increase message. There are two types of group increase:

            + invite: the user is invited to the group.
            + approve: the user is approved to join the group.
            """

            context["event_description"] = "\u2139 Group Member Increase Event"
            if (context["sub_type"]) == "invite":
                text = "{nickname}({context[user_id]}) joined the group({group_name}) via invitation"
            else:
                text = "{nickname}({context[user_id]}) joined the group({group_name})"

            original_group = await self.get_group_info(context["group_id"], False)
            group_name = context["group_id"]
            if original_group is not None and "group_name" in original_group:
                group_name = original_group["group_name"]
            text = text.format(
                nickname=(await self.get_stranger_info(context["user_id"]))["nickname"],
                context=context,
                group_name=group_name,
            )

            context["message"] = text
            await self.send_efb_group_notice(context)

        @self.coolq_bot.on_notice("group_decrease")
        async def handle_group_decrease_msg(context: Event):
            """
            Handle the group decrease message. There are three types of group decrease:

            + leave: the user leaves the group.
            + kick: the member is kicked from the group.
            + kick_me: the QQ itself is kicked from the group.
            """

            context["event_description"] = "\u2139 Group Member Decrease Event"
            original_group = await self.get_group_info(context["group_id"], False)
            group_name = context["group_id"]
            if original_group is not None and "group_name" in original_group:
                group_name = original_group["group_name"]
            text = ""
            if context["sub_type"] == "kick_me":
                text = ("You've been kicked from the group({})").format(group_name)
            else:
                if context["sub_type"] == "leave":
                    text = "{nickname}({context[user_id]}) quited the group({group_name})"
                else:
                    text = "{nickname}({context[user_id]}) was kicked from the group({group_name})"
                text = text.format(
                    nickname=(await self.get_stranger_info(context["user_id"]))["nickname"],
                    context=context,
                    group_name=group_name,
                )
            context["message"] = text
            await self.send_efb_group_notice(context)

        @self.coolq_bot.on_notice("group_admin")
        async def handle_group_admin_msg(context: Event):
            """
            Handle the group admin change message. There are two types of group admin change:

            + set: the user is appointed as the group admin.
            + unset: the user is de-appointed as the group admin.
            """

            context["event_description"] = "\u2139 Group Admin Change Event"
            if (context["sub_type"]) == "set":
                text = "{nickname}({context[user_id]}) has been appointed as the group({group_name}) administrator"
            else:
                text = "{nickname}({context[user_id]}) has been de-appointed as the group({group_name}) administrator"

            original_group = await self.get_group_info(context["group_id"], False)
            group_name = context["group_id"]
            if original_group is not None and "group_name" in original_group:
                group_name = original_group["group_name"]
            text = text.format(
                nickname=(await self.get_stranger_info(context["user_id"]))["nickname"],
                context=context,
                group_name=group_name,
            )

            context["message"] = text
            await self.send_efb_group_notice(context)

        @self.coolq_bot.on_notice("group_ban")
        async def handle_group_ban_msg(context: Event):
            """
            Handle the group ban message. There are two types of group ban:

            + ban: the user is banned from the group.
            + lift_ban: the user is lifted from the ban list.
            """

            context["event_description"] = "\u2139 Group Member Restrict Event"
            if (context["sub_type"]) == "ban":
                text = (
                    "{nickname}({context[user_id]}) "
                    "is restricted for speaking for {time} at the group({group_name}) by "
                    "{nickname_}({context[operator_id]})"
                )
                time_text = strf_time(context["duration"])
            else:
                text = (
                    "{nickname}({context[user_id]}) "
                    "is lifted from restrictions at the group({group_name}) by "
                    "{nickname_}({context[operator_id]}){time}"
                )
                time_text = ""

            original_group = await self.get_group_info(context["group_id"], False)
            group_name = context["group_id"]
            if original_group is not None and "group_name" in original_group:
                group_name = original_group["group_name"]
            text = text.format(
                nickname=(await self.get_stranger_info(context["user_id"]))["nickname"],
                context=context,
                time=time_text,
                group_name=group_name,
                nickname_=(await self.get_stranger_info(context["operator_id"]))["nickname"],
            )

            context["message"] = text
            await self.send_efb_group_notice(context)

        @self.coolq_bot.on_notice("offline_file")
        async def handle_offline_file_upload_msg(context: Event):
            async def _handle_offline_file_upload_msg():
                context["event_description"] = "\u2139 Offline File Upload Event"
                context["uid_prefix"] = "offline_file"
                file_info_msg = ("Filename: {file[name]}\n" "File size: {file[size]}").format(file=context["file"])
                # A friend's file can name its recipient too, so only the sender tells whose file it is.
                is_self_sent = context["user_id"] == context["self_id"] and "target_id" in context
                if is_self_sent:
                    context["user_id"] = context["target_id"]
                    context["_is_self_sent"] = True
                user = await self.get_user_info(context["user_id"])
                # The author gets the alias too, and is shown as "alias (name)" even if the two are the same.
                if user["remark"] != user["nickname"]:
                    context["alias"] = user["remark"]
                if is_self_sent:
                    text = "You uploaded a file to {remark}({nickname})\n"
                else:
                    text = "{remark}({nickname}) uploaded a file to you\n"
                text = text.format(remark=user["remark"], nickname=user["nickname"]) + file_info_msg
                context["message"] = text
                chat = await self.chat_manager.build_efb_chat_as_private(context)
                if is_self_sent:
                    assert chat.self is not None  # every chat built here has the user in it
                    author = chat.self
                else:
                    author = await self.chat_manager.build_or_get_efb_member(chat, context)
                msg = Message(
                    uid=MessageID(f"{context['uid']}_0"),
                    type=MsgType.Text,
                    chat=chat,
                    author=author,
                    text=context["event_description"] + "\n\n" + text,
                    deliver_to=coordinator.master,
                )
                await async_send_messages_to_master(msg)

                # Size check gate
                size = context.get("file", {}).get("size")
                if isinstance(size, int) and size > self.file_size_limit_bytes:
                    await self._send_placeholder_file_message(
                        context=context,
                        download_url=context["file"]["url"],
                        original_name=context["file"].get("name", "file"),
                        kind="File",
                    )
                    return

                # Proceed with download for files within limit
                param_dict = {
                    "context": context,
                    "download_url": context["file"]["url"],
                }
                await self.async_download_file(**param_dict)

            await self._handle_file_notice(context, _handle_offline_file_upload_msg)

        @self.coolq_bot.on_notice("group_upload")
        async def handle_group_file_upload_msg(context: Event):
            async def _handle_group_file_upload_msg():
                context["event_description"] = "\u2139 Group File Upload Event"
                context["uid_prefix"] = "group_upload"
                original_group = await self.get_group_info(context["group_id"], False)
                group_name = context["group_id"]
                if original_group is not None and "group_name" in original_group:
                    group_name = original_group["group_name"]

                file_info_msg = ("File ID: {file[id]}\n" "Filename: {file[name]}\n" "File size: {file[size]}").format(
                    file=context["file"]
                )
                member_info = (await self.get_user_info(context["user_id"], group_id=context["group_id"]))[
                    "in_group_info"
                ]
                group_card = member_info["card"] if member_info["card"] != "" else member_info["nickname"]
                text = "{member_card}({context[user_id]}) uploaded a file to group({group_name})\n"
                text = text.format(member_card=group_card, context=context, group_name=group_name) + file_info_msg
                context["message"] = text
                await self.send_efb_group_notice(context, uid=f"{context['uid']}_0")

                # Size check gate
                size = context.get("file", {}).get("size")
                if isinstance(size, int) and size > self.file_size_limit_bytes:
                    # Fetch URL only, no byte download
                    try:
                        file_meta = await self.coolq_api_query(
                            "get_group_file_url",
                            group_id=context["group_id"],
                            file_id=context["file"]["id"],
                            busid=context["file"]["busid"],
                        )
                        download_url = file_meta["url"]
                    except Exception:
                        # Fallback: cannot obtain URL
                        context["message"] = "[File exceeds size limit and download URL cannot be retrieved]"
                        await self.send_efb_group_notice(context, uid=f"{context['uid']}_1")
                        return

                    await self._send_placeholder_file_message(
                        context=context,
                        download_url=download_url,
                        original_name=context["file"].get("name", "file"),
                        kind="File",
                    )
                    return

                # Proceed with download for files within limit
                param_dict = {
                    "context": context,
                    "group_id": context["group_id"],
                    "file_id": context["file"]["id"],
                    "busid": context["file"]["busid"],
                }
                await self.async_download_group_file(**param_dict)

            await self._handle_file_notice(context, _handle_group_file_upload_msg)

        @self.coolq_bot.on_notice("friend_add")
        async def handle_friend_add_msg(context: Event):
            context["event_description"] = "\u2139 New Friend Event"
            context["uid_prefix"] = "friend_add"
            text = "{nickname}({context[user_id]}) has become your friend!"
            text = text.format(
                nickname=(await self.get_stranger_info(context["user_id"]))["nickname"],
                context=context,
            )
            context["message"] = text
            await self.async_send_msg_to_master(context)

        @self.coolq_bot.on_notice("group_recall")
        async def handle_group_recall_msg(context: Event):
            coolq_msg_id = context["message_id"]
            chat = GroupChat(channel=self.channel, uid=ChatID(f"group_{context['group_id']}"))

            efb_msg = Message(chat=chat, uid=MessageID(f"{chat.uid.split('_')[-1]}_{coolq_msg_id}"))
            await asyncio.to_thread(
                coordinator.send_status,
                MessageRemoval(source_channel=self.channel, destination_channel=coordinator.master, message=efb_msg),
            )

        @self.coolq_bot.on_notice("friend_recall")
        async def handle_friend_recall_msg(context: Event):
            coolq_msg_id = context["message_id"]

            try:
                chat: PrivateChat = await self.chat_manager.build_efb_chat_as_private(context)
            except Exception:
                return
            efb_msg = Message(chat=chat, uid=MessageID(f"{chat.uid.split('_')[-1]}_{coolq_msg_id}"))
            await asyncio.to_thread(
                coordinator.send_status,
                MessageRemoval(source_channel=self.channel, destination_channel=coordinator.master, message=efb_msg),
            )

        @self.coolq_bot.on_request("friend")
        async def handle_add_friend_request(context: Event):
            """
            Add friend request by customized commands and will
            later handled by `process_friend_request` method.
            """

            self.logger.debug(repr(context))
            context["event_description"] = "\u2139 New Friend Request"
            context["uid_prefix"] = "friend_request"
            text = (
                "{nickname}({context[user_id]}) wants to be your friend!\n"
                "Here is the verification comment:\n"
                "{context[comment]}"
            )
            text = text.format(
                nickname=(await self.get_stranger_info(context["user_id"]))["nickname"],
                context=context,
            )
            context["message"] = text
            commands = [
                MessageCommand(
                    name=("Accept"),
                    callable_name="process_friend_request",
                    kwargs={"result": "accept", "flag": context["flag"]},
                ),
                MessageCommand(
                    name=("Decline"),
                    callable_name="process_friend_request",
                    kwargs={"result": "decline", "flag": context["flag"]},
                ),
            ]
            context["commands"] = commands
            await self.async_send_msg_to_master(context)

        @self.coolq_bot.on_request("group")
        async def handle_group_request(context: Event):
            """
            Add group request by customized commands and will
            later handled by `process_group_request` method.
            """

            self.logger.debug(repr(context))
            group_id = context["group_id"]
            group_info = await self.get_group_info(group_id)
            group_name = group_id if group_info is None else group_info["group_name"]
            context["uid_prefix"] = "group_request"
            context["group_name"] = f"[Request]{group_name}"
            context["group_id"] = str(group_id) + "_notification"
            context["event_description"] = "\u2139 New Group Join Request"
            msg = Message()
            msg.uid = MessageID("group" + "_" + context["group_id"])
            msg.author = (self.chat_manager.build_efb_chat_as_system_user(context)).other
            msg.chat = await self.chat_manager.build_efb_chat_as_group(context)
            msg.deliver_to = coordinator.master
            msg.type = MsgType.Text
            user = await self.get_user_info(context["user_id"])
            # Someone without a remark has the nickname in its place.
            remark = "" if user["remark"] == user["nickname"] else f"({user['remark']})"
            name = f"{user['nickname']}{remark}[{context['user_id']}] "
            msg.text = "{} wants to join the group {}({}). \nHere is the comment: {}".format(
                name, group_name, group_id, context["comment"]
            )
            msg.commands = MessageCommands(
                [
                    MessageCommand(
                        name="Accept",
                        callable_name="process_group_request",
                        kwargs={
                            "result": "accept",
                            "flag": context["flag"],
                            "sub_type": context["sub_type"],
                        },
                    ),
                    MessageCommand(
                        name="Decline",
                        callable_name="process_group_request",
                        kwargs={
                            "result": "decline",
                            "flag": context["flag"],
                            "sub_type": context["sub_type"],
                        },
                    ),
                ]
            )
            await async_send_messages_to_master(msg)

        # Conditionally register message_sent handler if patch is applied
        if self.handle_own_messages:
            self.coolq_bot.on("message_sent")(handle_msg)
            self.logger.info("Registered message_sent handler conditionally")

        # The master channel asks for the chats once, at its start, so a client that is still starting is
        # waited for. One that needs a scan or does not come must not keep the other channels from starting.
        asyncio.run(self.check_status_periodically(run_once=True))
        while not self.is_logged_in and not self._login_prompts() and time.monotonic() - self._last_seen < START_WAIT:
            time.sleep(LOGIN_LOOK_INTERVAL)
            asyncio.run(self.check_status_periodically(run_once=True))

    def run_instance(self, host: str, port: int, debug: bool = False) -> None:
        """
        Run the http server in a new thread. Although EFB will create a
        thread for each slave instance, however, each thread would call
        `coordinator.send_message` to send message to master instance.
        Thus we need to create a new thread to isolate the event loop,
        thus avoiding blocking the whole EFB process.
        """

        def _run() -> None:
            """
            The thread entry point, which would initialize the http server
            config. And will use `loop.create_task` to start the server,
            check status periodically and update contacts periodically.
            This thread will never return and should be shutdown by
            `stop_polling` method.
            """

            config = HyperConfig()
            config.access_log_format = "%(h)s %(r)s %(s)s %(b)s %(D)s"
            access_logger = create_logger(Quart("quart.serving"))
            access_logger.setLevel(logging.WARNING)
            config.accesslog = access_logger
            config.bind = [f"{host}:{port}"]
            if debug is not None:
                self.debug = debug
                config.use_reloader = debug
            config.errorlog = config.accesslog
            # Requests held by `_hold_request_on_exit` must stay unanswered until the process
            # exits: when the grace period ends, the server cancels them and replies 500.
            config.graceful_timeout = 3600

            self.coolq_bot.server_app.before_request(self._hold_request_on_exit)

            # Gracefully shutdown the Quard app `coolq_bot.server_app`
            # See https://hypercorn.readthedocs.io/en/latest/how_to_guides/api_usage.html#graceful-shutdown
            self.loop.create_task(
                # hypercorn wants an awaitable of None, and drops the True that Event.wait gives.
                # pyrefly: ignore[bad-argument-type]
                serve(self.coolq_bot.server_app, config, shutdown_trigger=self.shutdown_event.wait)
            )
            self.loop.create_task(self._close_listener_on_exit())
            self.loop.create_task(self.check_status_periodically())
            self.loop.create_task(self.update_contacts_periodically())
            self.loop.run_forever()

        self.t = threading.Thread(target=_run)
        self.t.daemon = True
        self.t.start()

    async def _close_listener_on_exit(self):
        """
        Close the HTTP listener as soon as EFB starts to shut down.

        EFB stops the master channel before the slave channels, and the master
        drops incoming messages from then on. An event POSTed by the QQ client in
        that window would get HTTP 200 and be lost, since the client retries only
        when the connection itself fails. Refusing the connection makes it retry.
        """
        from ehforwarderbot.__main__ import exit_event

        while not exit_event.is_set():
            await asyncio.sleep(0.1)
        self.logger.debug("EFB is exiting, closing the QQ event listener")
        self.shutdown_event.set()

    async def _hold_request_on_exit(self):
        """
        Never answer a request once EFB has started to shut down.

        The QQ client keeps its connection to the listener open, and closing the
        listener does not close that connection, so an event could still be posted
        on it and answered with 200. Left unanswered, the request ends when the
        server drops the connection, which the client counts as a failure to retry.
        """
        from ehforwarderbot.__main__ import exit_event

        if exit_event.is_set():
            await asyncio.Event().wait()

    async def _handle_file_notice(self, context: Event, handle: Callable[[], Awaitable[None]]):
        """
        Handle the notice of a file with `handle`, and return only when that is done:
        the QQ client posts a notice again until it is answered.

        The uid of the messages comes from the notice, so that the master recognizes
        them if they were delivered before. The client stops waiting for the answer
        after some time, so a notice that comes again does not start a second download.

        What was fetched of the file is deleted once the notice is handled, but not while EFB exits:
        the notice then comes again, and the next run goes on where this one stopped.
        """
        from ehforwarderbot.__main__ import exit_event

        notice = json.dumps(context, sort_keys=True)
        uid = context["uid"] = f"{context['user_id']}_{uuid.uuid5(uuid.NAMESPACE_OID, notice)}"

        async def _handle_logged():
            try:
                await handle()
            except Exception:
                self.logger.exception("Failed to handle file notice %s", uid)
                del self._file_tasks[uid]
            else:
                # Remembered for a while, as the client may be about to post the notice again.
                asyncio.get_running_loop().call_later(3600, self._file_tasks.pop, uid)
            if not exit_event.is_set():
                self._file_part(uid).unlink(missing_ok=True)

        if uid not in self._file_tasks:
            self._file_tasks[uid] = asyncio.create_task(_handle_logged())
        # A client that disconnects ends this request, but not the task.
        await asyncio.shield(self._file_tasks[uid])
        await self._hold_request_on_exit()

    def _file_part(self, uid: str) -> Path:
        """Where the file of the notice `uid` is fetched to."""
        return get_data_path(self.channel.channel_id) / f"{uid}.part"

    def relogin(self):
        raise NotImplementedError

    def logout(self):
        raise NotImplementedError

    @extra(
        name=("Check CoolQ Status"),
        desc=("Force efb-qq-slave to refresh status from CoolQ Client.\n" "Usage: {function_name}"),
    )
    # pyrefly: ignore[bad-override]  # ehforwarderbot types @extra as returning a str, not the method
    def login(self, param: str = "") -> str:
        asyncio.run(self.check_status_periodically(run_once=True))
        return "Done"

    async def get_stranger_info(self, user_id: Union[int, str], no_cache: bool = False) -> Dict[str, Any]:
        user_id = int(user_id)
        return await self.get_user_info(user_id, no_cache=no_cache)

    # pyrefly: ignore[bad-override]  # efb-qq-slave declares it synchronous and never calls it; only this client does
    async def get_login_info(self) -> Dict[Any, Any]:
        res = await self.coolq_bot.get_status()
        if "good" in res or "online" in res:
            data = await self.coolq_bot.get_login_info()
            return {
                "status": 0,
                "data": {"uid": data["user_id"], "nickname": data["nickname"]},
            }
        else:
            return {"status": 1}

    async def get_groups(self) -> List[GroupChat]:
        await self.update_group_list()  # Force update group list
        res = self.group_list
        # res = self.coolq_bot.get_group_list()
        groups = []
        for i in range(len(res)):
            context = {"group_id": res[i]["group_id"]}
            efb_chat = await self.chat_manager.build_efb_chat_as_group(context)
            groups.append(efb_chat)
        for i in range(len(self.extra_group_list)):
            does_exist = False
            for _j in range(len(res)):
                if str(self.extra_group_list[i]["group_id"]) == str(res[_j]["group_id"]):
                    does_exist = True
                    break
            if does_exist:
                continue
            context = {"group_id": self.extra_group_list[i]["group_id"]}
            efb_chat = await self.chat_manager.build_efb_chat_as_group(context)
            groups.append(efb_chat)
        return groups

    async def get_friends(self) -> List[PrivateChat]:
        """
        Get the friend list from CoolQ, and call `build_efb_chat_as_private`
        to build the chat object for each friend.
        """

        try:
            await self.update_friend_list()  # Force update friend list
        except CoolQAPIFailureException:
            self.deliver_alert_to_master(("Failed to retrieve the friend list.\n" "Only groups are shown."))
            return []
        users = []
        for current_user in self.friend_list:
            context = {
                "user_id": str(current_user["user_id"]),
                "nickname": current_user["nickname"],
                "alias": current_user["remark"],
            }
            efb_chat = await self.chat_manager.build_efb_chat_as_private(context)
            users.append(efb_chat)
        return users

    def receive_message(self) -> None:
        # Replaced by handle_msg()
        pass

    def supported_message_types(self) -> set[MsgType]:
        """
        Return a set of supported message types to the efb-qq-slave
        """

        return {
            MsgType.Text,
            MsgType.Sticker,
            MsgType.Image,
            MsgType.Link,
            MsgType.Voice,
            MsgType.Animation,
            MsgType.File,
            MsgType.Video,
        }

    def send_message(self, msg: "Message") -> "Message":
        # todo Add support for edited message
        """
        self.logger.info("[%s] Sending message to WeChat:\n"
                         "uid: %s\n"
                         "Type: %s\n"
                         "Text: %s\n"
                         "Target Chat: %s\n"
                         "Target uid: %s\n",
                         msg.uid,
                         msg.chat.chat_uid, msg.type, msg.text, repr(msg.target.chat), msg.target.uid)
        """
        if msg.chat.uid == "__alert__":
            self._answer_login(msg.text)
            return msg
        m = QQMsgProcessor(instance=self)
        chat_type = msg.chat.uid.split("_")

        self.logger.debug("[%s] Is edited: %s", msg.uid, msg.edit)
        if msg.edit:
            try:
                assert msg.uid is not None  # an edited message has one
                uid_type = msg.uid.split("_")
                asyncio.run(self.recall_message(uid_type[1]))
            except CoolQAPIFailureException:
                raise EFBOperationNotSupported(
                    ("Failed to recall the message!\n" "This message may have already expired.")
                )

        if msg.type in [MsgType.Text, MsgType.Link]:
            if msg.text == "kick`":
                group_id = chat_type[1]
                assert msg.target is not None  # the command answers the message of the member to kick
                user_id = msg.target.author.uid
                asyncio.run(self.coolq_api_query("set_group_kick", group_id=group_id, user_id=user_id))
            else:
                if isinstance(msg.target, Message):
                    max_length = 50
                    tgt_text = coolq_text_encode(process_quote_text(msg.target.text, max_length))
                    tgt_alias = ""
                    if chat_type[0] != "private" and not isinstance(msg.target.author, SelfChatMember):
                        tgt_alias += m.coolq_code_at_wrapper(msg.target.author.uid)
                    else:
                        tgt_alias = ""
                    msg.text = "%s%s\n\n%s" % (
                        tgt_alias,
                        tgt_text,
                        coolq_text_encode(msg.text),
                    )
                msg.uid = asyncio.run(self.coolq_send_message(chat_type[0], chat_type[1], msg.text))
                self.logger.debug("[%s] Sent as a text message. %s", msg.uid, msg.text)
        elif msg.type in (MsgType.Image, MsgType.Sticker, MsgType.Animation):
            self.logger.info("[%s] Image/Sticker/Animation %s", msg.uid, msg.type)
            text = ""
            if msg.type != MsgType.Sticker:
                sticker = msg.type == MsgType.Animation and msg.vendor_specific.get(TELEGRAM_STICKER_VENDOR_KEY) is True
                assert msg.file is not None  # the master sends a picture with its file
                text += m.coolq_code_image_wrapper(msg.file, msg.path, sticker)
            else:
                with cast(BinaryIO, tempfile.NamedTemporaryFile(suffix=".gif")) as f:
                    img = Image.open(msg.file)
                    try:
                        alpha = img.split()[3]
                        # pyrefly: ignore[implicit-any-lambda]  # Pillow 9 has no types, so none for its argument
                        mask = Image.eval(alpha, lambda a: 255 if a <= 128 else 0)
                    except IndexError:
                        # pyrefly: ignore[implicit-any-lambda]  # Pillow 9 has no types, so none for its argument
                        mask = Image.eval(img.split()[0], lambda a: 0)
                    img = img.convert("RGB").convert("P", palette=Image.ADAPTIVE, colors=255)
                    img.paste(255, mask)
                    img.save(f, transparency=255)
                    assert msg.file is not None  # read just above
                    msg.file.close()
                    f.seek(0)
                    text += m.coolq_code_image_wrapper(f, f.name, sticker=True)
            if msg.text:
                msg.uid = asyncio.run(
                    self.coolq_send_message(chat_type[0], chat_type[1], text + coolq_text_encode(msg.text))
                )
            else:
                msg.uid = asyncio.run(self.coolq_send_message(chat_type[0], chat_type[1], text))
        # todo More MsgType Support
        elif msg.type is MsgType.Voice:
            assert msg.file is not None  # the master sends a voice message with its file
            text = m.coolq_voice_image_wrapper(msg.file, msg.path)
            msg.uid = asyncio.run(self.coolq_send_message(chat_type[0], chat_type[1], text))
            if msg.text:
                asyncio.run(self.coolq_send_message(chat_type[0], chat_type[1], msg.text))
        elif msg.type in [MsgType.File, MsgType.Video]:
            msg.uid = asyncio.run(self.coolq_send_file(chat_type[0], chat_type[1], msg.path, msg.filename))
        return msg

    async def call_msg_decorator(self, msg_type: str, *args: object) -> List[Message]:
        """
        Call the corresponding message decorator function according to
        the message type.
        """

        try:
            func = getattr(self.msg_decorator, "qq_{}_wrapper".format(msg_type))
        except AttributeError:
            msg = f"Unsupported message type: {msg_type}"
            self.logger.error(msg)
            return self.msg_decorator.qq_unsupported_wrapper(msg)
        else:
            result = func(*args)
            return await result if inspect.isawaitable(result) else result

    def qq_face_map(self) -> Dict[int, Dict[str, str]]:
        """The QQ face -> Telegram custom emoji map, read once from the plugin's data folder."""
        if self._qq_face_map is None:
            self._qq_face_map = load_qq_face_map(get_data_path(self.channel.channel_id) / "qq_face_map.json")
        return self._qq_face_map

    async def get_qq_uid(self):
        res = await self.get_login_info()
        if res["status"] == 0:
            return res["data"]["uid"]
        else:
            return None

    async def get_group_member_list(self, group_id: int, no_cache: bool = False) -> List[Dict[str, Any]]:
        """
        First call the `/get_group_member_list` API to get the member
        list of the group. And update the `group_member_dict`. And
        return the member list.

        The response list of a dict is the following format:
        + `group_id`: The group id.
        + `user_id`: The QQ user id.
        + `nickname`: The name of the user.
        + `card`: The remark of the user in this group.
        + ... See https://docs.go-cqhttp.org/api

        :param group_id: The group id.
        :param no_cache: If True, force update the member list.
        :return: The member list.
        """

        if (
            no_cache
            or (group_id not in self.group_member_dict)
            or (datetime.now() - self.group_member_dict[group_id]["time"] > timedelta(hours=1))
        ):  # Force Update
            try:
                member_list = await self.coolq_api_query("get_group_member_list", group_id=group_id, no_cache=no_cache)
            except CoolQAPIFailureException as e:
                self.deliver_alert_to_master(("Failed the get group member detail.") + "{}".format(e))
                return []
            if member_list is None:
                return []
            self.group_member_dict[group_id] = {
                "members": member_list,
                "time": datetime.now(),
            }
        return self.group_member_dict[group_id]["members"]

    async def get_user_info(
        self,
        user_id: Union[int, str],
        group_id: Optional[int] = None,
        no_cache: bool = False,
        sender: Optional[Dict[str, Any]] = None,
    ):
        """
        Get the user info from the cache `self.friend_dict` or `self.stranger_dict`.
        If the user is not in the cache, then query the CoolQ API. And then update the cache.
        If the `group_id` is not None, we should use the information in the group.

        Note: we need to add the following fields to the user info:
        + `is_friend`: True if the user is a friend of the bot.
        + `is_group_member`: True if the user is a member of the group.
        + `in_group_info`: The member info in the group; for someone not in it, an empty card and the nickname.

        :param user_id: The user id.
        :param group_id: The group id. If the user is in the group, then the user is a member.
        :param no_cache: If True, then query the CoolQ API directly.
        :param sender: The sender of the event, whose nickname is used if QQ does not tell who the user is.

        :return: The user info.
        """
        user_id = int(user_id)
        if no_cache or not self._friend_list_loaded:
            await self.update_friend_list()
        stranger = None
        friend = self.friend_dict.get(user_id)
        if friend:
            user = copy.deepcopy(friend)
            user["is_friend"] = True
        else:
            stranger = self.stranger_dict.get(user_id)
            if no_cache or stranger is None:
                try:
                    stranger = await self.coolq_api_query("get_stranger_info", user_id=user_id) or stranger
                except CoolQAPIFailureException as e:
                    self.logger.warning("Failed to get the info of user %s: %s", user_id, e)
                if stranger:
                    self.stranger_dict[user_id] = stranger
            user = copy.deepcopy(stranger) or {"nickname": (sender or {}).get("nickname") or str(user_id)}
            user["is_friend"] = False
        if group_id is not None:
            member = next(
                filter(lambda member: member["user_id"] == user_id, await self.get_group_member_list(group_id)), None
            )
            if member is None:
                member = next(
                    filter(
                        lambda member: member["user_id"] == user_id,
                        await self.get_group_member_list(group_id, no_cache=True),
                    ),
                    None,
                )
            if member and not friend and not stranger:
                user["nickname"] = member["nickname"]
            user["is_in_group"] = member is not None
            # Someone who left the group has no card in it, but can still be mentioned there.
            user["in_group_info"] = member or {"card": "", "nickname": user["nickname"]}
        remark = user.get("remark")
        if not remark:
            user["remark"] = user["nickname"]
        return user

    async def get_group_info(self, group_id: int, no_cache: bool = False):
        if no_cache or not self._group_list_loaded:
            await self.update_group_list()
        group = self.group_dict.get(group_id)
        if group:
            return group
        if no_cache:
            for extra_group in self.extra_group_list:
                if extra_group["group_id"] == group_id:
                    return extra_group
        try:
            external_group = await self.get_external_group_info(group_id)
        except CoolQAPIFailureException:
            self.logger.error(f"Get external group({group_id}) info failed.")
            return None
        else:
            if external_group and not any(g["group_id"] == external_group["group_id"] for g in self.extra_group_list):
                self.extra_group_list.append(external_group)
            return external_group

    async def coolq_send_message(self, msg_type: str, uid: str, message: str) -> MessageID:
        keyword = msg_type if msg_type != "private" else "user"
        message_id, sent = None, Future()
        self._sends.append((f"{msg_type}_{uid}", sent))
        try:
            res = await self.coolq_api_query(
                "send_msg", message_type=msg_type, **{keyword + "_id": uid}, message=message
            )
            message_id = res["message_id"]
        finally:
            sent.set_result(message_id)
        return MessageID(f"{uid}_{message_id}")

    async def _is_sent_from_here(self, chat_uid: str, message_id: int) -> bool:
        """
        Whether the QQ client reports a message that `coolq_send_message` sent, and not one from another device.

        The report can come before the call returns the ID, so a call to the same chat that still runs is waited for.
        A call accounts for one report only: QQ can give a private message from another device the same ID.
        """
        for send in list(self._sends):
            if send[0] == chat_uid and await asyncio.wrap_future(send[1]) == message_id and send in self._sends:
                self._sends.remove(send)
                return True
        return False

    async def coolq_send_file(self, msg_type: str, uid: str, path: Path | None, filename: str | None) -> MessageID:
        """
        Send a file to the user/group. We already have the temp file,
        which is the `path`. It is a PosixPath object. We need to use
        `str` to convert it to a string for the CQHTTP API.

        + user: /upload_private_file
        + group: /upload_group_file

        However, the CQHTTP api has no return value. So we need to
        generate a unique id for the file. We use the hash of the
        temp file name to generate the unique id.

        :param msg_type: The message type. Can be `private` or `group`.
        :param uid: The user/group id.
        :param path: The temp file Path object.
        :param filename: The file name.
        """

        keyword = msg_type if msg_type != "private" else "user"
        func_name = f"upload_{msg_type}_file"

        await self.coolq_api_query(func_name, **{keyword + "_id": uid}, file=str(path), name=filename)
        return MessageID(f"{uid}_{hash(path)}")

    async def _coolq_api_wrapper(self, func_name: str, **kwargs: object):
        try:
            res = await self.coolq_bot.call_action(func_name, **kwargs)
        except NetworkError as e:
            raise CoolQDisconnectedException(("Unable to connect to CoolQ Client!" "Error Message:\n{}").format(str(e)))
        except aiocqhttp.Error as ex:
            raise CoolQAPIFailureException(
                "CoolQ HTTP API encountered an error!\nStatus Code:{} Return Code:{}".format(
                    ex.status_code if hasattr(ex, "status_code") else "Unknown",
                    ex.retcode if hasattr(ex, "retcode") else "Unknown",
                )
            )
        else:
            return res

    async def _fetch_rkeys(self):
        """Return the QQ client's /get_rkey payload."""
        return await self.coolq_api_query("get_rkey")

    async def check_running_status(self):
        res = await self._coolq_api_wrapper("get_status")
        if res["good"] or res["online"]:
            return True
        else:
            raise CoolQOfflineException(("CoolQ Client isn't working correctly!"))

    async def coolq_api_query(self, func_name: str, **kwargs: object) -> Any:
        """# Do not call get_status too frequently
        if self.check_running_status():
            return self._coolq_api_wrapper(func_name, **kwargs)
        """
        if self.is_logged_in and self.is_connected:
            started_at = time.monotonic()
            try:
                return await self._coolq_api_wrapper(func_name, **kwargs)
            finally:
                elapsed = time.monotonic() - started_at
                if elapsed >= 1:
                    self.logger.debug("CoolQ API %s took %.2fs", func_name, elapsed)
        elif self._alert_due():
            self.deliver_alert_to_master(("Your status is offline.\n" "You may try login with /0_login"))
            self.repeat_counter += 1

    async def _mark_msg_as_read(self, message_id: int):
        try:
            await self.coolq_api_query("mark_msg_as_read", message_id=message_id)
            self.logger.debug(f"Marked message {message_id} as read")
        except Exception as e:
            self.logger.warning(f"Failed to mark message {message_id} as read: {e}")

    def _login_prompts(self) -> Optional[List[Dict[str, Any]]]:
        """What the QQ client wants from the user for a login, None if no login is under way."""
        try:
            return json.loads(self._login_file.read_bytes()) if self._login_file else None
        except FileNotFoundError:
            return None

    async def _show_login_prompts(self, prompts: List[Dict[str, Any]]):
        """Send the user what a login wants from them. A renewed code replaces the picture in the same message."""
        for prompt in prompts:
            self._last_seen = time.monotonic()
            if self._login_shown.get(prompt["id"], "") == prompt["picture"]:
                continue
            msg = self._make_msg_to_master(
                {"message": prompt["text"], "uid_prefix": "alert", "event_description": "CoolQ Alert"}
            )
            msg.uid = MessageID(f"__alert__.{prompt['id']}")
            if prompt["picture"]:
                try:
                    image = Image.open(BytesIO(base64.b64decode(prompt["picture"])))
                    # The client gives a code with one pixel per module, which is too small to scan.
                    scale = max(1, 500 // image.width)
                    file = cast(BinaryIO, tempfile.NamedTemporaryFile(suffix=".png"))  # noqa: SIM115 - closed once sent
                    image.resize((image.width * scale, image.height * scale), Image.NEAREST).save(file, "PNG")
                    file.seek(0)
                    msg.type, msg.file, msg.mime = MsgType.Image, file, "image/png"
                    msg.path = file.name  # pyrefly: ignore[bad-assignment]  # EFB says Path, and takes a str
                    # The master sends a new message if there is none to edit, so a restart of EFB does not send it
                    # twice.
                    msg.edit = msg.edit_media = True
                except Exception:  # the text alone, so that it and the code after it still arrive
                    self.logger.exception("The picture of a login message cannot be read")
            await async_send_messages_to_master(msg)
            self._login_shown[prompt["id"]] = prompt["picture"]

    def _answer_login(self, text: str) -> None:
        """Hand what the user has typed to the QQ client, whose login waits for it."""
        if not any(prompt["answer"] for prompt in self._login_prompts() or []):
            raise EFBMessageError("QQ 现在没有在等待输入。")
        file = self._login_file.with_name("login_answer.txt")
        part = file.with_suffix(".tmp")
        part.write_text(text, "utf-8")
        part.replace(file)

    def _alert_due(self, asked: bool = False) -> bool:
        """
        Whether to tell the user now that QQ is away: after five minutes, as the client may only
        be starting, then every hour, at most three times. If the user `asked`, that is not waited
        for. A login that waits for the user tells enough by itself.
        """
        if self._login_prompts() or not getattr(coordinator, "master", None) or self.repeat_counter >= 3:
            return False
        return asked or time.monotonic() - self._last_seen >= 300 + 3600 * self.repeat_counter

    async def check_status_periodically(self, run_once: bool = False):
        away = not self.is_logged_in
        while True:
            self.logger.debug("Start checking status...")
            flag = True
            try:
                flag = await self.check_running_status()
            except CoolQDisconnectedException as e:
                if self._alert_due(run_once):
                    self.deliver_alert_to_master(
                        (
                            "We're unable to communicate with CoolQ Client.\n"
                            "Please check the connection and credentials provided.\n"
                            "{}"
                        ).format(str(e))
                    )
                    self.repeat_counter += 1
                self.is_connected = False
                self.is_logged_in = False
            except (CoolQOfflineException, CoolQAPIFailureException):
                if self._alert_due(run_once):
                    self.deliver_alert_to_master(
                        (
                            "CoolQ is running in abnormal status.\n"
                            "You may need to relogin your account "
                            "or have a check in CoolQ Client.\n"
                        )
                    )
                    self.repeat_counter += 1
                self.is_connected = True
                self.is_logged_in = False
            else:
                if not flag:
                    if self._alert_due(run_once):
                        self.deliver_alert_to_master(
                            (
                                "We don't know why, but status check failed.\n"
                                "Please enable debug mode and consult the log "
                                "for more details."
                            )
                        )
                        self.repeat_counter += 1
                    self.is_connected = True
                    self.is_logged_in = False
                else:
                    self.logger.debug("Status: OK")
                    self.is_connected = True
                    self.is_logged_in = True
                    self._last_seen = time.monotonic()
            if run_once:
                return
            looks = 1  # at the login state until the status is asked for again
            try:
                prompts = self._login_prompts()
                away = away or not self.is_logged_in
                if prompts is not None:  # QQ can want a new login while it is online, too
                    await self._show_login_prompts(prompts)
                elif self.is_logged_in:
                    if self._login_shown or self.repeat_counter:
                        await asyncio.to_thread(self.deliver_alert_to_master, "QQ is back online.")
                        self._login_shown = {}
                        self.repeat_counter = 0
                    if away:
                        await self.update_contacts_periodically(run_once=True)
                        away = False
                    looks = 300 // LOGIN_LOOK_INTERVAL
            except Exception:
                self.logger.exception("Failed to handle the login state of QQ")
            for _ in range(looks):
                await asyncio.sleep(LOGIN_LOOK_INTERVAL)
                if self._login_file and self._login_file.exists():
                    break

    def deliver_alert_to_master(self, message: str) -> None:
        context = {
            "message": message,
            "uid_prefix": "alert",
            "event_description": ("CoolQ Alert"),
        }
        self.send_msg_to_master(context)

    async def update_friend_list(self):
        """
        Call `/get_friend_list` to get the friend list to `friend_list`.
        See https://docs.go-cqhttp.org/api/

        The response json is:
        + `user_id`: QQ number
        + `nickname`: nickname
        + `remark`: remark

        Iterate the `friend_list` and update `friend_dict` with `user_id` as key.
        If the remark is empty, use the nickname instead.
        """

        friend_list = await self.coolq_api_query("get_friend_list")
        if friend_list is not None:
            self.friend_list = friend_list
            self._friend_list_loaded = True
            self.logger.debug("Update friend list completed. Entries: %s", len(self.friend_list))
            for friend in self.friend_list:
                if friend["remark"] == "":
                    friend["remark"] = friend["nickname"]
                self.friend_dict[friend["user_id"]] = friend
        else:
            self.logger.warning("Failed to update friend list")

    async def update_group_list(self):
        """
        Call `/get_group_list` to get the group list to `group_list`.
        See https://docs.go-cqhttp.org/api/

        The response json is:
        + `group_id`: group id
        + `group_name`: group name
        + `group_memo`: group remark
        + `group_create_time`: group create time
        + `group_level`: group level
        + `member_count`: member count
        + `max_member_count`: max member count

        Iterate the `group_list` and update `group_dict` with `group_id` as key.
        """

        group_list = await self.coolq_api_query("get_group_list")
        if group_list is not None:
            self.group_list = group_list
            self._group_list_loaded = True
            self.logger.debug("Update group list completed. Entries: %s", len(self.group_list))
            for group in self.group_list:
                self.group_dict[group["group_id"]] = group
        else:
            self.logger.warning("Failed to update group list")

    async def update_contacts_periodically(self, run_once: bool = False):
        interval = 1800
        while True:
            self.logger.debug("Start updating friend & group list")
            if self.is_connected and self.is_logged_in:
                try:
                    await self.update_friend_list()
                    await self.update_group_list()
                except CoolQClientException as ex:
                    if self.update_repeat_counter < 3:
                        self.deliver_alert_to_master(f"Errors occurred when updating contacts: {ex}")
                        self.update_repeat_counter += 1
                else:
                    self.update_repeat_counter = 0
            self.logger.debug("Update completed")
            if run_once:
                return
            await asyncio.sleep(interval)

    async def get_friend_remark(self, uid: int):
        if not self._friend_list_loaded:
            await self.update_friend_list()
        if uid not in self.friend_dict:
            return None  # I don't think you have such a friend
        return self.friend_dict[uid]["remark"]

    async def send_efb_group_notice(self, context: Event, uid: Optional[str] = None):
        """
        Send a message to the group specified in `context`.
        The message will be sent as a system message for `author`.
        """

        self.logger.debug(repr(context))
        chat = await self.chat_manager.build_efb_chat_as_group(context)
        try:
            author = chat.get_member(SystemChatMember.SYSTEM_ID)
        except KeyError:
            author = chat.add_system_member()
        event_description = context.get("event_description", "")
        msg = Message(
            uid=MessageID(uid or "__group_notice__.%s" % int(time.time())),
            type=MsgType.Text,
            chat=chat,
            author=author,
            text=(event_description + "\n\n" + context["message"]) if event_description else context["message"],
            deliver_to=coordinator.master,
        )
        set_source_time(msg, context)
        await async_send_messages_to_master(msg)

    def _make_msg_to_master(self, context: Dict[str, Any]) -> Message:
        self.logger.debug(repr(context))
        if not getattr(coordinator, "master", None):  # Master Channel not initialized
            raise Exception(context["message"])
        chat = self.chat_manager.build_efb_chat_as_system_user(context)
        try:
            author = chat.get_member(SystemChatMember.SYSTEM_ID)
        except KeyError:
            author = chat.add_system_member()
        msg = Message(
            uid=MessageID("__{context[uid_prefix]}__.{uni_id}".format(context=context, uni_id=str(int(time.time())))),
            type=MsgType.Text,
            chat=chat,
            author=author,
            deliver_to=coordinator.master,
        )

        if "message" in context:
            msg.text = context["message"]
        if "commands" in context:
            msg.commands = MessageCommands(context["commands"])
        return msg

    async def async_send_msg_to_master(self, context: Dict[str, Any]):
        await async_send_messages_to_master(self._make_msg_to_master(context))

    def send_msg_to_master(self, context: Dict[str, Any]) -> None:
        coordinator.send_message(self._make_msg_to_master(context))

    # As the old saying goes
    # A programmer spent 20% of time on coding
    # while the rest 80% on considering a variable/function/class name
    async def get_external_group_info(self, group_id: int):  # Special thanks to @lwl12 for thinking of this name
        res = await self.coolq_api_query("get_group_info", group_id=group_id)
        return res

    def send_status(self, status: "Status") -> None:
        if isinstance(status, MessageRemoval):
            if not isinstance(status.message.author, SelfChatMember):
                raise EFBMessageError(("You can only recall your own messages."))
            try:
                assert status.message.uid is not None  # the master removes a message it has the ID of
                uid_type = status.message.uid.split("_")
                asyncio.run(self.recall_message(uid_type[1]))
            except CoolQAPIFailureException:
                # The file cannot use `delete_msg` to recall
                raise EFBMessageError(
                    (
                        "Failed to recall the message. This message may have already expired,"
                        "or this message is a file."
                    )
                )
        else:
            raise EFBOperationNotSupported()
        # todo

    async def recall_message(self, message_id: str):
        await self.coolq_api_query("delete_msg", message_id=message_id)

    def process_friend_request(self, result: str, flag: str):
        res = result == "accept"
        try:
            self.coolq_bot.sync.set_friend_add_request(flag=flag, approve=res)
        except ActionFailed as e:
            if e.retcode == 100:
                return "Processed By Other Clients"
            return "Failed to process request! Error Message:\n" + getattr(e, "message", repr(e))
        except CoolQAPIFailureException as e:
            return "Failed to process request! Error Message:\n" + getattr(e, "message", repr(e))
        return "Done"

    def process_group_request(self, result: str, flag: str, sub_type: str):
        res = result == "accept"
        try:
            self.coolq_bot.sync.set_group_add_request(flag=flag, approve=res, sub_type=sub_type)
        except ActionFailed as e:
            if e.retcode == 100:
                return "Processed By Other Admins"
            return "Failed to process request! Error Message:\n" + getattr(e, "message", repr(e))
        except CoolQAPIFailureException as e:
            return "Failed to process request! Error Message:\n" + getattr(e, "message", repr(e))
        return "Done"

    def _bytes_to_mb(self, n: int) -> int:
        """Convert bytes to MB, rounded."""
        try:
            return round(n / (1024 * 1024))
        except Exception:
            return 0

    async def _send_placeholder_file_message(
        self,
        context: Dict[str, Any],
        download_url: str,
        original_name: str,
        kind: str,
        reason: str = "exceeds size limit",
    ):
        """
        Send a text EFB message with a link to a file.
        kind: 'File' | 'Image' | 'Video' etc. For annotation only.
        reason: Text to explain why the file is not attached.
        """
        efb_msg = Message()
        efb_msg.type = MsgType.Text
        efb_msg.filename = original_name or kind.lower()
        if "exceeds size limit" in reason:
            mb = self._bytes_to_mb(self.file_size_limit_bytes)
            reason_text = f"exceeds size limit ({mb} MB)"
        else:
            reason_text = reason
        efb_msg.text = f"[{kind} {reason_text}]\n{download_url}"

        # Bind chat & author like normal path
        if context.get("uid_prefix") == "offline_file":
            efb_msg.chat = await self.chat_manager.build_efb_chat_as_private(context)
        elif context.get("uid_prefix") == "group_upload":
            efb_msg.chat = await self.chat_manager.build_efb_chat_as_group(context)
        else:
            # fallback: infer from context
            if "group_id" in context:
                efb_msg.chat = await self.chat_manager.build_efb_chat_as_group(context)
            else:
                efb_msg.chat = await self.chat_manager.build_efb_chat_as_private(context)

        if context.get("_is_self_sent"):
            assert efb_msg.chat.self is not None  # every chat built here has the user in it
            efb_msg.author = efb_msg.chat.self
        else:
            efb_msg.author = await self.chat_manager.build_or_get_efb_member(efb_msg.chat, context)
        efb_msg.uid = MessageID(f"{context['uid']}_1")
        efb_msg.deliver_to = coordinator.master
        set_source_time(efb_msg, context)
        await async_send_messages_to_master(efb_msg)

    async def async_download_file(self, context: Dict[str, Any], download_url: str):
        try:
            # Defensive limit in case upstream metadata was wrong
            res = await download_file_with_limit(
                download_url,
                max_bytes=self.file_size_limit_bytes,
                part=self._file_part(context["uid"]),
                size=context["file"]["size"],
            )
        except DownloadTooLargeError:
            await self._send_placeholder_file_message(
                context=context,
                download_url=download_url,
                original_name=context.get("file", {}).get("name", "file"),
                kind="File",
            )
            return
        except Exception:
            # EFB prints only errors by default, and a file that is missing has to leave a trace.
            self.logger.error("File download failed: %s, Notice: %s", download_error.get(), context["uid"])
            await self._send_placeholder_file_message(
                context=context,
                download_url=download_url,
                original_name=context.get("file", {}).get("name", "file"),
                kind="File",
                reason="download failed",
            )
            return

        if res is None:
            return
        data = {"file": res, "filename": context["file"]["name"]}
        efb_msg = await self.msg_decorator.qq_file_after_wrapper(data)
        efb_msg.uid = MessageID(f"{context['uid']}_1")
        efb_msg.text = "Sent a file\n{}".format(context["file"]["name"])
        if context["uid_prefix"] == "offline_file":
            efb_msg.chat = await self.chat_manager.build_efb_chat_as_private(context)
        elif context["uid_prefix"] == "group_upload":
            efb_msg.chat = await self.chat_manager.build_efb_chat_as_group(context)
        if context.get("_is_self_sent"):
            assert efb_msg.chat.self is not None  # every chat built here has the user in it
            efb_msg.author = efb_msg.chat.self
        else:
            efb_msg.author = await self.chat_manager.build_or_get_efb_member(efb_msg.chat, context)
        efb_msg.deliver_to = coordinator.master
        set_source_time(efb_msg, context)
        await async_send_messages_to_master(efb_msg)

    async def async_download_group_file(self, context: Dict[str, Any], group_id: int, file_id: str, busid: int):
        try:
            file = await self.coolq_api_query("get_group_file_url", group_id=group_id, file_id=file_id, busid=busid)
            download_url = file["url"]
        except Exception as e:
            # QQ can refuse a new link to an older file. The one in the notice may still work.
            download_url = context["file"].get("url")
            if not download_url:
                raise
            self.logger.warning("No new link to the file of notice %s, trying the one in it: %r", context["uid"], e)
        await self.async_download_file(context, download_url)

    def get_chat_picture(self, chat: "Chat") -> BinaryIO:
        """
        Get the picture of a private or group chat. The format of the `chat`
        is either `private_<user_id>` or `group_<group_id>`.

        :param chat: The chat to get picture.
        :return: The picture of the chat.
        """

        chat_type = chat.uid.split("_")
        if chat_type[0] == "private":
            return download_user_avatar(chat_type[1])
        elif chat_type[0] == "group":
            return download_group_avatar(chat_type[1])
        else:
            return download_group_avatar("")

    def get_chat_member_picture(self, chat_member: "ChatMember") -> BinaryIO:
        uid = chat_member.uid
        return download_user_avatar(uid)

    def get_chats(self):
        async def _get_chats():
            return await asyncio.gather(self.get_friends(), self.get_groups())

        friend_chats, group_chats = asyncio.run(_get_chats())
        return friend_chats + group_chats

    def get_chat(self, chat_uid: ChatID) -> "Chat":
        # todo what is member_uid used for?
        chat_type = chat_uid.split("_")
        if chat_type[0] == "private":
            qq_uid = int(chat_type[1])
            remark = asyncio.run(self.get_friend_remark(qq_uid))
            context: Dict[str, Any] = {"user_id": qq_uid}
            if remark is not None:
                context["alias"] = remark
            return asyncio.run(self.chat_manager.build_efb_chat_as_private(context))
        elif chat_type[0] == "group":
            group_id = int(chat_type[1])
            context = {"group_id": group_id}
            return asyncio.run(self.chat_manager.build_efb_chat_as_group(context, update_member=True))
        raise EFBChatNotFound()

    async def check_self_update(self, run_once: bool = False):
        interval = 60 * 60 * 24
        while True:
            latest_version = self.channel.check_updates()
            if latest_version is not None:
                self.deliver_alert_to_master(
                    "New version({version}) of EFB-QQ-Slave has released! "
                    "Please manually update EQS by stopping ehForwarderbot first and then execute "
                    "<code>pip3 install --upgrade efb-qq-slave</code>".format(version=latest_version)
                )
            else:
                pass
            if run_once:
                return
            await asyncio.sleep(interval)

    def poll(self) -> None:
        asyncio.run(self.check_self_update(run_once=True))
        self.run_instance(
            host=self.client_config["host"],
            port=self.client_config["port"],
            debug=False,
        )

    def stop_polling(self) -> None:
        """
        Gracefully stop the slave, set the flag of `shutdown_event` to
        stop the Hypercorn server and stop the event loop and join the
        thread.
        """

        self.logger.debug("Gracefully stopping QQ Slave")
        self.loop.call_soon_threadsafe(self.shutdown_event.set)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.t.join()

    def _apply_message_sent_patch(self) -> None:
        """
        Apply monkey patch to handle message_sent events from other devices.
        This patches Event.from_payload to handle go-cqhttp's message_sent format.

        Note: We use global monkey patching instead of subclassing because:
        1. aiocqhttp internally uses Event.from_payload in multiple places
        2. The CQHttp library doesn't provide hooks for custom Event classes
        3. Monkey patching ensures compatibility with existing aiocqhttp ecosystem
        4. Thread-safe implementation prevents race conditions
        """
        from aiocqhttp.event import Event
        from typing import Dict, Any, Optional

        with GoCQHttp._patch_lock:
            if not hasattr(Event, "_original_from_payload"):
                original_from_payload = Event.from_payload
                Event._original_from_payload = original_from_payload

                def patched_from_payload(payload: Dict[str, Any]) -> "Optional[Event]":
                    logger = logging.getLogger(__name__)
                    try:
                        if payload.get("post_type") == "message_sent":
                            # Convert go-cqhttp format to aiocqhttp expected format
                            patched_payload = payload.copy()
                            patched_payload["message_sent_type"] = payload.get("message_type", "unknown")
                            event = original_from_payload(patched_payload)
                            if event:
                                event._is_self_sent = True
                                logger.info(
                                    f"Processed message_sent event: type={payload.get('message_type')}, "
                                    f"user_id={payload.get('user_id')}, "
                                    f"message_id={payload.get('message_id')}"
                                )
                                logger.debug(f"Full message_sent payload: {payload}")
                            return event
                        return original_from_payload(payload)
                    except Exception as e:
                        # Fallback to original method on any error
                        logger.warning(f"Error in message_sent patch: {e}, payload: {payload}")
                        return original_from_payload(payload)

                # pyrefly: ignore[method-assign]  # replacing the method is what this patch does
                Event.from_payload = staticmethod(patched_from_payload)
                self.logger.info("Applied message_sent event patch for own message handling")
                self.logger.debug("Monkey patch allows handling of 'message_sent' events with 'message_type' field")
            else:
                self.logger.debug("Message_sent patch already applied by another instance")
