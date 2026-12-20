import asyncio
import socket
import unittest

from ehforwarderbot.__main__ import exit_event
from hypercorn.asyncio import serve
from hypercorn.config import Config
from quart import Quart

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ListenerCloseOnExitTest(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        exit_event.clear()

    async def test_connection_is_refused_once_efb_exits(self):
        client = GoCQHttp.__new__(GoCQHttp)
        client.shutdown_event = asyncio.Event()
        port = _free_port()
        config = Config()
        config.bind = [f"127.0.0.1:{port}"]
        server = asyncio.create_task(serve(Quart(__name__), config, shutdown_trigger=client.shutdown_event.wait))
        watcher = asyncio.create_task(client._close_listener_on_exit())

        for _ in range(50):
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
                break
            except ConnectionRefusedError:
                await asyncio.sleep(0.05)
        else:
            self.fail("listener never came up")
        writer.close()

        exit_event.set()
        await asyncio.wait_for(asyncio.gather(server, watcher), timeout=10)

        with self.assertRaises(ConnectionRefusedError):
            await asyncio.open_connection("127.0.0.1", port)
