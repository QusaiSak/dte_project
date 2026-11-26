"""State of every turbine, driven by the replayed messages. All time logic uses data time, never the wall clock.

Per finished 10-minute step the twin works out, in this order: the relations between the turbines (wind direction,
wakes, how far each wind speed is from the rest of the farm), which readings are suspect, the ML health scores, the
operating state with its reason, and the derived variables.
"""
import statistics
from collections import deque
from datetime import datetime, timedelta

from ml.model import BASE_INPUTS, COMPONENTS, HISTORY, ComponentMonitor, NormalBehaviourModel, history, producing
from preprocessing.config import SIGNAL_NAMES, VALID_RANGES
from twin import rules
from twin.relations import Layout, circular_mean

STEP = timedelta(minutes=10)
STALE_AFTER = timedelta(minutes=30)  # 3 missed readings
RESTART_JUMP = timedelta(days=1)  # data time going back this far means a new replay has started
ON_SITE_WORDS = ("manual", "test")
KEEP = max(HISTORY, timedelta(hours=3))  # readings kept per signal: the ML windows and the frozen-sensor check


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def floor_step(time: datetime) -> datetime:
    return time.replace(minute=time.minute - time.minute % 10, second=0, microsecond=0)


def within(readings: deque, since: datetime, until: datetime) -> list[tuple[datetime, float]]:
    """The readings with since < time <= until."""
    return [(t, v) for t, v in readings if since < t <= until]


class Turbine:
    def __init__(self, number: int, models: dict[str, NormalBehaviourModel] | None = None, params: dict | None = None):
        self.number = number
        self.params = params  # this turbine's part of twin.json; None without it: no curve, margins or wind check
        self.latest: dict[str, float] = {}
        self.last_seen: dict[str, datetime] = {}
        self.active: dict[tuple, dict] = {}
        self.monitors = {c: ComponentMonitor((models or {}).get(c)) for c in COMPONENTS}
        self.recent: dict[str, deque[tuple[datetime, float]]] = {s: deque() for s in SIGNAL_NAMES}  # in-range only
        self.machine = rules.StateMachine()
        self.suspect: dict[str, str] = {}  # signal -> why its readings are suspect, for the current step
        self.wind_deviations: deque[tuple[datetime, float]] = deque()
        self.waked_by: list[int] | None = None
        self.derived: dict = {}

    def apply(self, time: datetime, message: dict) -> list[dict]:
        """Update from one message. Returns the records to store."""
        if message["signal"] == "status":
            return self._apply_status(time, message)
        return self._apply_reading(time, message["signal"], float(message["value"]))

    def _apply_status(self, time: datetime, message: dict) -> list[dict]:
        key = (message["status"], message["code"], message["message"])
        if message["value"] == "start":
            self.active[key] = message
        else:
            self.active.pop(key, None)
        return [{
            "measurement": "events",
            "tags": {"turbine": str(self.number), "status": message["status"], "edge": message["value"],
                     "code": str(message["code"])},
            "fields": {"message": message["message"] or "no message"},
            "time": time,
        }]

    def _apply_reading(self, time: datetime, signal: str, value: float) -> list[dict]:
        low, high = VALID_RANGES[signal]
        if not low <= value <= high:
            # Not used as the current value, so the signal counts as missing for this reading.
            return [self._warning(time, signal, value)]
        self.latest[signal] = value
        self.last_seen[signal] = time
        readings = self.recent[signal]
        readings.append((time, value))
        while readings[0][0] <= time - KEEP:
            readings.popleft()
        return [{"measurement": "sensor", "tags": {"turbine": str(self.number)}, "fields": {signal: value}, "time": time}]

    def _warning(self, time: datetime, signal: str, value: float) -> dict:
        on_site = [m["message"] for m in self.active.values()
                   if any(word in (m["message"] or "").lower() for word in ON_SITE_WORDS)]
        if on_site:
            severity, text = "low", f"{signal} = {value:g} out of range during on-site work ({on_site[0]})"
        else:
            severity, text = "warning", f"{signal} = {value:g} out of range, no on-site work active"
        return {
            "measurement": "warnings",
            "tags": {"turbine": str(self.number), "signal": signal, "severity": severity, "kind": "out of range"},
            "fields": {"value": value, "message": text},
            "time": time,
        }

    def is_stale(self, signal: str, step: datetime) -> bool:
        seen = self.last_seen.get(signal)
        return seen is None or step - seen >= STALE_AFTER

    def fresh(self, signal: str, step: datetime) -> float | None:
        return None if self.is_stale(signal, step) else self.latest[signal]

    def value_at(self, signal: str, time: datetime) -> float | None:
        for t, v in reversed(self.recent[signal]):
            if t == time:
                return v
            if t < time:
                return None
        return None

    def stopped(self) -> bool:
        return any(status == "Stop" for status, _, _ in self.active)

    def check_suspect(self, step: datetime) -> list[dict]:
        """Find the suspect readings of this step. Returns a warning when a signal turns suspect or recovers."""
        found = {}
        powers = dict(self.recent["power"])
        for signal, steps in rules.FROZEN_STEPS.items():
            readings = list(self.recent[signal])
            if rules.frozen(readings, powers, steps):
                found[signal] = f"{signal} stuck at {readings[-1][1]:g} for {steps * 10} min while producing"
        if rules.contradiction(self.value_at("power", step), self.value_at("rotor_speed", step)):
            text = f"power {self.value_at('power', step):.0f} kW with rotor at {self.value_at('rotor_speed', step):.1f} RPM"
            found.setdefault("power", text)
            found.setdefault("rotor_speed", text)
        deviations = [d for t, d in self.wind_deviations if t > step - rules.WIND_DEVIATION_WINDOW]
        if self.params and len(deviations) >= rules.WIND_DEVIATION_MIN_STEPS:
            mean = sum(deviations) / len(deviations)
            if mean > self.params["wind_deviation_limit"]:
                found["wind_speed"] = (f"wind speed {mean:.1f} m/s from the median of the other turbines over 1 h "
                                       f"(normal up to {self.params['wind_deviation_limit']:.1f}); anemometer?")
        records = [self._suspect_record(step, s, found[s], "start") for s in found if s not in self.suspect]
        records += [self._suspect_record(step, s, self.suspect[s], "end") for s in self.suspect if s not in found]
        self.suspect = found
        return records

    def _suspect_record(self, step: datetime, signal: str, text: str, edge: str) -> dict:
        return {
            "measurement": "warnings",
            "tags": {"turbine": str(self.number), "signal": signal, "severity": "suspect", "kind": "suspect",
                     "edge": edge},
            "fields": {"message": text if edge == "start" else f"{signal} back to normal ({text})"},
            "time": step,
        }

    def hour_pairs(self, step: datetime) -> tuple[list[float], list[float]]:
        """Power and expected power of the steps of the last hour that have both a power and a wind reading."""
        if not self.params:
            return [], []
        winds = dict(within(self.recent["wind_speed"], step - rules.RATIO_WINDOW, step))
        pairs = [(p, rules.expected_power(winds[t], self.params["power_curve"]))
                 for t, p in within(self.recent["power"], step - rules.RATIO_WINDOW, step) if t in winds]
        return [p for p, _ in pairs], [e for _, e in pairs]

    def infer(self, step: datetime) -> list[dict]:
        """Work out the state and derived variables of one finished step. Returns a record if the state changed."""
        power, wind = self.fresh("power", step), self.fresh("wind_speed", step)
        powers, expected = self.hour_pairs(step)
        derived = {}
        if wind is not None and self.params:
            derived["expected_power"] = rules.expected_power(wind, self.params["power_curve"])
        if self.params:
            for component, signal in rules.MARGIN_SIGNALS.items():
                if (value := self.fresh(signal, step)) is not None:
                    derived[f"{component}_margin"] = self.params["temperature_limit"][signal] - value

        if event := rules.event_state(list(self.active.values())):
            state, reason, from_event = *event, True
        elif power is None:
            state, reason, from_event = "no data", "power missing for 30 min", False
        else:
            state, reason = rules.power_state(power, wind, self.params["cut_in"] if self.params else None)
            from_event = False
        previous = self.machine.update(state, reason, from_event)

        if self.machine.state in ("producing", "curtailed") and "wind_speed" not in self.suspect:
            if (ratio := rules.performance_ratio(powers, expected)) is not None:
                derived["performance_ratio"] = ratio
        self.derived = derived
        if previous is None:
            return []
        return [{
            "measurement": "transitions",
            "tags": {"turbine": str(self.number)},
            "fields": {"from_state": previous, "to_state": self.machine.state, "reason": self.machine.reason},
            "time": step,
        }]

    def snapshot(self, step: datetime) -> dict:
        """The state record of one finished 10-minute step."""
        fields = {
            "state": self.machine.state,
            "state_reason": self.machine.reason,
            "stale": sum(self.is_stale(s, step) for s in SIGNAL_NAMES),
            "suspect_signals": ", ".join(sorted(self.suspect)),
            **self.derived,
        }
        if not self.is_stale("power", step):
            fields["power"] = self.latest["power"]
        if self.waked_by is not None:
            fields["waked"] = bool(self.waked_by)
            fields["waked_by"] = ", ".join(f"WT{t}" for t in self.waked_by)
        for component, monitor in self.monitors.items():
            fields[f"{component}_status"] = monitor.status
            if monitor.health is not None:
                fields[f"{component}_health"] = monitor.health
        return {"measurement": "state", "tags": {"turbine": str(self.number)}, "fields": fields, "time": step}

    def assess(self, step: datetime) -> list[dict]:
        """Score every component with a model for one finished step. Returns the records to store.

        A component is scored only when the inputs, its temperature and enough history are present and not suspect,
        and the turbine has produced for the last hour. Otherwise its status says why and its health score keeps its
        last value.
        """
        if all(m.model is None for m in self.monitors.values()):
            return []
        windows = history(self.recent, step)
        inputs_fresh = windows is not None and not any(self.is_stale(s, step) for s in BASE_INPUTS)
        records = []
        for component, monitor in self.monitors.items():
            if monitor.model is None:
                continue
            target = COMPONENTS[component]
            if not inputs_fresh or self.is_stale(target, step):
                monitor.skip("no data")
            elif any(s in self.suspect for s in BASE_INPUTS + [target]):
                monitor.skip("suspect data")
            elif not producing(windows["power_min_1h"]):
                monitor.skip("not producing")
            elif fields := monitor.score(step, {**self.latest, **windows}, self.latest[target], self.stopped()):
                records.append({
                    "measurement": "ml",
                    "tags": {"turbine": str(self.number), "component": component,
                             "model_version": monitor.model.version},
                    "fields": fields,
                    "time": step,
                })
        return records


class Farm:
    def __init__(self, turbines: list[int], models: dict[int, dict[str, NormalBehaviourModel]] | None = None,
                 params: dict | None = None, layout: Layout | None = None):
        self.numbers = turbines
        self.models = models or {}
        self.params = params
        self.layout = layout
        self._reset()

    def _reset(self) -> None:
        self.turbines = {n: Turbine(n, self.models.get(n), self.params["turbines"].get(str(n)) if self.params else None)
                         for n in self.numbers}
        self.step = None  # the oldest 10-minute step that is not finished yet
        self.last_message = None

    def handle(self, message: dict) -> list[dict]:
        """Process one message. Returns the records to store."""
        time = parse_time(message["timestamp"])
        if self.step is not None and time < self.step - RESTART_JUMP:
            self._reset()
        records = self.advance(time)
        self.last_message = time
        turbine = self.turbines.get(message["turbine"])
        return records + (turbine.apply(time, message) if turbine else [])

    def tick(self, seconds_since_message: float, speed: float) -> list[dict]:
        """Move data time on while no messages arrive, so a farm-wide outage still turns stale.

        Stops once every signal is stale, so nothing more is written after the replay has ended.
        """
        if self.last_message is None:
            return []
        elapsed = min(timedelta(seconds=seconds_since_message * speed), STALE_AFTER + 2 * STEP)
        return self.advance(self.last_message + elapsed)

    def relate(self, step: datetime) -> dict:
        """Wind direction and wakes, and each turbine's distance to the farm's wind speed, for one step.

        The wind direction is the circular mean of the nacelle directions of the turbines that produce.
        Returns the fields of the farm record.
        """
        winds = {n: t.value_at("wind_speed", step) for n, t in self.turbines.items()}
        for n, turbine in self.turbines.items():
            others = [w for m, w in winds.items() if m != n and w is not None]
            if winds[n] is not None and len(others) >= rules.WIND_MIN_OTHERS:
                turbine.wind_deviations.append((step, abs(winds[n] - statistics.median(others))))
            while turbine.wind_deviations and turbine.wind_deviations[0][0] <= step - rules.WIND_DEVIATION_WINDOW:
                turbine.wind_deviations.popleft()
        directions = [t.fresh("nacelle_direction", step) for t in self.turbines.values()
                      if (t.fresh("power", step) or 0) > 0 and t.fresh("nacelle_direction", step) is not None]
        wind_from = circular_mean(directions)
        wakes = self.layout.waked_by(wind_from) if self.layout and wind_from is not None else {}
        for n, turbine in self.turbines.items():
            turbine.waked_by = [m for m in wakes.get(n, []) if m in self.turbines] if wakes else None
        powers = [p for t in self.turbines.values() if (p := t.fresh("power", step)) is not None]
        fields = {"turbines_reporting": len(powers)}
        if powers:
            fields["power"] = sum(powers)
        if wind_from is not None:
            fields["wind_direction"] = wind_from
        return fields

    def advance(self, now: datetime) -> list[dict]:
        """Write the records of every step that has finished. All readings of a step arrive before it finishes."""
        if self.step is None:
            self.step = floor_step(now)
        records = []
        while self.step + STEP <= now:
            farm = self.relate(self.step)
            for turbine in self.turbines.values():
                records += turbine.check_suspect(self.step)  # first, so the ML skips suspect readings
                assessments = turbine.assess(self.step)  # before the snapshot, so it carries the new health scores
                records += turbine.infer(self.step)
                records.append(turbine.snapshot(self.step))
                records += assessments
            records.append({"measurement": "farm", "tags": {}, "fields": farm, "time": self.step})
            self.step += STEP
        return records
