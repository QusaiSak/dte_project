"""Run the twin over a period without MQTT or InfluxDB, and save what it would store, for validation.

The messages come from the same code as the replayer and go through the same Farm as the live twin, so the result is
what the dashboard would show, step by step.

Usage:
    python -m twin.offline [--start 2021-01-01] [--end 2023-01-01] [--out data/offline]

Output: one Parquet file per measurement (state, transitions, warnings, ml, farm) in --out.
"""
import argparse
import json
from pathlib import Path

import pandas as pd
from threadpoolctl import threadpool_limits

from ml.model import MODELS_DIR, load_models
from preprocessing.config import EVENT_STATUSES, OUT_DIR, PERIODS, PROJECT_ROOT, TURBINES
from replayer.streams import load_messages
from twin.learn import TWIN_PARAMS
from twin.relations import Layout
from twin.state import Farm
from twin.warmstart import warm_start

MEASUREMENTS = ["state", "transitions", "warnings", "ml", "farm"]


def run(data_dir: Path, models_dir: Path, start: pd.Timestamp, end: pd.Timestamp) -> dict[str, pd.DataFrame]:
    params_file = models_dir / TWIN_PARAMS.name
    models = load_models(models_dir, TURBINES)
    # The twin predicts one row at a time; a thread pool per prediction costs far more than it saves. Limited after
    # loading the models, because the limit only reaches thread libraries that are already loaded.
    threadpool_limits(1)
    farm = Farm(TURBINES, models,
                json.loads(params_file.read_text()) if params_file.exists() else None,
                Layout(json.loads((data_dir / "turbines.json").read_text())))
    warm_start(farm, data_dir, start, EVENT_STATUSES)
    rows = {m: [] for m in MEASUREMENTS}
    for message in load_messages(data_dir, TURBINES, start, end, EVENT_STATUSES):
        for record in farm.handle(message.payload):
            if record["measurement"] in rows:
                rows[record["measurement"]].append({"time": record["time"], **record["tags"], **record["fields"]})
    for record in farm.advance(end.to_pydatetime()):  # finish the last step
        if record["measurement"] in rows:
            rows[record["measurement"]].append({"time": record["time"], **record["tags"], **record["fields"]})
    return {m: pd.DataFrame(r) for m, r in rows.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", default=PERIODS["replay"][0], help="first data time, UTC")
    parser.add_argument("--end", default=PERIODS["replay"][1], help="end of data, UTC, exclusive")
    parser.add_argument("--data", type=Path, default=OUT_DIR, help="folder with the processed Parquet files")
    parser.add_argument("--models", type=Path, default=MODELS_DIR, help="folder with the models and twin.json")
    parser.add_argument("--out", type=Path, default=PROJECT_ROOT / "data" / "offline")
    args = parser.parse_args()

    frames = run(args.data, args.models, pd.Timestamp(args.start, tz="UTC"), pd.Timestamp(args.end, tz="UTC"))
    args.out.mkdir(parents=True, exist_ok=True)
    for measurement, df in frames.items():
        df.to_parquet(args.out / f"{measurement}.parquet")
        print(f"{measurement}: {len(df):,} records", flush=True)
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
