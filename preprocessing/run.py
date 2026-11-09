"""Preprocess the Kelmarsh raw CSVs into clean per-turbine Parquet files.

Usage:
    python -m preprocessing.run [--raw kelmarsh] [--out data/processed] [--turbines 1 2 3]

Output:
    <out>/scada/wt<N>.parquet    10-min signals as recorded, UTC index, NaN for missing values
    <out>/status/wt<N>.parquet   status events, deduplicated
    <out>/turbines.json          coordinates and specs per turbine
    <out>/quality_report.json    out-of-range counts, coverage and gaps per period
"""
import argparse
import json
from pathlib import Path

import pandas as pd

from preprocessing import quality, scada, status
from preprocessing.config import OUT_DIR, RAW_DIR, TURBINES


def write_turbines(raw_dir: Path, out_dir: Path) -> None:
    """Turbine coordinates and specs from Kelmarsh_WT_static.csv, for the map and neighbour relations."""
    df = pd.read_csv(raw_dir / "Kelmarsh_WT_static.csv", encoding="utf-8-sig")
    turbines = [
        {
            "turbine": int(row["Title"].split()[-1]),
            "name": row["Title"],
            "model": f"{row['Manufacturer']} {row['Model']}",
            "rated_power_kw": float(row["Rated power (kW)"]),
            "hub_height_m": float(row["Hub Height (m)"]),
            "rotor_diameter_m": float(row["Rotor Diameter (m)"]),
            "latitude": float(row["Latitude"]),
            "longitude": float(row["Longitude"]),
            "elevation_m": float(row["Elevation (m)"]),
        }
        for _, row in df.iterrows()
    ]
    (out_dir / "turbines.json").write_text(json.dumps(turbines, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--raw", type=Path, default=RAW_DIR, help="folder with the Kelmarsh_SCADA_<year>_<id> folders")
    parser.add_argument("--out", type=Path, default=OUT_DIR, help="output folder")
    parser.add_argument("--turbines", type=int, nargs="+", default=TURBINES)
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    write_turbines(args.raw, args.out)
    report = {}
    for t in args.turbines:
        df, scada_summary = scada.process_turbine(args.raw, args.out / "scada", t)
        _, status_summary = status.process_turbine(args.raw, args.out / "status", t)
        report[f"wt{t}"] = {"scada": scada_summary, "status": status_summary, **quality.turbine_report(df)}
        out_of_range = sum(scada_summary["out_of_range"].values())
        print(f"WT{t}: {scada_summary['rows']:,} rows, {out_of_range} out-of-range readings kept, "
              f"{status_summary['events']:,} events ({status_summary['duplicates_dropped']} duplicates dropped)")
    (args.out / "quality_report.json").write_text(json.dumps(report, indent=2))
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
