"""Test the Anova Bluetooth client against a fake cooker."""

import asyncio
from collections.abc import Awaitable, Callable
from unittest.mock import patch

import pytest
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError

from pyanova_ble import (
    AnovaBLE,
    AnovaBLEError,
    AnovaBLENotRunningError,
    AnovaBLERejectedError,
    AnovaDeviceInfo,
    AnovaState,
    AnovaStatus,
    TemperatureUnit,
)
from pyanova_ble import client as client_module

from .conftest import ADDRESS, FakeCooker


async def test_get_state(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test reading the state, reusing one connection."""
    state = await anova.async_get_state()
    assert state == AnovaState(
        status=AnovaStatus.RUNNING,
        unit=TemperatureUnit.CELSIUS,
        target_temperature=56.5,
        current_temperature=55.9,
        timer_minutes=42,
        timer_running=True,
        calibration=0.0,
    )
    assert state.running

    cooker.replies["status"] = "stopped"
    cooker.replies["read unit"] = "F"
    cooker.replies["read timer"] = "0 stopped"
    state = await anova.async_get_state()
    assert state.status is AnovaStatus.STOPPED
    assert not state.running
    assert state.unit is TemperatureUnit.FAHRENHEIT
    assert state.timer_running is False
    assert cooker.connect.call_count == 1
    assert anova.is_connected
    assert anova.address == ADDRESS


@pytest.mark.parametrize(
    ("reply", "status"),
    [
        pytest.param("low water", AnovaStatus.LOW_WATER, id="low_water"),
        pytest.param("power loss", AnovaStatus.POWER_LOSS, id="power_loss"),
        pytest.param("heater error", AnovaStatus.HEATER_ERROR, id="heater_error"),
        pytest.param(
            "user change parameter",
            AnovaStatus.USER_CHANGE_PARAMETER,
            id="user_change_parameter",
        ),
        pytest.param("overheated", None, id="unknown"),
    ],
)
async def test_alarm_status(
    cooker: FakeCooker, anova: AnovaBLE, reply: str, status: AnovaStatus | None
) -> None:
    """Test alarms and unknown statuses read as not running."""
    cooker.replies["status"] = reply
    state = await anova.async_get_state()
    assert state.status is status
    assert not state.running


async def test_reply_split_over_notifications(
    cooker: FakeCooker, anova: AnovaBLE
) -> None:
    """Test a reply split over several notifications is joined."""
    cooker.chunk_size = 3
    state = await anova.async_get_state()
    assert state.running
    assert state.target_temperature == 56.5


async def test_get_device_info(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test reading the firmware version and serial number."""
    assert await anova.async_get_device_info() == AnovaDeviceInfo(
        firmware_version="2.7.6", serial_number="f56-0123456789a"
    )


async def test_get_device_info_unknown_command(
    cooker: FakeCooker, anova: AnovaBLE
) -> None:
    """Test the first Bluetooth model, which rejects these commands."""
    cooker.replies["version"] = "Invalid Command"
    cooker.replies["get id card"] = "Invalid Command"
    assert await anova.async_get_device_info() == AnovaDeviceInfo(
        firmware_version=None, serial_number=None
    )
    assert anova.is_connected


@pytest.mark.parametrize(
    ("method", "commands"),
    [
        pytest.param("async_start", ["start"], id="start"),
        pytest.param("async_stop", ["stop"], id="stop"),
        pytest.param("async_stop_timer", ["stop time"], id="stop_timer"),
        pytest.param("async_clear_alarm", ["clear alarm"], id="clear_alarm"),
    ],
)
async def test_echo_commands(
    cooker: FakeCooker, anova: AnovaBLE, method: str, commands: list[str]
) -> None:
    """Test commands the cooker answers by repeating them."""
    await getattr(anova, method)()
    assert cooker.written == commands


@pytest.mark.parametrize(
    ("device_unit", "temperature", "unit", "command"),
    [
        pytest.param("c", 60.0, TemperatureUnit.CELSIUS, "set temp 60.0", id="c"),
        pytest.param("f", 60.0, TemperatureUnit.CELSIUS, "set temp 140.0", id="c_to_f"),
        pytest.param(
            "c", 140.0, TemperatureUnit.FAHRENHEIT, "set temp 60.0", id="f_to_c"
        ),
    ],
)
async def test_set_target_temperature(
    cooker: FakeCooker,
    anova: AnovaBLE,
    device_unit: str,
    temperature: float,
    unit: TemperatureUnit,
    command: str,
) -> None:
    """Test the target is converted to the unit the cooker is set to."""
    cooker.replies["read unit"] = device_unit
    await anova.async_set_target_temperature(temperature, unit)
    assert cooker.written == ["read unit", command]


async def test_set_unit(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test switching the unit."""
    await anova.async_set_unit(TemperatureUnit.FAHRENHEIT)
    assert cooker.written == ["set unit f"]


async def test_set_calibration(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test setting the calibration offset."""
    await anova.async_set_calibration(-1.25)
    assert cooker.written == ["cal -1.2"]


@pytest.mark.parametrize(
    ("minutes", "commands"),
    [
        pytest.param(90, ["status", "set timer 90", "start time"], id="new"),
        pytest.param(None, ["status", "start time"], id="resume"),
    ],
)
async def test_start_timer(
    cooker: FakeCooker, anova: AnovaBLE, minutes: int | None, commands: list[str]
) -> None:
    """Test starting a new timer or resuming a paused one."""
    await anova.async_start_timer(minutes)
    assert cooker.written == commands


async def test_start_timer_not_running(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test the timer is not started while not cooking."""
    cooker.replies["status"] = "stopped"
    with pytest.raises(AnovaBLENotRunningError):
        await anova.async_start_timer(90)
    assert cooker.written == ["status"]
    assert anova.is_connected


@pytest.mark.parametrize(
    ("prefix", "reply", "call", "match"),
    [
        pytest.param(
            "set temp ",
            "56.5",
            lambda a: a.async_set_target_temperature(150.0, TemperatureUnit.CELSIUS),
            "kept 56.5",
            id="temperature",
        ),
        pytest.param(
            "set unit ",
            "c",
            lambda a: a.async_set_unit(TemperatureUnit.FAHRENHEIT),
            "kept unit c",
            id="unit",
        ),
        pytest.param(
            "set timer ",
            "6000",
            lambda a: a.async_start_timer(9999),
            "6000 instead of 9999",
            id="timer",
        ),
        pytest.param(
            "cal ",
            "cal 9.9",
            lambda a: a.async_set_calibration(12.0),
            "kept calibration 9.9",
            id="calibration",
        ),
    ],
)
async def test_value_rejected(
    cooker: FakeCooker,
    anova: AnovaBLE,
    prefix: str,
    reply: str,
    call: Callable[[AnovaBLE], Awaitable[object]],
    match: str,
) -> None:
    """Test the cooker keeping its old value raises, keeping the connection."""
    cooker.set_replies[prefix] = reply
    with pytest.raises(AnovaBLERejectedError, match=match):
        await call(anova)
    assert anova.is_connected


@pytest.mark.parametrize(
    ("command", "reply", "call"),
    [
        pytest.param("status", "c", lambda a: a.async_get_state(), id="status_unit"),
        pytest.param(
            "status", "56.5", lambda a: a.async_get_state(), id="status_number"
        ),
        pytest.param("read unit", "x", lambda a: a.async_get_state(), id="unit"),
        pytest.param(
            "read temp", "low water", lambda a: a.async_get_state(), id="temperature"
        ),
        pytest.param("read timer", "42", lambda a: a.async_get_state(), id="timer"),
        pytest.param(
            "read timer", "x running", lambda a: a.async_get_state(), id="timer_minutes"
        ),
        pytest.param(
            "version", "stopped", lambda a: a.async_get_device_info(), id="version"
        ),
        pytest.param("start", "stopped", lambda a: a.async_start(), id="start"),
    ],
)
async def test_unexpected_reply(
    cooker: FakeCooker,
    anova: AnovaBLE,
    command: str,
    reply: str,
    call: Callable[[AnovaBLE], Awaitable[object]],
) -> None:
    """Test an out-of-step reply raises and drops the connection."""
    cooker.replies[command] = reply
    with pytest.raises(AnovaBLEError, match="Unexpected"):
        await call(anova)
    cooker.client.disconnect.assert_awaited_once()
    assert not anova.is_connected


async def test_calibration_reply_without_prefix(
    cooker: FakeCooker, anova: AnovaBLE
) -> None:
    """Test a calibration reply that does not start with "cal " raises."""
    cooker.set_replies["cal "] = "running"
    with pytest.raises(AnovaBLEError, match="Unexpected"):
        await anova.async_set_calibration(1.0)
    assert not anova.is_connected


async def test_timer_reply_not_a_number(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test a set timer reply that is not a number raises."""
    cooker.set_replies["set timer "] = "stopped"
    with pytest.raises(AnovaBLEError, match="whole number"):
        await anova.async_start_timer(5)
    assert not anova.is_connected


async def test_lost_link_released_before_reconnect(
    cooker: FakeCooker, anova: AnovaBLE
) -> None:
    """Test a client whose link dropped is disconnected before connecting again."""
    await anova.async_start()
    cooker.client.is_connected = False
    await anova.async_stop()
    cooker.client.disconnect.assert_awaited_once()
    assert cooker.connect.call_count == 2


async def test_no_reply_disconnects(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test a missing reply closes the connection so a late one is not misread."""
    cooker.replies["status"] = None
    with (
        patch.object(client_module, "COMMAND_TIMEOUT", 0),
        pytest.raises(AnovaBLEError, match="No reply"),
    ):
        await anova.async_get_state()
    cooker.client.disconnect.assert_awaited_once()
    assert not anova.is_connected


async def test_disconnect_while_waiting(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test losing the connection while waiting for a reply raises."""
    cooker.replies["status"] = None
    task = asyncio.create_task(anova.async_get_state())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert cooker.disconnected is not None
    cooker.client.is_connected = False
    cooker.disconnected(None)
    with pytest.raises(AnovaBLEError, match="Disconnected"):
        await task


async def test_unexpected_notification_ignored(
    cooker: FakeCooker, anova: AnovaBLE
) -> None:
    """Test a notification with no command waiting is ignored."""
    await anova.async_start()
    assert cooker.notify is not None
    cooker.notify(None, bytearray(b"stray\r"))
    assert cooker.disconnected is not None
    cooker.disconnected(None)


@pytest.mark.parametrize(
    "error", [BleakError("boom"), TimeoutError()], ids=["bleak", "timeout"]
)
async def test_connect_error(
    cooker: FakeCooker, anova: AnovaBLE, error: Exception
) -> None:
    """Test a failed connection raises."""
    cooker.connect.side_effect = error
    with pytest.raises(AnovaBLEError, match="Could not connect"):
        await anova.async_start()


async def test_subscribe_error(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test a device without the Anova characteristic raises and is released."""
    cooker.client.start_notify.side_effect = BleakError("no characteristic")
    with pytest.raises(AnovaBLEError, match="not an Anova"):
        await anova.async_start()
    cooker.client.disconnect.assert_awaited_once()


async def test_disconnect(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test disconnecting, including errors and when never connected."""
    await anova.async_disconnect()
    cooker.client.disconnect.assert_not_called()

    await anova.async_start()
    cooker.client.disconnect.side_effect = BleakError("boom")
    await anova.async_disconnect()
    assert not anova.is_connected


async def test_set_ble_device_used_for_next_connection(
    cooker: FakeCooker, anova: AnovaBLE
) -> None:
    """Test a newer device, e.g. via a closer proxy, is used to reconnect."""
    new_device = BLEDevice(ADDRESS, "Anova", None)
    anova.set_ble_device(new_device)
    await anova.async_start()
    assert cooker.connect.call_args.args[1] is new_device
    assert cooker.connect.call_args.kwargs["ble_device_callback"]() is new_device
