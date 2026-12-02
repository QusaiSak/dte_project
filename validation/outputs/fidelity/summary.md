# Fidelity validation: twin vs operator status log

Period 2021-01-01 00:00 to 2021-03-31 23:50 UTC, 6 turbines, 77,760 ten-minute steps.

## State agreement

| scope | steps | agree_pct |
|---|---|---|
| all steps | 77,760 | 99.74 |
| excluding ±20 min of event boundaries | 76,885 | 100.0 |
| event-driven (fault/stopped/curtailed) | 7,263 | 98.88 |
| inferred by twin (no event / no data) | 70,497 | 99.83 |

### Per turbine

| turbine | steps | agree_pct |
|---|---|---|
| WT1 | 12,960 | 99.68 |
| WT2 | 12,960 | 99.71 |
| WT3 | 12,960 | 99.75 |
| WT4 | 12,960 | 99.79 |
| WT5 | 12,960 | 99.73 |
| WT6 | 12,960 | 99.79 |

### Per operator-derived state (recall: how often the twin shows it)

| operator-derived state (recall) | steps | agree_pct |
|---|---|---|
| fault | 1084.0 | 98.62 |
| stopped | 6179.0 | 98.93 |
| no data | 48.0 | 41.67 |
| no event | 70449.0 | 99.87 |

### Per twin state (precision: how often the log supports it)

| twin state (precision) | steps | agree_pct |
|---|---|---|
| fault | 1084.0 | 98.62 |
| stopped (event) | 6159.0 | 98.91 |
| stopped (inferred) | 43.0 | 48.84 |
| no data | 20.0 | 100.0 |
| idle | 6319.0 | 99.67 |
| producing | 64135.0 | 99.88 |

## Confusion matrix (row %)

![confusion matrix](confusion_matrix.png)

| expected | fault | stopped (event) | stopped (inferred) | curtailed | no data | idle | producing |
|---|---|---|---|---|---|---|---|
| fault | 98.62 | 0.28 | 0.46 | 0.0 | 0.0 | 0.0 | 0.65 |
| stopped | 0.06 | 98.59 | 0.34 | 0.0 | 0.0 | 0.34 | 0.66 |
| no data | 0.0 | 0.0 | 0.0 | 0.0 | 41.67 | 0.0 | 58.33 |
| no event | 0.02 | 0.09 | 0.02 | 0.0 | 0.0 | 8.94 | 90.93 |

## Alerts

Twin alerts matched to an operator Warning event (same turbine, ±30 min): 13 of 30 (43.3%).  
Operator Warning events with a twin alert: 22 of 185 (11.9%).

| kind | signal | alerts | matched | matched_pct |
|---|---|---|---|---|
| suspect | wind_speed | 20 | 3 | 15.0 |
| out of range | pitch_angle | 10 | 10 | 100.0 |

Most frequent operator Warning messages:

| message | events | matched | matched_pct |
|---|---|---|---|
| High yaw motor current | 57 | 0 | 0.0 |
| Timeout brake closed | 17 | 2 | 11.8 |
| Brake accumulator defect | 12 | 1 | 8.3 |
| Battery charge cycle axis 1 error | 11 | 3 | 27.3 |
| Battery charge cycle axis 2 error | 11 | 3 | 27.3 |
| Battery charge cycle axis 3 error | 11 | 3 | 27.3 |
| Breakdown obstacle light | 10 | 0 | 0.0 |
| Easy yaw | 10 | 0 | 0.0 |
| Drivetrain oscillations | 10 | 0 | 0.0 |
| Overload generator heating | 5 | 2 | 40.0 |

## Mismatches

| type | episodes | steps | longest_steps | hours | top_reason | top_operator_event | examples |
|---|---|---|---|---|---|---|---|
| operator: no event | twin: stopped (event) | 64 | 64 | 1 | 10.7 | Stop event: Manual stop - on site |  | WT1 2021-01-02 14:00 (1 steps); WT1 2021-01-27 19:50 (1 steps); WT1 2021-02-01 14:30 (1 steps) |
| operator: stopped | twin: producing | 41 | 41 | 1 | 6.8 |  | Battery test | WT1 2021-02-05 08:30 (1 steps); WT1 2021-03-15 06:00 (1 steps); WT2 2021-01-01 16:50 (1 steps) |
| operator: no data | twin: producing | 13 | 28 | 7 | 4.7 |  | Data communication unavailable | WT1 2021-01-03 22:30 (7 steps); WT3 2021-01-01 09:50 (3 steps); WT6 2021-01-01 09:50 (3 steps) |
| operator: stopped | twin: idle | 21 | 21 | 1 | 3.5 | wind # m/s, too low to produce | Hydraulic oil flushing operation | WT1 2021-01-02 14:10 (1 steps); WT1 2021-01-27 20:10 (1 steps); WT1 2021-02-01 14:40 (1 steps) |
| operator: no event | twin: stopped (inferred) | 17 | 17 | 1 | 2.8 | no power at # m/s; no event logged |  | WT1 2021-02-02 16:30 (1 steps); WT1 2021-01-10 18:50 (1 steps); WT1 2021-01-01 16:50 (1 steps) |
| operator: no event | twin: fault | 11 | 11 | 1 | 1.8 | Stop event: Tower oscillation Y level # |  | WT1 2021-03-11 05:50 (1 steps); WT1 2021-03-07 23:20 (1 steps); WT2 2021-02-02 16:00 (1 steps) |
| operator: fault | twin: producing | 7 | 7 | 1 | 1.2 |  | Frequency converter not ready | WT1 2021-03-08 17:10 (1 steps); WT2 2021-03-09 11:20 (1 steps); WT3 2021-02-02 16:30 (1 steps) |
| operator: fault | twin: stopped (inferred) | 5 | 5 | 1 | 0.8 | no power at # m/s; no event logged | Frequency converter not ready | WT1 2021-03-11 06:10 (1 steps); WT2 2021-02-02 16:20 (1 steps); WT3 2021-03-11 03:00 (1 steps) |
| operator: stopped | twin: fault | 4 | 4 | 1 | 0.7 | Stop event: Frequency converter not ready | Park master stop | WT1 2021-02-02 16:00 (1 steps); WT3 2021-02-02 16:00 (1 steps); WT5 2021-02-02 16:00 (1 steps) |
| operator: fault | twin: stopped (event) | 3 | 3 | 1 | 0.5 | Stop event (grid): Timeout ready for connection | Frequency converter not ready | WT1 2021-02-02 16:10 (1 steps); WT6 2021-01-18 14:40 (1 steps); WT6 2021-02-08 13:50 (1 steps) |

## Validation limitations

- **Circularity.** The twin sets fault, stopped and curtailed directly from the operator's Stop and Curtailment events, so agreement on those states is high by construction and does not show that the twin is accurate. The informative part is the inferred group: steps with no event, where the twin decides from power and wind (producing, idle, stopped without an event) or from stale data (no data).
- **Mapping is an assumption.** Communication events are mapped to 'no data' for comparison; this is not a twin rule. 'No event' counts as agreeing with both producing and idle, because the log cannot tell them apart.
- **Timing.** A state inferred from power and wind must hold 2 steps before the twin switches, and event times are not aligned to 10-minute steps, so differences near event boundaries are expected (agreement excluding ±20 min of boundaries: 100.00%).
- **Events without an end time** are left out of the comparison (option `--open-ended`), because the log does not say when they finished.
- **Informational events are not replayed** by default, so any condition logged only as Informational cannot be reproduced by the twin.
- **Alerts measure different things.** Twin alerts come from sensor readings (out of range, suspect sensor); operator Warnings come from the turbine controller. Many unmatched alerts in both directions are expected, and a match in time does not prove the same cause.
- **No ground truth.** The status log is itself a record kept by the operator's systems, and there are no maintenance records to confirm faults. Agreement with the log is consistency, not proof of correctness.
- **Warm start.** The twin primes its state from the 12 h before the start of the period; those records are not stored, so the first steps depend on that priming.