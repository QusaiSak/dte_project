# Kelmarsh Wind Farm Digital Twin

Replays historical SCADA data from the Kelmarsh wind farm as if it were live. Currently built: preprocessing, the replayer, the Mosquitto broker, a first version of the twin, the component health models, InfluxDB and a Grafana dashboard.

## Setup

```bash
./download_kelmarsh.sh                  # raw CSVs into kelmarsh/
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m preprocessing.run   # clean Parquet into data/processed/
.venv/bin/python -m ml.train            # models into data/models/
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
| `state` | `state`, `power`, number of stale signals, `<component>_health`, `<component>_status` | Per turbine per finished 10-minute step |
| `ml` | `predicted`, `actual`, `residual`, `smoothed_residual`, `health`, `anomaly`, `trend_7d`, `trend_30d`, `degrading`, `unusual_inputs`, `status`; tags `component`, `model_version` | Per turbine and component per scored step |
| `events` | Status event starts and ends | Per event |
| `warnings` | Out-of-range readings | Per reading |

- State so far: `stopped` while a `Stop` event is active, `no data` if power is stale, `producing` if power is above zero, otherwise `idle`.
- A signal is stale after 3 missed readings. An out-of-range reading counts as missed.
- An out-of-range reading raises a warning. It is `low` severity while a manual stop or test event is active, otherwise `warning`.

## ML: component health

One normal-behaviour model per turbine and component predicts its temperature from wind speed, power, ambient temperature and the mean power over the last 1 h, 3 h and 12 h (`HistGradientBoostingRegressor`). The components are the **gearbox** (gear oil temperature) and the **generator bearing** (front bearing temperature). Temperatures follow the load over hours: without the recent load the model mistook every cool-down after a drop in wind for overheating.

```bash
.venv/bin/python -m ml.train      # train and save data/models/wt<N>_<component>.joblib + .json
.venv/bin/python -m ml.evaluate   # score 2021–2022 offline: alarm episodes and degradation, in data/models/replay_anomalies.json
```

- **Training data:** 2016-05-03 → 2020-12-31 only. Rows with all values present, no `Stop` event active, power above 100 kW for the whole last hour, and the component warmed up (see below). Out-of-range readings are not removed; none are in the model's signals.
- **Power windows:** the 1 h mean needs at least 4 of 6 readings, the 3 h mean 12 of 18 and the 12 h mean 48 of 72; otherwise the value is missing. After the twin starts, each turbine shows `no data` until it has 8 h of power readings.
- **Validation:** fitted on 2016–2019 and scored on 2020; `train` prints MAE and a mean-only baseline. The saved model is then refitted on the whole training period.
- **Version:** every training run gets a version (its UTC time). The twin stores it as the `model_version` tag of each result.

### When a step is scored

| Status | When | Health score |
|---|---|---|
| `no model` | No model file for this turbine and component | – |
| `no data` | An input, the temperature or the power history is missing or stale | Keeps its last value |
| `not producing` | Power was not above 100 kW for the whole last hour | Keeps its last value |
| `warming up` | Temperature below the 5th percentile of training (about 48 °C gear oil, 28 °C bearing). The model is known to be wrong there, and a cold component cannot be overheating | Keeps its last value |
| `ok` / `anomaly` | Scored | Updated |

A scored status can get `, degrading` and `, unusual conditions` appended.

### Rules
- **Residual:** actual minus predicted, averaged over the last hour.
- **Health:** 100 when not hotter than expected, 0 at the alarm threshold (3.5 σ of that smoothed residual in 2020). Only hotter than expected counts.
- **Alarm (`anomaly`):** raised when the smoothed residual stays above the threshold for 6 scored steps (1 hour) in a row, never while a `Stop` event is active. It clears only once the residual falls below 70 % of the threshold, or after an hour without scored steps, so it does not flicker.
- **Trend (`trend_7d`, `trend_30d`):** mean residual of the scored steps of the last 7 and 30 days, shown from 2 and 7 days of scored data on. **Degrading** means the 30-day trend has stayed above its threshold (4 σ of the 30-day trend in 2020) for 14 days: the component runs hotter than it used to under the same conditions, so plan an inspection.
- **Unusual conditions (`unusual_inputs`):** an input is outside the range seen in training (for example the 39 °C nacelle ambient of 19 July 2022). The prediction is an extrapolation there, so treat an alarm with care. It does not suppress the alarm: the temperature is still really high.
- **Tuning:** 3.5 σ and 6 steps give about 4× fewer gearbox alarm episodes than 3 σ and 3 steps (75 instead of 329 in 2021–2022), while the 19 July 2022 heatwave and the WT2 bearing event of 1–2 January 2021 still alarm. Without the 14-day hold, the noisier bearing trends were flagged up to 10 % of the time with no lasting rise.
- `wt<N>_<component>.json` also holds a sample and quantiles of the training inputs, for drift checks (KS test).

### Retraining
Retrain only after **confirmed maintenance** that changes the component's normal temperature (oil change, cooler repair, bearing replacement), on data from after that maintenance. Never retrain automatically on recent data: a slowly degrading component would become the new normal and its trend would disappear. scikit-learn is pinned in `requirements.txt` because the models are trained locally and loaded in the twin container; train again after changing it.

The dashboard shows the status and health per component in the current-state table, and for the component chosen at the top: actual vs predicted temperature of one turbine, the health score and the 30-day trend of all turbines.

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
