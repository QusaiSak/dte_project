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

One normal-behaviour model per turbine and component predicts its temperature from wind speed, power, ambient temperature, rotor speed, the mean power over the last 1 h, 3 h and 12 h, the mean rotor speed over the last hour and the mean ambient temperature over the last 6 h (`HistGradientBoostingRegressor`). The components are the **gearbox** (gear oil temperature) and the **generator bearing** (front bearing temperature). Temperatures follow the load over hours: without the recent load the model mistook every cool-down after a drop in wind for overheating.

```bash
.venv/bin/python -m ml.tune       # choose the alarm settings on 2019–2020 (about 5 min), in data/models/tuning.json
.venv/bin/python -m ml.train      # train and save data/models/wt<N>_<component>.joblib + .json
.venv/bin/python -m ml.evaluate   # score 2021–2022 offline: alarm episodes and degradation, in data/models/replay_anomalies.json
.venv/bin/python -m ml.evaluate --inject   # also: how fast an injected fault is found, in data/models/fault_injection.json
```

- **Training data:** 2016-05-03 → 2020-12-31 only. Rows with all values present, no `Stop` event active, power above 100 kW for the whole last hour, and the component warmed up (see below). Out-of-range readings are not removed; none are in the model's signals.
- **Windows:** each mean needs about two thirds of its readings: 4 of 6 for 1 h, 12 of 18 for 3 h, 24 of 36 for 6 h and 48 of 72 for 12 h; otherwise the value is missing. After the twin starts, each turbine shows `no data` until it has 8 h of power readings. Rotor speed glitches (up to 49.9 RPM) happen only with no power, so none are in the training rows.
- **Validation:** fitted on 2016–2019 and scored on 2020; `train` prints MAE and a mean-only baseline. The saved model is then refitted on the whole training period.
- **Version:** every training run gets a version (its UTC time). The twin stores it as the `model_version` tag of each result.

### When a step is scored

| Status | When | Health score |
|---|---|---|
| `no model` | No model file for this turbine and component | – |
| `no data` | An input, the temperature or the history of power, rotor speed or ambient is missing or stale | Keeps its last value |
| `not producing` | Power was not above 100 kW for the whole last hour | Keeps its last value |
| `warming up` | Temperature below the 5th percentile of training (about 48 °C gear oil, 28 °C bearing). The model is known to be wrong there, and a cold component cannot be overheating | Keeps its last value |
| `ok` / `anomaly` | Scored | Updated |

A scored status can get `, degrading` and `, unusual conditions` appended.

### Rules
- **Residual:** actual minus predicted, averaged over the last hour (gearbox) or 6 hours (bearing). A bearing wears over days and its residual is noisy and slow, so a long window costs little delay and removes much noise.
- **Load scaling:** the residual is divided by its spread at the current load (four bins of the 1 h mean power, spread measured in the validation year) and multiplied by its overall spread, so it stays in °C at a typical load. The residual is noisier at low load. The 30-day trend uses the unscaled residual.
- **Health:** 100 when not hotter than expected, 0 at the alarm threshold (3 σ of that smoothed residual in the validation year for the gearbox, 4.5 σ for the bearing). Only hotter than expected counts.
- **Alarm (`anomaly`):** raised when the smoothed residual stays above the threshold for 6 scored steps (1 hour) in a row, never while a `Stop` event is active. It clears only once the residual falls below 70 % of the threshold, or after an hour without scored steps, so it does not flicker.
- **Trend (`trend_7d`, `trend_30d`):** mean residual of the scored steps of the last 7 and 30 days, shown from 2 and 7 days of scored data on. **Degrading** means the 30-day trend has stayed above its threshold (4 σ of the 30-day trend in the validation year) for 14 days: the component runs hotter than it used to under the same conditions, so plan an inspection.
- **Unusual conditions (`unusual_inputs`):** an input is outside the range seen in training (for example the 39 °C nacelle ambient of 19 July 2022). The prediction is an extrapolation there, so treat an alarm with care. It does not suppress the alarm: the temperature is still really high.
- `wt<N>_<component>.json` also holds a sample and quantiles of the training inputs, for drift checks (KS test).

### How the settings were chosen, without the replay period
Nothing is tuned on 2021–2022. The features and the regressor were chosen by their error in 2020. The alarm settings (smoothing window, load scaling, σ) are chosen by `ml.tune`, which mirrors the real setup inside the training period: fitted on 2016–2017, calibrated on 2018, refitted on 2016–2018, and 2019–2020 scored as if it were the replay. There are no confirmed failures, so faults are injected: from an onset every 60 days a rise grows linearly to +3 °C (gearbox) or +5 °C (bearing) over 14 days and is then held for 14 days.

The rule was fixed before looking at the results: the fastest detection (a missed fault counts as 28 days) among the settings with at most **6 false alarm episodes per turbine per year**, about one every two months. That budget is an operator requirement; change `FALSE_ALARM_BUDGET` in `ml/tune.py` and rerun to choose again. The 6-step alarm, the 70 % clear level and the degradation rule (4 σ for 14 days) were set beforehand and are not tuned.

| On 2019–2020 | Chosen setting | False alarms per turbine-year | Injected faults found | Mean days to alarm |
|---|---|---|---|---|
| Gearbox | 1 h, load-scaled, 3 σ | 5.8 | 100 % | 6.2 |
| Bearing | 6 h, load-scaled, 4.5 σ | 5.9 | 85 % | 15.9 |

On 2019–2020 the degradation rule flagged the WT1 bearing 3.3 % and the WT6 bearing 1.3 % of the time.

### Result on the replay period (test only)
`ml.evaluate --inject` runs the same fault injection on 2021–2022 with the final models (fitted on 2016–2020). These numbers are a test result; nothing was changed because of them.

| On 2021–2022 | Alarm episodes per turbine-year | Injected faults found | Median days to alarm |
|---|---|---|---|
| Gearbox | 18.3 (WT1–5: 11.2, WT6: 54) | 99 % | 2.6–6.1 |
| Bearing | 4.8 | 88 % | 9.6–19.4 |

- The bearing stays within the budget.
- The gearbox raises about twice the false alarms it raised on 2019–2020. The 2021–2022 data differs from the training years (drift), and its threshold is low (3 σ), so a small shift gives many alarms.
- WT6's gearbox is a special case. 49 of its 108 episodes fall in October–December 2022, when its 30-day trend also turns `degrading` (from 2 December 2022). Every model version flagged this, so it may be a real change in the gearbox and not only false alarms. There is no maintenance record to confirm it.
- A larger gradient boosting model, exponentially weighted power and a 24 h power mean did not lower the error in 2020.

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
