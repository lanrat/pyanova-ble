"""Bluetooth client for the original Anova Precision Cooker.

The cooker exposes one characteristic: ASCII commands ending in a carriage
return are written to it, and replies end in a carriage return too. A reply
longer than 20 bytes is split over several notifications. Replies do not name
the command they answer, so commands are sent one at a time under a lock.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    BleakNotFoundError,
    establish_connection,
)

from .const import CHARACTERISTIC_UUID
from .exceptions import AnovaBLEError, AnovaBLENotRunningError, AnovaBLERejectedError
from .models import AnovaDeviceInfo, AnovaState, AnovaStatus, TemperatureUnit

_LOGGER = logging.getLogger(__name__)

COMMAND_TIMEOUT = 5.0
# The cooker drops a command written too soon after subscribing; 0.5 s was
# reliable on hardware, so wait twice that.
CONNECT_SETTLE = 1.0

CMD_STATUS = "status"
CMD_READ_UNIT = "read unit"
CMD_READ_TARGET_TEMP = "read set temp"
CMD_READ_CURRENT_TEMP = "read temp"
CMD_READ_TIMER = "read timer"
CMD_READ_CALIBRATION = "read cal"
CMD_READ_VERSION = "version"
CMD_READ_ID_CARD = "get id card"
CMD_SET_TARGET_TEMP = "set temp {}"
CMD_SET_UNIT = "set unit {}"
CMD_SET_TIMER = "set timer {}"
CMD_SET_CALIBRATION = "cal {}"
CMD_START = "start"
CMD_STOP = "stop"
CMD_START_TIMER = "start time"
CMD_STOP_TIMER = "stop time"
CMD_CLEAR_ALARM = "clear alarm"

# Reply of the first Bluetooth model to a command it does not know.
REPLY_INVALID_COMMAND = "Invalid Command"


def _convert(
    value: float, from_unit: TemperatureUnit, to_unit: TemperatureUnit
) -> float:
    if from_unit is to_unit:
        return value
    if to_unit is TemperatureUnit.FAHRENHEIT:
        return value * 9 / 5 + 32
    return (value - 32) * 5 / 9


def _is_number(reply: str) -> bool:
    try:
        float(reply)
    except ValueError:
        return False
    return True


def _parse_float(reply: str) -> float:
    try:
        return float(reply)
    except ValueError as err:
        raise AnovaBLEError(f"Unexpected reply, expected a number: {reply!r}") from err


def _parse_int(reply: str) -> int:
    try:
        return int(reply)
    except ValueError as err:
        raise AnovaBLEError(
            f"Unexpected reply, expected a whole number: {reply!r}"
        ) from err


def _parse_prefixed(reply: str, prefix: str) -> str:
    if not reply.startswith(prefix):
        raise AnovaBLEError(f"Unexpected reply, expected {prefix!r}: {reply!r}")
    return reply.removeprefix(prefix)


def _parse_optional_prefixed(reply: str, prefix: str) -> str | None:
    """Parse a prefixed reply; None when the cooker lacks the command."""
    if reply == REPLY_INVALID_COMMAND:
        return None
    return _parse_prefixed(reply, prefix)


def _parse_status(reply: str) -> AnovaStatus | None:
    # A unit or a number answers another command: replies are out of step.
    if reply.lower() in TemperatureUnit or _is_number(reply):
        raise AnovaBLEError(f"Unexpected status reply: {reply!r}")
    try:
        return AnovaStatus(reply)
    except ValueError:
        _LOGGER.debug("Unknown status %r", reply)
        return None


def _parse_unit(reply: str) -> TemperatureUnit:
    try:
        return TemperatureUnit(reply.lower())
    except ValueError as err:
        raise AnovaBLEError(f"Unexpected unit reply: {reply!r}") from err


def _parse_timer(reply: str) -> tuple[int, bool]:
    """Parse e.g. "42 running" into minutes left and whether it runs."""
    minutes, _, state = reply.partition(" ")
    if state not in ("running", "stopped"):
        raise AnovaBLEError(f"Unexpected timer reply: {reply!r}")
    return _parse_int(minutes), state == "running"


def _expect_echo(reply: str, command: str) -> None:
    if reply != command:
        raise AnovaBLEError(f"Unexpected reply to {command!r}: {reply!r}")


class AnovaBLE:
    """Talk to an Anova Precision Cooker over Bluetooth."""

    def __init__(self, ble_device: BLEDevice) -> None:
        """Initialize the client."""
        self._ble_device = ble_device
        self._client: BleakClientWithServiceCache | None = None
        self._lock = asyncio.Lock()
        self._reply: asyncio.Future[str] | None = None
        self._reply_buffer = bytearray()

    @property
    def address(self) -> str:
        """Return the Bluetooth address of the cooker."""
        return self._ble_device.address

    @property
    def is_connected(self) -> bool:
        """Return whether a connection to the cooker is open."""
        return self._client is not None and self._client.is_connected

    def set_ble_device(self, ble_device: BLEDevice) -> None:
        """Update the device used for the next connection, e.g. a closer proxy."""
        self._ble_device = ble_device

    async def async_get_state(self) -> AnovaState:
        """Read the status, unit, temperatures, timer and calibration."""
        async with self._session():
            status = _parse_status(await self._async_command(CMD_STATUS))
            unit = _parse_unit(await self._async_command(CMD_READ_UNIT))
            target = _parse_float(await self._async_command(CMD_READ_TARGET_TEMP))
            current = _parse_float(await self._async_command(CMD_READ_CURRENT_TEMP))
            timer_minutes, timer_running = _parse_timer(
                await self._async_command(CMD_READ_TIMER)
            )
            calibration = _parse_float(await self._async_command(CMD_READ_CALIBRATION))
        return AnovaState(
            status=status,
            unit=unit,
            target_temperature=target,
            current_temperature=current,
            timer_minutes=timer_minutes,
            timer_running=timer_running,
            calibration=calibration,
        )

    async def async_get_device_info(self) -> AnovaDeviceInfo:
        """Read the firmware version and serial number.

        Either is None on cookers that do not know the command for it.
        """
        async with self._session():
            version = _parse_optional_prefixed(
                await self._async_command(CMD_READ_VERSION), "ver "
            )
            serial = _parse_optional_prefixed(
                await self._async_command(CMD_READ_ID_CARD), "anova "
            )
        return AnovaDeviceInfo(firmware_version=version, serial_number=serial)

    async def async_start(self) -> None:
        """Start cooking; this also starts the last timer set, if any."""
        await self._async_echo_command(CMD_START)

    async def async_stop(self) -> None:
        """Stop cooking; this resets the time left on the timer."""
        await self._async_echo_command(CMD_STOP)

    async def async_set_target_temperature(
        self, temperature: float, unit: TemperatureUnit
    ) -> None:
        """Set the target temperature, given in ``unit``.

        Raises AnovaBLERejectedError when the cooker keeps its old target,
        which it does for values outside its range.
        """
        async with self._session():
            device_unit = _parse_unit(await self._async_command(CMD_READ_UNIT))
            value = f"{_convert(temperature, unit, device_unit):.1f}"
            reply = _parse_float(
                await self._async_command(CMD_SET_TARGET_TEMP.format(value))
            )
        if reply != float(value):
            raise AnovaBLERejectedError(
                f"Cooker kept {reply} instead of {value} {device_unit}"
            )

    async def async_set_unit(self, unit: TemperatureUnit) -> None:
        """Switch the cooker's unit; it converts its target temperature."""
        async with self._session():
            reply = _parse_unit(await self._async_command(CMD_SET_UNIT.format(unit)))
        if reply is not unit:
            raise AnovaBLERejectedError(f"Cooker kept unit {reply} instead of {unit}")

    async def async_start_timer(self, minutes: int | None = None) -> None:
        """Start the timer, from ``minutes`` or where it was paused.

        The timer counts down while cooking and does not stop the cooker when
        it reaches zero. The cooker keeps the duration and starts it again
        with every async_start(). Raises AnovaBLENotRunningError when not
        cooking, since the cooker ignores the timer then.
        """
        set_minutes: int | None = None
        async with self._session():
            status = _parse_status(await self._async_command(CMD_STATUS))
            if status is AnovaStatus.RUNNING and minutes is not None:
                set_minutes = _parse_int(
                    await self._async_command(CMD_SET_TIMER.format(minutes))
                )
            if status is AnovaStatus.RUNNING and set_minutes == minutes:
                _expect_echo(
                    await self._async_command(CMD_START_TIMER), CMD_START_TIMER
                )
        if status is not AnovaStatus.RUNNING:
            raise AnovaBLENotRunningError("The timer only runs while cooking")
        if set_minutes != minutes:
            raise AnovaBLERejectedError(
                f"Cooker set the timer to {set_minutes} instead of {minutes}"
            )

    async def async_stop_timer(self) -> None:
        """Pause the timer; cooking continues."""
        await self._async_echo_command(CMD_STOP_TIMER)

    async def async_clear_alarm(self) -> None:
        """Clear an alarm such as low water."""
        await self._async_echo_command(CMD_CLEAR_ALARM)

    async def async_set_calibration(self, offset: float) -> None:
        """Set the temperature calibration offset.

        Raises AnovaBLERejectedError when the cooker keeps its old offset,
        which it does for values outside its range.
        """
        value = f"{offset:.1f}"
        async with self._session():
            reply = _parse_float(
                _parse_prefixed(
                    await self._async_command(CMD_SET_CALIBRATION.format(value)),
                    "cal ",
                )
            )
        if reply != float(value):
            raise AnovaBLERejectedError(
                f"Cooker kept calibration {reply} instead of {value}"
            )

    async def async_disconnect(self) -> None:
        """Close the connection, freeing the Bluetooth connection slot."""
        async with self._lock:
            await self._async_disconnect()

    async def _async_echo_command(self, command: str) -> None:
        async with self._session():
            _expect_echo(await self._async_command(command), command)

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[None]:
        """Hold the lock; after any error, drop the connection.

        A missing or unexpected reply means later replies may answer earlier
        commands, so the next command starts on a fresh connection.
        """
        async with self._lock:
            try:
                yield
            except AnovaBLEError:
                await self._async_disconnect()
                raise

    async def _async_disconnect(self) -> None:
        client, self._client = self._client, None
        if client is None:
            return
        # Also after the link was lost, to release the client's D-Bus
        # connection and notification subscription.
        try:
            await client.disconnect()
        except (BleakError, TimeoutError):
            _LOGGER.debug("%s: error while disconnecting", self.address)

    async def _async_ensure_connected(self) -> BleakClientWithServiceCache:
        if self._client is not None:
            if self._client.is_connected:
                return self._client
            await self._async_disconnect()
        try:
            client = await establish_connection(
                BleakClientWithServiceCache,
                self._ble_device,
                self._ble_device.name or self.address,
                self._handle_disconnect,
                ble_device_callback=lambda: self._ble_device,
            )
        except (BleakNotFoundError, BleakError, TimeoutError) as err:
            raise AnovaBLEError(f"Could not connect to {self.address}: {err}") from err
        try:
            await client.start_notify(CHARACTERISTIC_UUID, self._handle_notify)
        except (BleakError, TimeoutError) as err:
            await client.disconnect()
            raise AnovaBLEError(
                f"Could not subscribe to {self.address}, not an Anova?: {err}"
            ) from err
        await asyncio.sleep(CONNECT_SETTLE)
        self._client = client
        return client

    async def _async_command(self, command: str) -> str:
        client = await self._async_ensure_connected()
        reply: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._reply = reply
        self._reply_buffer.clear()
        try:
            await client.write_gatt_char(
                CHARACTERISTIC_UUID, f"{command}\r".encode(), response=False
            )
            async with asyncio.timeout(COMMAND_TIMEOUT):
                text = await reply
        except (BleakError, TimeoutError) as err:
            raise AnovaBLEError(
                f"No reply from {self.address} to {command!r}: {err}"
            ) from err
        finally:
            self._reply = None
        _LOGGER.debug("%s: %r -> %r", self.address, command, text)
        return text

    def _handle_notify(self, _sender: object, data: bytearray) -> None:
        if self._reply is None or self._reply.done():
            _LOGGER.debug("%s: unexpected notification %r", self.address, data)
            return
        self._reply_buffer += data
        if self._reply_buffer.endswith(b"\r"):
            self._reply.set_result(self._reply_buffer.decode(errors="replace").strip())

    def _handle_disconnect(self, _client: object) -> None:
        _LOGGER.debug("%s: disconnected", self.address)
        if self._reply is not None and not self._reply.done():
            self._reply.set_exception(BleakError("Disconnected"))
