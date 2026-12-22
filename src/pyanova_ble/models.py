"""Data read from the cooker."""

from dataclasses import dataclass
from enum import StrEnum


class TemperatureUnit(StrEnum):
    """Temperature unit the cooker is set to."""

    CELSIUS = "c"
    FAHRENHEIT = "f"


class AnovaStatus(StrEnum):
    """What the cooker reports as its status."""

    RUNNING = "running"
    STOPPED = "stopped"
    # Alarms; the cooker is not heating while one is shown.
    LOW_WATER = "low water"
    POWER_LOSS = "power loss"
    # Listed by the Anova app but not seen on hardware yet.
    HEATER_ERROR = "heater error"
    USER_CHANGE_PARAMETER = "user change parameter"


@dataclass(frozen=True, slots=True)
class AnovaState:
    """State read from the cooker, with temperatures in its own unit."""

    # None when the cooker reports a status this library does not know.
    status: AnovaStatus | None
    unit: TemperatureUnit
    target_temperature: float
    current_temperature: float
    # Minutes left; 0 until a timer is started.
    timer_minutes: int
    timer_running: bool
    calibration: float

    @property
    def running(self) -> bool:
        """Return whether the cooker is cooking."""
        return self.status is AnovaStatus.RUNNING


@dataclass(frozen=True, slots=True)
class AnovaDeviceInfo:
    """Details of the cooker that do not change."""

    # None when the cooker does not know the command, like the first model.
    firmware_version: str | None
    serial_number: str | None
