"""
Member A - Fidelity validation of the Kelmarsh digital twin.

Compares what the offline twin inferred with what the operator logged:

  twin side      data/offline/state.parquet     (python -m twin.offline)
                 data/offline/warnings.parquet
  operator side  data/processed/status/wt<N>.parquet   (python -m preprocessing.run)

Outputs (validation/outputs/fidelity/):
  agreement_overall.csv, agreement_by_turbine.csv, agreement_by_state.csv
  confusion_matrix_counts.csv, confusion_matrix_pct.csv, confusion_matrix.png
  alerts_by_kind.csv, operator_warnings_by_message.csv
  mismatch_types.csv, mismatch_episodes.csv
  summary.md   <- key numbers and limitations, for the report

Usage:
  python validation/fidelity.py
  python validation/fidelity.py --offline data/offline_2021 data/offline_2022
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import numpy as np
import pandas as pd

STEP = pd.Timedelta(minutes=10)
STEP_NS = STEP.value

# Operator-derived expected state. The order is the twin's own priority
# (README, "State"): a Stop with IEC category "Forced outage" beats any other
# Stop, which beats Curtailment, which beats missing data.
EXPECTED_ORDER = ["fault", "stopped", "curtailed", "no data", "no event"]
PRIORITY = {name: i for i, name in enumerate(EXPECTED_ORDER)}
NO_EVENT = PRIORITY["no event"]

# Twin state, with "stopped" split by where it came from.
TWIN_ORDER = ["fault", "stopped (event)", "stopped (inferred)", "curtailed",
              "no data", "idle", "producing"]

EVENT_DRIVEN = {"fault", "stopped", "curtailed"}


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------
def ns(values) -> np.ndarray:
    """Timestamps (tz-aware, UTC) -> int64 nanoseconds, for fast searching."""
    s = pd.Series(values)
    return s.dt.tz_convert(None).astype("datetime64[ns]").to_numpy().astype("int64")


def turbine_number(s: pd.Series) -> pd.Series:
    """'1', 1, 'wt1', 'WT01' -> 1"""
    return s.astype(str).str.extract(r"(\d+)", expand=False).astype(int)


def load_offline(dirs: list[str], name: str) -> pd.DataFrame:
    """Read <dir>/<name>.parquet from every offline folder and combine them."""
    frames = []
    for d in dirs:
        p = Path(d) / f"{name}.parquet"
        if p.exists():
            frames.append(pd.read_parquet(p))
        else:
            print(f"  missing: {p}")
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    if "time" not in df.columns:
        df = df.reset_index()
    if "time" not in df.columns:
        raise SystemExit(f"{name}.parquet has no 'time' column. Columns: {list(df.columns)}")
    df["time"] = pd.to_datetime(df["time"], utc=True)
    df["turbine"] = turbine_number(df["turbine"])
    # Overlapping folders (e.g. two runs that share a day): keep one row per step.
    if name == "state":
        df = df.drop_duplicates(["turbine", "time"], keep="last")
    return df.sort_values(["turbine", "time"]).reset_index(drop=True)


def load_status(status_dir: str) -> pd.DataFrame:
    """Operator status log: one row per event, with start and end."""
    frames = []
    for p in sorted(Path(status_dir).glob("wt*.parquet")):
        df = pd.read_parquet(p)
        df["turbine"] = int(re.search(r"(\d+)", p.stem).group(1))
        frames.append(df)
    if not frames:
        raise SystemExit(f"No wt*.parquet in {status_dir}. Run python -m preprocessing.run first.")
    ev = pd.concat(frames, ignore_index=True)
    ev["start"] = pd.to_datetime(ev["start"], utc=True, errors="coerce")
    ev["end"] = pd.to_datetime(ev["end"], utc=True, errors="coerce")  # "-" / empty -> NaT
    ev["status"] = ev["status"].astype(str).str.strip()
    for col in ("iec_category", "message"):
        ev[col] = ev[col].fillna("").astype(str) if col in ev else ""
    return ev.dropna(subset=["start"]).reset_index(drop=True)


# --------------------------------------------------------------------------
# State agreement
# --------------------------------------------------------------------------
def event_category(ev: pd.DataFrame) -> pd.Series:
    """Map each operator event to the twin state it should produce."""
    status = ev["status"].str.lower()
    forced = ev["iec_category"].str.lower().str.contains("forced outage")
    cat = pd.Series(pd.NA, index=ev.index, dtype=object)
    cat[(status == "stop") & forced] = "fault"
    cat[(status == "stop") & ~forced] = "stopped"
    cat[status == "curtailment"] = "curtailed"
    # Not a twin rule: a communication loss should show up as stale power.
    cat[status == "communication"] = "no data"
    return cat  # Warning / Informational -> NA (they do not set a state)


def expected_states(state: pd.DataFrame, ev: pd.DataFrame, open_ended: str = "ignore"):
    """
    For every twin step, the state the operator log implies (start <= t < end),
    the operator event that set it (row of `ev`, -1 for none), and a flag for
    steps within 20 min of an event start or end, where timing differences are
    expected.

    Events with no end time: the processed log keeps an empty or "-" end as
    missing. By default ("ignore") such an event covers no steps, because one
    old event without an end would otherwise mark a turbine as stopped for
    years. "until-end" treats it as running to the end of the period.
    """
    ev = ev.assign(category=event_category(ev)).dropna(subset=["category"])
    if open_ended == "until-end":
        ev["end"] = ev["end"].fillna(state["time"].max() + STEP)
    else:
        ev = ev.dropna(subset=["end"])

    prio = np.full(len(state), NO_EVENT, dtype=int)
    src = np.full(len(state), -1, dtype=np.int64)
    near = np.zeros(len(state), dtype=bool)

    for turbine, idx in state.groupby("turbine").indices.items():
        times = ns(state["time"].iloc[idx])            # sorted within a turbine
        e = ev[ev["turbine"] == turbine]
        if e.empty:
            continue
        starts, ends = ns(e["start"]), ns(e["end"])
        lo = np.searchsorted(times, starts, "left")    # first step >= start
        hi = np.searchsorted(times, ends, "left")      # first step >= end
        p, s_ = prio[idx], src[idx]
        for a, b, c, row in zip(lo, hi, e["category"].map(PRIORITY).to_numpy(), e.index.to_numpy()):
            if b > a:
                better = c < p[a:b]                    # higher-priority event wins
                p[a:b][better] = c
                s_[a:b][better] = row
        prio[idx], src[idx] = p, s_

        bounds = np.sort(np.concatenate([starts, ends]))
        i = np.searchsorted(bounds, times)
        left = bounds[np.clip(i - 1, 0, len(bounds) - 1)]
        right = bounds[np.clip(i, 0, len(bounds) - 1)]
        dist = np.minimum(np.abs(times - left), np.abs(right - times))
        near[idx] = dist <= 2 * STEP_NS

    expected = pd.Series(np.array(EXPECTED_ORDER, dtype=object)[prio], index=state.index)
    return expected, near, src


def twin_category(state: pd.DataFrame) -> pd.Series:
    """Twin state, with 'stopped' split into from-an-event vs inferred from power and wind."""
    s = state["state"].astype(str).str.strip().str.lower()
    reason = (state["state_reason"] if "state_reason" in state else pd.Series("", index=state.index))
    reason = reason.fillna("").astype(str).str.lower()
    from_event = reason.str.contains("event") & ~reason.str.contains("no event")
    out = s.copy()
    out[(s == "stopped") & from_event] = "stopped (event)"
    out[(s == "stopped") & ~from_event] = "stopped (inferred)"
    return out


def agreement(df: pd.DataFrame, by) -> pd.DataFrame:
    g = df.groupby(by, observed=True)["match"]
    return pd.DataFrame({"steps": g.size(), "agree_pct": (g.mean() * 100).round(2)})


# --------------------------------------------------------------------------
# Alerts
# --------------------------------------------------------------------------
def match_alerts(warn: pd.DataFrame, ev: pd.DataFrame, tmin, tmax, tol: pd.Timedelta):
    """
    Twin alerts vs operator Warning events on the same turbine, matched when
    the alert falls inside [event start - tol, event end + tol].
    """
    w = warn.copy()
    kind = w["kind"].astype(str) if "kind" in w else pd.Series("alert", index=w.index)
    if "edge" in w:
        # One alert per suspect episode (its start); every out-of-range reading counts.
        w = w[~((kind == "suspect") & (w["edge"].astype(str) != "start"))]
    w = w.sort_values(["turbine", "time"]).reset_index(drop=True)
    w["kind"] = w["kind"].astype(str) if "kind" in w else "alert"
    w["signal"] = w["signal"].fillna("-").astype(str) if "signal" in w else "-"

    ops = ev[ev["status"].str.lower() == "warning"].copy()
    ops["end"] = ops["end"].fillna(ops["start"])
    ops = ops[(ops["end"] + tol >= tmin) & (ops["start"] - tol <= tmax)].reset_index(drop=True)

    w_matched = np.zeros(len(w), dtype=bool)
    o_matched = np.zeros(len(ops), dtype=bool)
    for turbine in set(w["turbine"]) | set(ops["turbine"]):
        wi = np.flatnonzero(w["turbine"].to_numpy() == turbine)
        oi = np.flatnonzero(ops["turbine"].to_numpy() == turbine)
        if len(wi) == 0 or len(oi) == 0:
            continue
        times = ns(w["time"].iloc[wi])
        lo = np.searchsorted(times, ns(ops["start"].iloc[oi]) - tol.value, "left")
        hi = np.searchsorted(times, ns(ops["end"].iloc[oi]) + tol.value, "right")
        marks = np.zeros(len(wi), dtype=bool)
        for a, b in zip(lo, hi):
            marks[a:b] = True
        w_matched[wi] = marks
        o_matched[oi] = hi > lo
    w["matched"] = w_matched
    ops["matched"] = o_matched
    return w, ops


# --------------------------------------------------------------------------
# Mismatches
# --------------------------------------------------------------------------
def mismatch_episodes(df: pd.DataFrame):
    """Group consecutive mismatching steps of the same kind into episodes."""
    mm = df[~df["match"]].copy()
    for col in ("event_start", "event_end", "event_status", "event_message", "event_iec_category"):
        if col not in mm:
            mm[col] = pd.NA
    if mm.empty:
        return pd.DataFrame(), pd.DataFrame()
    mm["type"] = "operator: " + mm["expected"] + " | twin: " + mm["twin"]
    mm["reason"] = (mm["state_reason"] if "state_reason" in mm else pd.Series("", index=mm.index))
    mm["reason"] = (mm["reason"].fillna("").astype(str)
                    .str.replace(r"\d+(\.\d+)?", "#", regex=True).str.slice(0, 80))
    mm = mm.sort_values(["turbine", "time"])
    new = ((mm["type"] != mm["type"].shift()) | (mm["turbine"] != mm["turbine"].shift())
           | (mm["time"].diff() != STEP))
    mm["episode"] = new.cumsum()

    ep = mm.groupby("episode").agg(
        type=("type", "first"), turbine=("turbine", "first"),
        start=("time", "first"), end=("time", "last"), steps=("time", "size"),
        reason=("reason", lambda s: s.value_counts().index[0]),
        event_start=("event_start", "first"), event_end=("event_end", "first"),
        event_status=("event_status", "first"), event_message=("event_message", "first"),
        event_iec=("event_iec_category", "first"),
    ).reset_index(drop=True)
    ep["hours"] = (ep["steps"] / 6).round(2)   # 6 ten-minute steps per hour

    types = ep.groupby("type").agg(
        episodes=("steps", "size"), steps=("steps", "sum"), longest_steps=("steps", "max"))
    types["hours"] = (types["steps"] / 6).round(1)
    types["top_reason"] = mm.groupby("type")["reason"].agg(lambda s: s.value_counts().index[0])
    types["top_operator_event"] = mm.groupby("type")["event_message"].agg(
        lambda s: s.dropna().value_counts().index[0] if s.notna().any() else "")
    types["examples"] = ep.sort_values("steps", ascending=False).groupby("type").apply(
        lambda g: "; ".join(f"WT{r.turbine} {r.start:%Y-%m-%d %H:%M} ({r.steps} steps)"
                            for r in g.head(3).itertuples()),
        include_groups=False)
    return types.sort_values("steps", ascending=False), ep.sort_values(["type", "turbine", "start"])


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------
def plot_confusion(pct: pd.DataFrame, counts: pd.DataFrame, path: Path) -> bool:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("  matplotlib not installed - skipping the PNG (pip install matplotlib)")
        return False
    fig, ax = plt.subplots(figsize=(10, 5.5))
    im = ax.imshow(pct.to_numpy(), cmap="Blues", vmin=0, vmax=100)
    ax.set_xticks(range(len(pct.columns)), pct.columns, rotation=30, ha="right")
    ax.set_yticks(range(len(pct.index)), pct.index)
    for i in range(pct.shape[0]):
        for j in range(pct.shape[1]):
            n = counts.iat[i, j]
            if n:
                v = pct.iat[i, j]
                ax.text(j, i, f"{v:.1f}%\n({n:,})", ha="center", va="center", fontsize=8,
                        color="white" if v > 60 else "black")
    ax.set_xlabel("Twin state")
    ax.set_ylabel("Operator-derived state")
    ax.set_title("Twin state vs operator status log (row %, step counts)")
    fig.colorbar(im, ax=ax, label="% of row")
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return True


def md_table(df: pd.DataFrame) -> str:
    df = df.reset_index()
    cols = [str(c) for c in df.columns]
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for row in df.itertuples(index=False):
        lines.append("| " + " | ".join(f"{v:,}" if isinstance(v, (int, np.integer)) else str(v)
                                        for v in row) + " |")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--offline", nargs="+", default=["data/offline"], help="offline twin output folder(s)")
    ap.add_argument("--status", default="data/processed/status", help="processed operator status folder")
    ap.add_argument("--out", default="validation/outputs/fidelity", help="output folder")
    ap.add_argument("--tolerance", type=int, default=30, help="alert matching tolerance, minutes")
    ap.add_argument("--open-ended", choices=["ignore", "until-end"], default="ignore",
                    help="operator events with no end time: ignore them (default) or treat as still running")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    tol = pd.Timedelta(minutes=args.tolerance)

    # 1. Load ------------------------------------------------------------
    print("Loading twin output from", ", ".join(args.offline))
    state = load_offline(args.offline, "state")
    if state.empty:
        raise SystemExit("No state.parquet found. Run python -m twin.offline first.")
    warn = load_offline(args.offline, "warnings")
    ev = load_status(args.status)
    ev = ev[ev["turbine"].isin(state["turbine"].unique())]
    tmin, tmax = state["time"].min(), state["time"].max()
    print(f"  {len(state):,} twin steps, {state['turbine'].nunique()} turbines, "
          f"{tmin:%Y-%m-%d} to {tmax:%Y-%m-%d}; {len(ev):,} operator events")

    # 2. State agreement -------------------------------------------------
    df = state[["time", "turbine"] + (["state_reason"] if "state_reason" in state else [])].copy()
    df["twin"] = twin_category(state)
    # Diagnostics on events with no end time
    cats = event_category(ev)
    no_end = ev[cats.notna() & ev["end"].isna() & (ev["start"] <= tmax)]
    print(f"  {len(no_end):,} Stop/Curtailment/Communication events have no end time "
          f"({'ignored' if args.open_ended == 'ignore' else 'treated as running to the end'})")
    if len(no_end):
        print(no_end.groupby(["turbine", "status"]).size().rename("events").to_string())
    df["expected"], df["near_boundary"], src = expected_states(state, ev, args.open_ended)
    has_src = src >= 0
    for col in ("start", "end", "status", "message", "iec_category"):
        vals = pd.Series(pd.NA, index=df.index, dtype=object)
        vals[has_src] = ev[col].to_numpy()[src[has_src]]
        df["event_" + col] = vals
    df["match"] = np.where(df["expected"] == "no event",
                           df["twin"].isin(["producing", "idle"]),
                           df["twin"].str.replace(r" \(.*\)$", "", regex=True) == df["expected"])
    df["group"] = np.where(df["expected"].isin(EVENT_DRIVEN),
                           "event-driven (fault/stopped/curtailed)",
                           "inferred by twin (no event / no data)")

    overall = pd.concat([
        agreement(df.assign(scope="all steps"), "scope"),
        agreement(df[~df["near_boundary"]].assign(scope="excluding ±20 min of event boundaries"), "scope"),
        agreement(df, "group"),
    ])
    overall.index.name = "scope"
    by_turbine = agreement(df, "turbine")
    by_turbine.index = "WT" + by_turbine.index.astype(str)
    by_expected = agreement(df, "expected").reindex(EXPECTED_ORDER).dropna()
    by_expected.index.name = "operator-derived state (recall)"
    by_twin = agreement(df, "twin").reindex(TWIN_ORDER).dropna()
    by_twin.index.name = "twin state (precision)"

    overall.to_csv(out / "agreement_overall.csv")
    by_turbine.to_csv(out / "agreement_by_turbine.csv")
    pd.concat([by_expected.rename_axis("state").assign(view="operator (recall)"),
               by_twin.rename_axis("state").assign(view="twin (precision)")]).to_csv(out / "agreement_by_state.csv")

    # 3. Confusion matrix ------------------------------------------------
    counts = (pd.crosstab(df["expected"], df["twin"])
              .reindex(index=EXPECTED_ORDER, columns=TWIN_ORDER, fill_value=0))
    counts = counts.loc[counts.sum(axis=1) > 0]
    pct = (counts.div(counts.sum(axis=1), axis=0) * 100).round(2)
    counts.to_csv(out / "confusion_matrix_counts.csv")
    pct.to_csv(out / "confusion_matrix_pct.csv")
    png = plot_confusion(pct, counts, out / "confusion_matrix.png")

    # 4. Alerts ----------------------------------------------------------
    if warn.empty:
        alerts_kind = ops_msg = pd.DataFrame()
        w = ops = pd.DataFrame(columns=["matched"])
    else:
        w, ops = match_alerts(warn, ev, tmin, tmax, tol)
        g = w.groupby(["kind", "signal"])["matched"]
        alerts_kind = pd.DataFrame({"alerts": g.size(), "matched": g.sum(),
                                    "matched_pct": (g.mean() * 100).round(1)}).sort_values("alerts", ascending=False)
        g = ops.groupby("message")["matched"]
        ops_msg = pd.DataFrame({"events": g.size(), "matched": g.sum(),
                                "matched_pct": (g.mean() * 100).round(1)}).sort_values("events", ascending=False)
        alerts_kind.to_csv(out / "alerts_by_kind.csv")
        ops_msg.to_csv(out / "operator_warnings_by_message.csv")

    # 5. Mismatches ------------------------------------------------------
    types, episodes = mismatch_episodes(df)
    types.to_csv(out / "mismatch_types.csv")
    episodes.to_csv(out / "mismatch_episodes.csv", index=False)

    # 6. Summary ---------------------------------------------------------
    a = overall["agree_pct"]
    lines = [
        "# Fidelity validation: twin vs operator status log", "",
        f"Period {tmin:%Y-%m-%d %H:%M} to {tmax:%Y-%m-%d %H:%M} UTC, "
        f"{state['turbine'].nunique()} turbines, {len(df):,} ten-minute steps.", "",
        "## State agreement", "", md_table(overall), "",
        "### Per turbine", "", md_table(by_turbine), "",
        "### Per operator-derived state (recall: how often the twin shows it)", "", md_table(by_expected), "",
        "### Per twin state (precision: how often the log supports it)", "", md_table(by_twin), "",
        "## Confusion matrix (row %)", "",
        "![confusion matrix](confusion_matrix.png)" if png else "", "", md_table(pct), "",
        "## Alerts", "",
        f"Twin alerts matched to an operator Warning event (same turbine, ±{args.tolerance} min): "
        f"{int(w['matched'].sum()):,} of {len(w):,}"
        + (f" ({w['matched'].mean() * 100:.1f}%)" if len(w) else "") + ".  ",
        f"Operator Warning events with a twin alert: {int(ops['matched'].sum()):,} of {len(ops):,}"
        + (f" ({ops['matched'].mean() * 100:.1f}%)" if len(ops) else "") + ".", "",
        md_table(alerts_kind) if len(alerts_kind) else "_No twin alerts in this period._", "",
        "Most frequent operator Warning messages:", "",
        md_table(ops_msg.head(10)) if len(ops_msg) else "_None._", "",
        "## Mismatches", "",
        md_table(types) if len(types) else "_No mismatches._", "",
        "## Validation limitations", "",
        "- **Circularity.** The twin sets fault, stopped and curtailed directly from the operator's Stop and "
        "Curtailment events, so agreement on those states is high by construction and does not show that the "
        "twin is accurate. The informative part is the inferred group: steps with no event, where the twin "
        "decides from power and wind (producing, idle, stopped without an event) or from stale data (no data).",
        "- **Mapping is an assumption.** Communication events are mapped to 'no data' for comparison; this is "
        "not a twin rule. 'No event' counts as agreeing with both producing and idle, because the log cannot "
        "tell them apart.",
        "- **Timing.** A state inferred from power and wind must hold 2 steps before the twin switches, and event "
        "times are not aligned to 10-minute steps, so differences near event boundaries are expected "
        f"(agreement excluding ±20 min of boundaries: {a.get('excluding ±20 min of event boundaries', float('nan')):.2f}%).",
        "- **Events without an end time** are left out of the comparison (option `--open-ended`), because "
        "the log does not say when they finished.",
        "- **Informational events are not replayed** by default, so any condition logged only as Informational "
        "cannot be reproduced by the twin.",
        "- **Alerts measure different things.** Twin alerts come from sensor readings (out of range, suspect "
        "sensor); operator Warnings come from the turbine controller. Many unmatched alerts in both directions "
        "are expected, and a match in time does not prove the same cause.",
        "- **No ground truth.** The status log is itself a record kept by the operator's systems, and there are "
        "no maintenance records to confirm faults. Agreement with the log is consistency, not proof of correctness.",
        "- **Warm start.** The twin primes its state from the 12 h before the start of the period; those records "
        "are not stored, so the first steps depend on that priming.",
    ]
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")

    # Console ------------------------------------------------------------
    pd.set_option("display.width", 160)
    print("\nAgreement\n", overall.to_string())
    print("\nPer turbine\n", by_turbine.to_string())
    print("\nConfusion matrix (row %)\n", pct.to_string())
    if len(w):
        print(f"\nTwin alerts matched: {int(w['matched'].sum()):,}/{len(w):,}; "
              f"operator Warnings matched: {int(ops['matched'].sum()):,}/{len(ops):,}")
    if len(types):
        print("\nTop mismatch types\n",
              types[["episodes", "hours", "top_reason", "top_operator_event"]].head(8).to_string())
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
