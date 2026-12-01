"""Relations between the turbines: fixed distances and bearings from the layout, and which turbine stands in the
wake of which, from the nacelle directions.

A nacelle faces into the wind, so the wind comes from the nacelle direction and blows towards that direction + 180°.
The nacelle directions of the turbines agree within ±5° (checked on 2016-2020), so no correction is applied.
"""
import math
from dataclasses import dataclass

WAKE_DIAMETERS = 10  # a wake is felt up to about 10 rotor diameters downwind
WAKE_SECTOR = 30.0  # degrees either side of the downwind direction
EARTH_RADIUS_M = 6_371_000


@dataclass(frozen=True)
class Pair:
    distance_m: float
    bearing: float  # compass direction from the first turbine to the second, degrees


def pair(a: dict, b: dict) -> Pair:
    """Distance and initial compass bearing from turbine a to turbine b (each with latitude and longitude)."""
    lat1, lat2 = math.radians(a["latitude"]), math.radians(b["latitude"])
    dlon = math.radians(b["longitude"] - a["longitude"])
    x = math.sin(dlon) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return Pair(2 * EARTH_RADIUS_M * math.asin(math.sqrt(h)), math.degrees(math.atan2(x, y)) % 360)


def angle_between(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


def circular_mean(degrees: list[float]) -> float | None:
    if not degrees:
        return None
    s = sum(math.sin(math.radians(d)) for d in degrees)
    c = sum(math.cos(math.radians(d)) for d in degrees)
    return math.degrees(math.atan2(s, c)) % 360


class Layout:
    """The fixed geometry of the farm."""

    def __init__(self, turbines: list[dict]):
        self.turbines = {t["turbine"]: t for t in turbines}
        self.pairs = {(a, b): pair(self.turbines[a], self.turbines[b])
                      for a in self.turbines for b in self.turbines if a != b}

    def neighbours(self, turbine: int) -> list[tuple[int, float]]:
        """The other turbines with their distance in metres, nearest first."""
        return sorted(((b, p.distance_m) for (a, b), p in self.pairs.items() if a == turbine), key=lambda x: x[1])

    def waked_by(self, wind_from: float) -> dict[int, list[int]]:
        """Per turbine, the turbines upwind of it whose wake reaches it, nearest first, for wind from `wind_from`."""
        downwind = (wind_from + 180) % 360
        result = {}
        for b in self.turbines:
            upwind = [(a, p.distance_m) for (a, c), p in self.pairs.items() if c == b
                      and p.distance_m <= WAKE_DIAMETERS * self.turbines[a]["rotor_diameter_m"]
                      and angle_between(p.bearing, downwind) <= WAKE_SECTOR]
            result[b] = [a for a, _ in sorted(upwind, key=lambda x: x[1])]
        return result
