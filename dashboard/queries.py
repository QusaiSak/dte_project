from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from statistics import mean

from influxdb_client import InfluxDBClient

EPOCH = datetime(2015, 1, 1, tzinfo=timezone.utc)
STEP = timedelta(minutes=10)
GAP = timedelta(minutes=20)
HOUR_MS = 3600 * 1000
COMPONENTS = {"gearbox": "gear_oil_temp", "gear_bearing": "gear_bearing_temp", "generator_bearing": "gen_bearing_temp"}
SIGNALS = ["wind_speed", "power", "rotor_speed", "pitch_angle", "nacelle_direction", "gear_oil_temp",
           "gear_bearing_temp", "gen_bearing_temp", "ambient_temp"]
TURBINE_FIELDS = ["power", "expected_power", "state"]
QUIET_STATUSES = ["Informational", "Communication"]


def flux_time(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def with_gaps(points: list[list]) -> list[list]:
    result = []
    for point in points:
        if result and point[0] - result[-1][0] > GAP.total_seconds() * 1000:
            result.append([result[-1][0] + 1] + [None] * (len(point) - 1))
        result.append(point)
    return result


RUNNING = {"producing", "idle", "curtailed"}
DOWN = {"stopped", "fault"}


def turbine_summary(rows: list[dict]) -> dict:
    known = [r for r in rows if r.get("state") not in (None, "no data")]
    states = [r.get("state") for r in rows]
    stops = sum(1 for a, b in zip([None] + states, states) if b in DOWN and a not in DOWN)
    return {
        "energy_mwh": sum(r["power"] for r in rows if r.get("power") is not None) / 6 / 1000,
        "available_pct": 100 * sum(r["state"] in RUNNING for r in known) / len(known) if known else None,
        "stops": stops,
    }


def normal_band(predicted: list[list], power: list[list], model: dict | None) -> list[list]:
    if not model:
        return []
    times = [t for t, _ in power]
    band = []
    for t, p in predicted:
        factor = 1.0
        recent = [v for _, v in power[bisect_right(times, t - HOUR_MS):bisect_right(times, t)]]
        if model.get("load_factors") and recent:
            factor = model["load_factors"][bisect_right(model["load_bins"], mean(recent))]
        margin = model["threshold"] / factor
        band.append([t, p - margin, p + margin])
    return with_gaps(band)


class Influx:
    def __init__(self, url: str, token: str, org: str, bucket: str):
        self.bucket = bucket
        self._client = InfluxDBClient(url=url, token=token, org=org, timeout=10_000)
        self._query = self._client.query_api()
        self._since = None

    def records(self, flux: str) -> list[dict]:
        return [record.values for table in self._query.query(f'from(bucket: "{self.bucket}")\n' + flux)
                for record in table.records]

    def latest(self) -> dict:
        start = self._since or EPOCH
        found = {r["_measurement"]: r["_time"] for r in self.records(f"""
  |> range(start: {flux_time(start)})
  |> filter(fn: (r) => (r._measurement == "state" and r._field == "stale" and r.turbine == "1")
                    or ((r._measurement == "events" or r._measurement == "warnings") and r._field == "message"))
  |> last()
  |> group(columns: ["_measurement"])
  |> sort(columns: ["_time"], desc: true)
  |> limit(n: 1)""")}
        step = found.get("state")
        self._since = step - timedelta(days=2) if step else None
        return {"step": step, "events": found.get("events"), "warnings": found.get("warnings")}

    def turbines(self, step: datetime) -> list[dict]:
        states = self.records(f"""
  |> range(start: {flux_time(step - timedelta(hours=1))}, stop: {flux_time(step + timedelta(seconds=1))})
  |> filter(fn: (r) => r._measurement == "state")
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])
  |> tail(n: 1)""")
        winds = {r["turbine"]: r["_value"] for r in self.records(f"""
  |> range(start: {flux_time(step - 2 * STEP)}, stop: {flux_time(step + STEP)})
  |> filter(fn: (r) => r._measurement == "sensor" and r._field == "wind_speed")
  |> last()""")}
        hour = {}
        for r in self.records(f"""
  |> range(start: {flux_time(step - timedelta(minutes=50))}, stop: {flux_time(step + timedelta(seconds=1))})
  |> filter(fn: (r) => r._measurement == "ml" and (r._field == "actual" or r._field == "predicted"))
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")"""):
            if r.get("actual") is not None and r.get("predicted") is not None:
                hour.setdefault((r["turbine"], r["component"]), []).append(r)
        comparisons = {}
        for (turbine, component), rows in hour.items():
            now = [r for r in rows if r["_time"] == step]
            if now:
                comparisons.setdefault(turbine, {}).update({
                    f"{component}_actual": now[0]["actual"],
                    f"{component}_predicted": now[0]["predicted"],
                    f"{component}_gap": mean(r["actual"] - r["predicted"] for r in rows),
                })
        result = []
        for r in states:
            fields = {k: v for k, v in r.items() if not k.startswith("_") and k not in ("result", "table")}
            fields["turbine"] = int(r["turbine"])
            fields["time"] = ms(r["_time"])
            fields["wind_speed"] = winds.get(r["turbine"])
            fields.update(comparisons.get(r["turbine"], {}))
            result.append(fields)
        return sorted(result, key=lambda f: f["turbine"])

    def farm(self, step: datetime) -> dict:
        rows = self.records(f"""
  |> range(start: {flux_time(step - timedelta(hours=1))}, stop: {flux_time(step + timedelta(seconds=1))})
  |> filter(fn: (r) => r._measurement == "farm")
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])
  |> tail(n: 1)""")
        if not rows:
            return {}
        return {k: rows[0].get(k) for k in ("power", "wind_direction", "turbines_reporting")}

    def log(self, step: datetime, limit: int, quiet: bool) -> list[dict]:
        span = f"range(start: {flux_time(step - timedelta(days=30))}, stop: {flux_time(step + timedelta(hours=1))})"
        newest = f'|> group()\n  |> sort(columns: ["_time"], desc: true)\n  |> limit(n: {limit})'
        skip = "" if quiet else "".join(f' and r.status != "{s}"' for s in QUIET_STATUSES)
        entries = []
        for r in self.records(f"""
  |> {span}
  |> filter(fn: (r) => r._measurement == "events" and r._field == "message"{skip})
  {newest}"""):
            entries.append({"time": ms(r["_time"]), "turbine": int(r["turbine"]), "kind": "event",
                            "type": r["status"], "detail": f"{r['edge']}: {r['_value']}",
                            "level": {"Stop": "stop", "Warning": "warning"}.get(r["status"], "info")})
        for r in self.records(f"""
  |> {span}
  |> filter(fn: (r) => r._measurement == "warnings" and r._field == "message")
  {newest}"""):
            kind = (f"Suspect {r['signal']} ({r.get('edge')})" if r.get("kind") == "suspect"
                    else f"Out of range ({r['severity']})")
            entries.append({"time": ms(r["_time"]), "turbine": int(r["turbine"]), "kind": "warning", "type": kind,
                            "detail": r["_value"], "level": "info" if r.get("edge") == "end" else "warning"})
        for r in self.records(f"""
  |> {span}
  |> filter(fn: (r) => r._measurement == "transitions")
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  {newest}"""):
            reason = f": {r['reason']}" if r.get("reason") else ""
            entries.append({"time": ms(r["_time"]), "turbine": int(r["turbine"]), "kind": "state", "type": "State",
                            "detail": f"{r['from_state']} → {r['to_state']}{reason}",
                            "level": {"fault": "stop", "stopped": "warning"}.get(r["to_state"], "info")})
        return sorted(entries, key=lambda e: e["time"], reverse=True)[:limit]

    def energy(self, number: int, step: datetime) -> dict:
        now = step + STEP
        periods = {"today": now.replace(hour=0, minute=0, second=0, microsecond=0) if now.hour or now.minute
                   else now - timedelta(days=1), "week": now - timedelta(days=7)}
        result = {}
        for name, start in periods.items():
            rows = self.records(f"""
  |> range(start: {flux_time(start)}, stop: {flux_time(now)})
  |> filter(fn: (r) => r._measurement == "sensor" and r.turbine == "{number}" and r._field == "power")
  |> sum()""")
            result[name] = {"kwh": rows[0]["_value"] / 6 if rows else None, "since": ms(start)}
        return result

    def turbine(self, number: int, step: datetime, hours: int, models: dict | None = None) -> dict:
        sensors = " or ".join(f'r._field == "{s}"' for s in SIGNALS)
        state_fields = " or ".join(f'r._field == "{f}"' for f in TURBINE_FIELDS)
        series = {}
        for r in self.records(f"""
  |> range(start: {flux_time(step - timedelta(hours=hours))}, stop: {flux_time(step + STEP)})
  |> filter(fn: (r) => r.turbine == "{number}")
  |> filter(fn: (r) => (r._measurement == "sensor" and ({sensors}))
                    or (r._measurement == "ml" and (r._field == "predicted" or r._field == "scored" or r._field == "anomaly"))
                    or (r._measurement == "state" and ({state_fields})))
  |> sort(columns: ["_time"])"""):
            key = (r["_measurement"], r.get("component"), r["_field"])
            series.setdefault(key, []).append([ms(r["_time"]), r["_value"]])

        def get(*key):
            return series.get(key, [])

        winds = dict(get("sensor", None, "wind_speed"))
        result = {
            "curve": [[winds[t], p] for t, p in get("sensor", None, "power") if t in winds],
            "power": with_gaps(get("state", None, "power")),
            "expected_power": with_gaps(get("state", None, "expected_power")),
            "state": get("state", None, "state"),
        }
        result["signals"] = {s: with_gaps(get("sensor", None, s)) for s in SIGNALS}
        result["latest"] = {s: get("sensor", None, s)[-1] if get("sensor", None, s) else None for s in SIGNALS}
        power = get("sensor", None, "power")
        for component, signal in COMPONENTS.items():
            predicted = get("ml", component, "predicted")
            # A step below the normal temperature is predicted but not compared, so the chart greys it out.
            scored = dict(get("ml", component, "scored"))
            result[component] = {
                "actual": with_gaps(get("sensor", None, signal)),
                "predicted": with_gaps([[t, p, scored.get(t, True)] for t, p in predicted]),
                "band": normal_band(predicted, power, (models or {}).get(component)),
                "anomaly": [t for t, flag in get("ml", component, "anomaly") if flag],
            }
        result["energy"] = self.energy(number, step)
        return result

    def overview(self, step: datetime, hours: int) -> dict:
        span = f"range(start: {flux_time(step - timedelta(hours=hours) + STEP)}, stop: {flux_time(step + timedelta(seconds=1))})"
        per_turbine = {}
        for r in self.records(f"""
  |> {span}
  |> filter(fn: (r) => r._measurement == "state"
                    and (r._field == "state" or r._field == "power" or r._field == "expected_power"
                         or r._field == "gearbox_status" or r._field == "gearbox_health"
                         or r._field == "gear_bearing_status" or r._field == "gear_bearing_health"
                         or r._field == "generator_bearing_status" or r._field == "generator_bearing_health"))
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])"""):
            per_turbine.setdefault(int(r["turbine"]), []).append(r)
        winds = {}
        for r in self.records(f"""
  |> range(start: {flux_time(step - timedelta(hours=hours) + STEP)}, stop: {flux_time(step + STEP)})
  |> filter(fn: (r) => r._measurement == "sensor" and r._field == "wind_speed")"""):
            winds.setdefault(int(r["turbine"]), []).append(r["_value"])
        farm = {}
        for rows in per_turbine.values():
            for r in rows:
                t = ms(r["_time"])
                power, expected = farm.get(t, (0.0, 0.0))
                # Without a wind reading there is no expected power, so the turbine counts as making what is normal;
                # without a power reading it adds to neither line. Otherwise a gap would open a false shortfall.
                if (made := r.get("power")) is not None:
                    normal = r.get("expected_power")
                    farm[t] = (power + made, expected + (made if normal is None else normal))
        hourly = {}
        for t, (power, _) in farm.items():
            hourly[t - t % HOUR_MS] = hourly.get(t - t % HOUR_MS, 0.0) + power / 6 / 1000
        turbines = {}
        for n, rows in per_turbine.items():
            turbines[n] = turbine_summary(rows) | {"mean_wind": mean(winds[n]) if winds.get(n) else None}
        return {
            "farm": with_gaps([[t, p, e] for t, (p, e) in sorted(farm.items())]),
            "hourly": sorted([t, v] for t, v in hourly.items()),
            "states": {n: [[ms(r["_time"]), r.get("state")] for r in rows] for n, rows in per_turbine.items()},
            "health": {n: {c: [[ms(r["_time"]), r.get(f"{c}_status"), r.get(f"{c}_health")] for r in rows]
                           for c in COMPONENTS} for n, rows in per_turbine.items()},
            "turbines": turbines,
        }

    def close(self) -> None:
        self._client.close()
