"""Fixtures for pyanova-ble tests: a fake cooker answering like the real one."""

import asyncio
from collections.abc import Callable, Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bleak.backends.device import BLEDevice

from pyanova_ble import CHARACTERISTIC_UUID, AnovaBLE
from pyanova_ble import client as client_module

ADDRESS = "AA:BB:CC:DD:EE:FF"

# Replies to commands that take a value, built from the value sent.
SET_COMMANDS: dict[str, Callable[[str], str]] = {
    "set temp ": lambda value: value,
    "set unit ": lambda value: value,
    "set timer ": lambda value: value,
    "cal ": lambda value: f"cal {value}",
}


class FakeCooker:
    """Answer commands the way the cooker does, in notifications of 20 bytes."""

    def __init__(self) -> None:
        """Initialize the fake cooker."""
        self.replies: dict[str, str | None] = {
            "status": "running",
            "read unit": "c",
            "read set temp": "56.5",
            "read temp": "55.9",
            "read timer": "42 running",
            "read cal": "0.0",
            "version": "ver 2.7.6",
            "get id card": "anova f56-0123456789a",
            "start": "start",
            "stop": "stop",
            "start time": "start time",
            "stop time": "stop time",
            "clear alarm": "clear alarm",
        }
        # Replies to send instead of echoing the value, keyed by command prefix.
        self.set_replies: dict[str, str] = {}
        self.chunk_size = 20
        self.written: list[str] = []
        self.notify: Callable[[object, bytearray], None] | None = None
        self.disconnected: Callable[[object], None] | None = None
        self.connect = MagicMock()
        self.client = MagicMock()
        self.client.is_connected = True
        self.client.start_notify = AsyncMock(side_effect=self._start_notify)
        self.client.write_gatt_char = AsyncMock(side_effect=self._write)
        self.client.disconnect = AsyncMock(side_effect=self._disconnect)

    async def _start_notify(
        self, uuid: str, callback: Callable[[object, bytearray], None]
    ) -> None:
        assert uuid == CHARACTERISTIC_UUID
        self.notify = callback

    def _reply(self, command: str) -> str | None:
        for prefix, build in SET_COMMANDS.items():
            if command.startswith(prefix):
                return self.set_replies.get(prefix) or build(
                    command.removeprefix(prefix)
                )
        return self.replies[command]

    async def _write(self, uuid: str, data: bytes, response: bool) -> None:
        assert uuid == CHARACTERISTIC_UUID
        assert response is False
        text = data.decode()
        assert text.endswith("\r")
        command = text[:-1]
        self.written.append(command)
        reply = self._reply(command)
        if reply is None:
            return
        assert self.notify is not None
        payload = f"{reply}\r".encode()
        for start in range(0, len(payload), self.chunk_size):
            asyncio.get_running_loop().call_soon(
                self.notify, None, bytearray(payload[start : start + self.chunk_size])
            )

    async def _disconnect(self) -> None:
        self.client.is_connected = False


@pytest.fixture
def cooker() -> Generator[FakeCooker]:
    """Patch connecting to return a fake cooker."""
    fake = FakeCooker()

    async def _connect(
        _client_class: type,
        _device: object,
        _name: str,
        disconnected_callback: Callable[[object], None],
        **kwargs: object,
    ) -> MagicMock:
        fake.disconnected = disconnected_callback
        fake.client.is_connected = True
        return fake.client

    with (
        patch.object(
            client_module, "establish_connection", side_effect=_connect
        ) as connect,
        patch.object(client_module, "CONNECT_SETTLE", 0),
    ):
        fake.connect = connect
        yield fake


@pytest.fixture
def anova() -> AnovaBLE:
    """Return a client for the fake cooker."""
    return AnovaBLE(BLEDevice(ADDRESS, "Anova", None))
