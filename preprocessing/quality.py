"""Coverage and gap statistics of the cleaned SCADA data, per train/replay period."""
import pandas as pd

from preprocessing.config import PERIODS, SIGNAL_NAMES

ROWS_PER_DAY = 144


def first_valid(df: pd.DataFrame) -> dict[str, str | None]:
    """First timestamp with a value, per signal."""
    out = {}
    for signal in SIGNAL_NAMES:
        ts = df[signal].first_valid_index()
        out[signal] = ts.isoformat() if ts is not None else None
    return out


def coverage(df: pd.DataFrame) -> dict[str, float]:
    """Percentage of rows with a value, per signal."""
    return {s: round(float(df[s].notna().mean() * 100), 2) for s in SIGNAL_NAMES}


def gaps(series: pd.Series, min_days: float) -> list[dict]:
    """Runs of consecutive NaN of at least min_days, as start/end/days."""
    missing = series.isna()
    run_id = (missing != missing.shift()).cumsum()
    runs = series.index.to_series()[missing].groupby(run_id[missing]).agg(["min", "max", "size"])
    runs = runs[runs["size"] >= min_days * ROWS_PER_DAY]
    return [
        {"start": r.min.isoformat(), "end": r.max.isoformat(), "days": round(r.size / ROWS_PER_DAY, 1)}
        for r in runs.itertuples()
    ]


def turbine_report(df: pd.DataFrame, min_gap_days: float = 3) -> dict:
    """Quality report of one cleaned turbine frame."""
    report = {"first_valid": first_valid(df), "periods": {}}
    for name, (start, end) in PERIODS.items():
        part = df[(df.index >= start) & (df.index < end)]
        report["periods"][name] = {
            "rows": len(part),
            "coverage_pct": coverage(part),
            "gaps": {s: gaps(part[s], min_gap_days) for s in SIGNAL_NAMES},
        }
    return report
