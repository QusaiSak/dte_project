"""Train one normal-behaviour model per turbine and component: the gear oil and generator bearing temperatures
from wind speed, power, ambient temperature and the mean power over the last 1 h, 3 h and 12 h.

Only the training period is used. The last year of it is held out to measure the error and to set the alarm and
degradation thresholds; the saved model is then refitted on the whole training period.

Usage:
    python -m ml.train [--data data/processed] [--models data/models] [--turbines 1 2 3] [--components gearbox]

Output per turbine and component:
    <models>/wt<N>_<component>.joblib   the regressor
    <models>/wt<N>_<component>.json     version, thresholds, input range, validation metrics and a summary of the
                                        training inputs (for drift checks)
"""
import argparse
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import sklearn
from sklearn.ensemble import HistGradientBoostingRegressor

from ml.model import (COMPONENTS, DEGRADATION_SIGMA, DEGRADATION_TREND, FEATURES, MODELS_DIR, PRODUCING_KW,
                      SMOOTH_WINDOW, THRESHOLD_SIGMA, TRENDS, WARM_QUANTILE, NormalBehaviourModel, add_power_history,
                      producing, stop_mask)
from preprocessing.config import OUT_DIR, PERIODS, TURBINES

VALIDATION_START = "2020-01-01"  # the last year of the training period
DRIFT_SAMPLE = 2000  # training inputs kept per feature for KS tests against the replayed data


def producing_rows(data_dir: Path, turbine: int) -> pd.DataFrame:
    """Rows of the training period with all inputs present, producing for the last hour and no Stop event.

    The power history is computed on the full timeline, so the first rows of the period have it too.
    Out-of-range readings are not removed; none of them are in the model's inputs or targets.
    """
    scada = add_power_history(pd.read_parquet(data_dir / "scada" / f"wt{turbine}.parquet"))
    status = pd.read_parquet(data_dir / "status" / f"wt{turbine}.parquet")
    start, end = PERIODS["train"]
    df = scada[(scada.index >= start) & (scada.index < end)]
    complete = df[FEATURES + ["power_min_1h"]].notna().all(axis=1).to_numpy()
    running = producing(df["power_min_1h"]).to_numpy() & ~stop_mask(df.index, status)
    return df.loc[complete & running, FEATURES + list(COMPONENTS.values())]


def new_regressor() -> HistGradientBoostingRegressor:
    return HistGradientBoostingRegressor(max_iter=300, learning_rate=0.1, random_state=0)


def fit(df: pd.DataFrame, target: str) -> HistGradientBoostingRegressor:
    # Fitted on plain arrays, so the twin can predict from an array without feature-name warnings.
    return new_regressor().fit(df[FEATURES].to_numpy(), df[target].to_numpy())


def validate(df: pd.DataFrame, target: str) -> tuple[dict, float, float]:
    """Fit on the years before VALIDATION_START and score the year after.

    Returns the metrics, the alarm threshold (on the one-hour smoothed residual) and the degradation threshold
    (on the long-term trend), THRESHOLD_SIGMA and DEGRADATION_SIGMA standard deviations of what a healthy year shows.
    """
    fit_part = df[df.index < VALIDATION_START]
    val_part = df[df.index >= VALIDATION_START]
    regressor = fit(fit_part, target)
    residual = val_part[target] - regressor.predict(val_part[FEATURES].to_numpy())
    smoothed = residual.rolling(SMOOTH_WINDOW).mean()  # the same one-hour window as the twin
    length, min_count = TRENDS[DEGRADATION_TREND]
    trend = residual.rolling(length, min_periods=min_count).mean()
    baseline = val_part[target] - fit_part[target].mean()
    metrics = {
        "fit_rows": len(fit_part),
        "validation_rows": len(val_part),
        "mae": round(float(residual.abs().mean()), 3),
        "rmse": round(float(np.sqrt((residual ** 2).mean())), 3),
        "bias": round(float(residual.mean()), 3),
        "baseline_mae": round(float(baseline.abs().mean()), 3),
        "smoothed_residual_std": round(float(smoothed.std()), 3),
        f"{DEGRADATION_TREND}_std": round(float(trend.std()), 3),
    }
    return metrics, THRESHOLD_SIGMA * float(smoothed.std()), DEGRADATION_SIGMA * float(trend.std())


def input_summary(df: pd.DataFrame) -> dict:
    """Distribution of the training inputs, for drift checks without the training data."""
    sample = df.sample(min(DRIFT_SAMPLE, len(df)), random_state=0)
    return {
        feature: {
            "mean": round(float(df[feature].mean()), 4),
            "std": round(float(df[feature].std()), 4),
            "quantiles": {str(q): round(float(df[feature].quantile(q)), 4) for q in (0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99)},
            "sample": [round(float(v), 4) for v in sample[feature]],
        }
        for feature in FEATURES
    }


def train_component(rows: pd.DataFrame, turbine: int, component: str, version: str) -> NormalBehaviourModel:
    target = COMPONENTS[component]
    df = rows[rows[target].notna()]
    warm_threshold = float(df[target].quantile(WARM_QUANTILE))
    df = df[df[target] >= warm_threshold]  # trained on the same steps the twin scores
    metrics, threshold, trend_threshold = validate(df, target)
    meta = {
        "version": version,
        "turbine": turbine,
        "component": component,
        "features": FEATURES,
        "target": target,
        "train_period": PERIODS["train"],
        "validation_start": VALIDATION_START,
        "producing_kw": PRODUCING_KW,
        "train_rows": len(df),
        "sklearn_version": sklearn.__version__,
        "threshold": round(threshold, 4),
        "trend_threshold": round(trend_threshold, 4),
        "warm_threshold": round(warm_threshold, 2),
        "input_range": {f: [round(float(df[f].min()), 4), round(float(df[f].max()), 4)] for f in FEATURES},
        "validation": metrics,
        "inputs": input_summary(df),
    }
    return NormalBehaviourModel(fit(df, target), meta)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=OUT_DIR, help="folder with the processed Parquet files")
    parser.add_argument("--models", type=Path, default=MODELS_DIR, help="output folder for the models")
    parser.add_argument("--turbines", type=int, nargs="+", default=TURBINES)
    parser.add_argument("--components", nargs="+", default=list(COMPONENTS), choices=list(COMPONENTS))
    args = parser.parse_args()

    # One version for every model of this run; the twin stores it with each result, so scores stay traceable.
    version = datetime.now(timezone.utc).strftime("%Y%m%dT%H%MZ")
    for t in args.turbines:
        rows = producing_rows(args.data, t)
        for component in args.components:
            model = train_component(rows, t, component, version)
            model.save(args.models, t, component)
            v = model.meta["validation"]
            print(f"WT{t} {component}: {model.meta['train_rows']:,} rows | 2020 MAE {v['mae']} °C "
                  f"(baseline {v['baseline_mae']}), bias {v['bias']} | alarm above +{model.threshold:.2f} °C, "
                  f"degrading above +{model.trend_threshold:.2f} °C, warm from {model.warm_threshold} °C", flush=True)
    print(f"Wrote version {version} to {args.models}")


if __name__ == "__main__":
    main()
