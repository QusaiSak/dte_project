"""Load, deduplicate and save the status/alarm event logs, one Parquet file per turbine."""
from pathlib import Path

import pandas as pd

from preprocessing.config import STATUS_COLUMNS

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def status_files(raw_dir: Path, turbine: int) -> list[Path]:
    """All yearly status files of one turbine, oldest first."""
    return sorted(raw_dir.glob(f"*/Status_Kelmarsh_{turbine}_*.csv"))


def read_status_file(path: Path) -> pd.DataFrame:
    """Read one status CSV. The first 9 lines are comments."""
    df = pd.read_csv(path, skiprows=9, usecols=list(STATUS_COLUMNS))
    return df.rename(columns=STATUS_COLUMNS)


def load_turbine(raw_dir: Path, turbine: int) -> tuple[pd.DataFrame, int]:
    """All events of one turbine, sorted by start time. Returns the events and the number of duplicates dropped.

    Events that span New Year are listed in both yearly files, so they are deduplicated.
    An end time of '-' (most Informational events) or empty means the event has no end time.
    """
    files = status_files(raw_dir, turbine)
    if not files:
        raise FileNotFoundError(f"No status files for turbine {turbine} in {raw_dir}")
    df = pd.concat([read_status_file(f) for f in files], ignore_index=True)
    df["start"] = pd.to_datetime(df["start"], utc=True, format=TIME_FORMAT)
    df["end"] = pd.to_datetime(df["end"].where(df["end"] != "-"), utc=True, format=TIME_FORMAT)
    df["code"] = df["code"].astype("Int64")
    df["duration_s"] = (df["end"] - df["start"]).dt.total_seconds()
    for col in ["status", "message", "comment", "service_category", "iec_category"]:
        df[col] = df[col].astype("string")

    before = len(df)
    # The same event in two yearly files can have a different end time (cut at the year boundary); keep the longest.
    df = df.sort_values(["start", "duration_s"], ascending=[True, False])
    df = df.drop_duplicates(["start", "status", "code", "message"], keep="first")
    df = df.sort_values(["start", "code"]).reset_index(drop=True)
    return df, before - len(df)


def process_turbine(raw_dir: Path, out_dir: Path, turbine: int) -> tuple[pd.DataFrame, dict]:
    """Load and write one turbine's events. Returns the events and a small summary."""
    df, dropped = load_turbine(raw_dir, turbine)
    out_dir.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out_dir / f"wt{turbine}.parquet", index=False)
    summary = {
        "events": len(df),
        "duplicates_dropped": dropped,
        "by_status": df["status"].value_counts().to_dict(),
    }
    return df, summary
