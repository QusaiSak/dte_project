"""Choose the alarm settings of each component (SCORING in ml.model) without looking at the replay period.

The real setup is mirrored inside the training period: the models are fitted on 2016-05-03 → 2017-12-31, their
thresholds are calibrated on 2018 (as train.py does on 2020), they are refitted on 2016-05-03 → 2018-12-31, and
2019-2020 is scored as if it were the replay: alarm episodes on the clean data, and how fast an injected slow rise
is found (as ml.evaluate --inject). The replay period 2021-2022 is never read.

Rule, fixed before looking at the results: per component, the setting with the lowest mean days to alarm (a missed
fault counts as RAMP_DAYS + HOLD_DAYS) among those with at most FALSE_ALARM_BUDGET alarm episodes per turbine per
year on the clean data. The budget is an operator requirement, not a fitted value.

Usage:
    python -m ml.tune [--data data/processed] [--out data/models/tuning.json]

Prints the full grid and the chosen settings, and says whether SCORING in ml/model.py matches them.
"""
import argparse
import itertools
import json
from concurrent.futures import ProcessPoolExecutor
from datetime import timedelta
from pathlib import Path

import pandas as pd

from ml.evaluate import HOLD_DAYS, RAMP_DAYS, episodes, inject, score, usable_rows
from ml.model import COMPONENTS, MODELS_DIR, SCORING
from ml.train import build_model, calibrate, fit, producing_rows, validate, warm_rows
from preprocessing.config import OUT_DIR, TURBINES

FIT_PERIOD = ("2016-05-03", "2019-01-01")
CALIBRATION_START = "2018-01-01"
DEV_PERIOD = ("2019-01-01", "2021-01-01")
FALSE_ALARM_BUDGET = 6.0  # alarm episodes per turbine per year on data without known faults: one every two months
SMOOTHS = [timedelta(hours=1), timedelta(hours=3), timedelta(hours=6)]
LOAD_SCALED = [False, True]
SIGMAS = [3.0, 3.5, 4.0, 4.5, 5.0, 6.0]


def tune_turbine(data_dir: Path, turbine: int) -> list[dict]:
    """Alarm episodes and injected-fault delays of every setting, for one turbine on the development period."""
    rows = producing_rows(data_dir, turbine, FIT_PERIOD)
    start, end = (pd.Timestamp(d, tz="UTC") for d in DEV_PERIOD)
    results = []
    for component, target in COMPONENTS.items():
        df, warm_threshold = warm_rows(rows, target)
        metrics, residual, load = validate(df, target, CALIBRATION_START)
        regressor = fit(df, target)
        scored = None  # the usable rows and predictions do not depend on the setting
        for smooth, scaled, sigma in itertools.product(SMOOTHS, LOAD_SCALED, SIGMAS):
            calibration = calibrate(residual, load, {"smooth": smooth, "load_scaled": scaled, "sigma": sigma})
            model = build_model(regressor, df, turbine, component, "tune", FIT_PERIOD, CALIBRATION_START,
                                warm_threshold, metrics, calibration)
            scored = scored or usable_rows(data_dir, turbine, component, model, start, end)
            clean = score(*scored, model, scored[0][target])
            injected = inject(*scored, model, component, start, end, clean)
            warm = clean[clean["status"] != "warming up"]
            results.append({
                "turbine": turbine, "component": component, "smooth_hours": smooth / timedelta(hours=1),
                "load_scaled": scaled, "sigma": sigma, "false_alarm_episodes": injected["false_alarm_episodes"],
                "mean_alarm_after_days": injected["mean_alarm_after_days"], "detected_pct": injected["detected_pct"],
                "degrading_pct": round(float(warm["degrading"].astype(bool).mean() * 100), 2),
            })
    print(f"WT{turbine} done", flush=True)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=OUT_DIR, help="folder with the processed Parquet files")
    parser.add_argument("--out", type=Path, default=MODELS_DIR / "tuning.json")
    args = parser.parse_args()

    with ProcessPoolExecutor() as pool:
        rows = [r for turbine in pool.map(tune_turbine, [args.data] * len(TURBINES), TURBINES) for r in turbine]
    years = (pd.Timestamp(DEV_PERIOD[1]) - pd.Timestamp(DEV_PERIOD[0])) / pd.Timedelta(days=365.25)
    grid = (pd.DataFrame(rows)
            .groupby(["component", "smooth_hours", "load_scaled", "sigma"])
            .agg(false_alarms_per_turbine_year=("false_alarm_episodes", lambda x: x.sum() / len(x) / years),
                 mean_alarm_after_days=("mean_alarm_after_days", "mean"), detected_pct=("detected_pct", "mean"),
                 degrading_pct=("degrading_pct", "max"))
            .round(2).reset_index())
    pd.set_option("display.width", 200)
    print(grid.to_string(index=False))

    chosen, matches = {}, True
    for component, options in grid.groupby("component"):
        allowed = options[options["false_alarms_per_turbine_year"] <= FALSE_ALARM_BUDGET]
        best = allowed.sort_values(["mean_alarm_after_days", "false_alarms_per_turbine_year"]).iloc[0]
        chosen[component] = best.to_dict()
        current = SCORING[component]
        same = (current["smooth"] == timedelta(hours=best["smooth_hours"])
                and current["load_scaled"] == best["load_scaled"] and current["sigma"] == best["sigma"])
        matches &= same
        print(f"{component}: smooth {best['smooth_hours']:g} h, load-scaled {best['load_scaled']}, "
              f"{best['sigma']} sigma -> {best['false_alarms_per_turbine_year']} false alarms per turbine-year, "
              f"mean {best['mean_alarm_after_days']} days to alarm, {best['detected_pct']}% found"
              + ("" if same else "  (SCORING in ml/model.py differs)"))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"fit_period": FIT_PERIOD, "calibration_start": CALIBRATION_START,
                                    "dev_period": DEV_PERIOD, "false_alarm_budget": FALSE_ALARM_BUDGET,
                                    "ramp_days": RAMP_DAYS, "hold_days": HOLD_DAYS, "chosen": chosen,
                                    "grid": grid.to_dict("records"), "per_turbine": rows}, indent=2, default=str))
    print(f"Wrote {args.out}" + ("" if matches else "; update SCORING in ml/model.py to the chosen settings"))


if __name__ == "__main__":
    main()
