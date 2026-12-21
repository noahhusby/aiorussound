"""Tests for RIO client reconnection."""

import asyncio
import re

import pytest

from aiorussound.connection import RussoundConnectionHandler
from aiorussound.rio import RussoundRIOClient
from aiorussound.rio.models import CallbackType

ZONE = "C[1].Z[1]"


class FakeRIOHandler(RussoundConnectionHandler):
    """Connection handler that answers like a single MCA-66 controller."""

    def __init__(self) -> None:
        super().__init__()
        self.connections = 0
        self.commands: list[list[str]] = []

    async def connect(self) -> None:
        self.reader = asyncio.StreamReader()
        self.connections += 1
        self.commands.append([])

    async def write_str(self, cmd: str) -> None:
        self.commands[-1].append(cmd)
        self.reader.feed_data(f"{self._answer(cmd)}\r\n".encode())

    @staticmethod
    def _answer(cmd: str) -> str:
        if cmd == "VERSION":
            return 'S VERSION="01.16.03"'
        if cmd.startswith("WATCH "):
            return "S"
        match = re.fullmatch(r"GET (C\[(\d+)])\.(\w+)", cmd)
        if match and match.group(2) == "1":
            values = {
                "type": "MCA-66",
                "macAddress": "00:00:00:00:00:01",
                "firmwareVersion": "1.0.0",
            }
            return f'S {match.group(1)}.{match.group(3)}="{values[match.group(3)]}"'
        return "E Invalid Command"

    def drop(self) -> None:
        """Close the stream, as a lost connection does."""
        self.reader.feed_eof()


async def _connected_client(
    handler: FakeRIOHandler, events: list[tuple[CallbackType, bool]]
) -> RussoundRIOClient:
    client = RussoundRIOClient(handler)

    async def callback(_client: RussoundRIOClient, callback_type: CallbackType) -> None:
        events.append((callback_type, _client.is_connected()))

    await client.register_state_update_callbacks(callback)
    await client.connect()
    # Stand in for load_zone_source_metadata: one watched zone with cached state.
    client.state = {"C": {1: {"Z": {1: {"name": "Kitchen", "status": "ON"}}}}}
    client._subscriptions[ZONE] = client._async_handle_zone
    await client._async_handle_zone()
    return client


async def _wait_for(condition, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_initial_connect_sends_no_connection_callback() -> None:
    """The first connection does not report a reconnection."""
    events: list[tuple[CallbackType, bool]] = []
    client = await _connected_client(FakeRIOHandler(), events)

    assert (CallbackType.CONNECTION, True) not in events
    await client.disconnect()


@pytest.mark.asyncio
async def test_reconnect_reports_connection_and_restores_state() -> None:
    """After a reconnect, listeners are told and watched zones come back."""
    handler = FakeRIOHandler()
    events: list[tuple[CallbackType, bool]] = []
    client = await _connected_client(handler, events)

    handler.drop()
    await _wait_for(lambda: (CallbackType.CONNECTION, True) in events)

    assert handler.connections == 2
    assert events.index((CallbackType.CONNECTION, False)) < events.index(
        (CallbackType.CONNECTION, True)
    )
    assert client.is_connected()
    assert f"WATCH {ZONE} ON" in handler.commands[1]
    assert client.controllers[1].zones[1].name == "Kitchen"
    await client.disconnect()
