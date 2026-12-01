"""The initial state of the twin: rebuilt from the data before the replay start, so the twin starts in the state the
farm was really in.

The twin is fed the readings of the WARM_UP before the start and every status event that is active at some point of
that period, through the same code as the live messages. Nothing after the start is read, and the records it produces
are not stored. Without this, a turbine that is already stopped at the start would look like it was producing (the
replayer only sends the end of an event that began earlier), and the ML scores would wait 8 hours for their history.
"""
from collections.abc import Iterable
from pathlib import Path

import pandas as pd

from ml.model import HISTORY
from replayer.streams import Message, iso, load_messages, optional

WARM_UP = HISTORY  # the longest window the twin needs


def active_events(status: pd.DataFrame, turbine: int, at: pd.Timestamp, statuses: Iterable[str]) -> list[Message]:
    """A start message, stamped `at`, for every event that started before `at` and had not ended by then.

    An event without an end time only marks its start, as in ml.model.stop_mask: the 17 such events in the log are
    from the commissioning in early 2016 and were never closed, so they would otherwise stay active forever.
    """
    running = status[status["status"].isin(list(statuses)) & (status["start"] < at) & (status["end"] >= at)]
    return [Message(at.to_pydatetime(), f"kelmarsh/wt{turbine}/status", {
        "timestamp": iso(at.to_pydatetime()),
        "turbine": turbine,
        "signal": "status",
        "value": "start",
        "status": row.status,
        "code": None if pd.isna(row.code) else int(row.code),
        "message": optional(row.message),
        "iec_category": optional(row.iec_category),
    }) for row in running.itertuples()]


def warm_messages(data_dir: Path, turbines: Iterable[int], start: pd.Timestamp,
                  statuses: Iterable[str]) -> list[Message]:
    """The messages that rebuild the state at `start`, in time order."""
    begin = start - pd.Timedelta(WARM_UP)
    events = [m for t in turbines
              for m in active_events(pd.read_parquet(data_dir / "status" / f"wt{t}.parquet"), t, begin, statuses)]
    return events + list(load_messages(data_dir, turbines, begin, start, statuses))


def warm_start(farm, data_dir: Path, start: pd.Timestamp, statuses: Iterable[str]) -> int:
    """Feed the farm the history before `start`. Returns the number of messages; their records are dropped."""
    messages = warm_messages(data_dir, farm.numbers, start, statuses)
    for message in messages:
        farm.handle(message.payload)
    farm.advance(start.to_pydatetime())  # finish the last warm-up step, so its records are dropped too
    return len(messages)
