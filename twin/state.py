"""State of every turbine, driven by the replayed messages. All time logic uses data time, never the wall clock."""
from collections import deque
from datetime import datetime, timedelta

from ml.model import (BASE_INPUTS, COMPONENTS, HISTORY, HISTORY_SIGNALS, ComponentMonitor, NormalBehaviourModel,
                      history, producing)
from preprocessing.config import SIGNAL_NAMES, VALID_RANGES

STEP = timedelta(minutes=10)
STALE_AFTER = timedelta(minutes=30)  # 3 missed readings
RESTART_JUMP = timedelta(days=1)  # data time going back this far means a new replay has started
ON_SITE_WORDS = ("manual", "test")


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def floor_step(time: datetime) -> datetime:
    return time.replace(minute=time.minute - time.minute % 10, second=0, microsecond=0)


class Turbine:
    def __init__(self, number: int, models: dict[str, NormalBehaviourModel] | None = None):
        self.number = number
        self.latest: dict[str, float] = {}
        self.last_seen: dict[str, datetime] = {}
        self.active: dict[tuple, dict] = {}
        self.monitors = {c: ComponentMonitor((models or {}).get(c)) for c in COMPONENTS}
        # In-range readings of the last HISTORY, per signal the model needs a window mean of.
        self.history: dict[str, deque[tuple[datetime, float]]] = {s: deque() for s in HISTORY_SIGNALS}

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
            "fields": {"message": message["message"] or ""},
            "time": time,
        }]

    def _apply_reading(self, time: datetime, signal: str, value: float) -> list[dict]:
        low, high = VALID_RANGES[signal]
        if not low <= value <= high:
            # Not used as the current value, so the signal counts as missing for this reading.
            return [self._warning(time, signal, value)]
        self.latest[signal] = value
        self.last_seen[signal] = time
        if signal in self.history:
            readings = self.history[signal]
            readings.append((time, value))
            while readings[0][0] <= time - HISTORY:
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
            "tags": {"turbine": str(self.number), "signal": signal, "severity": severity},
            "fields": {"value": value, "message": text},
            "time": time,
        }

    def is_stale(self, signal: str, step: datetime) -> bool:
        seen = self.last_seen.get(signal)
        return seen is None or step - seen >= STALE_AFTER

    def stopped(self) -> bool:
        return any(status == "Stop" for status, _, _ in self.active)

    def state(self, step: datetime) -> str:
        if self.stopped():
            return "stopped"
        if self.is_stale("power", step):
            return "no data"
        return "producing" if self.latest["power"] > 0 else "idle"

    def snapshot(self, step: datetime) -> dict:
        """The state record of one finished 10-minute step."""
        fields = {"state": self.state(step), "stale": sum(self.is_stale(s, step) for s in SIGNAL_NAMES)}
        if not self.is_stale("power", step):
            fields["power"] = self.latest["power"]
        for component, monitor in self.monitors.items():
            fields[f"{component}_status"] = monitor.status
            if monitor.health is not None:
                fields[f"{component}_health"] = monitor.health
        return {"measurement": "state", "tags": {"turbine": str(self.number)}, "fields": fields, "time": step}

    def assess(self, step: datetime) -> list[dict]:
        """Score every component with a model for one finished step. Returns the records to store.

        A component is scored only when the inputs, its temperature and enough history are present, and the
        turbine has produced for the last hour. Otherwise its status says why and its health score keeps its last
        value.
        """
        if all(m.model is None for m in self.monitors.values()):
            return []
        windows = history(self.history, step)
        inputs_fresh = windows is not None and not any(self.is_stale(s, step) for s in BASE_INPUTS)
        records = []
        for component, monitor in self.monitors.items():
            if monitor.model is None:
                continue
            target = COMPONENTS[component]
            if not inputs_fresh or self.is_stale(target, step):
                monitor.skip("no data")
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
    def __init__(self, turbines: list[int], models: dict[int, dict[str, NormalBehaviourModel]] | None = None):
        self.numbers = turbines
        self.models = models or {}
        self._reset()

    def _reset(self) -> None:
        self.turbines = {n: Turbine(n, self.models.get(n)) for n in self.numbers}
        self.step = None  # the oldest 10-minute step that is not finished yet
        self.last_message = None

    def handle(self, message: dict) -> list[dict]:
        """Process one message. Returns the records to store."""
        time = parse_time(message["timestamp"])
        if self.step is not None and time < self.step - RESTART_JUMP:
            self._reset()
        records = self._advance(time)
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
        return self._advance(self.last_message + elapsed)

    def _advance(self, now: datetime) -> list[dict]:
        """Write a state record for every step that has finished. All readings of a step arrive before it finishes."""
        if self.step is None:
            self.step = floor_step(now)
        records = []
        while self.step + STEP <= now:
            for turbine in self.turbines.values():
                assessments = turbine.assess(self.step)  # first, so the state record carries the new health scores
                records.append(turbine.snapshot(self.step))
                records += assessments
            self.step += STEP
        return records
