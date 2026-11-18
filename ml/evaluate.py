"""Score the replay period offline with the trained models: anomaly episodes and degradation per component.

Uses the same rules as the twin (ComponentMonitor), without MQTT. Useful for the report (how often the models
alarm, which components degrade) and to pick a replay window for the demo.

Usage:
    python -m ml.evaluate [--start 2021-01-01] [--end 2023-01-01] [--turbines 1 2 3]

Output:
    <models>/replay_anomalies.json
"""
import argparse
import json
from pathlib import Path

import pandas as pd

from ml.model import (BASE_INPUTS, COMPONENTS, DEGRADATION_TREND, FEATURES, MODELS_DIR, ComponentMonitor,
                      NormalBehaviourModel, add_power_history, load_models, producing, stop_mask)
from preprocessing.config import OUT_DIR, PERIODS, TURBINES, VALID_RANGES


def scored_rows(data_dir: Path, turbine: int, component: str, model: NormalBehaviourModel, start, end) -> pd.DataFrame:
    """Every row the twin could score, with its fields; rows still warming up have status "warming up" only.

    Like in the twin, an out-of-range reading is not used, and a row is only scored after an hour of production.
    """
    target = COMPONENTS[component]
    scada = pd.read_parquet(data_dir / "scada" / f"wt{turbine}.parquet")
    status = pd.read_parquet(data_dir / "status" / f"wt{turbine}.parquet")
    for signal in BASE_INPUTS + [target]:
        low, high = VALID_RANGES[signal]
        scada[signal] = scada[signal].where(scada[signal].between(low, high))
    df = add_power_history(scada)
    df = df[(df.index >= start) & (df.index < end)]
    stopped = stop_mask(df.index, status)
    usable = (df[FEATURES + [target, "power_min_1h"]].notna().all(axis=1) & producing(df["power_min_1h"])).to_numpy()
    df, stopped = df[usable], stopped[usable]
    predicted = model.predict(df[FEATURES].to_numpy()) if len(df) else []
    monitor = ComponentMonitor(model)
    rows = []
    for time, inputs, actual, stop, pred in zip(df.index.to_pydatetime(), df[FEATURES].to_dict("records"),
                                                 df[target], stopped, predicted):
        fields = monitor.score(time, inputs, float(actual), bool(stop), float(pred))
        rows.append(fields or {"status": monitor.status})
    return pd.DataFrame(rows, index=df.index)


def episodes(df: pd.DataFrame) -> list[dict]:
    """Runs of consecutive scored rows with an active alarm."""
    flag = df["anomaly"]
    run_id = (flag != flag.shift()).cumsum()
    return [
        {
            "start": run.index[0].isoformat(),
            "end": run.index[-1].isoformat(),
            "steps": len(run),
            "max_smoothed_residual": round(float(run["smoothed_residual"].max()), 2),
            "max_temperature": round(float(run["actual"].max()), 1),
            "unusual_inputs_pct": round(float(run["unusual_inputs"].mean() * 100), 1),
        }
        for _, run in df[flag].groupby(run_id[flag])
    ]


def summary(df: pd.DataFrame) -> dict:
    scored = df[df["status"] != "warming up"].astype({"anomaly": bool, "degrading": bool, "unusual_inputs": bool})
    trend = scored[DEGRADATION_TREND].dropna() if DEGRADATION_TREND in scored else pd.Series(dtype=float)
    degrading = scored.index[scored["degrading"]]
    return {
        "scored_rows": len(scored),
        "warming_up_rows": int((df["status"] == "warming up").sum()),
        "mae": round(float(scored["residual"].abs().mean()), 3),
        "bias": round(float(scored["residual"].mean()), 3),
        "anomalous_pct": round(float(scored["anomaly"].mean() * 100), 3),
        "unusual_inputs_pct": round(float(scored["unusual_inputs"].mean() * 100), 3),
        "degrading_pct": round(float(scored["degrading"].mean() * 100), 2),
        "first_degrading": degrading[0].isoformat() if len(degrading) else None,
        f"{DEGRADATION_TREND}_last": round(float(trend.iloc[-1]), 3) if len(trend) else None,
        f"{DEGRADATION_TREND}_max": round(float(trend.max()), 3) if len(trend) else None,
        "episodes": episodes(scored),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", default=PERIODS["replay"][0], help="first data time, UTC")
    parser.add_argument("--end", default=PERIODS["replay"][1], help="end of data, UTC, exclusive")
    parser.add_argument("--data", type=Path, default=OUT_DIR, help="folder with the processed Parquet files")
    parser.add_argument("--models", type=Path, default=MODELS_DIR, help="folder with the trained models")
    parser.add_argument("--turbines", type=int, nargs="+", default=TURBINES)
    args = parser.parse_args()

    models = load_models(args.models, args.turbines)
    if not models:
        parser.error(f"No models in {args.models}; run python -m ml.train first")
    start, end = pd.Timestamp(args.start, tz="UTC"), pd.Timestamp(args.end, tz="UTC")
    report = {}
    for t, components in models.items():
        for component, model in components.items():
            df = scored_rows(args.data, t, component, model, start, end)
            if (df["status"] == "warming up").all():
                print(f"WT{t} {component}: no rows to score", flush=True)
                continue
            s = report.setdefault(f"wt{t}", {})[component] = summary(df)
            print(f"WT{t} {component}: {s['scored_rows']:,} scored, {s['warming_up_rows']:,} warming up | "
                  f"MAE {s['mae']} °C, bias {s['bias']} | {len(s['episodes'])} alarm episodes, {s['anomalous_pct']}% "
                  f"| degrading {s['degrading_pct']}% (first {s['first_degrading']}), {DEGRADATION_TREND} "
                  f"last {s[f'{DEGRADATION_TREND}_last']} max {s[f'{DEGRADATION_TREND}_max']} "
                  f"| unusual inputs {s['unusual_inputs_pct']}%", flush=True)
    out = args.models / "replay_anomalies.json"
    out.write_text(json.dumps({"start": args.start, "end": args.end, "turbines": report}, indent=2))
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
