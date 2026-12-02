"""Shared settings for preprocessing: signal names, periods and valid ranges."""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "kelmarsh"
OUT_DIR = PROJECT_ROOT / "data" / "processed"

TURBINES = [1, 2, 3, 4, 5, 6]
FREQ = "10min"

# Raw SCADA column -> signal name (also the MQTT topic suffix).
SIGNALS = {
    "Wind speed (m/s)": "wind_speed",
    "Power (kW)": "power",
    "Rotor speed (RPM)": "rotor_speed",
    "Blade angle (pitch position) A (°)": "pitch_angle",
    "Nacelle position (°)": "nacelle_direction",
    "Gear oil temperature (°C)": "gear_oil_temp",
    "Generator bearing front temperature (°C)": "gen_bearing_temp",
    # The gearbox's front bearing: it reads ~84 °C when the log has "High temp. gear bearing 1" (WT6, 2021).
    # "Rotor bearing temp" is the main bearing (~28 °C).
    "Front bearing temperature (°C)": "gear_bearing_temp",
    "Nacelle ambient temperature (°C)": "ambient_temp",
}
SIGNAL_NAMES = list(SIGNALS.values())
TIMESTAMP_COLUMN = "# Date and time"

# Values outside [low, high] are not valid operating readings. They are kept in the data, like in a real system,
# and counted in the quality report; the twin uses these limits to raise warnings.
# Rotor speed above the limit is a sensor glitch. Pitch outside the limit is real but only occurs on a
# stopped turbine (on-site work and tests, WT5 past its 95° limit switch), which the status log records.
VALID_RANGES = {
    "wind_speed": (0.0, 40.0),
    "power": (-50.0, 2200.0),
    "rotor_speed": (0.0, 17.0),
    "pitch_angle": (-5.0, 95.0),
    "nacelle_direction": (0.0, 360.0),
    "gear_oil_temp": (-30.0, 100.0),
    "gen_bearing_temp": (-30.0, 120.0),
    "gear_bearing_temp": (-30.0, 120.0),
    "ambient_temp": (-30.0, 50.0),
}

# Train / replay split (UTC, end exclusive). The ML model only sees the training period.
PERIODS = {
    "train": ("2016-05-03", "2021-01-01"),
    "replay": ("2021-01-01", "2023-01-01"),
}

# Raw status column -> output column.
STATUS_COLUMNS = {
    "Timestamp start": "start",
    "Timestamp end": "end",
    "Status": "status",
    "Code": "code",
    "Message": "message",
    "Comment": "comment",
    "Service contract category": "service_category",
    "IEC category": "iec_category",
}
# Status types that form the event stream by default; Informational is high volume.
EVENT_STATUSES = ["Stop", "Warning", "Curtailment", "Communication"]
