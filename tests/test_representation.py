"""Tests for the representation model: state rules, derived variables, suspect readings, relations, warm start."""
from datetime import timedelta

import pandas as pd

from preprocessing.config import SIGNAL_NAMES
from tests.test_twin import reading, t
from twin import rules
from twin.relations import Layout, angle_between, circular_mean, pair
from twin.state import Farm, Turbine
from twin.warmstart import active_events, warm_start

STEP = timedelta(minutes=10)
CURVE = {"wind": [3.0, 5.0, 8.0, 12.0, 20.0], "power": [10.0, 200.0, 900.0, 2040.0, 2040.0]}
PARAMS = {"power_curve": CURVE, "cut_in": 3.0, "wind_deviation_limit": 2.0,
          "temperature_limit": {"gear_oil_temp": 60.0, "gen_bearing_temp": 55.0}}
FARM_PARAMS = {"turbines": {str(n): PARAMS for n in range(1, 5)}}


def turbine_with_params() -> Turbine:
    return Turbine(1, params=PARAMS)


def feed(turbine, start, steps, **signals):
    """Readings for `steps` steps from `start`; a value may be a function of the step number."""
    for i in range(steps):
        time = start + i * STEP
        for signal, value in signals.items():
            turbine.apply(time, reading(time, signal, value(i) if callable(value) else value))
    return start + (steps - 1) * STEP


# Rules

def test_forced_outage_is_a_fault_and_grid_loss_a_stop():
    fault = {"status": "Stop", "message": "Converter not ready", "iec_category": "Forced outage"}
    grid = {"status": "Stop", "message": "Grid loss", "iec_category": "Out of Electrical Specification"}
    assert rules.event_state([fault]) == ("fault", "Stop event: Converter not ready")
    assert rules.event_state([grid]) == ("stopped", "Stop event (grid): Grid loss")
    assert rules.event_state([grid, fault])[0] == "fault"
    curtail = {"status": "Curtailment", "message": "Technical curtailment", "iec_category": "Partial Performance"}
    assert rules.event_state([curtail])[0] == "curtailed"
    assert rules.event_state([curtail, grid])[0] == "stopped"
    assert rules.event_state([{"status": "Warning", "message": "x"}]) is None


def test_power_state_without_events():
    assert rules.power_state(500.0, 8.0, 3.0)[0] == "producing"
    assert rules.power_state(-5.0, 3.5, 3.0)[0] == "idle"
    state, reason = rules.power_state(-5.0, 9.0, 3.0)
    assert state == "stopped" and "no event logged" in reason


def test_state_machine_holds_power_changes_but_not_event_changes():
    machine = rules.StateMachine()
    assert machine.update("producing", "", False) == "no data"  # out of "no data" at once
    assert machine.update("idle", "", False) is None
    assert machine.update("producing", "", False) is None  # back again: the pending change is dropped
    assert machine.update("idle", "", False) is None
    assert machine.update("idle", "", False) == "producing"
    assert machine.update("fault", "Stop event: x", True) == "idle"  # an event applies at once
    assert machine.update("producing", "", False) == "fault"  # and so does its end


def test_performance_ratio_ignores_low_expected_power():
    assert rules.performance_ratio([90.0, 450.0, 450.0, 450.0, 450.0], [50.0, 500.0, 500.0, 500.0, 500.0]) == 0.9
    assert rules.performance_ratio([10.0] * 6, [50.0] * 6) is None


def test_frozen_needs_consecutive_equal_readings_while_producing():
    readings = [(t(0) + i * STEP, 51.2) for i in range(6)]
    producing = {time: 800.0 for time, _ in readings}
    assert rules.frozen(readings, producing, 6)
    assert not rules.frozen(readings, {time: 0.0 for time, _ in readings}, 6)  # a parked turbine may sit still
    assert not rules.frozen(readings[:2] + [(t(0, 25), 51.2)] + readings[3:], producing, 6)
    assert not rules.frozen(readings[:-1] + [(readings[-1][0], 51.3)], producing, 6)


# Relations

def test_pair_distance_and_bearing():
    a = {"latitude": 52.0, "longitude": -0.9}
    north = pair(a, {"latitude": 52.009, "longitude": -0.9})
    east = pair(a, {"latitude": 52.0, "longitude": -0.885})
    assert abs(north.distance_m - 1000.8) < 1 and north.bearing < 0.1
    assert abs(east.bearing - 90) < 0.1


def test_circular_mean_and_angle_wrap_around_north():
    assert abs(circular_mean([350.0, 10.0]) % 360) < 1e-9
    assert angle_between(355.0, 5.0) == 10.0


def test_waked_by_follows_the_wind():
    layout = Layout([
        {"turbine": 1, "latitude": 52.0, "longitude": -0.9, "rotor_diameter_m": 92.0},
        {"turbine": 2, "latitude": 52.0, "longitude": -0.893, "rotor_diameter_m": 92.0},  # ~480 m east of 1
        {"turbine": 3, "latitude": 52.0, "longitude": -0.88, "rotor_diameter_m": 92.0},  # ~1370 m east of 1
    ])
    west_wind = layout.waked_by(270.0)  # wind from the west blows towards the east
    assert west_wind == {1: [], 2: [1], 3: [2]}  # 3 is beyond 10 diameters of 1
    assert layout.waked_by(90.0)[1] == [2]
    assert layout.waked_by(0.0) == {1: [], 2: [], 3: []}


# The turbine and the farm

def test_expected_power_margin_and_performance_ratio():
    turbine = turbine_with_params()
    last = feed(turbine, t(0), 6, power=lambda i: 700.0 + 20 * i, wind_speed=8.0, gear_oil_temp=lambda i: 52.0 + i / 10)
    turbine.infer(last)
    fields = turbine.snapshot(last)["fields"]
    assert fields["expected_power"] == 900.0
    assert abs(fields["gearbox_margin"] - (60.0 - 52.5)) < 1e-9
    assert abs(fields["performance_ratio"] - 750.0 / 900.0) < 1e-9
    assert fields["state"] == "producing" and fields["state_reason"] == ""


def test_no_power_in_good_wind_without_event_is_stopped_after_two_steps():
    turbine = turbine_with_params()
    feed(turbine, t(0), 1, power=800.0, wind_speed=8.0)
    turbine.infer(t(0))
    records = []
    for i in (1, 2):
        feed(turbine, t(0) + i * STEP, 1, power=-2.0, wind_speed=8.0)
        records += turbine.infer(t(0) + i * STEP)
    assert turbine.machine.state == "stopped" and "no event logged" in turbine.machine.reason
    [transition] = records
    assert transition["measurement"] == "transitions"
    assert transition["fields"]["from_state"] == "producing" and transition["fields"]["to_state"] == "stopped"


def test_frozen_temperature_warns_once_and_skips_the_ml():
    from tests.test_ml import fake_model
    turbine = Turbine(1, {"gearbox": fake_model()})
    feed(turbine, t(0), 72, wind_speed=9.0, power=lambda i: 800.0 + i, ambient_temp=lambda i: 10 + i % 2,
         rotor_speed=lambda i: 14 + i % 2 / 10, gear_oil_temp=lambda i: 51.0 + (i % 2) / 10 if i < 60 else 52.0)
    warnings = []
    for i in range(55, 72):
        warnings += turbine.check_suspect(t(0) + i * STEP)
    assert [w["tags"]["edge"] for w in warnings] == ["start"]
    assert warnings[0]["tags"]["signal"] == "gear_oil_temp" and "stuck at 52" in warnings[0]["fields"]["message"]
    assert turbine.assess(t(0) + 71 * STEP) == []
    assert turbine.snapshot(t(0) + 71 * STEP)["fields"]["gearbox_status"] == "suspect data"
    feed(turbine, t(0) + 72 * STEP, 1, wind_speed=9.0, power=800.0, ambient_temp=10.0, rotor_speed=14.0,
         gear_oil_temp=52.3)
    [recovered] = turbine.check_suspect(t(0) + 72 * STEP)
    assert recovered["tags"]["edge"] == "end"


def test_farm_flags_a_wind_speed_far_from_the_others_and_finds_wakes():
    layout = Layout([
        {"turbine": 1, "latitude": 52.0, "longitude": -0.9, "rotor_diameter_m": 92.0},
        {"turbine": 2, "latitude": 52.0, "longitude": -0.893, "rotor_diameter_m": 92.0},
        {"turbine": 3, "latitude": 52.003, "longitude": -0.9, "rotor_diameter_m": 92.0},
        {"turbine": 4, "latitude": 51.99, "longitude": -0.9, "rotor_diameter_m": 92.0},
    ])
    farm = Farm([1, 2, 3, 4], params=FARM_PARAMS, layout=layout)
    records = []
    for i in range(8):
        time = t(0) + i * STEP
        for n, wind in ((1, 8.0), (2, 8.2), (3, 12.0), (4, 8.1)):  # WT3's anemometer reads 4 m/s high
            for signal, value in {"wind_speed": wind, "power": 800.0 + i, "nacelle_direction": 270.0}.items():
                records += farm.handle(reading(time, signal, value, turbine=n))
    suspects = [r for r in records if r["measurement"] == "warnings" and r["tags"].get("kind") == "suspect"]
    assert [(r["tags"]["turbine"], r["tags"]["signal"]) for r in suspects] == [("3", "wind_speed")]
    states = {r["tags"]["turbine"]: r["fields"] for r in records if r["measurement"] == "state" and r["time"] == t(1)}
    assert states["2"]["waked_by"] == "WT1" and states["2"]["waked"] is True
    assert states["1"]["waked"] is False
    assert states["3"]["suspect_signals"] == "wind_speed" and "performance_ratio" not in states["3"]
    [farm_record] = [r for r in records if r["measurement"] == "farm" and r["time"] == t(1)]
    assert abs(farm_record["fields"]["wind_direction"] - 270.0) < 1e-9


# Warm start

def status_frame(rows):
    return pd.DataFrame(rows, columns=["start", "end", "status", "code", "message", "comment", "service_category",
                                       "iec_category", "duration_s"])


def test_active_events_are_those_running_at_the_moment():
    at = pd.Timestamp("2021-01-01", tz="UTC")
    status = status_frame([
        [at - pd.Timedelta(days=3), at + pd.Timedelta(hours=1), "Stop", 1, "Long stop", None, None, "Forced outage", 0],
        [at - pd.Timedelta(days=3), at - pd.Timedelta(days=2), "Stop", 2, "Over", None, None, "Forced outage", 0],
        [at - pd.Timedelta(hours=1), at + pd.Timedelta(hours=1), "Warning", 3, "Open", None, None, None, 0],
        [at - pd.Timedelta(days=900), pd.NaT, "Stop", 5, "Never closed", None, None, "Forced outage", 0],
        [at - pd.Timedelta(hours=1), pd.NaT, "Informational", 4, "Not streamed", None, None, None, 0],
    ])
    messages = active_events(status, 1, at, ["Stop", "Warning"])
    assert [m.payload["message"] for m in messages] == ["Long stop", "Open"]
    assert all(m.payload["timestamp"] == "2021-01-01T00:00:00Z" and m.payload["value"] == "start" for m in messages)


def test_warm_start_begins_in_the_real_state(tmp_path):
    start = pd.Timestamp("2021-01-01", tz="UTC")
    index = pd.date_range(start - pd.Timedelta(days=1), start + pd.Timedelta(days=1), freq="10min", inclusive="left")
    (tmp_path / "scada").mkdir()
    (tmp_path / "status").mkdir()
    for n in (1, 2):
        scada = pd.DataFrame({s: 1.0 for s in SIGNAL_NAMES}, index=index).rename_axis("timestamp")
        scada["power"] = 900.0 if n == 1 else -1.0
        scada["wind_speed"] = 9.0
        scada.to_parquet(tmp_path / "scada" / f"wt{n}.parquet")
    status_frame([[start - pd.Timedelta(days=2), start + pd.Timedelta(hours=3), "Stop", 7, "Grid loss", None, None,
                   "Out of Electrical Specification", 0]]).to_parquet(tmp_path / "status" / "wt2.parquet")
    status_frame([]).astype({"start": "datetime64[ns, UTC]", "end": "datetime64[ns, UTC]"}).to_parquet(
        tmp_path / "status" / "wt1.parquet")
    farm = Farm([1, 2])
    count = warm_start(farm, tmp_path, start, ["Stop"])
    assert count == 72 * len(SIGNAL_NAMES) * 2 + 1
    assert farm.turbines[1].machine.state == "producing"
    assert farm.turbines[2].machine.state == "stopped" and "grid" in farm.turbines[2].machine.reason
    assert farm.step == start.to_pydatetime()  # the first replayed step continues where the warm start ended
    first = farm.handle(reading(start.to_pydatetime(), "power", 900.0))
    assert [r for r in first if r["measurement"] == "state"] == []  # nothing from before the start is written
