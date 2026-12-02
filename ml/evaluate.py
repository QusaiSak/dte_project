"""Score the replay period offline with the trained models: anomaly episodes and degradation per component.

Uses the same rules as the twin (ComponentMonitor), without MQTT. Useful for the report (how often the models
alarm, which components degrade) and to pick a replay window for the demo.

With --inject it also measures how fast a fault is found. There are no confirmed failures in the data, so a slow
temperature rise is added to the real replay data: from each onset it grows linearly to INJECTED_RISE over
RAMP_DAYS and then holds. The delay is the data time from the onset to the first alarm (or degrading flag) that the
clean data does not have at that time.

Usage:
    python -m ml.evaluate [--start 2021-01-01] [--end 2023-01-01] [--turbines 1 2 3] [--inject]

Output:
    <models>/replay_anomalies.json
    <models>/fault_injection.json   with --inject
"""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from ml.model import (BASE_INPUTS, COMPONENTS, DEGRADATION_TREND, FEATURES, MODELS_DIR, ComponentMonitor,
                      NormalBehaviourModel, add_history, load_models, producing, stop_mask)
from preprocessing.config import OUT_DIR, PERIODS, TURBINES, VALID_RANGES

INJECTED_RISE = {"gearbox": 3.0, "gear_bearing": 5.0, "generator_bearing": 5.0}  # °C the injected fault reaches after RAMP_DAYS
RAMP_DAYS = 14
HOLD_DAYS = 14  # the rise is held this long after the ramp; not found by then counts as missed
LEAD_DAYS = 35  # scored before each onset, so the 30-day trend is filled as in a running twin
ONSET_EVERY = pd.Timedelta(days=60)


def usable_rows(data_dir: Path, turbine: int, component: str, model: NormalBehaviourModel, start, end):
    """The rows the twin could score (inputs present, producing for an hour), their Stop flags and predictions.

    Like in the twin, an out-of-range reading is not used.
    """
    target = COMPONENTS[component]
    scada = pd.read_parquet(data_dir / "scada" / f"wt{turbine}.parquet")
    status = pd.read_parquet(data_dir / "status" / f"wt{turbine}.parquet")
    for signal in BASE_INPUTS + [target]:
        low, high = VALID_RANGES[signal]
        scada[signal] = scada[signal].where(scada[signal].between(low, high))
    df = add_history(scada)
    df = df[(df.index >= start) & (df.index < end)]
    stopped = stop_mask(df.index, status)
    usable = (df[FEATURES + [target, "power_min_1h"]].notna().all(axis=1) & producing(df["power_min_1h"])).to_numpy()
    df, stopped = df[usable], stopped[usable]
    predicted = model.predict(df[FEATURES].to_numpy()) if len(df) else np.array([])
    return df, stopped, predicted


def score(df: pd.DataFrame, stopped: np.ndarray, predicted: np.ndarray, model: NormalBehaviourModel,
          actual: pd.Series) -> pd.DataFrame:
    """Every usable row with its fields; rows below normal temperature have scored = False and no health fields."""
    monitor = ComponentMonitor(model)
    rows = []
    for time, inputs, value, stop, pred in zip(df.index.to_pydatetime(), df[FEATURES].to_dict("records"),
                                                actual, stopped, predicted):
        rows.append({"anomaly": False, "degrading": False}
                    | monitor.score(time, inputs, float(value), bool(stop), float(pred)))
    return pd.DataFrame(rows, index=df.index)


def first_new_flag(injected: pd.DataFrame, clean: pd.DataFrame, flag: str, onset: pd.Timestamp) -> float | None:
    """Days from the onset to the first row flagged with the fault injected but not without it; None if missed."""
    end = onset + pd.Timedelta(days=RAMP_DAYS + HOLD_DAYS)
    window = (injected.index >= onset) & (injected.index < end)
    new = injected[flag].astype(bool) & ~clean[flag].astype(bool)
    hits = injected.index[window & new.to_numpy()]
    return round((hits[0] - onset) / pd.Timedelta(days=1), 2) if len(hits) else None


def inject(df: pd.DataFrame, stopped: np.ndarray, predicted: np.ndarray, model: NormalBehaviourModel, component: str,
           start, end, clean: pd.DataFrame) -> dict:
    """Detection delays of an injected slow rise from every onset in [start, end), on the rows from usable_rows."""
    actual = df[COMPONENTS[component]]
    onsets = pd.date_range(start + pd.Timedelta(days=LEAD_DAYS),
                           end - pd.Timedelta(days=RAMP_DAYS + HOLD_DAYS), freq=ONSET_EVERY)
    results = []
    for onset in onsets:
        part = (df.index >= onset - pd.Timedelta(days=LEAD_DAYS)) & (df.index < onset + pd.Timedelta(days=RAMP_DAYS + HOLD_DAYS))
        age = ((df.index[part] - onset) / pd.Timedelta(days=RAMP_DAYS)).to_numpy()
        rise = np.clip(age, 0, 1) * INJECTED_RISE[component]
        injected = score(df[part], stopped[part], predicted[part], model, actual[part] + rise)
        results.append({
            "onset": onset.isoformat(),
            "alarm_after_days": first_new_flag(injected, clean.loc[injected.index], "anomaly", onset),
            "degrading_after_days": first_new_flag(injected, clean.loc[injected.index], "degrading", onset),
        })
    alarms = [r["alarm_after_days"] for r in results if r["alarm_after_days"] is not None]
    missed = RAMP_DAYS + HOLD_DAYS
    return {
        "rise": INJECTED_RISE[component],
        "onsets": len(results),
        "detected_pct": round(100 * len(alarms) / len(results), 1) if results else None,
        "median_alarm_after_days": round(float(np.median(alarms)), 2) if alarms else None,
        # a missed fault counts as found at the end of the hold, so detection rate and speed are one number
        "mean_alarm_after_days": round(float(np.mean([r["alarm_after_days"] if r["alarm_after_days"] is not None
                                                      else missed for r in results])), 2) if results else None,
        "false_alarm_episodes": len(episodes(clean[clean["scored"]].astype({"anomaly": bool}))),
        "results": results,
    }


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
    scored = df[df["scored"]].astype({"anomaly": bool, "degrading": bool, "unusual_inputs": bool})
    trend = scored[DEGRADATION_TREND].dropna() if DEGRADATION_TREND in scored else pd.Series(dtype=float)
    degrading = scored.index[scored["degrading"]]
    return {
        "scored_rows": len(scored),
        "below_normal_rows": int((~df["scored"]).sum()),
        "mae": round(float(scored["residual"].abs().mean()), 3),
        "rmse": round(float(np.sqrt((scored["residual"] ** 2).mean())), 3),
        "bias": round(float(scored["residual"].mean()), 3),
        "r2": round(float(1 - (scored["residual"] ** 2).sum() / ((scored["actual"] - scored["actual"].mean()) ** 2).sum()), 3),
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
    parser.add_argument("--inject", action="store_true", help="also measure detection delays of injected faults")
    args = parser.parse_args()

    models = load_models(args.models, args.turbines)
    if not models:
        parser.error(f"No models in {args.models}; run python -m ml.train first")
    start, end = pd.Timestamp(args.start, tz="UTC"), pd.Timestamp(args.end, tz="UTC")
    report, injection = {}, {}
    for t, components in models.items():
        for component, model in components.items():
            rows = usable_rows(args.data, t, component, model, start, end)
            df = score(*rows, model, rows[0][COMPONENTS[component]])
            if not df["scored"].any():
                print(f"WT{t} {component}: no rows to score", flush=True)
                continue
            s = report.setdefault(f"wt{t}", {})[component] = summary(df)
            print(f"WT{t} {component}: {s['scored_rows']:,} scored, {s['below_normal_rows']:,} below normal temperature | "
                  f"MAE {s['mae']} °C, bias {s['bias']} | {len(s['episodes'])} alarm episodes, {s['anomalous_pct']}% "
                  f"| degrading {s['degrading_pct']}% (first {s['first_degrading']}), {DEGRADATION_TREND} "
                  f"last {s[f'{DEGRADATION_TREND}_last']} max {s[f'{DEGRADATION_TREND}_max']} "
                  f"| unusual inputs {s['unusual_inputs_pct']}%", flush=True)
            if args.inject:
                i = injection.setdefault(f"wt{t}", {})[component] = inject(*rows, model, component, start, end, df)
                print(f"   injected +{i['rise']} °C over {RAMP_DAYS} days: alarm in {i['detected_pct']}% of "
                      f"{i['onsets']} onsets, median after {i['median_alarm_after_days']} days", flush=True)
    out = args.models / "replay_anomalies.json"
    out.write_text(json.dumps({"start": args.start, "end": args.end, "turbines": report}, indent=2))
    print(f"Wrote {out}")
    if args.inject:
        out = args.models / "fault_injection.json"
        out.write_text(json.dumps({"start": args.start, "end": args.end, "ramp_days": RAMP_DAYS,
                                   "hold_days": HOLD_DAYS, "turbines": injection}, indent=2))
        print(f"Wrote {out}")


if __name__ == "__main__":
    main()
