import asyncio
import unittest
from unittest.mock import AsyncMock

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp


class ChatBuilder:
    def __init__(self, client):
        self.client = client

    async def build_efb_chat_as_group(self, context):
        # Like ChatMgr, look the group up through the client to get its name.
        await self.client.get_group_info(context["group_id"])
        return context["group_id"]


class GetGroupsTest(unittest.TestCase):
    def setUp(self):
        self.client = GoCQHttp.__new__(GoCQHttp)
        self.client.group_list = [{"group_id": 1}, {"group_id": 2}]
        self.client.group_dict = {group["group_id"]: group for group in self.client.group_list}
        self.client._group_list_loaded = True
        self.client.extra_group_list = []
        self.client.discuss_list = []
        self.client.chat_manager = ChatBuilder(self.client)
        self.client.update_group_list = AsyncMock()
        self.client.get_external_group_info = AsyncMock(side_effect=lambda group_id: {"group_id": group_id})

    def test_repeated_calls_do_not_grow_extra_groups(self):
        asyncio.run(self.client.get_group_info(3))

        for _ in range(3):
            self.assertEqual(asyncio.run(self.client.get_groups()), [1, 2, 3])

        self.assertEqual(self.client.extra_group_list, [{"group_id": 3}])

    def test_extra_group_that_is_now_listed_is_returned_once(self):
        self.client.extra_group_list = [{"group_id": 2}]

        self.assertEqual(asyncio.run(self.client.get_groups()), [1, 2])


if __name__ == "__main__":
    unittest.main()
