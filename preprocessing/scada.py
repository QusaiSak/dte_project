"""Load and save the 10-minute SCADA data as recorded, one Parquet file per turbine."""
from pathlib import Path

import pandas as pd

from preprocessing.config import FREQ, SIGNAL_NAMES, SIGNALS, TIMESTAMP_COLUMN, VALID_RANGES


def scada_files(raw_dir: Path, turbine: int) -> list[Path]:
    """All yearly SCADA files of one turbine, oldest first."""
    return sorted(raw_dir.glob(f"*/Turbine_Data_Kelmarsh_{turbine}_*.csv"))


def read_scada_file(path: Path) -> pd.DataFrame:
    """Read the 8 signals of one SCADA CSV. The first 9 lines are comments; the header starts with '# '."""
    df = pd.read_csv(path, skiprows=9, usecols=[TIMESTAMP_COLUMN, *SIGNALS])
    df = df.rename(columns={TIMESTAMP_COLUMN: "timestamp", **SIGNALS})
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    return df


def load_turbine(raw_dir: Path, turbine: int) -> tuple[pd.DataFrame, int, int]:
    """All years of one turbine, deduplicated and on a complete 10-minute timeline.

    Returns the frame, the number of duplicate rows dropped and the number of missing timestamps added.
    """
    files = scada_files(raw_dir, turbine)
    if not files:
        raise FileNotFoundError(f"No SCADA files for turbine {turbine} in {raw_dir}")
    df = pd.concat([read_scada_file(f) for f in files], ignore_index=True)
    before = len(df)
    df = df.drop_duplicates("timestamp", keep="first").sort_values("timestamp")
    grid = pd.date_range(df["timestamp"].min(), df["timestamp"].max(), freq=FREQ, name="timestamp")
    added = len(grid) - len(df)
    return df.set_index("timestamp").reindex(grid)[SIGNAL_NAMES], before - len(df), added


def count_out_of_range(df: pd.DataFrame) -> dict[str, int]:
    """Number of readings outside the valid range, per signal. The readings themselves are kept."""
    return {
        signal: int((df[signal].notna() & ~df[signal].between(low, high)).sum())
        for signal, (low, high) in VALID_RANGES.items()
    }


def process_turbine(raw_dir: Path, out_dir: Path, turbine: int) -> tuple[pd.DataFrame, dict]:
    """Load and write one turbine. Returns the frame and a small summary."""
    raw, duplicates, added = load_turbine(raw_dir, turbine)
    df = raw.astype("float32")
    out_dir.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out_dir / f"wt{turbine}.parquet")
    summary = {
        "rows": len(df),
        "start": df.index.min().isoformat(),
        "end": df.index.max().isoformat(),
        "duplicate_rows_dropped": duplicates,
        "missing_timestamps_added": added,
        "out_of_range": count_out_of_range(raw),
    }
    return df, summary
