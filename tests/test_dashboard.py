from dashboard.queries import normal_band, turbine_summary, with_gaps

MINUTE = 60_000


def test_consecutive_steps_stay_one_line():
    points = [[0, 1.0], [10 * MINUTE, 2.0], [20 * MINUTE, 3.0]]
    assert with_gaps(points) == points


def test_a_gap_breaks_the_line():
    result = with_gaps([[0, 1.0], [10 * MINUTE, 2.0], [60 * MINUTE, 3.0]])
    assert [p[1] for p in result] == [1.0, 2.0, None, 3.0]
    assert 10 * MINUTE < result[2][0] < 60 * MINUTE


def test_band_is_the_alarm_margin_scaled_by_load():
    model = {"threshold": 2.0, "load_bins": [500.0, 1000.0, 1500.0], "load_factors": [1.0, 1.0, 2.0, 4.0]}
    power = [[t * 10 * MINUTE, 1200.0] for t in range(7)]
    band = normal_band([[60 * MINUTE, 50.0]], power, model)
    assert band == [[60 * MINUTE, 49.0, 51.0]]


def test_no_band_without_a_model():
    assert normal_band([[0, 50.0]], [], None) == []


def test_summary_counts_each_stop_once():
    states = ["producing", "stopped", "stopped", "producing", "fault", "no data"]
    summary = turbine_summary([{"state": s, "power": 0.0} for s in states])
    assert summary["stops"] == 2
    assert summary["available_pct"] == 40.0
