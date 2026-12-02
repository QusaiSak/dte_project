"""Tests for preprocessing on tiny fake Kelmarsh files."""
import numpy as np
import pandas as pd
import pytest

from preprocessing import quality, scada, status
from preprocessing.config import SIGNALS

COMMENT_LINES = "".join(f"# comment {i}\n" for i in range(9))


def write_scada(path, timestamps, overrides=None):
    """Write a fake SCADA CSV with the 8 signals plus one extra column that must be ignored."""
    df = pd.DataFrame({"# Date and time": timestamps})
    for i, col in enumerate(SIGNALS):
        df[col] = float(i + 1)
    df["Wind speed, Standard deviation (m/s)"] = 0.5
    for (row, col), value in (overrides or {}).items():
        df.loc[row, col] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(COMMENT_LINES + df.to_csv(index=False))


def write_status(path, rows):
    cols = ["Timestamp start", "Timestamp end", "Duration", "Status", "Code", "Message", "Comment",
            "Service contract category", "IEC category", "Global contract category", "Custom contract category"]
    df = pd.DataFrame(rows, columns=cols[:6])
    for c in cols[6:]:
        df[c] = ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(COMMENT_LINES + df[cols].to_csv(index=False))


@pytest.fixture
def raw(tmp_path):
    # Year 1 ends with a row that is repeated in year 2; year 2 misses one timestamp (00:20).
    write_scada(tmp_path / "Kelmarsh_SCADA_2016_1" / "Turbine_Data_Kelmarsh_1_2016-01-01_-_2017-01-01_1.csv",
                ["2016-12-31 23:40:00", "2016-12-31 23:50:00"],
                {(0, "Blade angle (pitch position) A (°)"): 337.0})
    write_scada(tmp_path / "Kelmarsh_SCADA_2017_2" / "Turbine_Data_Kelmarsh_1_2017-01-01_-_2018-01-01_1.csv",
                ["2016-12-31 23:50:00", "2017-01-01 00:00:00", "2017-01-01 00:10:00", "2017-01-01 00:30:00"],
                {(1, "Rotor speed (RPM)"): 49.9, (2, "Power (kW)"): -17.0})
    write_status(tmp_path / "Kelmarsh_SCADA_2016_1" / "Status_Kelmarsh_1_2016-01-01_-_2017-01-01_1.csv",
                 [["2016-12-31 20:00:00", "2017-01-01 00:00:00", "4:00:00", "Stop", 6540, "Icing (anemometer)"]])
    write_status(tmp_path / "Kelmarsh_SCADA_2017_2" / "Status_Kelmarsh_1_2017-01-01_-_2018-01-01_1.csv",
                 [["2016-12-31 20:00:00", "2017-01-01 06:00:00", "10:00:00", "Stop", 6540, "Icing (anemometer)"],
                  ["2017-01-01 06:00:00", "-", "-", "Warning", 100, "Open warning"]])
    return tmp_path


def test_scada_complete_timeline_and_dedupe(raw):
    df, duplicates, added = scada.load_turbine(raw, 1)
    assert list(df.columns) == list(SIGNALS.values())
    assert str(df.index.tz) == "UTC"
    assert len(df) == 6  # 23:40 .. 00:30 every 10 min
    assert duplicates == 1
    assert added == 1
    assert df.loc["2017-01-01 00:20:00"].isna().all()


def test_scada_out_of_range_is_counted_and_kept(raw, tmp_path):
    df, summary = scada.process_turbine(raw, tmp_path / "out", 1)
    counts = summary["out_of_range"]
    assert counts["pitch_angle"] == 1 and df["pitch_angle"].iloc[0] == 337.0
    assert counts["rotor_speed"] == 1 and df.loc["2017-01-01 00:00:00", "rotor_speed"] == pytest.approx(49.9)
    # Slightly negative power when idle is normal, so it is not counted.
    assert df.loc["2017-01-01 00:10:00", "power"] == -17.0
    assert counts["power"] == 0


def test_status_dedupe_keeps_longest_and_open_events(raw):
    df, dropped = status.load_turbine(raw, 1)
    assert dropped == 1
    assert len(df) == 2
    icing = df[df["code"] == 6540].iloc[0]
    assert icing["duration_s"] == 10 * 3600
    assert pd.isna(df[df["status"] == "Warning"].iloc[0]["end"])


def test_quality_gaps():
    idx = pd.date_range("2021-01-01", periods=144 * 10, freq="10min", tz="UTC")
    s = pd.Series(1.0, index=idx)
    s.iloc[144:144 * 5] = np.nan  # 4-day gap
    found = quality.gaps(s, min_days=3)
    assert len(found) == 1 and found[0]["days"] == 4.0
