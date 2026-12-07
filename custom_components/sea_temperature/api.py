"""Clients for the data sources used by Sea Temperature.

Kept free of Home Assistant imports so it can be tested on its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone, tzinfo
from math import asin, cos, radians, sin, sqrt

import aiohttp

OPEN_METEO_MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
CCO_TIDES_URL = "https://coastalmonitoring.org/observations/tidepredictions/latest.geojson"
CCO_WAVES_URL = "https://coastalmonitoring.org/observations/waves/latest.geojson"
NDBC_LATEST_URL = "https://www.ndbc.noaa.gov/data/latest_obs/latest_obs.txt"

_CURRENT_FIELDS = "sea_surface_temperature,wave_height,wave_period,wave_direction"
_TIMEOUT = aiohttp.ClientTimeout(total=20)
FORECAST_DAYS = 7


class SeaTemperatureError(Exception):
    """Base error."""


class CannotConnect(SeaTemperatureError):
    """The service could not be reached."""


class NoSeaData(SeaTemperatureError):
    """The service has no sea data for this point (e.g. it is inland)."""


class InvalidAuth(SeaTemperatureError):
    """The buoy service rejected the API key or domain."""


@dataclass
class SeaReading:
    """A single reading for a location."""

    source: str
    observed_at: datetime
    temperature: float
    wave_height: float | None
    wave_period: float | None
    wave_direction: float | None
    # Model grid point actually used (None if only a buoy was available).
    grid_latitude: float | None = None
    grid_longitude: float | None = None
    distance_km: float | None = None
    # Set when a measured buoy reading was used.
    station: str | None = None
    station_distance_km: float | None = None
    model_temperature: float | None = None
    # Change in sea temperature over the last 24 hours, and where it came from
    # ("buoy" when worked out from the buoy's own readings, else "model").
    temperature_change_24h: float | None = None
    temperature_change_source: str | None = None
    tide: Tide | None = None
    # Hourly modelled sea temperature from now on. When a buoy is used the values
    # are shifted by forecast_offset (buoy minus model) so they follow on from it.
    forecast: list[ForecastPoint] = field(default_factory=list)
    forecast_offset: float | None = None


@dataclass
class ForecastPoint:
    """Forecast sea temperature for one hour."""

    time: datetime
    temperature: float


@dataclass
class Tide:
    """Where the tide is heading and the next high and low water."""

    state: str  # "rising" or "falling"
    next_high: datetime | None
    next_low: datetime | None
    next_high_height: float | None
    next_low_height: float | None
    source: str


@dataclass
class Buoy:
    """A buoy's latest observation."""

    name: str
    latitude: float
    longitude: float
    observed_at: datetime
    temperature: float
    wave_height: float | None
    wave_period: float | None
    wave_direction: float | None


@dataclass
class Place:
    """A search result."""

    name: str
    latitude: float
    longitude: float
    kind: str


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres."""
    p1, p2 = radians(lat1), radians(lat2)
    dlat, dlon = p2 - p1, radians(lon2 - lon1)
    a = sin(dlat / 2) ** 2 + cos(p1) * cos(p2) * sin(dlon / 2) ** 2
    return 6371.0 * 2 * asin(sqrt(a))


async def async_get_open_meteo(
    session: aiohttp.ClientSession, latitude: float, longitude: float, user_agent: str
) -> SeaReading:
    """Fetch the current modelled sea conditions from Open-Meteo."""
    params = {
        "latitude": f"{latitude:.4f}",
        "longitude": f"{longitude:.4f}",
        "current": _CURRENT_FIELDS,
        "hourly": "sea_surface_temperature,sea_level_height_msl",
        "past_hours": "25",
        "forecast_hours": str(FORECAST_DAYS * 24),
        "timezone": "GMT",
        "cell_selection": "sea",
    }
    try:
        async with session.get(
            OPEN_METEO_MARINE_URL,
            params=params,
            headers={"User-Agent": user_agent},
            timeout=_TIMEOUT,
        ) as resp:
            resp.raise_for_status()
            data = await resp.json()
    except (aiohttp.ClientError, TimeoutError) as err:
        raise CannotConnect(str(err)) from err

    current = data.get("current") or {}
    temperature = current.get("sea_surface_temperature")
    if temperature is None:
        raise NoSeaData("Open-Meteo has no sea temperature for this point")

    grid_lat = float(data["latitude"])
    grid_lon = float(data["longitude"])
    observed = datetime.fromisoformat(current["time"]).replace(tzinfo=timezone.utc)

    hourly = data.get("hourly") or {}
    times = hourly.get("time") or []
    change = _change_24h(times, hourly.get("sea_surface_temperature") or [], observed, float(temperature))
    now = datetime.now(timezone.utc)
    tide = _tide_from_series(times, hourly.get("sea_level_height_msl") or [], now)
    forecast = _forecast_from_series(times, hourly.get("sea_surface_temperature") or [], now)

    return SeaReading(
        source="Open-Meteo Marine (model)",
        observed_at=observed,
        temperature=float(temperature),
        temperature_change_24h=change,
        temperature_change_source="model" if change is not None else None,
        tide=tide,
        forecast=forecast,
        wave_height=current.get("wave_height"),
        wave_period=current.get("wave_period"),
        wave_direction=current.get("wave_direction"),
        grid_latitude=grid_lat,
        grid_longitude=grid_lon,
        distance_km=round(distance_km(latitude, longitude, grid_lat, grid_lon), 1),
    )


def _change_24h(
    times: list[str], values: list[float | None], now: datetime, current: float
) -> float | None:
    """Current temperature minus the value 24 hours earlier, if the model has it."""
    target = (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:00")
    try:
        earlier = values[times.index(target)]
    except (ValueError, IndexError):
        return None
    return None if earlier is None else round(current - earlier, 2)


def _forecast_from_series(
    times: list[str], values: list[float | None], now: datetime
) -> list[ForecastPoint]:
    """Hourly forecast from the current hour onwards, skipping gaps."""
    start = now.replace(minute=0, second=0, microsecond=0)
    points: list[ForecastPoint] = []
    for stamp, value in zip(times, values, strict=False):
        if value is None:
            continue
        when = datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc)
        if when >= start:
            points.append(ForecastPoint(when, float(value)))
    return points


@dataclass
class DailyForecast:
    """Forecast sea temperature summary for one local calendar day."""

    date: date
    low: float
    high: float
    mean: float


def daily_forecast(points: list[ForecastPoint], tz: tzinfo) -> list[DailyForecast]:
    """Group the hourly forecast into local days.

    Days with only a few hours (the rest of today late in the evening, or the
    last day of the model run) are still returned; callers can check the date.
    """
    days: dict[date, list[float]] = {}
    for point in points:
        days.setdefault(point.time.astimezone(tz).date(), []).append(point.temperature)
    return [
        DailyForecast(
            date=day,
            low=round(min(values), 2),
            high=round(max(values), 2),
            mean=round(sum(values) / len(values), 2),
        )
        for day, values in sorted(days.items())
    ]


def buoy_change_24h(
    history: list[tuple[datetime, float]],
    observed_at: datetime,
    temperature: float,
    tolerance: timedelta = timedelta(hours=1),
) -> float | None:
    """Change since the buoy's own reading closest to 24 hours before observed_at.

    Returns None when no earlier reading falls within the tolerance, so the
    caller can fall back to the model.
    """
    target = observed_at - timedelta(hours=24)
    best: tuple[timedelta, float] | None = None
    for when, value in history:
        gap = abs(when - target)
        if gap <= tolerance and (best is None or gap < best[0]):
            best = (gap, value)
    return None if best is None else round(temperature - best[1], 2)


def _tide_from_series(
    times: list[str], levels: list[float | None], now: datetime
) -> Tide | None:
    """Find the next high and low water in the modelled hourly sea level.

    The model's tide times can be around an hour out, so this is approximate.
    """
    extremes: list[tuple[datetime, str, float]] = []
    for i in range(1, len(levels) - 1):
        a, b, c = levels[i - 1], levels[i], levels[i + 1]
        if a is None or b is None or c is None:
            continue
        is_high = b > a and b >= c
        is_low = b < a and b <= c
        if not (is_high or is_low):
            continue
        denominator = a - 2 * b + c
        offset = 0.5 * (a - c) / denominator if denominator else 0.0
        when = datetime.fromisoformat(times[i]).replace(tzinfo=timezone.utc) + timedelta(
            hours=offset
        )
        extremes.append((when, "high" if is_high else "low", b))

    upcoming = [e for e in extremes if e[0] > now]
    if not upcoming:
        return None
    high = next((e for e in upcoming if e[1] == "high"), None)
    low = next((e for e in upcoming if e[1] == "low"), None)
    return Tide(
        state="rising" if upcoming[0][1] == "high" else "falling",
        next_high=high[0] if high else None,
        next_low=low[0] if low else None,
        next_high_height=round(high[2], 2) if high else None,
        next_low_height=round(low[2], 2) if low else None,
        source="Open-Meteo model (approximate: times can be up to about an hour out)",
    )


async def async_search_places(
    session: aiohttp.ClientSession, query: str, user_agent: str
) -> list[Place]:
    """Search OpenStreetMap for places, preferring beaches."""
    params = {"q": query, "format": "jsonv2", "limit": "15"}
    try:
        async with session.get(
            NOMINATIM_URL,
            params=params,
            headers={"User-Agent": user_agent},
            timeout=_TIMEOUT,
        ) as resp:
            resp.raise_for_status()
            rows = await resp.json()
    except (aiohttp.ClientError, TimeoutError) as err:
        raise CannotConnect(str(err)) from err

    places = [
        Place(
            name=row["display_name"],
            latitude=float(row["lat"]),
            longitude=float(row["lon"]),
            kind=row.get("type", ""),
        )
        for row in rows
    ]
    # Beaches first, keeping Nominatim's relevance order within each group.
    places.sort(key=lambda p: p.kind != "beach")
    return places


def _float(value: str | float | None) -> float | None:
    """Parse the buoy API's string numbers, treating blanks as missing."""
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


async def async_get_cco_buoys(
    session: aiohttp.ClientSession, api_key: str, domain: str, user_agent: str
) -> list[Buoy]:
    """Fetch the latest observation from every Regional Coastal Monitoring wave buoy.

    Only buoys that currently report a sea temperature are returned.
    """
    headers = {
        "X-API-Key": api_key,
        "Referer": f"https://{domain}/",
        "User-Agent": user_agent,
        "Accept": "application/json",
    }
    try:
        async with session.get(CCO_WAVES_URL, headers=headers, timeout=_TIMEOUT) as resp:
            if resp.status in (401, 403):
                raise InvalidAuth(f"HTTP {resp.status}")
            resp.raise_for_status()
            data = await resp.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError) as err:
        raise CannotConnect(str(err)) from err

    buoys: list[Buoy] = []
    for feature in data.get("features", []):
        props = feature.get("properties") or {}
        temperature = _float(props.get("sst"))
        lat = _float(props.get("gps_latitude"))
        lon = _float(props.get("gps_longitude"))
        stamp = props.get("date")
        if temperature is None or lat is None or lon is None or not stamp:
            continue
        try:
            observed = datetime.strptime(stamp, "%Y%m%d#%H%M%S").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            continue
        buoys.append(
            Buoy(
                name=props.get("sensor") or "Unknown buoy",
                latitude=lat,
                longitude=lon,
                observed_at=observed,
                temperature=temperature,
                wave_height=_float(props.get("hs")),
                wave_period=_float(props.get("tp")),
                wave_direction=_float(props.get("pdir")),
            )
        )
    return buoys


# The NDBC feed covers every station and only changes about hourly, so share one
# download between all configured locations for a few minutes.
_NDBC_CACHE_TTL = timedelta(minutes=10)
_ndbc_cache: tuple[datetime, list[Buoy]] | None = None


def parse_ndbc(text: str) -> list[Buoy]:
    """Parse NDBC's latest_obs.txt, keeping stations that report a water temperature.

    Columns: STN LAT LON YYYY MM DD hh mm WDIR WSPD GST WVHT DPD APD MWD PRES PTDY
    ATMP WTMP DEWP VIS TIDE. Missing values are "MM". Times are UTC.
    """
    buoys: list[Buoy] = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        cols = line.split()
        if len(cols) < 19:
            continue
        temperature = _float(None if cols[18] == "MM" else cols[18])
        lat = _float(cols[1])
        lon = _float(cols[2])
        if temperature is None or lat is None or lon is None:
            continue
        try:
            observed = datetime(
                int(cols[3]), int(cols[4]), int(cols[5]), int(cols[6]), int(cols[7]),
                tzinfo=timezone.utc,
            )
        except ValueError:
            continue

        def value(i: int) -> float | None:
            return None if cols[i] == "MM" else _float(cols[i])

        buoys.append(
            Buoy(
                name=f"NDBC {cols[0]}",
                latitude=lat,
                longitude=lon,
                observed_at=observed,
                temperature=temperature,
                wave_height=value(11),
                wave_period=value(12),
                wave_direction=value(14),
            )
        )
    return buoys


async def async_get_ndbc_buoys(
    session: aiohttp.ClientSession, user_agent: str
) -> list[Buoy]:
    """Fetch the latest NOAA NDBC observations (no API key needed)."""
    global _ndbc_cache
    now = datetime.now(timezone.utc)
    if _ndbc_cache is not None and now - _ndbc_cache[0] < _NDBC_CACHE_TTL:
        return _ndbc_cache[1]
    try:
        async with session.get(
            NDBC_LATEST_URL, headers={"User-Agent": user_agent}, timeout=_TIMEOUT
        ) as resp:
            resp.raise_for_status()
            text = await resp.text()
    except (aiohttp.ClientError, TimeoutError) as err:
        raise CannotConnect(str(err)) from err
    buoys = parse_ndbc(text)
    _ndbc_cache = (now, buoys)
    return buoys


def nearest_buoy(
    buoys: list[Buoy],
    latitude: float,
    longitude: float,
    max_km: float,
    max_age: timedelta,
    now: datetime,
) -> tuple[Buoy, float] | None:
    """Closest recent buoy within max_km, with its distance, or None."""
    candidates = [
        (b, distance_km(latitude, longitude, b.latitude, b.longitude))
        for b in buoys
        if now - b.observed_at <= max_age
    ]
    candidates = [(b, d) for b, d in candidates if d <= max_km]
    if not candidates:
        return None
    buoy, dist = min(candidates, key=lambda c: c[1])
    return buoy, round(dist, 1)


def combine(
    model: SeaReading | None,
    nearest: tuple[Buoy, float] | None,
    tide: Tide | None = None,
) -> SeaReading | None:
    """Prefer the measured buoy temperature, filling the gaps from the model.

    An official tide prediction, when given, replaces the modelled tide.
    """
    if tide is not None and model is not None:
        model = replace(model, tide=tide)
    if nearest is None:
        return model
    buoy, dist = nearest

    def pick(measured: float | None, modelled: float | None) -> float | None:
        return measured if measured is not None else modelled

    # Shift the model forecast so it starts from the measured temperature.
    offset: float | None = None
    forecast: list[ForecastPoint] = []
    if model is not None and model.forecast:
        offset = round(buoy.temperature - model.temperature, 2)
        forecast = [
            ForecastPoint(p.time, round(p.temperature + offset, 2)) for p in model.forecast
        ]

    return SeaReading(
        source=f"Buoy: {buoy.name} (measured)",
        observed_at=buoy.observed_at,
        temperature=buoy.temperature,
        wave_height=pick(buoy.wave_height, model.wave_height if model else None),
        wave_period=pick(buoy.wave_period, model.wave_period if model else None),
        wave_direction=pick(buoy.wave_direction, model.wave_direction if model else None),
        grid_latitude=model.grid_latitude if model else None,
        grid_longitude=model.grid_longitude if model else None,
        distance_km=model.distance_km if model else None,
        station=buoy.name,
        station_distance_km=dist,
        model_temperature=model.temperature if model else None,
        temperature_change_24h=model.temperature_change_24h if model else None,
        temperature_change_source=model.temperature_change_source if model else None,
        tide=model.tide if model else tide,
        forecast=forecast,
        forecast_offset=offset,
    )


@dataclass
class TideStation:
    """A tide prediction station with the next high and low water."""

    name: str
    latitude: float
    longitude: float
    next_high: datetime
    next_low: datetime
    next_high_height: float | None
    next_low_height: float | None


def _cco_time(stamp: str | None) -> datetime | None:
    if not stamp:
        return None
    try:
        return datetime.strptime(stamp, "%Y%m%d#%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


async def async_get_cco_tides(
    session: aiohttp.ClientSession, api_key: str, domain: str, user_agent: str
) -> list[TideStation]:
    """Fetch official tide predictions. Many stations return nothing; those are skipped."""
    headers = {
        "X-API-Key": api_key,
        "Referer": f"https://{domain}/",
        "User-Agent": user_agent,
        "Accept": "application/json",
    }
    try:
        async with session.get(CCO_TIDES_URL, headers=headers, timeout=_TIMEOUT) as resp:
            if resp.status in (401, 403):
                raise InvalidAuth(f"HTTP {resp.status}")
            resp.raise_for_status()
            data = await resp.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError) as err:
        raise CannotConnect(str(err)) from err

    stations: list[TideStation] = []
    for feature in data.get("features", []):
        props = feature.get("properties") or {}
        coords = (feature.get("geometry") or {}).get("coordinates") or []
        high = _cco_time(props.get("hw_timestamp"))
        low = _cco_time(props.get("lw_timestamp"))
        if high is None or low is None or len(coords) < 2:
            continue
        stations.append(
            TideStation(
                name=props.get("sensor") or "Unknown station",
                latitude=float(coords[1]),
                longitude=float(coords[0]),
                next_high=high,
                next_low=low,
                next_high_height=_float(props.get("hw")),
                next_low_height=_float(props.get("lw")),
            )
        )
    return stations


def nearest_tide_station(
    stations: list[TideStation],
    latitude: float,
    longitude: float,
    max_km: float,
    now: datetime,
) -> Tide | None:
    """Official prediction from the closest station whose next high and low are still ahead."""
    candidates = [
        (s, distance_km(latitude, longitude, s.latitude, s.longitude))
        for s in stations
        if s.next_high > now and s.next_low > now
    ]
    candidates = [(s, d) for s, d in candidates if d <= max_km]
    if not candidates:
        return None
    station, dist = min(candidates, key=lambda c: c[1])
    return Tide(
        state="rising" if station.next_high < station.next_low else "falling",
        next_high=station.next_high,
        next_low=station.next_low,
        next_high_height=station.next_high_height,
        next_low_height=station.next_low_height,
        source=f"Official predictions: {station.name} ({dist:.1f} km)",
    )
