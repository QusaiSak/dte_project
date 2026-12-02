# Kelmarsh Wind Farm Digital Twin

Replays historical SCADA data from the Kelmarsh wind farm as if it were live, keeps a model of every turbine's state, checks the gearbox and bearings with machine learning, and shows it all on a live dashboard.

```
CSV → preprocessing → replayer → MQTT (Mosquitto) → twin (state + ML) → InfluxDB → dashboard
```

Data: [Kelmarsh wind farm data v0.1.0](https://doi.org/10.5281/zenodo.8252025) (CC BY 4.0, Cubico Sustainable Investments). Trained on 2016-05-03 → 2020-12-31, replayed on 2021–2022; nothing is fitted on the replay period.

| At a glance | |
|---|---|
| Turbines | 6 × Senvion MM92 (2.05 MW) |
| Streams | 54 periodic (9 signals × 6 turbines, every 10 min) + 6 event streams |
| Data | 2.2 M ten-minute rows, 18.8 M readings, 384 k status events (2016–2022) |
| ML | 18 normal-behaviour models (3 components × 6 turbines), MAE 0.9–2.1 °C on 2021–2022 |
| Fidelity | Twin state agrees with the operator's status log on 97.4 % of 630,720 steps |

## Quick start: one command

Needs Docker with Compose (on macOS start it first, for example `colima start`) and about 10 GB of free disk (6.3 GB raw data).

```bash
git clone <this repo> && cd dte_project
docker compose up --build
```

Open <http://localhost:8000>.

The first run starts the one-off `setup` service, which runs [`setup/run.sh`](setup/run.sh) to build what the twin needs and then exits; the other services wait for it:

1. downloads the data from Zenodo into `kelmarsh/` with `download_kelmarsh.sh` (MD5-checked, resumable),
2. cleans it into Parquet in `data/processed/` (`preprocessing.run`),
3. trains the 18 models into `data/models/` (`ml.train`),
4. learns the power curve and limits into `data/models/twin.json` (`twin.learn`).

Apart from the download (about 2.3 GB of zips, 6.3 GB unzipped), steps 2–4 take about a minute. `setup` runs on every `docker compose up`, but each step is skipped when its output already exists, so later runs start in seconds. In the log, `setup exited with code 0` means it finished; it is not an error.

To run only the setup, for example to download and train before a demo:

```bash
docker compose run --rm --build setup
```

| Step | Skipped when | To rebuild, delete |
|---|---|---|
| Download | `kelmarsh/Kelmarsh_SCADA_2022_*` exists (or step 2 is skipped) | `kelmarsh/` |
| Preprocessing | `data/processed/scada/*.parquet` exists | `data/processed/` |
| Training | `data/models/wt*_*.joblib` exists | `data/models/wt*_*.joblib` |
| Power curve | `data/models/twin.json` exists | `data/models/twin.json` |

Deleting `data/processed/` does not retrain the models; delete their files too. `docker compose down -v` only empties InfluxDB, never `kelmarsh/` or `data/`.

If `setup` fails, the other services do not start; see why with `docker compose logs setup`. An interrupted download resumes when you run the command again.

A demo window with real alarms (WT6 gearbox and WT5 generator bearing on 19 December 2022), about 4 minutes:

```bash
docker compose down -v
REPLAY_START=2022-12-18T12:00 REPLAY_END=2022-12-21 REPLAY_SPEED=1200 docker compose up --build -d
```

### Settings

| Variable | Default | Meaning |
|---|---|---|
| `REPLAY_START` | `2021-01-01` | First data time (UTC) |
| `REPLAY_END` | `2023-01-01` | End of the data, exclusive (UTC) |
| `REPLAY_SPEED` | `600` | Data seconds per wall-clock second; 600 is one 10-minute step per second |
| `INITIAL_STATE` | `warm` | `warm` reads the 12 h before `REPLAY_START`, `empty` starts without state |

A reading with timestamp T is published at wall-clock `t0 + (T − T0) / speed`, with T0 = `REPLAY_START`. At the default speed the full two years take about 29 hours, so choose a shorter window for a demo.

To replay again, start from an empty database, because the dashboard follows the newest timestamp stored:

```bash
docker compose down -v
```

## Reproduce step by step (without Docker)

The same pipeline as `setup`, plus the offline evaluation behind every number in this README. Needs Python 3.14, as in the Docker images.

```bash
./download_kelmarsh.sh                            # raw CSVs into kelmarsh/ (about 6 GB unzipped)
python -m venv .venv
.venv/bin/pip install -r requirements.txt matplotlib
.venv/bin/python -m preprocessing.run             # clean Parquet + quality_report.json into data/processed/
.venv/bin/python -m ml.tune                       # alarm settings chosen on 2019–2020 (about 5 min)
.venv/bin/python -m ml.train                      # 18 models into data/models/
.venv/bin/python -m twin.learn                    # power curve and limits into data/models/twin.json
.venv/bin/python -m ml.evaluate --inject          # alarms and fault injection on 2021–2022
.venv/bin/python -m ml.fidelity                   # alarm episodes vs the status log
.venv/bin/python -m twin.offline                  # the twin over 2021–2022 without MQTT (about 16–26 min)
.venv/bin/python validation/fidelity.py           # states and alerts vs the status log
.venv/bin/python validation/drift.py              # residual drift and KS test of the inputs
```

The download, `preprocessing.run`, `ml.train` and `twin.learn` lines are what `setup/run.sh` does. To run that script without Docker, with the same skip rules, start it from the repository root with the virtual environment active:

```bash
source .venv/bin/activate
bash setup/run.sh
```

`ml.tune` only reports; the chosen settings are fixed in `ml/model.py`, so `ml.train` gives the same models without it. Each step is described in its section below; the validation results are written to `validation/outputs/`.

## Dashboard

Open <http://localhost:8000> while the stack runs; no login is needed.

The dashboard is a FastAPI service (`dashboard/app.py`) with a plain HTML and JavaScript page (`dashboard/static/`). It reads what the twin stores in InfluxDB. The page holds an open server-sent-events connection (`/api/stream`); the backend checks InfluxDB every 0.5 s and tells the page when a new step, status event or warning is stored, and the page then fetches the new state. So it updates with every replayed step and event.

The page is written for someone without wind-energy knowledge: every value is turned into plain words, and the layout keeps a fixed size, so live updates never move the page.

The page has a dark control-room look with a sidebar: the live-replay status, the pages (Farm, Alerts, Glossary) and the six turbines with their state.

| Part | What it answers |
|---|---|
| Farm page: map | The turbines at their real positions on a faded map, north up. Blades spin while a turbine makes electricity; the label gives the state in words; an amber or red `!` marks a part getting warm or too hot; a light shadow shows a wake; drifting lines and a compass show the wind direction and strength (Beaufort) |
| Farm page: output now | Farm power on a bar against the farm maximum, with a mark at what is normal for the wind; energy made and time available over the chosen period; how many items need a look |
| Farm page: needs attention | One line per problem: broken down, switched off with the reason, a part getting warm or too hot, a sensor giving odd readings |
| Farm page: turbines | Six tiles with the status only: state, what it is doing, gearbox, gearbox bearing and generator bearing as Normal / Getting warm / Too hot / not checked |
| Farm page: history | Toggle between the operating state of every turbine over time and the part health from the machine-learning check |
| Farm page: farm output and figures | Farm power against what is normal for the wind; a sortable table per turbine (power now, energy, availability, stops, mean wind, part health) |
| Turbine panel (click a turbine anywhere) | Slides in from the right. Live readings of all 9 sensors plus energy; the machine-learning check with the gap in °C, the prediction, its normal range and the inputs the model uses; power curve; state history; recent events |
| Alerts page | What needs attention now, and the full log (operator events, twin warnings, state changes) with filters, for the fidelity check |
| Glossary page | Every state, part and term in plain words |

The states in plain words, with the twin's name in brackets as in the legend:

| Shown as | Twin state |
|---|---|
| Making electricity | `producing` |
| Waiting for wind | `idle` |
| Held back on purpose | `curtailed` |
| Switched off | `stopped` |
| Broken down | `fault` |
| No signal | `no data` |

Health of each part:

| Shown as | When |
|---|---|
| Normal | Scored and no anomaly, health score at least 50 |
| Getting warm | Health score below 50, or the 30-day trend says the part is degrading |
| Too hot | The model flags an anomaly (threshold chosen by `ml.tune`) |
| "(last check)" | Not scored at this step (not producing, still warming up, data missing); the last level is kept |

- **The gap in °C** is the mean of measured minus predicted temperature over the last hour, in plain degrees. The alarm itself uses the model's smoothed residual, which is scaled by load (`ml.model`), so the two can differ.
- **The normal range** is the prediction ± the alarm threshold divided by the load factor for the mean power of the last hour: the same margin the alarm uses. At full load the gearbox margin is about 1 °C, at low load about 2.9 °C. A measured value above the band for a short time is normal; only a lasting rise raises an alarm.
- **Energy** is the sum of the 10-minute power readings × 1/6 h, from midnight UTC of the data day and over the last 7 days. Missing readings count as zero.

- All times are real data times (UTC), also on the chart axes. Missing values show as "no data", and lines break at gaps.
- `REPLAY_END` is also passed to the dashboard. After the replay ends it shows a "Replay finished" banner and the farm as it was at the last step, not six turbines with "no data".
- The map tiles come from OpenStreetMap. Without internet the page draws the turbines to scale on a plain grid and says so; Leaflet and Chart.js are served from `dashboard/static/vendor/`, so the rest works offline.
- Demo window with real alarms: `REPLAY_START=2022-12-18T12:00 REPLAY_END=2022-12-21 REPLAY_SPEED=1200`. On 19 December the WT6 gearbox and the WT5 generator bearing run several degrees warmer than expected.
- To run it outside Docker: `INFLUX_URL=http://localhost:8086 .venv/bin/uvicorn dashboard.app:app --port 8000`.

## Twin

The twin subscribes to `kelmarsh/#` and keeps a representation model of the farm. It writes these InfluxDB measurements, all with real data timestamps:

| Measurement | Content | Written |
|---|---|---|
| `sensor` | In-range readings | Per reading |
| `state` | `state`, `state_reason`, `power`, `expected_power`, `performance_ratio`, `gearbox_margin`, `generator_bearing_margin`, `waked`, `waked_by`, `suspect_signals`, number of stale signals, `<component>_health`, `<component>_status` | Per turbine per finished 10-minute step |
| `transitions` | `from_state`, `to_state`, `reason` | When a turbine's state changes |
| `farm` | `wind_direction`, total `power`, `turbines_reporting` | Per finished step |
| `ml` | `predicted`, `actual`, `status`, `scored`; when scored also `residual`, `smoothed_residual`, `health`, `anomaly`, `trend_7d`, `trend_30d`, `degrading`, `unusual_inputs`; tags `component`, `model_version` | Per turbine and component per step that is producing with all inputs present (`scored` is false below normal temperature) |
| `events` | Status event starts and ends | Per event |
| `warnings` | Out-of-range readings (tag `kind` = `out of range`), and suspect readings (`kind` = `suspect`, with `edge` = `start` or `end`) | Per reading, or per start and end of a suspect episode |

### Parameters, learned on the training period only
`python -m twin.learn` writes `data/models/twin.json` from 2016–2020; the replay period is never read. Without it the twin still runs, without expected power, margins and the wind check.

- **Power curve:** per turbine (WT3 and WT6 have a 10 m lower hub), the median power per 0.5 m/s wind bin while no Stop or Curtailment event is active (IEC method of bins).
- **Cut-in:** the lower edge of the first bin with a median power above zero (2.5–3 m/s).
- **Temperature limit:** the 99.9th percentile of each component temperature (gear oil about 59.8 °C on every turbine, bearing 48–59 °C).
- **Wind deviation limit:** the 99.9th percentile of the 1-hour mean distance between the turbine's wind speed and the median of the others (3.0–3.9 m/s).

### State
Checked in this order; the first that applies wins. The reason is shown next to the state as text.

| State | When | Example reason |
|---|---|---|
| `fault` | A `Stop` event with IEC category *Forced outage*: the turbine itself failed | Stop event: Frequency converter not ready |
| `stopped` | Any other `Stop` event: maintenance, standby, requested, grid (*Out of Electrical Specification*) or environment (*Out of Environmental Specification*) | Stop event (grid): Grid loss |
| `curtailed` | A `Curtailment` event | Curtailment event: Technical curtailment |
| `no data` | Power is stale | power missing for 30 min |
| `stopped` | No power while the wind is at least 1.5 m/s above cut-in, without any event | no power at 8.2 m/s; no event logged |
| `idle` | No power, lower wind | wind 2.1 m/s, too low to produce |
| `producing` | Power above zero | |

- A state from power and wind must hold 2 steps in a row before the turbine changes to it, so it does not flicker. A state from an event, the end of one, and `no data` apply at once.
- Curtailment is only taken from events. The training period has no logged curtailment, so a rule that infers it from power and wind could not be designed or checked without the replay period.
- A signal is stale after 3 missed readings. An out-of-range reading counts as missed.

### Derived variables
- **`expected_power`:** the power curve at the current wind speed.
- **`performance_ratio`:** actual over expected energy of the last hour, from the steps with at least 100 kW expected; only while `producing` or `curtailed` and the wind reading is not suspect.
- **`<component>_margin`:** the temperature limit minus the current temperature, in °C. It complements the health score: health says whether the component is hotter than expected under these conditions, the margin how much room is left before it is hotter than it has ever normally been.

### Relations
- **Fixed:** distance and compass bearing between every pair of turbines, from `turbines.json` (270–935 m apart).
- **Wind direction:** the circular mean of the nacelle directions of the turbines that produce. The nacelle directions agree within ±5° on 2016–2020, so no correction is applied.
- **Wakes:** turbine B is in the wake of A when B lies within ±30° of the downwind direction of A and within 10 rotor diameters. `waked_by` lists those turbines, nearest first.

### Warnings
- **Out of range:** a reading outside `VALID_RANGES` raises a warning with its value and is not used as the current value. It is `low` severity while a manual stop or test event is active, otherwise `warning`.
- **Suspect:** the reading may be real, so it stays the current value, but a warning is raised when the episode starts and when it ends, and the ML model does not score a step whose inputs or temperature are suspect (status `suspect data`).
  - *Stuck sensor:* a component temperature unchanged for 1 h (ambient 3 h) or rotor speed for 1 h, while producing. In training a temperature never stayed the same for more than 3 steps while producing, though it often does on an idle turbine.
  - *Wind speed far from the farm:* the 1-hour mean distance to the median of the other turbines is above the turbine's limit. A sign of a faulty anemometer.
  - *Power without a turning rotor:* power above 500 kW with the rotor below 5 RPM; both are suspect.
- Temperature jumps are not flagged: in this data, fast changes are real (cooling down after a stop, warming up at full load, weather fronts).

### Initial state and time period
By default (`INITIAL_STATE=warm`) the twin starts by reading the 12 h before `REPLAY_START` from the Parquet files, plus every status event active then, through the same code as the live messages; those records are not stored. A turbine that is already stopped at the start therefore starts as `stopped` (the replayer only sends the end of such an event), and the ML scores from the first step. `INITIAL_STATE=empty` starts without state. The period is set with `REPLAY_START` and `REPLAY_END`.

### Offline run
`python -m twin.offline [--start 2021-01-01] [--end 2023-01-01]` runs the same twin over a period without MQTT or InfluxDB and saves each measurement as Parquet in `data/offline/`, for validation (fidelity against the status log).

## ML: component health

One normal-behaviour model per turbine and component predicts its temperature from wind speed, power, ambient temperature, rotor speed, the mean power over the last 1 h, 3 h and 12 h, the mean rotor speed over the last hour and the mean ambient temperature over the last 6 h (`HistGradientBoostingRegressor`). The components are the **gearbox** (gear oil temperature), the **gearbox bearing** (the SCADA column `Front bearing temperature`, the bearing behind the operator's `High temp. gear bearing 1` warning) and the **generator bearing** (generator bearing front temperature). Temperatures follow the load over hours: without the recent load the model mistook every cool-down after a drop in wind for overheating.

```bash
.venv/bin/python -m ml.tune       # choose the alarm settings on 2019–2020 (about 5 min), in data/models/tuning.json
.venv/bin/python -m ml.train      # train and save data/models/wt<N>_<component>.joblib + .json
.venv/bin/python -m ml.evaluate   # score 2021–2022 offline: alarm episodes and degradation, in data/models/replay_anomalies.json
.venv/bin/python -m ml.evaluate --inject   # also: how fast an injected fault is found, in data/models/fault_injection.json
.venv/bin/python -m ml.fidelity  # compare the alarm episodes with the status log, in data/models/fidelity.json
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
| `below normal temperature` | Temperature below the 5th percentile of training (about 48 °C gear oil, 65 °C gearbox bearing, 28 °C generator bearing): still warming up after a stop, or cooled down at low load. The model is less accurate there, and a component cooler than normal cannot be overheating. The prediction is still written, for the chart, but the step is not scored | Keeps its last value |
| `ok` / `anomaly` | Scored | Updated |

A scored status can get `, degrading` and `, unusual conditions` appended.

### Rules
- **Residual:** actual minus predicted, averaged over the last hour (gearbox) or 6 hours (both bearings). A bearing wears over days and its residual is noisy and slow, so a long window costs little delay and removes much noise.
- **Load scaling** (gearbox and generator bearing): the residual is divided by its spread at the current load (four bins of the 1 h mean power, spread measured in the validation year) and multiplied by its overall spread, so it stays in °C at a typical load. The residual is noisier at low load. The 30-day trend uses the unscaled residual.
- **Health:** 100 when not hotter than expected, 0 at the alarm threshold (in σ of that smoothed residual in the validation year: 3.5 for the gearbox, 3 for the gearbox bearing, 4.5 for the generator bearing). Only hotter than expected counts.
- **Alarm (`anomaly`):** raised when the smoothed residual stays above the threshold for 6 scored steps (1 hour) in a row, never while a `Stop` event is active. It clears only once the residual falls below 70 % of the threshold, or after an hour without scored steps, so it does not flicker.
- **Trend (`trend_7d`, `trend_30d`):** mean residual of the scored steps of the last 7 and 30 days, shown from 2 and 7 days of scored data on. **Degrading** means the 30-day trend has stayed above its threshold (4 σ of the 30-day trend in the validation year) for 14 days: the component runs hotter than it used to under the same conditions, so plan an inspection.
- **Unusual conditions (`unusual_inputs`):** an input is outside the range seen in training (for example the 39 °C nacelle ambient of 19 July 2022). The prediction is an extrapolation there, so treat an alarm with care. It does not suppress the alarm: the temperature is still really high.
- `wt<N>_<component>.json` also holds a sample and quantiles of the training inputs, for drift checks (KS test).

### How the settings were chosen, without the replay period
Nothing is tuned on 2021–2022. The features and the regressor were chosen by their error in 2020. The alarm settings (smoothing window, load scaling, σ) are chosen by `ml.tune`, which mirrors the real setup inside the training period: fitted on 2016–2017, calibrated on 2018, refitted on 2016–2018, and 2019–2020 scored as if it were the replay. There are no confirmed failures, so faults are injected: from an onset every 60 days a rise grows linearly to +3 °C (gearbox) or +5 °C (both bearings) over 14 days and is then held for 14 days.

The rule was fixed before looking at the results: the fastest detection (a missed fault counts as 28 days) among the settings with at most **6 false alarm episodes per turbine per year**, about one every two months. That budget is an operator requirement; change `FALSE_ALARM_BUDGET` in `ml/tune.py` and rerun to choose again. The 6-step alarm, the 70 % clear level and the degradation rule (4 σ for 14 days) were set beforehand and are not tuned.

| On 2019–2020 | Chosen setting | False alarms per turbine-year | Injected faults found | Mean days to alarm |
|---|---|---|---|---|
| Gearbox | 1 h, load-scaled, 3 σ (3.5 σ in use, see below) | 5.8 (2.6 at 3.5 σ) | 100 % | 6.2 (8.2) |
| Gearbox bearing | 6 h, not load-scaled, 3 σ | 5.6 | 100 % | 3.8 |
| Generator bearing | 6 h, load-scaled, 4.5 σ | 5.9 | 85 % | 15.9 |

On 2019–2020 the degradation rule flagged the WT1 bearing 3.3 % and the WT6 bearing 1.3 % of the time.

### Result on the replay period (test only)
`ml.evaluate --inject` runs the same fault injection on 2021–2022 with the final models (fitted on 2016–2020). `ml.fidelity` compares the alarm episodes with the operator's status log (`data/models/fidelity.json`).

| On 2021–2022 | MAE | R² | Alarm episodes per turbine-year | Injected faults found | Median days to alarm |
|---|---|---|---|---|---|
| Gearbox (3.5 σ) | 0.90 °C | 0.86 | 11.3 (WT1–5: 6.0, WT6: 38) | 99 % | 2.6–7.8 |
| Gearbox bearing | 0.97 °C | 0.75 | 19.0 (WT1, WT4: 3.5–5, WT5: 44.5) | 99 % | 2.1–3.5 |
| Generator bearing | 2.05 °C | 0.69 | 4.8 | 88 % | 9.6–19.4 |

**One change was made after seeing these results:** the gearbox ran at 3 σ, as `ml.tune` chose, and gave 18.3 alarm episodes per turbine-year here (WT1–5: 11.2). It was moved to the next grid step, 3.5 σ (2.6 per year on 2019–2020, still 100 % found). This used the test period, so the gearbox alarm rate above is optimistic.

**Fidelity against the status log.** An alarm episode counts as confirmed if it overlaps the window from 7 days before to 1 day after a log event about that component.
- Gearbox bearing: all 3 `High temp. gear bearing 1` warnings (WT6, Jan, Mar and Dec 2021) were found (recall 100 %): 3.5 h and 2 h before the first two, and 6 days before the third (with a second alarm 30 minutes before it). Precision is 3 % (7 of 228 episodes). There are only 3 events, so this is weak evidence. Most other episodes are on WT5 and WT3, which have no matching events but run increasingly warmer (`degrading` 20 % and 9 % of the time).
- Gearbox oil and generator bearing: no log event about them (only one 8-second oil pump overload), so their precision cannot be measured.
- The bearings stay within or near the budget on WT1, WT2 and WT4. The gearbox oil model raised about twice the false alarms of 2019–2020 at 3 σ: the 2021–2022 data differs from the training years (drift).
- WT6's gearbox is a special case. 49 of its 108 episodes fall in October–December 2022, when its 30-day trend also turns `degrading` (from 2 December 2022). Every model version flagged this, so it may be a real change in the gearbox and not only false alarms. There is no maintenance record to confirm it.
- A larger gradient boosting model, exponentially weighted power and a 24 h power mean did not lower the error in 2020.

### Retraining
Retrain only after **confirmed maintenance** that changes the component's normal temperature (oil change, cooler repair, bearing replacement), on data from after that maintenance. Never retrain automatically on recent data: a slowly degrading component would become the new normal and its trend would disappear. scikit-learn is pinned in `requirements.txt` because the models are trained locally and loaded in the twin container; train again after changing it.

The dashboard shows the health per component as a level (see Dashboard) on the cards and the map, and for the chosen turbine: measured vs expected temperature with the alarm steps.

## Validation

Both checks run on the replay period only and write their tables, plots and a `summary.md` for the report into `validation/outputs/`. They need matplotlib for the plots (`.venv/bin/pip install matplotlib`; without it the PNGs are skipped); it is not in `requirements.txt`, so the Docker images stay small.

```bash
.venv/bin/python -m twin.offline                 # the twin over 2021–2022 without MQTT, into data/offline/ (about 16 min)
.venv/bin/python validation/fidelity.py          # twin states and alerts vs the operator's status log
.venv/bin/python validation/drift.py             # residual drift and KS test of the inputs (about 15 s)
```

### Fidelity (`validation/fidelity.py`)
Compares the state the twin inferred at every 10-minute step with the state the operator's status log implies (a `Stop` with *Forced outage* → `fault`, any other `Stop` → `stopped`, `Curtailment` → `curtailed`, `Communication` → `no data`, no event → `producing` or `idle`). It reports agreement overall, per turbine and per state, a confusion matrix, the mismatch episodes with their reasons, and how many twin alerts fall within ±30 min of an operator `Warning` (and the reverse). The states set directly from events agree by construction; the informative part is the steps without an event, where the twin decides from power and wind. The component alarms are compared with the log by `ml.fidelity` (see ML).

Result on 2021–2022 (630,720 steps): **97.4 %** of the steps agree.
- **Steps without an event:** the twin shows `producing` or `idle` in 99.8 %. These states are inferred from power and wind alone, so this is the informative number.
- **Event-driven states:** `fault` 97.7 %, `stopped` 97.4 %, `curtailed` 99.9 %. They are set from the events themselves, so they agree by construction; the misses are steps at the edges of short events.
- **Largest mismatch:** steps during an operator `Communication` event, mapped to `no data`, which the twin shows only 1.2 % of the time. Most of them are the June 2021 gap: pitch, gear oil and ambient temperature are missing then, but power and wind speed still arrive, so the twin rightly keeps showing the state from power. A `Communication` event is a lost link in the operator's monitoring, not missing power data, so this mismatch comes from the mapping, not from the twin.
- **Alerts:** 24 % of the twin's 179 sensor alerts fall within ±30 min of an operator `Warning`, and 4.8 % of the 1,714 operator warnings have a twin alert. They measure different things (sensor readings vs controller messages). All 11 out-of-range pitch readings fall within 30 min of an operator warning (they happen during manual stops and tests).

### Drift (`validation/drift.py`)
- **Residual drift:** the 30-day rolling mean of measured minus predicted temperature, per turbine and component, against the model's own `trend_threshold` (the limit the twin uses for *degrading*).
- **Input drift:** a two-sample KS test of each model input, per calendar quarter, replay against the same quarter of 2016–2020. With this many rows every p-value is tiny, so a quarter counts as drifted only when its D is larger than that of every training year against the other training years.

Result on 2021–2022: the inputs drift on all six turbines in the same quarters (a cold spring 2021, calmer summers in 2021 and 2022, a warm autumn 2022), so the conditions changed, not the turbines. The residuals stay within their limits on most components; the exceptions are single turbines: the WT5 (32 % of days) and WT3 (21 %) gearbox bearings and the WT6 gearbox (11 %, mostly from November 2022), the same components the twin marks as *degrading*.

**Handling drift:** the twin monitors it live (`trend_7d`, `trend_30d`, *degrading*, *unusual conditions*). Retrain after confirmed maintenance, on data from after it; a scheduled (e.g. yearly) retraining on the full history only where the drift is explained by the conditions. Never retrain automatically on recent data, which would hide a degrading component (see Retraining).

## Check the streams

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

Open <http://localhost:8000> and watch it update. The twin log prints 10 `WARNING` lines. `docker compose logs replayer` ends with `Done: 34,620 messages`.

Stop everything with `docker compose down -v`.

## Streams

| Stream | Type | Topics | QoS |
|---|---|---|---|
| 9 SCADA signals × 6 turbines = 54 streams | Periodic, every 10 minutes | `kelmarsh/wt<N>/<signal>` | 0 |
| Status events, 1 per turbine | Event-based, irregular | `kelmarsh/wt<N>/status` | 1 |

Signals: `wind_speed`, `power`, `rotor_speed`, `pitch_angle`, `nacelle_direction`, `gear_oil_temp`, `gear_bearing_temp`, `gen_bearing_temp`, `ambient_temp`.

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

## Use of AI

We used an AI assistant (Claude) as a tool, not as an author of results:
- **Research:** reading up on SCADA-based condition monitoring, normal-behaviour models, the IEC method of bins and digital twin architectures, and checking the dataset's documentation.
- **Debugging:** finding the causes of errors in the replayer timing, the InfluxDB queries, Docker Compose and the dashboard charts.
- **Code and text review:** suggestions for refactoring, plotting and wording of this README.

Every design choice, threshold and result was checked by us against the data; all numbers here come from the scripts in this repository.
