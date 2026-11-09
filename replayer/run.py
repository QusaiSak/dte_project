"""Replay the processed Kelmarsh data over MQTT as if it were live.

A reading with timestamp T is published at wall-clock t0 + (T - T0) / speed, where T0 is --start.

Usage:
    python -m replayer.run [--start 2021-01-01] [--end 2023-01-01] [--speed 600] [--turbines 1 2 3]

Every option except --turbines, --statuses and --data can also be set by environment variable, for Docker.
"""
import argparse
import os
import time
from collections.abc import Callable, Iterable
from pathlib import Path

import pandas as pd

from preprocessing.config import EVENT_STATUSES, OUT_DIR, PERIODS, TURBINES
from replayer.publisher import Publisher
from replayer.streams import Message, load_messages

PROGRESS_EVERY = 100_000


def replay(messages: Iterable[Message], publish: Callable[[Message], None], start: pd.Timestamp, speed: float,
           clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> dict:
    """Publish each message at its scheduled wall-clock time.

    Targets are computed from t0 rather than from the previous message, so delays do not add up.
    If publishing cannot keep up, messages go out late and in order; max_lag_s shows by how much.
    """
    t0 = clock()
    published = 0
    max_lag = 0.0
    for message in messages:
        target = t0 + (message.time - start).total_seconds() / speed
        wait = target - clock()
        if wait > 0:
            sleep(wait)
        max_lag = max(max_lag, clock() - target)
        publish(message)
        published += 1
        if published % PROGRESS_EVERY == 0:
            print(f"{published:,} messages, data time {message.time:%Y-%m-%d %H:%M}, lag {clock() - target:.2f}s",
                  flush=True)
    return {"published": published, "max_lag_s": round(max_lag, 3), "wall_s": round(clock() - t0, 1)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", default=os.environ.get("REPLAY_START", PERIODS["replay"][0]), help="first data time, UTC")
    parser.add_argument("--end", default=os.environ.get("REPLAY_END", PERIODS["replay"][1]), help="end of data, UTC, exclusive")
    parser.add_argument("--speed", type=float, default=float(os.environ.get("REPLAY_SPEED", 600)),
                        help="data seconds per wall-clock second; 600 means one 10-minute step per second")
    parser.add_argument("--host", default=os.environ.get("MQTT_HOST", "localhost"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MQTT_PORT", 1883)))
    parser.add_argument("--turbines", type=int, nargs="+", default=TURBINES)
    parser.add_argument("--statuses", nargs="+", default=EVENT_STATUSES, help="status types that are published")
    parser.add_argument("--data", type=Path, default=OUT_DIR, help="folder with the processed Parquet files")
    args = parser.parse_args()

    start = pd.Timestamp(args.start, tz="UTC")
    end = pd.Timestamp(args.end, tz="UTC")
    if start >= end:
        parser.error("--start must be before --end")
    if args.speed <= 0:
        parser.error("--speed must be positive")

    messages = load_messages(args.data, args.turbines, start, end, args.statuses)
    publisher = Publisher(args.host, args.port)
    publisher.connect()
    print(f"Replaying {start} to {end} at speed {args.speed:g} to {args.host}:{args.port}", flush=True)
    try:
        stats = replay(messages, publisher.publish, start, args.speed)
    finally:
        publisher.close()
    print(f"Done: {stats['published']:,} messages in {stats['wall_s']}s, max lag {stats['max_lag_s']}s, "
          f"{publisher.failed} failed", flush=True)


if __name__ == "__main__":
    main()
