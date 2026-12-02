"""Compare the model alarms of the replay period with the operator's status log (fidelity).

There are no confirmed failures, so the closest ground truth is the log's own events about the monitored component:
a gearbox bearing temperature warning, an oil pump or oil cooler overload, a choked oil filter. An alarm episode is confirmed
if it overlaps [event start - LEAD, event end + LAG]: the twin is meant to warn before the operator's alarm.

- precision: share of alarm episodes that are confirmed by an event
- recall: share of events with an alarm episode in their window

Reads <models>/replay_anomalies.json, so run python -m ml.evaluate first.

Usage:
    python -m ml.fidelity [--models data/models] [--data data/processed]

Output:
    <models>/fidelity.json
"""
import argparse
import json
from pathlib import Path

import pandas as pd

from ml.model import COMPONENTS, MODELS_DIR
from preprocessing.config import OUT_DIR

# Status codes about each component, from all Stop and Warning messages in the log. The log has none about the
# generator bearing (only generator fan and heating overloads, which are not bearing faults).
EVENT_CODES = {
    "gearbox": {1800: "Overload gear oil pump", 1815: "Overload fan oil cooler gear", 1860: "Oil filter gear choked"},
    "gear_bearing": {1700: "High temp. gear bearing 1"},
    "generator_bearing": {},
}
LEAD = pd.Timedelta(days=7)
LAG = pd.Timedelta(days=1)


def component_events(data_dir: Path, turbine: int, component: str, start, end) -> pd.DataFrame:
    """The component's Stop and Warning events that start in [start, end), deduplicated across yearly files."""
    status = pd.read_parquet(data_dir / "status" / f"wt{turbine}.parquet")
    events = status[status["code"].isin(EVENT_CODES[component]) & status["status"].isin(["Stop", "Warning"])
                    & (status["start"] >= start) & (status["start"] < end)]
    events = events.drop_duplicates(["start", "code"])
    return events.assign(end=events["end"].fillna(events["start"]))


def match(episodes: list[dict], events: pd.DataFrame) -> tuple[list[bool], list[bool]]:
    """Per episode whether an event confirms it, and per event whether an episode found it."""
    windows = [(e.start - LEAD, e.end + LAG) for e in events.itertuples()]
    spans = [(pd.Timestamp(e["start"]), pd.Timestamp(e["end"])) for e in episodes]
    confirmed = [any(s <= w_end and e >= w_start for w_start, w_end in windows) for s, e in spans]
    found = [any(s <= w_end and e >= w_start for s, e in spans) for w_start, w_end in windows]
    return confirmed, found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=OUT_DIR, help="folder with the processed Parquet files")
    parser.add_argument("--models", type=Path, default=MODELS_DIR, help="folder with replay_anomalies.json")
    args = parser.parse_args()

    replay = json.loads((args.models / "replay_anomalies.json").read_text())
    start, end = (pd.Timestamp(d, tz="UTC") for d in (replay["start"], replay["end"]))
    report = {"start": replay["start"], "end": replay["end"], "lead_days": LEAD.days, "lag_days": LAG.days,
              "components": {}}
    for component in COMPONENTS:
        totals = {"episodes": 0, "confirmed": 0, "events": 0, "found": 0}
        turbines = {}
        for name, components in replay["turbines"].items():
            if component not in components:
                continue
            events = component_events(args.data, int(name.removeprefix("wt")), component, start, end)
            confirmed, found = match(components[component]["episodes"], events)
            turbines[name] = {
                "episodes": len(confirmed), "confirmed": sum(confirmed), "events": len(found), "found": sum(found),
                "event_list": [{"start": e.start.isoformat(), "code": int(e.code), "message": e.message, "found": f}
                               for e, f in zip(events.itertuples(), found)],
            }
            for key in totals:
                totals[key] += turbines[name][key]
        totals["precision"] = round(totals["confirmed"] / totals["episodes"], 3) if totals["episodes"] else None
        totals["recall"] = round(totals["found"] / totals["events"], 3) if totals["events"] else None
        report["components"][component] = totals | {"turbines": turbines}
        print(f"{component}: {totals['episodes']} alarm episodes, {totals['confirmed']} confirmed by the log "
              f"(precision {totals['precision']}) | {totals['events']} log events, {totals['found']} found "
              f"(recall {totals['recall']})")
        for name, t in turbines.items():
            for e in t["event_list"]:
                print(f"   {name} {e['start'][:16]} {e['message']}: {'found' if e['found'] else 'missed'}")
    out = args.models / "fidelity.json"
    out.write_text(json.dumps(report, indent=2))
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
