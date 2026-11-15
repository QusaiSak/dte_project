# Kelmarsh Wind Farm Digital Twin

Replays historical SCADA data from the Kelmarsh wind farm as if it were live. Currently built: preprocessing, the replayer, the Mosquitto broker, a first version of the twin, InfluxDB and a Grafana dashboard.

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

To replay again, start from an empty database, because the dashboard follows the newest timestamp stored:

```bash
docker compose down -v
```

## Dashboard

Open <http://localhost:3000> while the stack runs; no login is needed.

- The panels show the current state as text, power and state for the last 24 hours of replayed data, and the event and warning log.
- The replayed data is old, so the charts move the latest data to "now". Their time axis is therefore wall-clock time; the **Data time** panel and the log show the real data time. InfluxDB stores the real timestamps.
- When the replay ends, every turbine turns to "no data", because no more readings arrive.

## Twin

The twin subscribes to `kelmarsh/#` and writes four InfluxDB measurements, all with real data timestamps:

| Measurement | Content | Written |
|---|---|---|
| `sensor` | In-range readings | Per reading |
| `state` | `state`, `power`, number of stale signals | Per turbine per finished 10-minute step |
| `events` | Status event starts and ends | Per event |
| `warnings` | Out-of-range readings | Per reading |

- State so far: `stopped` while a `Stop` event is active, `no data` if power is stale, `producing` if power is above zero, otherwise `idle`.
- A signal is stale after 3 missed readings. An out-of-range reading counts as missed.
- An out-of-range reading raises a warning. It is `low` severity while a manual stop or test event is active, otherwise `warning`.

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

The replayer ends with a line like `Done: 2,364 messages in 4.9s, max lag 0.016s, 0 failed`. That day stops early because of the August 2021 outage.

Full chain with visible warnings. This window has two real outlier episodes (WT1 on 6 March, WT2 on 8 March) and takes about 72 seconds:

```bash
docker compose down -v
REPLAY_START=2021-03-05 REPLAY_END=2021-03-10 REPLAY_SPEED=6000 docker compose up --build -d
docker compose logs -f twin
```

Open <http://localhost:3000> and watch it update. The twin log prints 10 `WARNING` lines. `docker compose logs replayer` ends with `Done: 34,620 messages`.

Stop everything with `docker compose down -v`.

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
