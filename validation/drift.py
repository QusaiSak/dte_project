from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import ks_2samp

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script from the project root

from ml.evaluate import usable_rows  # noqa: E402
from ml.model import BASE_INPUTS, COMPONENTS, MODELS_DIR, load_models  # noqa: E402
from preprocessing.config import OUT_DIR, PERIODS, TURBINES  # noqa: E402

ROLLING = "30D"
ROLLING_MIN_DAYS = 7      # a 30-day mean needs scored data on at least this many days
KS_INPUTS = BASE_INPUTS + ["ambient_mean_6h"]  # the measured inputs; the other features are means of these
KS_MIN_ROWS = 200         # a quarter with fewer producing rows is not tested


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------
def scored_residuals(data_dir: Path, turbine: int, component: str, model, start, end) -> pd.DataFrame:
    """Rows the twin would score in [start, end): producing, inputs present, no Stop, component warmed up."""
    df, stopped, predicted = usable_rows(data_dir, turbine, component, model, start, end)
    target = COMPONENTS[component]
    out = pd.DataFrame({"actual": df[target], "predicted": predicted}, index=df.index)
    out["residual"] = out["actual"] - out["predicted"]
    warm = out["actual"] >= model.meta["warm_threshold"]
    return out[~stopped & warm.to_numpy()]


def quarter_of(index: pd.DatetimeIndex) -> pd.Series:
    return pd.Series(index.year.astype(str) + "Q" + index.quarter.astype(str), index=index)


# --------------------------------------------------------------------------
# 1. Residual drift
# --------------------------------------------------------------------------
def residual_drift(res: pd.DataFrame, limit: float) -> tuple[dict, pd.Series, pd.DataFrame]:
    daily = res["residual"].resample("1D").agg(["sum", "count"])
    roll = daily.rolling(ROLLING, min_periods=1).sum()
    days = (daily["count"] > 0).astype(int).rolling(ROLLING, min_periods=1).sum()
    rolling = (roll["sum"] / roll["count"]).where(days >= ROLLING_MIN_DAYS)
    over = rolling > limit
    summary = {
        "scored_rows": len(res),
        "bias": round(res["residual"].mean(), 3),
        "mae": round(res["residual"].abs().mean(), 3),
        "limit": round(limit, 3),
        "rolling_min": round(rolling.min(), 3),
        "rolling_max": round(rolling.max(), 3),
        "rolling_last": round(rolling.dropna().iloc[-1], 3) if rolling.notna().any() else np.nan,
        "days_over_limit": int(over.sum()),
        "days_over_limit_pct": round(over.sum() / rolling.notna().sum() * 100, 1) if rolling.notna().any() else np.nan,
        "first_over_limit": f"{rolling[over].index[0]:%Y-%m-%d}" if over.any() else "",
    }
    g = res["residual"].groupby(quarter_of(res.index))
    quarterly = pd.DataFrame({"rows": g.size(), "bias": g.mean().round(3), "mae": g.apply(lambda s: s.abs().mean()).round(3)})
    return summary, rolling, quarterly


# --------------------------------------------------------------------------
# 2. Input drift
# --------------------------------------------------------------------------
def ks_tests(train: pd.DataFrame, replay: pd.DataFrame, turbine: int) -> list[dict]:
    """KS D per input and calendar quarter: each training year against the other training years (baseline), and each
    replay quarter against all training years."""
    rows = []
    for q in range(1, 5):
        tq = train[train.index.quarter == q]
        rq = replay[replay.index.quarter == q]
        for feature in KS_INPUTS:
            def test(sample, reference, period, kind):
                a, b = sample[feature].dropna(), reference[feature].dropna()
                if len(a) < KS_MIN_ROWS or len(b) < KS_MIN_ROWS:
                    return
                r = ks_2samp(a, b)
                rows.append({"turbine": turbine, "input": feature, "quarter": q, "period": period, "kind": kind,
                             "rows": len(a), "reference_rows": len(b), "D": round(r.statistic, 4),
                             "p_value": r.pvalue, "median_shift": round(a.median() - b.median(), 3)})
            for year in sorted(set(tq.index.year)):
                in_year = tq.index.year == year
                test(tq[in_year], tq[~in_year], f"{year}Q{q}", "training (baseline)")
            for year in sorted(set(rq.index.year)):
                test(rq[rq.index.year == year], tq, f"{year}Q{q}", "replay")
    return rows


# --------------------------------------------------------------------------
# Plots and output
# --------------------------------------------------------------------------
def plot_rolling(rolling: dict, limits: dict, components: list[str], path: Path) -> bool:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("  matplotlib not installed - skipping the PNG (pip install matplotlib)")
        return False
    fig, axes = plt.subplots(len(components), 1, figsize=(11, 3.2 * len(components)), sharex=True, squeeze=False)
    for ax, component in zip(axes[:, 0], components):
        for turbine, series in rolling.get(component, {}).items():
            line, = ax.plot(series.index, series.to_numpy(), lw=1.2, label=f"WT{turbine}")
            ax.axhline(limits[component][turbine], color=line.get_color(), lw=0.6, ls=":")
        ax.axhline(0, color="black", lw=0.6)
        ax.set_ylabel("°C")
        ax.set_title(f"{component.replace('_', ' ')}: {ROLLING} rolling mean residual (dotted: each turbine's limit)",
                     fontsize=10)
        ax.legend(ncol=6, fontsize=8, loc="upper left")
        ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return True


def plot_ks(summary: pd.DataFrame, path: Path) -> bool:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return False
    pivot = summary.pivot_table(index=["turbine", "input"], columns="period", values="D")
    flags = summary.pivot_table(index=["turbine", "input"], columns="period", values="drift", aggfunc="max")
    fig, ax = plt.subplots(figsize=(10, 0.28 * len(pivot) + 1.5))
    im = ax.imshow(pivot.to_numpy(), cmap="Oranges", vmin=0, vmax=max(0.3, float(np.nanmax(pivot.to_numpy()))),
                   aspect="auto")
    ax.set_xticks(range(len(pivot.columns)), pivot.columns)
    ax.set_yticks(range(len(pivot.index)), [f"WT{t} {f}" for t, f in pivot.index], fontsize=7)
    for i in range(pivot.shape[0]):
        for j in range(pivot.shape[1]):
            v = pivot.iat[i, j]
            if pd.notna(v):
                mark = "*" if flags.iat[i, j] else ""
                ax.text(j, i, f"{v:.2f}{mark}", ha="center", va="center", fontsize=6)
    ax.set_title("KS statistic D, replay quarter vs same quarter of 2016-2020 (* = above training-year maximum)",
                 fontsize=9)
    fig.colorbar(im, ax=ax, label="D")
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return True


def md_table(df: pd.DataFrame, index: bool = True) -> str:
    if index:
        df = df.reset_index()
    cols = [str(c) for c in df.columns]
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for row in df.itertuples(index=False):
        lines.append("| " + " | ".join(f"{v:,}" if isinstance(v, (int, np.integer)) else str(v)
                                        for v in row) + " |")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, default=OUT_DIR, help="processed Parquet folder")
    ap.add_argument("--models", type=Path, default=MODELS_DIR, help="trained models folder")
    ap.add_argument("--out", type=Path, default=Path("validation/outputs/drift"), help="output folder")
    ap.add_argument("--turbines", type=int, nargs="+", default=TURBINES)
    ap.add_argument("--components", nargs="+", default=list(COMPONENTS), choices=list(COMPONENTS))
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    models = load_models(args.models, args.turbines)
    if not models:
        raise SystemExit(f"No models in {args.models}. Run python -m ml.train first.")
    train_start, train_end = (pd.Timestamp(t, tz="UTC") for t in PERIODS["train"])
    replay_start, replay_end = (pd.Timestamp(t, tz="UTC") for t in PERIODS["replay"])

    # 1. Residual drift ---------------------------------------------------
    summaries, quarterly, rolling, limits = [], [], {}, {}
    for turbine, components in models.items():
        for component in args.components:
            model = components.get(component)
            if model is None:
                continue
            res = scored_residuals(args.data, turbine, component, model, replay_start, replay_end)
            if res.empty:
                print(f"WT{turbine} {component}: nothing scored")
                continue
            limit = model.meta["trend_threshold"]
            s, r, q = residual_drift(res, limit)
            summaries.append({"turbine": f"WT{turbine}", "component": component, **s})
            quarterly.append(q.assign(turbine=f"WT{turbine}", component=component))
            rolling.setdefault(component, {})[turbine] = r
            limits.setdefault(component, {})[turbine] = limit
            print(f"WT{turbine} {component}: bias {s['bias']} °C, MAE {s['mae']} °C, {ROLLING} mean "
                  f"{s['rolling_min']}..{s['rolling_max']} (limit {s['limit']}), "
                  f"{s['days_over_limit_pct']}% of days over", flush=True)
    res_summary = pd.DataFrame(summaries).set_index(["turbine", "component"])
    res_quarterly = pd.concat(quarterly).rename_axis("quarter").reset_index()
    res_quarterly = res_quarterly[["turbine", "component", "quarter", "rows", "bias", "mae"]]
    res_summary.to_csv(args.out / "residual_summary.csv")
    res_quarterly.to_csv(args.out / "residual_quarterly.csv", index=False)
    png_res = plot_rolling(rolling, limits, args.components, args.out / "residual_rolling.png")

    # 2. Input drift ------------------------------------------------------
    ks_rows = []
    for turbine, components in models.items():
        # The inputs are the same for every component; take the rows the gearbox model could score.
        component, model = next(iter(components.items()))
        train, _, _ = usable_rows(args.data, turbine, component, model, train_start, train_end)
        replay, _, _ = usable_rows(args.data, turbine, component, model, replay_start, replay_end)
        ks_rows += ks_tests(train, replay, turbine)
        print(f"WT{turbine}: KS tests on {len(train):,} training and {len(replay):,} replay rows", flush=True)
    ks = pd.DataFrame(ks_rows)
    ks.to_csv(args.out / "ks_inputs.csv", index=False)

    baseline = (ks[ks["kind"] == "training (baseline)"]
                .groupby(["turbine", "input", "quarter"])["D"].agg(baseline_max="max", baseline_median="median"))
    ks_summary = ks[ks["kind"] == "replay"].join(baseline, on=["turbine", "input", "quarter"])
    ks_summary["drift"] = ks_summary["D"] > ks_summary["baseline_max"]
    ks_summary = ks_summary.drop(columns="kind")
    ks_summary.to_csv(args.out / "ks_summary.csv", index=False)
    png_ks = plot_ks(ks_summary, args.out / "ks_heatmap.png")

    per_input = ks_summary.groupby("input").agg(
        replay_quarters=("D", "size"), drifted=("drift", "sum"), median_D=("D", "median"), max_D=("D", "max"),
        baseline_median_D=("baseline_median", "median"), median_shift=("median_shift", "median"))
    per_input["drifted"] = per_input["drifted"].astype(int)
    per_input = per_input.round(3).reindex(KS_INPUTS)
    per_turbine = ks_summary.groupby("turbine").agg(tests=("D", "size"), drifted=("drift", "sum"))
    per_turbine["drifted"] = per_turbine["drifted"].astype(int)
    per_turbine.index = "WT" + per_turbine.index.astype(str)
    top = (ks_summary[ks_summary["drift"]].sort_values("D", ascending=False).head(10)
           .assign(turbine=lambda d: "WT" + d["turbine"].astype(str))
           [["turbine", "input", "period", "D", "baseline_max", "median_shift"]])

    # 3. Summary ----------------------------------------------------------
    n_turbines = ks_summary["turbine"].nunique()
    farm_wide = (ks_summary.groupby(["period", "input"])["drift"].sum().astype(int)
                 .loc[lambda x: x == n_turbines].reset_index().groupby("period")["input"].agg(", ".join))
    over = res_summary[res_summary["days_over_limit"] > 0]
    table = res_summary[["bias", "mae", "rolling_min", "rolling_max", "limit", "days_over_limit_pct",
                         "first_over_limit"]]
    lines = [
        "# Drift validation: replay period vs training period", "",
        f"Replay {PERIODS['replay'][0]} to {PERIODS['replay'][1]} (exclusive), against the training period "
        f"{PERIODS['train'][0]} to {PERIODS['train'][1]}. Models from `{args.models}`; nothing is fitted on the replay.",
        "",
        "## 1. Residual drift", "",
        f"Residual = measured − predicted temperature on every step the twin scores (producing for an hour, inputs "
        f"present, no Stop event, component warmed up). Rolling mean over {ROLLING} (at least {ROLLING_MIN_DAYS} days "
        "with data). The limit is each model's `trend_threshold`: 4 σ of the 30-day trend in the validation year 2020, "
        "the same limit the twin uses for *degrading*. A model without drift stays near 0.", "",
        "![rolling residual](residual_rolling.png)" if png_res else "", "",
        md_table(table), "",
        (f"**{len(over)} of {len(res_summary)}** turbine-components have a {ROLLING} mean above their limit at some "
         "point: " + ", ".join(f"{t} {c} ({r.days_over_limit_pct}% of days, from {r.first_over_limit})"
                               for (t, c), r in over.iterrows()) + "." if len(over) else
         "No turbine-component has its 30-day mean above the limit."), "",
        "Per quarter: `residual_quarterly.csv`.", "",
        "## 2. Input drift (KS test)", "",
        f"Inputs: {', '.join(f'`{f}`' for f in KS_INPUTS)} on the rows the twin could score (producing, inputs "
        "present). Each replay quarter is compared with the same calendar quarter of 2016–2020, so seasons are "
        "compared with seasons. With this many rows every p-value is tiny, so a quarter counts as **drifted** only "
        "when its D is larger than the largest D of any training year against the other training years: a change "
        "beyond normal year-to-year variation.", "",
        "![KS heatmap](ks_heatmap.png)" if png_ks else "", "",
        "### Per input", "", md_table(per_input), "",
        "### Per turbine", "", md_table(per_turbine), "",
        "### Largest drifted quarters", "", md_table(top, index=False) if len(top) else "_None._", "",
        f"Inputs drifted on all {n_turbines} turbines in the same quarter (a change in conditions, not in one "
        "turbine): " + ("; ".join(f"{q}: {inputs}" for q, inputs in farm_wide.items()) if len(farm_wide) else "none")
        + ".", "",
        "## Interpretation", "",
        "- Residual drift and input drift answer different questions. Input drift says the conditions differ from "
        "training (the model extrapolates); residual drift says the model no longer fits (the component or its "
        "cooling changed, or the inputs moved into a region the model fits badly).",
        "- A residual offset on one turbine only, with inputs that are not drifted, points at that component (e.g. "
        "WT6 gearbox at the end of 2022, see the ML section of the README). An offset on all turbines at once, "
        "together with drifted inputs, points at conditions (e.g. a hot summer).",
        "",
        "## Handling drift", "",
        "- **Monitored live.** The twin already computes the 7- and 30-day trend of the residual per component "
        "(`trend_7d`, `trend_30d`) and flags *degrading* when the 30-day trend stays above this same limit for 14 "
        "days; *unusual conditions* is flagged when an input leaves the training range.",
        "- **Retrain after confirmed maintenance** that changes a component's normal temperature (oil change, cooler "
        "repair, bearing replacement), on data from after the maintenance only (`python -m ml.train`).",
        "- **Scheduled retraining**, e.g. yearly, on the full history up to that point, only for components whose "
        "drift is explained by conditions (input drift on all turbines) and not by the component itself. Retraining "
        "automatically on recent data would make a slowly degrading component the new normal and hide its trend.",
        "- After each retraining the model version changes; the twin stores it with every result (`model_version`), "
        "so results before and after stay comparable.",
        "",
        "## Limitations", "",
        "- There are no confirmed failures or maintenance records, so a residual offset cannot be labelled as "
        "degradation or as model error with certainty.",
        "- KS compares the marginal distribution of each input separately; a change in how inputs combine (e.g. "
        "power at a given wind speed) is only visible in the residual.",
        "- Quarters with long gaps (June 2021: pitch, gear oil and ambient missing for two weeks) have fewer rows "
        "and are less reliable.",
        "- The baseline has only four or five training years per quarter (training starts in May 2016, so Q1 has "
        "2017–2020 and Q2 2016 is a partial quarter), so the training-year maximum is itself uncertain.",
    ]
    (args.out / "summary.md").write_text("\n".join(lines), encoding="utf-8")

    pd.set_option("display.width", 160)
    print("\nResidual drift\n", table.to_string())
    print("\nInput drift per input\n", per_input.to_string())
    print(f"\nWrote {args.out}")


if __name__ == "__main__":
    main()
