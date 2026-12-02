"""Tests for the replayer on tiny fake processed data."""
import json

import numpy as np
import pandas as pd
import pytest

from preprocessing.config import SIGNAL_NAMES
from replayer import run, streams

START = pd.Timestamp("2021-01-01 00:00", tz="UTC")
END = pd.Timestamp("2021-01-01 00:30", tz="UTC")


def ts(text):
    return pd.Timestamp(text, tz="UTC")


def scada_frame():
    """Four 10-minute rows; the last one falls exactly on END."""
    index = pd.date_range(START, periods=4, freq="10min", name="timestamp")
    df = pd.DataFrame({s: np.arange(4, dtype="float32") for s in SIGNAL_NAMES}, index=index)
    df.loc[index[1], "power"] = float("nan")
    return df


def status_frame():
    df = pd.DataFrame({
        "start": [ts("2021-01-01 00:05"), ts("2020-12-31 23:00"), ts("2021-01-01 00:06"), ts("2021-01-01 00:15")],
        "end": [ts("2021-01-01 00:12"), ts("2021-01-01 00:01"), pd.NaT, ts("2021-01-01 00:16")],
        "status": ["Stop", "Warning", "Stop", "Informational"],
        "code": [6540, 100, None, 1],
        "message": ["Icing", "Old warning", None, "Info"],
        "iec_category": ["Forced outage", None, None, None],
    })
    df["code"] = df["code"].astype("Int64")
    for col in ["status", "message", "iec_category"]:
        df[col] = df[col].astype("string")
    return df


def test_scada_one_message_per_reading_skips_nan_and_excludes_end():
    messages = list(streams.scada_messages(scada_frame(), 3, START, END))
    assert len(messages) == 3 * len(SIGNAL_NAMES) - 1
    assert all(m.time < END for m in messages)
    assert not [m for m in messages if m.topic == "kelmarsh/wt3/power" and m.time == ts("2021-01-01 00:10")]


def test_scada_message_format():
    first = next(streams.scada_messages(scada_frame(), 3, START, END))
    assert first.topic == "kelmarsh/wt3/wind_speed"
    assert first.payload == {"timestamp": "2021-01-01T00:00:00Z", "turbine": 3, "signal": "wind_speed", "value": 0.0}


def test_status_has_separate_start_and_end_messages():
    messages = streams.status_messages(status_frame(), 2, START, END, ["Stop"])
    icing = [m for m in messages if m.payload["message"] == "Icing"]
    assert [(m.payload["value"], m.time) for m in icing] == [("start", ts("2021-01-01 00:05")),
                                                            ("end", ts("2021-01-01 00:12"))]
    assert icing[0].topic == "kelmarsh/wt2/status"
    assert icing[0].payload == {"timestamp": "2021-01-01T00:05:00Z", "turbine": 2, "signal": "status", "value": "start",
                                "status": "Stop", "code": 6540, "message": "Icing", "iec_category": "Forced outage"}


def test_status_event_without_end_only_starts_and_missing_fields_are_null():
    messages = streams.status_messages(status_frame(), 2, START, END, ["Stop"])
    open_event = [m for m in messages if m.time == ts("2021-01-01 00:06")]
    assert len(open_event) == 1
    assert open_event[0].payload["code"] is None and open_event[0].payload["message"] is None
    json.dumps(open_event[0].payload)


def test_status_event_running_at_start_only_sends_end():
    messages = streams.status_messages(status_frame(), 2, START, END, ["Warning"])
    assert [(m.payload["value"], m.time) for m in messages] == [("end", ts("2021-01-01 00:01"))]


def test_status_filter():
    assert not [m for m in streams.status_messages(status_frame(), 2, START, END, ["Stop", "Warning"])
                if m.payload["status"] == "Informational"]


def test_load_messages_merges_turbines_in_time_order(tmp_path):
    (tmp_path / "scada").mkdir()
    (tmp_path / "status").mkdir()
    for t in (1, 2):
        scada_frame().to_parquet(tmp_path / "scada" / f"wt{t}.parquet")
        status_frame().to_parquet(tmp_path / "status" / f"wt{t}.parquet", index=False)
    messages = list(streams.load_messages(tmp_path, [1, 2], START, END, ["Stop"]))
    times = [m.time for m in messages]
    assert times == sorted(times)
    assert {m.payload["turbine"] for m in messages} == {1, 2}
    assert {m.topic.rsplit("/", 1)[1] for m in messages} == {*SIGNAL_NAMES, "status"}


class FakeClock:
    """A clock that only advances when slept, plus an optional cost per publish."""

    def __init__(self, publish_cost=0.0):
        self.now = 100.0
        self.publish_cost = publish_cost
        self.published_at = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def publish(self, message):
        self.published_at.append(self.now)
        self.now += self.publish_cost


def msg(text):
    return streams.Message(ts(text), "t", {})


def test_replay_publishes_at_t0_plus_scaled_data_time():
    fake = FakeClock()
    messages = [msg("2021-01-01 00:10"), msg("2021-01-01 00:10"), msg("2021-01-01 00:20")]
    stats = run.replay(messages, fake.publish, START, speed=600, clock=fake.clock, sleep=fake.sleep)
    assert fake.published_at == pytest.approx([101.0, 101.0, 102.0])  # first reading is 600 data seconds after T0
    assert stats["published"] == 3
    assert stats["max_lag_s"] == 0


def test_replay_delays_do_not_accumulate():
    fake = FakeClock(publish_cost=0.25)
    messages = [msg("2021-01-01 00:00"), msg("2021-01-01 00:10"), msg("2021-01-01 00:20")]
    run.replay(messages, fake.publish, START, speed=600, clock=fake.clock, sleep=fake.sleep)
    assert fake.published_at == pytest.approx([100.0, 101.0, 102.0])


def test_replay_reports_lag_when_it_cannot_keep_up():
    fake = FakeClock(publish_cost=2.0)
    messages = [msg("2021-01-01 00:00"), msg("2021-01-01 00:10"), msg("2021-01-01 00:20")]
    stats = run.replay(messages, fake.publish, START, speed=600, clock=fake.clock, sleep=fake.sleep)
    assert fake.published_at == pytest.approx([100.0, 102.0, 104.0])
    assert stats["max_lag_s"] == pytest.approx(2.0)
