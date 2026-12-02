# Fidelity validation: twin vs operator status log

Period 2021-01-01 00:00 to 2022-12-31 23:50 UTC, 6 turbines, 630,720 ten-minute steps.

## State agreement

| scope | steps | agree_pct |
|---|---|---|
| all steps | 630,720 | 97.43 |
| excluding ±20 min of event boundaries | 622,363 | 97.74 |
| event-driven (fault/stopped/curtailed) | 32,825 | 97.61 |
| inferred by twin (no event / no data) | 597,895 | 97.42 |

### Per turbine

| turbine | steps | agree_pct |
|---|---|---|
| WT1 | 105,120 | 97.35 |
| WT2 | 105,120 | 97.39 |
| WT3 | 105,120 | 97.46 |
| WT4 | 105,120 | 97.48 |
| WT5 | 105,120 | 97.39 |
| WT6 | 105,120 | 97.51 |

### Per operator-derived state (recall: how often the twin shows it)

| operator-derived state (recall) | steps | agree_pct |
|---|---|---|
| fault | 6,674 | 97.72 |
| stopped | 24,385 | 97.4 |
| curtailed | 1,766 | 99.94 |
| no data | 14,637 | 1.21 |
| no event | 583,258 | 99.84 |

### Per twin state (precision: how often the log supports it)

| twin state (precision) | steps | agree_pct |
|---|---|---|
| fault | 6,672 | 97.75 |
| stopped (event) | 24,315 | 97.16 |
| stopped (inferred) | 334 | 38.32 |
| curtailed | 1,766 | 99.94 |
| no data | 178 | 99.44 |
| idle | 70,730 | 96.69 |
| producing | 526,725 | 97.57 |

## Confusion matrix (row %)

![confusion matrix](confusion_matrix.png)

| expected | fault | stopped (event) | stopped (inferred) | curtailed | no data | idle | producing |
|---|---|---|---|---|---|---|---|
| fault | 97.72 | 0.16 | 0.67 | 0.0 | 0.0 | 0.48 | 0.96 |
| stopped | 0.06 | 96.88 | 0.52 | 0.0 | 0.0 | 1.39 | 1.14 |
| curtailed | 0.0 | 0.06 | 0.0 | 99.94 | 0.0 | 0.0 | 0.0 |
| no data | 0.01 | 0.14 | 0.01 | 0.0 | 1.21 | 13.47 | 85.15 |
| no event | 0.02 | 0.11 | 0.03 | 0.0 | 0.0 | 11.72 | 88.11 |

## Alerts

Twin alerts matched to an operator Warning event (same turbine, ±30 min): 42 of 179 (23.5%).  
Operator Warning events with a twin alert: 83 of 1,714 (4.8%).

| kind | signal | alerts | matched | matched_pct |
|---|---|---|---|---|
| suspect | wind_speed | 160 | 30 | 18.8 |
| out of range | pitch_angle | 11 | 11 | 100.0 |
| suspect | rotor_speed | 5 | 1 | 20.0 |
| suspect | power | 3 | 0 | 0.0 |

Most frequent operator Warning messages:

| message | events | matched | matched_pct |
|---|---|---|---|
| High yaw motor current | 350 | 3 | 0.9 |
| 4-20 mA vane 2 | 270 | 18 | 6.7 |
| 4-20mA anemometer 2 | 270 | 18 | 6.7 |
| Breakdown obstacle light | 136 | 2 | 1.5 |
| Timeout brake closed | 120 | 4 | 3.3 |
| Brake accumulator defect | 83 | 2 | 2.4 |
| Easy yaw | 48 | 1 | 2.1 |
| Battery charge cycle axis 3 error | 47 | 3 | 6.4 |
| Battery charge cycle axis 2 error | 47 | 3 | 6.4 |
| Battery charge cycle axis 1 error | 47 | 3 | 6.4 |

## Mismatches

| type | episodes | steps | longest_steps | hours | top_reason | top_operator_event | examples |
|---|---|---|---|---|---|---|---|
| operator: no data | twin: producing | 269 | 12,464 | 579 | 2077.3 |  | Data communication unavailable | WT3 2021-06-25 17:20 (579 steps); WT5 2021-06-25 17:20 (579 steps); WT2 2021-06-25 17:20 (579 steps) |
| operator: no data | twin: idle | 197 | 1,972 | 65 | 328.7 | wind # m/s, too low to produce | Data communication unavailable | WT1 2021-06-23 09:10 (65 steps); WT2 2021-06-23 09:50 (56 steps); WT6 2021-06-30 14:10 (49 steps) |
| operator: no event | twin: stopped (event) | 658 | 658 | 1 | 109.7 | Stop event: Cable autounwind |  | WT6 2022-05-11 06:10 (1 steps); WT6 2022-06-07 06:40 (1 steps); WT4 2022-12-11 20:30 (1 steps) |
| operator: stopped | twin: idle | 339 | 339 | 1 | 56.5 | wind # m/s, too low to produce | Cable autounwind | WT6 2022-06-07 16:20 (1 steps); WT6 2022-05-05 14:20 (1 steps); WT6 2022-05-31 11:50 (1 steps) |
| operator: stopped | twin: producing | 278 | 278 | 1 | 46.3 |  | Battery test | WT6 2022-06-15 06:00 (1 steps); WT6 2022-05-11 06:30 (1 steps); WT6 2022-05-19 11:50 (1 steps) |
| operator: no event | twin: stopped (inferred) | 141 | 159 | 3 | 26.5 | no power at # m/s; no event logged |  | WT5 2022-11-02 14:00 (3 steps); WT5 2022-10-20 14:20 (3 steps); WT5 2022-05-23 11:40 (3 steps) |
| operator: no event | twin: fault | 135 | 135 | 1 | 22.5 | Stop event: Anemometer defect |  | WT6 2022-05-11 11:00 (1 steps); WT6 2022-05-11 14:00 (1 steps); WT6 2022-05-12 02:30 (1 steps) |
| operator: fault | twin: producing | 64 | 64 | 1 | 10.7 |  | Anemometer defect | WT6 2022-05-11 11:10 (1 steps); WT6 2022-05-11 14:30 (1 steps); WT4 2022-11-03 13:00 (1 steps) |
| operator: fault | twin: stopped (inferred) | 45 | 45 | 1 | 7.5 | no power at # m/s; no event logged | Tower oscillation X level 2 | WT6 2022-05-19 11:10 (1 steps); WT6 2022-02-18 14:50 (1 steps); WT6 2022-02-20 19:50 (1 steps) |
| operator: fault | twin: idle | 32 | 32 | 1 | 5.3 | wind # m/s, too low to produce | Anemometer defect | WT6 2022-07-11 13:40 (1 steps); WT6 2022-03-18 17:50 (1 steps); WT6 2022-03-28 13:40 (1 steps) |
| operator: no data | twin: stopped (event) | 21 | 21 | 1 | 3.5 | Stop event: Cable autounwind | Data communication unavailable | WT4 2021-06-17 03:20 (1 steps); WT4 2021-06-24 06:50 (1 steps); WT4 2021-06-23 08:00 (1 steps) |
| operator: stopped | twin: fault | 14 | 14 | 1 | 2.3 | Stop event: Frequency converter not ready | Park master stop | WT6 2022-03-19 06:00 (1 steps); WT5 2021-02-02 16:00 (1 steps); WT4 2021-08-12 12:40 (1 steps) |
| operator: fault | twin: stopped (event) | 11 | 11 | 1 | 1.8 | Stop event: Manual stop - on site | Frequency converter not ready | WT6 2022-04-12 17:50 (1 steps); WT6 2022-02-18 12:50 (1 steps); WT6 2022-11-02 18:20 (1 steps) |
| operator: no data | twin: stopped (inferred) | 2 | 2 | 1 | 0.3 | no power at # m/s; no event logged | Data communication unavailable | WT4 2021-06-17 03:40 (1 steps); WT1 2022-10-31 14:00 (1 steps) |
| operator: stopped | twin: curtailed | 1 | 1 | 1 | 0.2 | Curtailment event: Technical curtailment | Battery test | WT6 2022-10-04 12:00 (1 steps) |
| operator: no data | twin: fault | 1 | 1 | 1 | 0.2 | Stop event: Tower resonance | Data communication unavailable | WT1 2021-06-30 22:10 (1 steps) |
| operator: stopped | twin: no data | 1 | 1 | 1 | 0.2 | power missing for # min | Grid loss | WT1 2022-06-07 07:30 (1 steps) |
| operator: curtailed | twin: stopped (event) | 1 | 1 | 1 | 0.2 | Stop event: Battery test | Technical curtailment | WT6 2022-10-04 11:50 (1 steps) |

## Validation limitations

- **Circularity.** The twin sets fault, stopped and curtailed directly from the operator's Stop and Curtailment events, so agreement on those states is high by construction and does not show that the twin is accurate. The informative part is the inferred group: steps with no event, where the twin decides from power and wind (producing, idle, stopped without an event) or from stale data (no data).
- **Mapping is an assumption.** Communication events are mapped to 'no data' for comparison; this is not a twin rule. 'No event' counts as agreeing with both producing and idle, because the log cannot tell them apart.
- **Timing.** A state inferred from power and wind must hold 2 steps before the twin switches, and event times are not aligned to 10-minute steps, so differences near event boundaries are expected (agreement excluding ±20 min of boundaries: 97.74%).
- **Events without an end time** are left out of the comparison (option `--open-ended`), because the log does not say when they finished.
- **Informational events are not replayed** by default, so any condition logged only as Informational cannot be reproduced by the twin.
- **Alerts measure different things.** Twin alerts come from sensor readings (out of range, suspect sensor); operator Warnings come from the turbine controller. Many unmatched alerts in both directions are expected, and a match in time does not prove the same cause.
- **No ground truth.** The status log is itself a record kept by the operator's systems, and there are no maintenance records to confirm faults. Agreement with the log is consistency, not proof of correctness.
- **Warm start.** The twin primes its state from the 12 h before the start of the period; those records are not stored, so the first steps depend on that priming.