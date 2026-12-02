# Drift validation: replay period vs training period

Replay 2021-01-01 to 2023-01-01 (exclusive), against the training period 2016-05-03 to 2021-01-01. Models from `/Users/qusaisak/Documents/UVA/dte_project/data/models`; nothing is fitted on the replay.

## 1. Residual drift

Residual = measured − predicted temperature on every step the twin scores (producing for an hour, inputs present, no Stop event, component warmed up). Rolling mean over 30D (at least 7 days with data). The limit is each model's `trend_threshold`: 4 σ of the 30-day trend in the validation year 2020, the same limit the twin uses for *degrading*. A model without drift stays near 0.

![rolling residual](residual_rolling.png)

| turbine | component | bias | mae | rolling_min | rolling_max | limit | days_over_limit_pct | first_over_limit |
|---|---|---|---|---|---|---|---|---|
| WT1 | gearbox | 0.007 | 0.857 | -0.347 | 0.311 | 0.455 | 0.0 |  |
| WT1 | gear_bearing | 0.053 | 0.914 | -0.201 | 0.313 | 0.687 | 0.0 |  |
| WT1 | generator_bearing | -0.308 | 1.843 | -1.125 | 0.648 | 1.226 | 0.0 |  |
| WT2 | gearbox | -0.14 | 0.87 | -0.368 | 0.173 | 0.23 | 0.0 |  |
| WT2 | gear_bearing | 0.101 | 0.892 | -0.079 | 0.362 | 0.403 | 0.0 |  |
| WT2 | generator_bearing | -1.188 | 2.177 | -2.151 | 1.768 | 1.162 | 2.6 | 2021-01-07 |
| WT3 | gearbox | -0.081 | 0.864 | -0.316 | 0.179 | 0.302 | 0.0 |  |
| WT3 | gear_bearing | 0.072 | 0.959 | -0.189 | 0.356 | 0.17 | 20.7 | 2021-01-07 |
| WT3 | generator_bearing | -0.479 | 2.03 | -1.539 | 1.0 | 1.476 | 0.0 |  |
| WT4 | gearbox | -0.053 | 0.855 | -0.5 | 0.18 | 0.428 | 0.0 |  |
| WT4 | gear_bearing | -0.024 | 0.96 | -0.466 | 0.303 | 0.369 | 0.0 |  |
| WT4 | generator_bearing | -0.529 | 1.988 | -1.225 | 0.2 | 1.364 | 0.0 |  |
| WT5 | gearbox | -0.265 | 0.97 | -1.126 | 0.234 | 0.495 | 0.0 |  |
| WT5 | gear_bearing | 0.23 | 0.932 | -0.159 | 0.648 | 0.298 | 31.6 | 2021-02-14 |
| WT5 | generator_bearing | 0.053 | 1.817 | -0.508 | 1.222 | 0.873 | 3.6 | 2021-01-11 |
| WT6 | gearbox | 0.309 | 0.999 | -0.046 | 1.136 | 0.465 | 11.0 | 2021-01-07 |
| WT6 | gear_bearing | 0.144 | 1.134 | -0.465 | 0.611 | 0.619 | 0.0 |  |
| WT6 | generator_bearing | 0.791 | 2.43 | -0.212 | 2.288 | 2.124 | 2.4 | 2021-09-29 |

**6 of 18** turbine-components have a 30D mean above their limit at some point: WT2 generator_bearing (2.6% of days, from 2021-01-07), WT3 gear_bearing (20.7% of days, from 2021-01-07), WT5 gear_bearing (31.6% of days, from 2021-02-14), WT5 generator_bearing (3.6% of days, from 2021-01-11), WT6 gearbox (11.0% of days, from 2021-01-07), WT6 generator_bearing (2.4% of days, from 2021-09-29).

Per quarter: `residual_quarterly.csv`.

## 2. Input drift (KS test)

Inputs: `wind_speed`, `power`, `ambient_temp`, `rotor_speed`, `ambient_mean_6h` on the rows the twin could score (producing, inputs present). Each replay quarter is compared with the same calendar quarter of 2016–2020, so seasons are compared with seasons. With this many rows every p-value is tiny, so a quarter counts as **drifted** only when its D is larger than the largest D of any training year against the other training years: a change beyond normal year-to-year variation.

![KS heatmap](ks_heatmap.png)

### Per input

| input | replay_quarters | drifted | median_D | max_D | baseline_median_D | median_shift |
|---|---|---|---|---|---|---|
| wind_speed | 48 | 14 | 0.05 | 0.19 | 0.069 | -0.097 |
| power | 48 | 13 | 0.048 | 0.163 | 0.058 | -5.97 |
| ambient_temp | 48 | 22 | 0.133 | 0.296 | 0.097 | 0.28 |
| rotor_speed | 48 | 12 | 0.048 | 0.163 | 0.059 | -0.003 |
| ambient_mean_6h | 48 | 22 | 0.138 | 0.301 | 0.112 | 0.306 |

### Per turbine

| turbine | tests | drifted |
|---|---|---|
| WT1 | 40 | 15 |
| WT2 | 40 | 14 |
| WT3 | 40 | 14 |
| WT4 | 40 | 12 |
| WT5 | 40 | 14 |
| WT6 | 40 | 14 |

### Largest drifted quarters

| turbine | input | period | D | baseline_max | median_shift |
|---|---|---|---|---|---|
| WT6 | ambient_mean_6h | 2021Q2 | 0.3011 | 0.1689 | -3.389 |
| WT5 | ambient_mean_6h | 2021Q2 | 0.296 | 0.1754 | -3.378 |
| WT5 | ambient_temp | 2021Q2 | 0.29589998722076416 | 0.17350000143051147 | -3.5209999084472656 |
| WT6 | ambient_temp | 2021Q2 | 0.28870001435279846 | 0.17640000581741333 | -3.4179999828338623 |
| WT4 | ambient_mean_6h | 2021Q2 | 0.2797 | 0.1726 | -3.34 |
| WT1 | ambient_temp | 2021Q2 | 0.27469998598098755 | 0.15070000290870667 | -3.3340001106262207 |
| WT1 | ambient_mean_6h | 2021Q2 | 0.2744 | 0.1586 | -3.186 |
| WT4 | ambient_temp | 2021Q2 | 0.2711000144481659 | 0.17350000143051147 | -3.305000066757202 |
| WT3 | ambient_mean_6h | 2021Q2 | 0.266 | 0.1681 | -3.072 |
| WT3 | ambient_temp | 2021Q2 | 0.2648000121116638 | 0.1662999987602234 | -3.240999937057495 |

Inputs drifted on all 6 turbines in the same quarter (a change in conditions, not in one turbine): 2021Q2: ambient_mean_6h, ambient_temp; 2021Q3: power, rotor_speed, wind_speed; 2022Q3: ambient_mean_6h, ambient_temp, power, rotor_speed, wind_speed; 2022Q4: ambient_mean_6h, ambient_temp.

## Interpretation

- Residual drift and input drift answer different questions. Input drift says the conditions differ from training (the model extrapolates); residual drift says the model no longer fits (the component or its cooling changed, or the inputs moved into a region the model fits badly).
- A residual offset on one turbine only, with inputs that are not drifted, points at that component (e.g. WT6 gearbox at the end of 2022, see the ML section of the README). An offset on all turbines at once, together with drifted inputs, points at conditions (e.g. a hot summer).

## Handling drift

- **Monitored live.** The twin already computes the 7- and 30-day trend of the residual per component (`trend_7d`, `trend_30d`) and flags *degrading* when the 30-day trend stays above this same limit for 14 days; *unusual conditions* is flagged when an input leaves the training range.
- **Retrain after confirmed maintenance** that changes a component's normal temperature (oil change, cooler repair, bearing replacement), on data from after the maintenance only (`python -m ml.train`).
- **Scheduled retraining**, e.g. yearly, on the full history up to that point, only for components whose drift is explained by conditions (input drift on all turbines) and not by the component itself. Retraining automatically on recent data would make a slowly degrading component the new normal and hide its trend.
- After each retraining the model version changes; the twin stores it with every result (`model_version`), so results before and after stay comparable.

## Limitations

- There are no confirmed failures or maintenance records, so a residual offset cannot be labelled as degradation or as model error with certainty.
- KS compares the marginal distribution of each input separately; a change in how inputs combine (e.g. power at a given wind speed) is only visible in the residual.
- Quarters with long gaps (June 2021: pitch, gear oil and ambient missing for two weeks) have fewer rows and are less reliable.
- The baseline has only four or five training years per quarter (training starts in May 2016, so Q1 has 2017–2020 and Q2 2016 is a partial quarter), so the training-year maximum is itself uncertain.