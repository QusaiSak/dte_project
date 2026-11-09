"""Turn the processed Parquet files into one time-ordered stream of MQTT messages."""
import heapq
from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import pandas as pd

from preprocessing.config import SIGNAL_NAMES


class Message(NamedTuple):
    time: datetime
    topic: str
    payload: dict


def iso(time: datetime) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ")


def optional(value):
    """A missing Parquet value as None, so it becomes null in JSON."""
    return None if pd.isna(value) else value


def scada_messages(df: pd.DataFrame, turbine: int, start: pd.Timestamp, end: pd.Timestamp) -> Iterator[Message]:
    """One message per reading in [start, end). NaN readings are not published, so a gap means no message."""
    df = df[(df.index >= start) & (df.index < end)][SIGNAL_NAMES]
    for time, row in zip(df.index.to_pydatetime(), df.to_numpy()):
        stamp = iso(time)
        for signal, value in zip(SIGNAL_NAMES, row.tolist()):
            if value == value:  # False only for NaN
                payload = {"timestamp": stamp, "turbine": turbine, "signal": signal, "value": round(value, 4)}
                yield Message(time, f"kelmarsh/wt{turbine}/{signal}", payload)


def status_messages(df: pd.DataFrame, turbine: int, start: pd.Timestamp, end: pd.Timestamp,
                    statuses: Iterable[str]) -> list[Message]:
    """Two messages per event, value "start" and "end", each sent at its own time.

    The start message does not carry the end time: a live system does not know it yet.
    Only edges inside [start, end) are sent, so an event already running at the start only sends its end.
    """
    df = df[df["status"].isin(list(statuses))]
    messages = []
    for edge in ("start", "end"):
        for row in df[(df[edge] >= start) & (df[edge] < end)].itertuples():
            time = getattr(row, edge)
            payload = {
                "timestamp": iso(time),
                "turbine": turbine,
                "signal": "status",
                "value": edge,
                "status": row.status,
                "code": None if pd.isna(row.code) else int(row.code),
                "message": optional(row.message),
                "iec_category": optional(row.iec_category),
            }
            messages.append(Message(time, f"kelmarsh/wt{turbine}/status", payload))
    return sorted(messages, key=lambda m: m.time)  # stable: a zero-length event keeps start before end


def load_messages(data_dir: Path, turbines: Iterable[int], start: pd.Timestamp, end: pd.Timestamp,
                  statuses: Iterable[str]) -> Iterator[Message]:
    """All streams of the chosen turbines merged by timestamp."""
    streams = []
    for t in turbines:
        scada = pd.read_parquet(data_dir / "scada" / f"wt{t}.parquet")
        status = pd.read_parquet(data_dir / "status" / f"wt{t}.parquet")
        streams += [scada_messages(scada, t, start, end), status_messages(status, t, start, end, statuses)]
    return heapq.merge(*streams, key=lambda m: m.time)
