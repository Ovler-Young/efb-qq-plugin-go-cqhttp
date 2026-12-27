import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiocqhttp.exceptions import ActionFailed, NetworkError

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp


class ContactRefreshTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_refresh_goes_on_after_a_failed_list_request(self):
        for error in (ActionFailed({"status": "failed", "retcode": 100}), NetworkError("connection refused")):
            with self.subTest(error=error):
                client = GoCQHttp.__new__(GoCQHttp)
                client.is_connected = client.is_logged_in = True
                client.coolq_bot = MagicMock(call_action=AsyncMock(side_effect=[error, [], []]))
                client.deliver_alert_to_master = MagicMock()
                # The refresh never ends by itself, so its second pause ends it here.
                pauses = AsyncMock(side_effect=[None, asyncio.CancelledError])
                with (
                    patch("efb_qq_plugin_go_cqhttp.GoCQHttp.asyncio.sleep", pauses),
                    self.assertRaises(asyncio.CancelledError),
                ):
                    await client.update_contacts_periodically()

                self.assertEqual(
                    [call.args[0] for call in client.coolq_bot.call_action.call_args_list],
                    ["get_friend_list", "get_friend_list", "get_group_list"],
                )
                client.deliver_alert_to_master.assert_called_once()
