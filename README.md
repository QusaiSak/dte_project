# Kelmarsh Wind Farm Digital Twin

Replays historical SCADA data from the Kelmarsh wind farm as if it were live. Currently built: preprocessing, the replayer and the Mosquitto broker.

## Setup

```bash
./download_kelmarsh.sh                  # raw CSVs into kelmarsh/
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m preprocessing.run   # clean Parquet into data/processed/
```

## Run the replay

```bash
docker compose up --build
```

| Variable | Default | Meaning |
|---|---|---|
| `REPLAY_START` | `2021-01-01` | First data time (UTC) |
| `REPLAY_END` | `2023-01-01` | End of the data, exclusive (UTC) |
| `REPLAY_SPEED` | `600` | Data seconds per wall-clock second; 600 is one 10-minute step per second |

A reading with timestamp T is published at wall-clock `t0 + (T − T0) / speed`, with T0 = `REPLAY_START`. At the default speed the full two years take about 29 hours, so choose a shorter window for a demo:

```bash
colima start
docker compose up -d --wait mosquitto
docker compose exec mosquitto mosquitto_sub -t 'kelmarsh/#' -vcolima start
docker compose up -d --wait mosquitto
docker compose exec mosquitto mosquitto_sub -t 'kelmarsh/#' -v
```

## Test it

Unit tests:

```bash
.venv/bin/python -m pytest tests -q
```

Watch the live messages. Start the broker, subscribe in one terminal, and start the replayer in a second one:

```bash
docker compose up -d --wait mosquitto
docker compose exec mosquitto mosquitto_sub -t 'kelmarsh/#' -v
```

```bash
REPLAY_START=2021-08-09 REPLAY_END=2021-08-10 REPLAY_SPEED=6000 docker compose up --build replayer
```

The replayer ends with a line like `Done: 12,958 messages in 36.0s, max lag 0.092s, 0 failed`. Stop everything with `docker compose down`.

## Streams

| Stream | Type | Topics | QoS |
|---|---|---|---|
| 8 SCADA signals × 6 turbines = 48 streams | Periodic, every 10 minutes | `kelmarsh/wt<N>/<signal>` | 0 |
| Status events, 1 per turbine | Event-based, irregular | `kelmarsh/wt<N>/status` | 1 |

Signals: `wind_speed`, `power`, `rotor_speed`, `pitch_angle`, `nacelle_direction`, `gear_oil_temp`, `gen_bearing_temp`, `ambient_temp`.

A periodic message:

```json
{"timestamp": "2021-08-08T00:00:00Z", "turbine": 1, "signal": "power", "value": 1008.7252}
```

A status message. Each event sends `"value": "start"` at its start and `"value": "end"` at its end, so subscribers never see the future:

```json
{"timestamp": "2021-08-09T07:25:06Z", "turbine": 2, "signal": "status", "value": "start",
 "status": "Stop", "code": 8000, "message": "Park master stop", "iec_category": "Requested Shutdown"}
```

- Missing readings are not published, so a gap means no message.
- By default `Stop`, `Warning`, `Curtailment` and `Communication` events are published. `Informational` is about 97% of all events; add it with `--statuses` when running `python -m replayer.run` directly.
- An event already running at `REPLAY_START` only sends its end message.
