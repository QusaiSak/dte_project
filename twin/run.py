"""Subscribe to the replayed streams, keep the state of the farm and store it in InfluxDB.

Usage:
    python -m twin.run [--speed 600] [--host localhost] [--start 2021-01-01] [--initial-state warm]

Every option can also be set by environment variable, for Docker. --speed and --start must match the replayer.
"""
import argparse
import json
import os
import threading
import time
from pathlib import Path

import pandas as pd
import paho.mqtt.client as mqtt
from threadpoolctl import threadpool_limits

from ml.model import COMPONENTS, MODELS_DIR, load_models
from preprocessing.config import EVENT_STATUSES, OUT_DIR, PERIODS, TURBINES
from twin.learn import TWIN_PARAMS
from twin.relations import Layout
from twin.state import Farm
from twin.storage import Storage
from twin.warmstart import WARM_UP, warm_start

READY_FILE = Path("/tmp/twin-ready")  # lets Docker start the replayer only after the twin has subscribed
TOPIC = "kelmarsh/#"
QOS = 1  # the replayer sends status events with QoS 1; this keeps that guarantee up to the twin


class Twin:
    def __init__(self, farm: Farm, storage: Storage, speed: float):
        self.farm = farm
        self.storage = storage
        self.speed = speed
        self.lock = threading.Lock()
        self.last_arrival = time.monotonic()

    def on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f"Broker refused the connection: {reason_code}", flush=True)
        else:
            client.subscribe(TOPIC, qos=QOS)

    def on_subscribe(self, client, userdata, mid, reason_codes, properties):
        READY_FILE.touch()
        print(f"Subscribed to {TOPIC}", flush=True)

    def on_message(self, client, userdata, message):
        try:
            payload = json.loads(message.payload)
            with self.lock:
                self.last_arrival = time.monotonic()
                records = self.farm.handle(payload)
        except (ValueError, KeyError, TypeError) as error:
            print(f"Skipping bad message on {message.topic}: {error!r}", flush=True)
            return
        self.store(records)

    def tick(self) -> None:
        with self.lock:
            records = self.farm.tick(time.monotonic() - self.last_arrival, self.speed)
        self.store(records)

    def store(self, records: list[dict]) -> None:
        for record in records:
            if record["measurement"] == "warnings":
                print(f"WARNING WT{record['tags']['turbine']} {record['time']}: {record['fields']['message']}", flush=True)
        self.storage.write(records)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=os.environ.get("MQTT_HOST", "localhost"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MQTT_PORT", 1883)))
    parser.add_argument("--speed", type=float, default=float(os.environ.get("REPLAY_SPEED", 600)))
    parser.add_argument("--influx-url", default=os.environ.get("INFLUX_URL", "http://localhost:8086"))
    parser.add_argument("--influx-token", default=os.environ.get("INFLUX_TOKEN", "kelmarsh-local-token"))
    parser.add_argument("--influx-org", default=os.environ.get("INFLUX_ORG", "kelmarsh"))
    parser.add_argument("--influx-bucket", default=os.environ.get("INFLUX_BUCKET", "kelmarsh"))
    parser.add_argument("--models", type=Path, default=Path(os.environ.get("MODELS_DIR", MODELS_DIR)),
                        help="folder with the trained models from python -m ml.train and twin.json from twin.learn")
    parser.add_argument("--data", type=Path, default=Path(os.environ.get("DATA_DIR", OUT_DIR)),
                        help="folder with the processed Parquet files and turbines.json")
    parser.add_argument("--start", default=os.environ.get("REPLAY_START", PERIODS["replay"][0]),
                        help="first data time of the replay, UTC; the warm start uses the data before it")
    parser.add_argument("--initial-state", choices=["warm", "empty"], default=os.environ.get("INITIAL_STATE", "warm"),
                        help="warm: rebuild the state from the data before --start; empty: start without state")
    args = parser.parse_args()
    if args.speed <= 0:
        parser.error("--speed must be positive")

    READY_FILE.unlink(missing_ok=True)
    models = load_models(args.models, TURBINES)
    # The twin predicts one row at a time; a thread pool per prediction costs far more than it saves. Limited after
    # loading the models, because the limit only reaches thread libraries that are already loaded.
    threadpool_limits(1)
    missing = [f"WT{t} {c}" for t in TURBINES for c in COMPONENTS if c not in models.get(t, {})]
    if missing:
        print(f"No model for {', '.join(missing)} in {args.models}; their health shows \"no model\". "
              f"Run python -m ml.train to create the models.", flush=True)
    params_file = args.models / TWIN_PARAMS.name
    params = json.loads(params_file.read_text()) if params_file.exists() else None
    if params is None:
        print(f"No {params_file}; expected power, margins and the suspect wind check are off. "
              f"Run python -m twin.learn to create it.", flush=True)
    layout = Layout(json.loads((args.data / "turbines.json").read_text()))
    farm = Farm(TURBINES, models, params, layout)
    if args.initial_state == "warm":
        start = pd.Timestamp(args.start, tz="UTC")
        count = warm_start(farm, args.data, start, EVENT_STATUSES)
        print(f"Warm start: {count:,} messages from the {WARM_UP} before {start:%Y-%m-%d %H:%M}; states "
              + ", ".join(f"WT{n} {t.machine.state}" for n, t in farm.turbines.items()), flush=True)
    storage = Storage(args.influx_url, args.influx_token, args.influx_org, args.influx_bucket)
    twin = Twin(farm, storage, args.speed)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="kelmarsh-twin")
    client.on_connect = twin.on_connect
    client.on_subscribe = twin.on_subscribe
    client.on_message = twin.on_message
    client.connect_async(args.host, args.port)
    client.loop_start()
    try:
        while True:
            time.sleep(1)
            twin.tick()
    except KeyboardInterrupt:
        pass
    finally:
        client.disconnect()
        client.loop_stop()
        storage.close()


if __name__ == "__main__":
    main()
