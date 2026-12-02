"""The rules of the representation model as plain functions, so the live twin, twin.learn and offline checks share them.

All thresholds that depend on the data come from twin.learn (training period only); the constants here are design
choices.
"""
from datetime import timedelta

import numpy as np

STATES = ["producing", "idle", "curtailed", "stopped", "fault", "no data"]

# Power curve (twin.learn)
CURVE_BIN = 0.5  # m/s
CURVE_MIN_ROWS = 20  # a wind speed bin needs this many rows of normal operation to be part of the curve
EXPECTED_MIN_KW = 100.0  # below this expected power the performance ratio is mostly noise, so it is not computed
RATIO_WINDOW = timedelta(hours=1)
RATIO_MIN_STEPS = 4  # steps of the hour the performance ratio needs

# Stop categories (IEC 61400-25). Only a forced outage is the turbine itself failing; the others stop a healthy turbine.
FAULT_CATEGORIES = {"Forced outage"}
STOP_LABELS = {"Out of Electrical Specification": "grid", "Out of Environmental Specification": "environment"}

# A turbine without power while the wind is this far above cut-in is stopped, even without a Stop event.
STOP_WIND_MARGIN = 1.5  # m/s
# A state inferred from power and wind must hold this many steps in a row before the turbine changes to it, so it
# does not flicker. A state from a status event (or the end of one) applies at once.
HOLD_STEPS = 2

# Curtailment is only taken from Curtailment events. The training period has no logged curtailment, so a rule that
# infers it from power and wind could not be designed or checked without looking at the replay period.

# Temperature margin: how far a temperature is below the highest normal value of training (twin.learn).
MARGIN_SIGNALS = {"gearbox": "gear_oil_temp", "gear_bearing": "gear_bearing_temp", "generator_bearing": "gen_bearing_temp"}

# Suspect readings: kept as the current value (they may be real), but warned about and not used by the ML model.
# A temperature that does not change at all while the turbine produces is a stuck sensor; in training it never
# stayed the same for more than 3 steps (ambient 13).
FROZEN_STEPS = {"gear_oil_temp": 6, "gear_bearing_temp": 6, "gen_bearing_temp": 6, "ambient_temp": 18, "rotor_speed": 6}
FROZEN_MIN_KW = 100.0
WIND_DEVIATION_WINDOW = timedelta(hours=1)
WIND_DEVIATION_MIN_STEPS = 4  # steps of the hour the mean deviation needs
WIND_MIN_OTHERS = 2  # other turbines with a wind reading needed for the farm median
CONTRADICTION = {"power_above": 500.0, "rotor_below": 5.0}  # power without a turning rotor


def expected_power(wind: float, curve: dict) -> float:
    return float(np.interp(wind, curve["wind"], curve["power"]))


def performance_ratio(powers: list[float], expected: list[float]) -> float | None:
    """Actual over expected energy of the steps of the last hour with enough expected power."""
    pairs = [(p, e) for p, e in zip(powers, expected) if e >= EXPECTED_MIN_KW]
    if len(pairs) < RATIO_MIN_STEPS:
        return None
    return sum(p for p, _ in pairs) / sum(e for _, e in pairs)


def event_state(events: list[dict]) -> tuple[str, str] | None:
    """The state set by the active status events, if any: a Stop wins over a Curtailment."""
    stops = [e for e in events if e["status"] == "Stop"]
    faults = [e for e in stops if e.get("iec_category") in FAULT_CATEGORIES]
    if faults:
        return "fault", f"Stop event: {faults[0]['message']}"
    if stops:
        stop = stops[0]
        label = STOP_LABELS.get(stop.get("iec_category"))
        detail = stop["message"] or stop.get("iec_category") or "no message"
        return "stopped", f"Stop event ({label}): {detail}" if label else f"Stop event: {detail}"
    curtailments = [e for e in events if e["status"] == "Curtailment"]
    if curtailments:
        return "curtailed", f"Curtailment event: {curtailments[0]['message']}"
    return None


def power_state(power: float, wind: float | None, cut_in: float | None) -> tuple[str, str]:
    """The state from power and wind speed alone, when no event sets it."""
    if power > 0:
        return "producing", ""
    if wind is None:
        return "idle", "no power, wind speed unknown"
    if cut_in is not None and wind >= cut_in + STOP_WIND_MARGIN:
        return "stopped", f"no power at {wind:.1f} m/s; no event logged"
    return "idle", f"wind {wind:.1f} m/s, too low to produce"


class StateMachine:
    """The state of one turbine with its reason; a power-based change must hold HOLD_STEPS steps."""

    def __init__(self):
        self.state = "no data"
        self.reason = ""
        self.from_event = False
        self.pending: str | None = None
        self.pending_steps = 0

    def update(self, state: str, reason: str, from_event: bool) -> str | None:
        """Feed the state inferred for one step. Returns the previous state if the state changed."""
        if state == self.state:
            self.pending, self.reason, self.from_event = None, reason, from_event
            return None
        # No hold when an event sets the state, when it ends, or to and from "no data" (staleness already waited).
        immediate = from_event or self.from_event or "no data" in (state, self.state)
        if not immediate:
            self.pending_steps = self.pending_steps + 1 if state == self.pending else 1
            self.pending = state
            if self.pending_steps < HOLD_STEPS:
                return None
        previous = self.state
        self.state, self.reason, self.from_event, self.pending = state, reason, from_event, None
        return previous


def frozen(readings: list[tuple], powers: dict, steps: int, step: timedelta = timedelta(minutes=10)) -> bool:
    """True if the last `steps` readings (time, value) are on consecutive steps, all equal, while producing."""
    if len(readings) < steps:
        return False
    last = readings[-steps:]
    times = [t for t, _ in last]
    return (len({v for _, v in last}) == 1
            and all(b - a == step for a, b in zip(times, times[1:]))
            and all(powers.get(t, 0) > FROZEN_MIN_KW for t in times))


def contradiction(power: float | None, rotor: float | None) -> bool:
    return (power is not None and rotor is not None
            and power > CONTRADICTION["power_above"] and rotor < CONTRADICTION["rotor_below"])
