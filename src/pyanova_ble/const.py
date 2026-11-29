"""Constants of the Anova Precision Cooker's Bluetooth protocol."""

SERVICE_UUID = "0000ffe0-0000-1000-8000-00805f9b34fb"
CHARACTERISTIC_UUID = "0000ffe1-0000-1000-8000-00805f9b34fb"
# The cooker advertises exactly this name.
LOCAL_NAME = "Anova"

# Target temperatures the cooker accepts; the °C maximum is lower than the
# °F maximum converted.
MIN_TEMP_C = 0.0
MAX_TEMP_C = 99.5
MIN_TEMP_F = 32.0
MAX_TEMP_F = 211.8

TIMER_MAX_MINUTES = 6000

# The calibration offset keeps its value when the unit changes, so its unit
# is not known.
MIN_CALIBRATION = -9.9
MAX_CALIBRATION = 9.9
