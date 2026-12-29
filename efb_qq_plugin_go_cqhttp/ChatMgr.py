import contextlib
import logging
from typing import TYPE_CHECKING, Any, Dict, cast

from efb_qq_slave import QQMessengerChannel
from ehforwarderbot import Chat
from ehforwarderbot.chat import ChatMember, GroupChat, PrivateChat, SystemChat
from ehforwarderbot.types import ChatID

from .Exceptions import CoolQClientException

if TYPE_CHECKING:
    from .GoCQHttp import GoCQHttp


class ChatManager:
    def __init__(self, channel: "QQMessengerChannel") -> None:
        self.channel: "QQMessengerChannel" = channel
        self.logger: logging.Logger = logging.getLogger(__name__)

        self.MISSING_GROUP: GroupChat = GroupChat(
            channel=self.channel, uid=ChatID("__error_group__"), name="Group Missing"
        )

        self.MISSING_CHAT: PrivateChat = PrivateChat(
            channel=self.channel, uid=ChatID("__error_chat__"), name="Chat Missing"
        )

    async def build_efb_chat_as_private(self, context: Dict[str, Any]):
        """
        Build a EFB PrivateChat from a QQ context.

        + The uid of the chat is `private_<user_id>`.
        + The name of the chat is the nickname of the user.
        """

        uid = context["user_id"]
        if "sender" not in context or "nickname" not in context["sender"]:
            i: Dict[str, Any] = await self.channel.QQClient.get_stranger_info(uid)
            chat_name = ""
            if i:
                chat_name = i["nickname"]
        else:
            chat_name = context["sender"]["nickname"]
        efb_chat = PrivateChat(
            channel=self.channel,
            uid=ChatID("private" + "_" + str(uid)),
            name=str(chat_name),
            alias=None if "alias" not in context else str(context["alias"]),
        )
        return efb_chat

    async def build_or_get_efb_member(self, chat: Chat, context: Dict[str, Any]):
        member_uid = context["user_id"]
        with contextlib.suppress(KeyError):
            return chat.get_member(ChatID(str(member_uid)))
        chat_name = ""
        if "nickname" not in context:
            i: Dict[str, Any] = await self.channel.QQClient.get_stranger_info(member_uid)
            chat_name = ""
            if i:
                chat_name = i["nickname"]
        else:
            chat_name = context["nickname"]
        return chat.add_member(
            name=str(chat_name),
            alias=None if "alias" not in context else str(context["alias"]),
            uid=ChatID(str(member_uid)),
        )

    async def build_efb_chat_as_group(self, context: Dict[str, Any], update_member: bool = False):
        """
        Should be cached
        """

        chat_uid = context["group_id"]
        efb_chat = GroupChat(channel=self.channel, uid=ChatID("group" + "_" + str(chat_uid)))
        if "group_name" in context:
            efb_chat.name = str(context["group_name"])
        else:
            i = await self.channel.QQClient.get_group_info(chat_uid)
            efb_chat.name = str(chat_uid if i is None else i["group_name"])
        if update_member:
            members = await self.channel.QQClient.get_group_member_list(chat_uid, False)
            if members:
                # efb-qq-slave types the client as its base class, which has no remarks; this plugin's client has.
                get_remark = cast("GoCQHttp", self.channel.QQClient).get_friend_remark
                try:
                    remarks: Dict[int, Any] = {
                        member["user_id"]: await get_remark(member["user_id"]) for member in members
                    }
                except CoolQClientException as e:
                    self.logger.warning("Failed to load the friend remarks for group %s: %s", chat_uid, e)
                    remarks = {}
                for member in members:
                    efb_chat.add_member(
                        name=str(remarks.get(member["user_id"]) or member["nickname"]),
                        alias=str(member["card"]),
                        uid=ChatID(str(member["user_id"])),
                    )
        return efb_chat

    def build_efb_chat_as_anonymous_user(self, chat: Chat, context: Dict[str, Any]) -> ChatMember:
        """
        Build a EFB Member from a QQ group context if it is anonymous, the
        context["anonymous"] should be a dict with keys ["id", "name", "flag"].

        + The name of this member is "[Anonymous] {name}".
        + The uid of this chat is "anonymous_{flag}".
        + Use vendor_specific to store the anonymous_id.

        :param chat: The EFB Chat to add the member to
        :param context: The QQ context
        """

        anonymous_data = context["anonymous"]
        member_uid = "anonymous" + "_" + anonymous_data["flag"]
        with contextlib.suppress(KeyError):
            return chat.get_member(ChatID(member_uid))
        chat_name = "[Anonymous] " + anonymous_data["name"]
        return chat.add_member(
            name=str(chat_name),
            alias=None if "alias" not in context else str(context["alias"]),
            uid=ChatID(str(member_uid)),
            vendor_specific={
                "is_anonymous": True,
                "anonymous_id": anonymous_data["id"],
            },
        )

    def build_efb_chat_as_system_user(self, context: Dict[str, Any]) -> SystemChat:
        """
        System user only!
        """

        return SystemChat(
            channel=self.channel,
            name=str(context["event_description"]),
            uid=ChatID("__{context[uid_prefix]}__".format(context=context)),
        )
