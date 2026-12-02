"""Tests for the health rules shared by training, the offline check and the twin, with a fake regressor."""
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from ml import model as ml
from ml.model import (ComponentMonitor, HealthTracker, NormalBehaviourModel, RollingMean, add_history,
                      health_score, history, load_factors, producing, stop_mask)

T0 = datetime(2021, 1, 1, tzinfo=timezone.utc)
STEP = timedelta(minutes=10)


def at(steps: int) -> datetime:
    return T0 + steps * STEP


class FakeRegressor:
    def __init__(self, value: float):
        self.value = value

    def predict(self, rows):
        return np.full(len(rows), self.value)


def fake_model(predicted=50.0, threshold=2.0, trend_threshold=0.5, warm_threshold=40.0, smooth_minutes=60,
               load_factors=None) -> NormalBehaviourModel:
    meta = {
        "version": "test",
        "features": ml.FEATURES,
        "threshold": threshold,
        "trend_threshold": trend_threshold,
        "warm_threshold": warm_threshold,
        "smooth_minutes": smooth_minutes,
        "load_factors": load_factors,
        "input_range": {f: [-100.0, 3000.0] for f in ml.FEATURES} | {"ambient_temp": [-10.0, 30.0]},
    }
    return NormalBehaviourModel(FakeRegressor(predicted), meta)


def inputs(**overrides) -> dict[str, float]:
    return {f: 10.0 for f in ml.FEATURES} | overrides


def test_history_matches_the_bulk_version():
    index = pd.date_range(T0, periods=90, freq="10min")
    frame = pd.DataFrame({"power": np.arange(90, dtype=float) * 10, "rotor_speed": np.arange(90) % 15 * 1.0,
                          "ambient_temp": np.arange(90) % 7 - 2.0}, index=index)
    frame.iloc[[5, 40, 41, 77], 0] = np.nan  # gaps are skipped, not filled
    frame.iloc[[6, 60], 1] = np.nan
    frame.iloc[[80], 2] = np.nan
    bulk = add_history(frame)
    readings = {s: [(t.to_pydatetime(), v) for t, v in frame[s].dropna().items()] for s in frame}
    for step in (index[75], index[89]):
        live = history(readings, step.to_pydatetime())
        assert set(live) == set(ml.WINDOWS) | {"power_min_1h"}
        for name, value in live.items():
            assert abs(bulk.loc[step, name] - value) < 1e-9, name


def test_history_needs_enough_readings():
    readings = {s: [(at(i), 500.0) for i in range(47)] for s in ml.HISTORY_SIGNALS}  # the 12 h power mean needs 48
    assert history(readings, at(46)) is None
    readings["power"].append((at(47), 500.0))
    assert history(readings, at(47)) is not None
    assert history({"power": readings["power"]}, at(47)) is None  # no rotor speed or ambient history


def test_producing_needs_more_than_100_kw():
    assert producing(100.1) and not producing(100.0)


def test_stop_mask_marks_overlapping_rows():
    index = pd.date_range(T0, periods=6, freq="10min")
    status = pd.DataFrame({
        "status": ["Stop", "Warning", "Stop"],
        "start": pd.to_datetime(["2021-01-01 00:15", "2021-01-01 00:00", "2021-01-01 00:50"], utc=True),
        "end": pd.to_datetime(["2021-01-01 00:25", "2021-01-01 00:59", None], utc=True),
    })
    # The 00:10 and 00:20 rows overlap the first stop; the open-ended stop only marks its start (00:50).
    assert stop_mask(index, status).tolist() == [False, True, True, False, False, True]


def test_health_score_bounds():
    assert health_score(-1.0, 2.0) == 100
    assert health_score(1.0, 2.0) == 50
    assert health_score(3.0, 2.0) == 0


def test_rolling_mean_drops_old_values_and_needs_min_count():
    mean = RollingMean(timedelta(minutes=30), 2)
    mean.add(at(0), 1.0)
    assert mean.mean() is None
    mean.add(at(1), 3.0)
    assert mean.mean() == 2.0
    mean.add(at(3), 5.0)  # at(0) is now outside the 30-minute window
    assert mean.mean() == 4.0


def test_alarm_needs_alarm_steps_in_a_row():
    tracker = HealthTracker(threshold=2.0, trend_threshold=10.0)
    flags = [tracker.update(at(i), 5.0, stopped=False)["anomaly"] for i in range(ml.ALARM_STEPS)]
    assert flags == [False] * (ml.ALARM_STEPS - 1) + [True]


def test_alarm_clears_only_well_below_the_threshold():
    tracker = HealthTracker(threshold=2.0, trend_threshold=10.0)
    for i in range(ml.ALARM_STEPS):
        tracker.update(at(i), 5.0, stopped=False)
    for i in range(ml.ALARM_STEPS, ml.ALARM_STEPS + 6):  # the hour average falls to 1.6: below 2.0, above 70 %
        assert tracker.update(at(i), 1.6, stopped=False)["anomaly"]
    assert not tracker.update(at(ml.ALARM_STEPS + 6), 0.0, stopped=False)["anomaly"]  # 1.33, below 1.4


def test_stopped_turbine_never_raises_an_alarm():
    tracker = HealthTracker(threshold=2.0, trend_threshold=10.0)
    assert not any(tracker.update(at(i), 5.0, stopped=True)["anomaly"] for i in range(20))


def test_an_hour_without_scored_steps_clears_the_alarm():
    tracker = HealthTracker(threshold=2.0, trend_threshold=10.0)
    for i in range(ml.ALARM_STEPS):
        tracker.update(at(i), 5.0, stopped=False)
    assert tracker.alarm
    assert not tracker.update(at(ml.ALARM_STEPS + 6), 5.0, stopped=False)["anomaly"]


def test_degrading_needs_the_trend_above_its_threshold_for_the_hold_period():
    tracker = HealthTracker(threshold=100.0, trend_threshold=0.5)
    length, min_count = ml.TRENDS[ml.DEGRADATION_TREND]
    hold_steps = ml.DEGRADATION_HOLD // STEP
    results = [tracker.update(at(i), 1.0, stopped=False) for i in range(min_count + hold_steps + 1)]
    first_trend = min_count - 1  # the trend exists from min_count residuals on
    assert ml.DEGRADATION_TREND not in results[first_trend - 1]
    assert not results[first_trend + hold_steps - 1]["degrading"]
    assert results[first_trend + hold_steps]["degrading"]
    assert not tracker.update(at(len(results)), -5000.0, stopped=False)["degrading"]  # trend falls: cleared at once


def test_monitor_predicts_but_does_not_score_a_cold_component():
    monitor = ComponentMonitor(fake_model(predicted=50.0, warm_threshold=40.0))
    fields = monitor.score(T0, inputs(), actual=30.0, stopped=False)
    assert fields == {"predicted": 50.0, "actual": 30.0, "status": "below normal temperature", "scored": False}
    assert monitor.health is None


def test_monitor_scores_and_builds_the_status():
    monitor = ComponentMonitor(fake_model(predicted=50.0, threshold=2.0))
    fields = monitor.score(T0, inputs(), actual=51.0, stopped=False)
    assert fields["predicted"] == 50.0 and fields["residual"] == 1.0
    assert fields["health"] == 50 and not fields["unusual_inputs"]
    assert monitor.status == "ok" and monitor.health == 50


def test_monitor_marks_unusual_inputs_but_still_alarms():
    monitor = ComponentMonitor(fake_model(predicted=50.0, threshold=2.0))
    for i in range(ml.ALARM_STEPS):
        fields = monitor.score(at(i), inputs(ambient_temp=39.0), actual=60.0, stopped=False)
    assert fields["anomaly"] and fields["unusual_inputs"]
    assert monitor.status == "anomaly, unusual conditions"


def test_load_factors_widen_noisy_loads_and_narrow_quiet_ones():
    load = pd.Series([200.0] * 4 + [1800.0] * 4)
    residual = pd.Series([-2.0, 2.0, -2.0, 2.0, -0.5, 0.5, -0.5, 0.5])
    low, *_, high = load_factors(residual, load)
    assert low < 1 < high
    assert load_factors(residual, load)[1:3] == [1.0, 1.0]  # no rows in the middle bins


def test_load_factor_scales_the_alarm_residual_but_not_the_trend():
    tracker = HealthTracker(threshold=100.0, trend_threshold=10.0)
    length, min_count = ml.TRENDS["trend_7d"]
    for i in range(min_count):
        result = tracker.update(at(i), 1.0, stopped=False, load_factor=3.0)
    assert result["smoothed_residual"] == 3.0 and result["trend_7d"] == 1.0


def test_monitor_uses_the_model_smoothing_and_load_factor():
    model = fake_model(predicted=50.0, threshold=2.0, smooth_minutes=180, load_factors=[0.5, 1.0, 1.0, 2.0])
    monitor = ComponentMonitor(model)
    assert monitor.tracker.smooth.length == timedelta(hours=3)
    assert monitor.score(T0, inputs(power_mean_1h=1800.0), actual=51.0, stopped=False)["smoothed_residual"] == 2.0
    assert monitor.score(at(1), inputs(power_mean_1h=200.0), actual=51.0, stopped=False)["smoothed_residual"] == 1.25


def test_monitor_without_model_says_so():
    monitor = ComponentMonitor(None)
    monitor.skip("no data")
    assert monitor.status == "no model"
