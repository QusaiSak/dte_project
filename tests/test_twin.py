"""Tests for the twin's state logic, without broker or database."""
from datetime import datetime, timedelta, timezone

from tests.test_ml import fake_model
from twin.state import Farm, Turbine


def t(hour, minute=0, day=1):
    return datetime(2021, 1, day, hour, minute, tzinfo=timezone.utc)


def stamp(time):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ")


def reading(time, signal, value, turbine=1):
    return {"timestamp": stamp(time), "turbine": turbine, "signal": signal, "value": value}


def event(time, edge, status="Stop", message="Some stop", code=1, turbine=1):
    return {"timestamp": stamp(time), "turbine": turbine, "signal": "status", "value": edge,
            "status": status, "code": code, "message": message, "iec_category": None}


def states(records):
    return [r for r in records if r["measurement"] == "state"]


def state_at(turbine, step):
    turbine.infer(step)
    return turbine.machine.state


def test_state_from_power_needs_two_steps_to_change():
    turbine = Turbine(1)
    turbine.apply(t(0), reading(t(0), "power", 500.0))
    assert state_at(turbine, t(0)) == "producing"  # from "no data" at once
    turbine.apply(t(0, 10), reading(t(0, 10), "power", -3.0))
    assert state_at(turbine, t(0, 10)) == "producing"
    turbine.apply(t(0, 20), reading(t(0, 20), "power", -3.0))
    assert state_at(turbine, t(0, 20)) == "idle"


def test_stop_event_wins_and_ends_at_once():
    turbine = Turbine(1)
    turbine.apply(t(0), reading(t(0), "power", 500.0))
    turbine.apply(t(0), event(t(0), "start"))
    assert state_at(turbine, t(0)) == "stopped"
    assert turbine.machine.reason == "Stop event: Some stop"
    turbine.apply(t(0), event(t(0), "end"))
    assert state_at(turbine, t(0)) == "producing"


def test_warning_event_does_not_stop():
    turbine = Turbine(1)
    turbine.apply(t(0), reading(t(0), "power", 500.0))
    turbine.apply(t(0), event(t(0), "start", status="Warning"))
    assert state_at(turbine, t(0)) == "producing"


def test_stale_after_three_missed_readings():
    turbine = Turbine(1)
    turbine.apply(t(0), reading(t(0), "power", 500.0))
    assert not turbine.is_stale("power", t(0, 20))
    assert turbine.is_stale("power", t(0, 30))
    assert state_at(turbine, t(0, 30)) == "no data"
    assert "power" not in turbine.snapshot(t(0, 30))["fields"]


def test_out_of_range_warns_and_is_not_the_current_value():
    turbine = Turbine(1)
    turbine.apply(t(0), reading(t(0), "pitch_angle", 2.0))
    records = turbine.apply(t(0, 10), reading(t(0, 10), "pitch_angle", 357.5))
    assert [r["measurement"] for r in records] == ["warnings"]
    assert records[0]["tags"]["severity"] == "warning"
    assert records[0]["fields"]["value"] == 357.5
    assert turbine.latest["pitch_angle"] == 2.0
    assert turbine.last_seen["pitch_angle"] == t(0)


def test_out_of_range_during_on_site_work_is_low_severity():
    turbine = Turbine(1)
    turbine.apply(t(0), event(t(0), "start", message="Manual stop - on site"))
    record = turbine.apply(t(0, 10), reading(t(0, 10), "pitch_angle", 357.5))[0]
    assert record["tags"]["severity"] == "low"
    assert "Manual stop - on site" in record["fields"]["message"]


def test_status_without_message_is_stored():
    record = Turbine(1).apply(t(0), event(t(0), "start", message=None))[0]
    assert record["measurement"] == "events" and record["fields"]["message"] == "no message"


def test_farm_writes_each_step_only_after_it_finished():
    farm = Farm([1, 2])
    assert states(farm.handle(reading(t(0), "power", 500.0))) == []
    assert states(farm.handle(reading(t(0), "power", 400.0, turbine=2))) == []
    records = states(farm.handle(reading(t(0, 10), "power", 450.0)))
    assert [(r["tags"]["turbine"], r["time"], r["fields"]["power"]) for r in records] == [("1", t(0), 500.0), ("2", t(0), 400.0)]


def test_one_silent_turbine_turns_stale_while_others_report():
    farm = Farm([1, 2])
    farm.handle(reading(t(0), "power", 500.0, turbine=2))
    for minute in (0, 10, 20, 30, 40):
        records = states(farm.handle(reading(t(0, minute), "power", 500.0)))
    last_for_2 = [r for r in records if r["tags"]["turbine"] == "2"][-1]
    assert last_for_2["time"] == t(0, 30) and last_for_2["fields"]["state"] == "no data"


def test_tick_marks_farm_wide_outage_and_then_stops():
    farm = Farm([1])
    farm.handle(reading(t(0), "power", 500.0))
    records = states(farm.tick(seconds_since_message=10, speed=600))  # 100 data minutes, capped at 50
    assert [r["time"] for r in records] == [t(0), t(0, 10), t(0, 20), t(0, 30), t(0, 40)]
    assert records[3]["fields"]["state"] == "no data"
    assert states(farm.tick(seconds_since_message=100, speed=600)) == []


def test_data_after_outage_recovers():
    farm = Farm([1])
    farm.handle(reading(t(0), "power", 500.0))
    farm.tick(seconds_since_message=10, speed=600)
    farm.handle(reading(t(3), "power", 700.0))
    records = states(farm.handle(reading(t(3, 10), "power", 700.0)))
    assert records[-1]["time"] == t(3) and records[-1]["fields"]["state"] == "producing"


def test_new_replay_resets_the_farm():
    farm = Farm([1])
    farm.handle(event(t(0, day=20), "start"))
    farm.handle(reading(t(0, day=1), "power", 500.0))
    assert farm.turbines[1].active == {}
    assert farm.step == t(0, day=1)


def feed(turbine, steps, power=800.0, gear_oil=51.0, start=0):
    """Readings of every model signal for `steps` 10-minute steps. Returns the data time of the last step."""
    for i in range(start, start + steps):
        time = t(0) + i * timedelta(minutes=10)
        for signal, value in {"wind_speed": 9.0, "power": power, "ambient_temp": 10.0, "rotor_speed": 14.0,
                              "gear_oil_temp": gear_oil}.items():
            turbine.apply(time, reading(time, signal, value))
    return time


def test_components_without_a_model_say_so():
    turbine = Turbine(1)
    assert turbine.assess(t(0)) == []
    fields = turbine.snapshot(t(0))["fields"]
    assert fields["gearbox_status"] == "no model" and fields["generator_bearing_status"] == "no model"
    assert "gearbox_health" not in fields


def test_no_score_until_there_is_enough_history():
    turbine = Turbine(1, {"gearbox": fake_model()})
    last = feed(turbine, 12)  # 2 hours; the 12-hour mean needs 8 hours of readings
    assert turbine.assess(last) == []
    assert turbine.snapshot(last)["fields"]["gearbox_status"] == "no data"


def test_producing_turbine_is_scored():
    turbine = Turbine(1, {"gearbox": fake_model(predicted=50.0, threshold=2.0)})
    last = feed(turbine, 72)
    [record] = turbine.assess(last)
    assert record["measurement"] == "ml" and record["time"] == last
    assert record["tags"] == {"turbine": "1", "component": "gearbox", "model_version": "test"}
    assert record["fields"]["residual"] == 1.0
    fields = turbine.snapshot(last)["fields"]
    assert fields["gearbox_status"] == "ok" and fields["gearbox_health"] == 50
    assert fields["generator_bearing_status"] == "no model"


def test_not_producing_keeps_the_last_health_score():
    turbine = Turbine(1, {"gearbox": fake_model(predicted=50.0, threshold=2.0)})
    turbine.assess(feed(turbine, 72))
    last = feed(turbine, 6, power=50.0, start=72)  # an hour below 100 kW
    assert turbine.assess(last) == []
    fields = turbine.snapshot(last)["fields"]
    assert fields["gearbox_status"] == "not producing" and fields["gearbox_health"] == 50


def test_cold_gearbox_is_predicted_but_not_scored():
    turbine = Turbine(1, {"gearbox": fake_model(warm_threshold=40.0)})
    last = feed(turbine, 72, gear_oil=30.0)
    [record] = turbine.assess(last)
    assert record["fields"]["scored"] is False and "health" not in record["fields"]
    fields = turbine.snapshot(last)["fields"]
    assert fields["gearbox_status"] == "below normal temperature" and "gearbox_health" not in fields


def test_stale_gear_oil_is_no_data():
    turbine = Turbine(1, {"gearbox": fake_model()})
    last = feed(turbine, 72)
    later = last + timedelta(minutes=30)
    for signal, value in {"wind_speed": 9.0, "power": 800.0, "ambient_temp": 10.0, "rotor_speed": 14.0}.items():  # no gear oil
        for minutes in (10, 20, 30):
            time = last + timedelta(minutes=minutes)
            turbine.apply(time, reading(time, signal, value))
    assert turbine.assess(later) == []
    assert turbine.snapshot(later)["fields"]["gearbox_status"] == "no data"


def test_farm_writes_the_ml_record_after_the_state_record():
    farm = Farm([1], {1: {"gearbox": fake_model()}})
    records = []
    for i in range(73):
        time = t(0) + i * timedelta(minutes=10)
        wobble = 0.1 * (i % 3)  # real readings move; a constant one while producing is a stuck sensor
        for signal, value in {"wind_speed": 9.0, "power": 800.0, "ambient_temp": 10.0 + wobble,
                              "rotor_speed": 14.0 + wobble, "gear_oil_temp": 51.0 + wobble}.items():
            records += farm.handle(reading(time, signal, value))
    last_step = [r["measurement"] for r in records if r["time"] == t(11, 50) and r["measurement"] in ("state", "ml")]
    assert last_step == ["state", "ml"]


def test_stale_rotor_speed_is_no_data():
    turbine = Turbine(1, {"gearbox": fake_model()})
    last = feed(turbine, 72)
    for minutes in (10, 20, 30):  # every model signal except rotor speed
        time = last + timedelta(minutes=minutes)
        for signal, value in {"wind_speed": 9.0, "power": 800.0, "ambient_temp": 10.0, "gear_oil_temp": 51.0}.items():
            turbine.apply(time, reading(time, signal, value))
    assert turbine.assess(time) == []
    assert turbine.snapshot(time)["fields"]["gearbox_status"] == "no data"


def test_storage_leaves_out_empty_text_fields():
    from twin.storage import Storage

    class FakeWriteApi:
        def write(self, bucket, record, write_precision):
            self.record = record

    storage = Storage.__new__(Storage)
    storage.bucket, storage._write = "kelmarsh", FakeWriteApi()
    original = {"measurement": "transitions", "tags": {"turbine": "1"},
                "fields": {"from_state": "idle", "to_state": "producing", "reason": ""}, "time": t(0)}
    storage.write([original])
    assert storage._write.record[0]["fields"] == {"from_state": "idle", "to_state": "producing"}
    assert original["fields"]["reason"] == ""  # the caller's record is not changed
