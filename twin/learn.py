"""Learn the twin's parameters from the training period only: power curve, cut-in wind speed, temperature limits and
how far a turbine's wind speed normally strays from the rest of the farm.

Usage:
    python -m twin.learn [--data data/processed] [--out data/models/twin.json]

The replay period is never read, like for the ML models.
"""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from ml.model import MODELS_DIR, stop_mask
from preprocessing.config import OUT_DIR, PERIODS, TURBINES, VALID_RANGES
from twin.rules import (CURVE_BIN, CURVE_MIN_ROWS, MARGIN_SIGNALS, WIND_DEVIATION_MIN_STEPS, WIND_DEVIATION_WINDOW,
                        WIND_MIN_OTHERS)

TWIN_PARAMS = MODELS_DIR / "twin.json"
LIMIT_QUANTILE = 0.999  # temperature limit and wind deviation limit: what normal operation exceeds 0.1 % of the time


def load(data_dir: Path, turbine: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The training period of one turbine, with out-of-range readings removed as the twin does."""
    scada = pd.read_parquet(data_dir / "scada" / f"wt{turbine}.parquet")
    status = pd.read_parquet(data_dir / "status" / f"wt{turbine}.parquet")
    start, end = PERIODS["train"]
    scada = scada[(scada.index >= start) & (scada.index < end)].copy()
    for signal, (low, high) in VALID_RANGES.items():
        scada[signal] = scada[signal].where(scada[signal].between(low, high))
    return scada, status


def power_curve(scada: pd.DataFrame, status: pd.DataFrame) -> dict:
    """Median power per wind speed bin while no Stop or Curtailment event is active (IEC method of bins)."""
    events = status[status["status"].isin(["Stop", "Curtailment"])].assign(status="Stop")
    normal = scada[~stop_mask(scada.index, events)].dropna(subset=["wind_speed", "power"])
    bins = np.floor(normal["wind_speed"] / CURVE_BIN) * CURVE_BIN + CURVE_BIN / 2
    grouped = normal["power"].groupby(bins)
    median = grouped.median()[grouped.size() >= CURVE_MIN_ROWS]
    return {"wind": [round(float(w), 2) for w in median.index], "power": [round(float(p), 1) for p in median]}


def cut_in(curve: dict) -> float:
    """The lower edge of the first bin whose median power is above zero."""
    return next(w - CURVE_BIN / 2 for w, p in zip(curve["wind"], curve["power"]) if p > 0)


def wind_deviation_limits(winds: pd.DataFrame) -> dict[int, float]:
    """Per turbine, LIMIT_QUANTILE of the 1-hour mean distance of its wind speed to the median of the others."""
    limits = {}
    for t in winds:
        others = winds.drop(columns=t)
        median = others.median(axis=1).where(others.notna().sum(axis=1) >= WIND_MIN_OTHERS)
        deviation = (winds[t] - median).abs().rolling(WIND_DEVIATION_WINDOW, min_periods=WIND_DEVIATION_MIN_STEPS).mean()
        limits[t] = round(float(deviation.quantile(LIMIT_QUANTILE)), 3)
    return limits


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=OUT_DIR, help="folder with the processed Parquet files")
    parser.add_argument("--out", type=Path, default=TWIN_PARAMS)
    args = parser.parse_args()

    frames = {}
    for t in TURBINES:
        scada, status = load(args.data, t)
        frames[t] = (scada, status, power_curve(scada, status))
    deviation = wind_deviation_limits(pd.DataFrame({t: scada["wind_speed"] for t, (scada, _, _) in frames.items()}))
    turbines = {}
    for t, (scada, _, curve) in frames.items():
        turbines[str(t)] = {
            "power_curve": curve,
            "cut_in": cut_in(curve),
            "temperature_limit": {s: round(float(scada[s].quantile(LIMIT_QUANTILE)), 2) for s in MARGIN_SIGNALS.values()},
            "wind_deviation_limit": deviation[t],
        }
        print(f"WT{t}: cut-in {turbines[str(t)]['cut_in']} m/s, limits {turbines[str(t)]['temperature_limit']}, "
              f"wind deviation limit {deviation[t]} m/s", flush=True)
    params = {
        "version": datetime.now(timezone.utc).strftime("%Y%m%dT%H%MZ"),
        "train_period": PERIODS["train"],
        "turbines": turbines,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(params, indent=2))
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
