from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from statistics import mean

from influxdb_client import InfluxDBClient

EPOCH = datetime(2015, 1, 1, tzinfo=timezone.utc)
STEP = timedelta(minutes=10)
GAP = timedelta(minutes=20)
HOUR_MS = 3600 * 1000
COMPONENTS = {"gearbox": "gear_oil_temp", "generator_bearing": "gen_bearing_temp"}
SIGNALS = ["wind_speed", "power", "rotor_speed", "pitch_angle", "nacelle_direction", "gear_oil_temp",
           "gen_bearing_temp", "ambient_temp"]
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
                    or (r._measurement == "ml" and (r._field == "predicted" or r._field == "anomaly"))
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
            result[component] = {
                "actual": with_gaps(get("sensor", None, signal)),
                "predicted": with_gaps(predicted),
                "band": normal_band(predicted, power, (models or {}).get(component)),
                "anomaly": [t for t, flag in get("ml", component, "anomaly") if flag],
            }
        result["energy"] = self.energy(number, step)
        return result

    def close(self) -> None:
        self._client.close()
