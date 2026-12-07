"""The Sea Temperature integration."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, Platform
from homeassistant.core import HomeAssistant
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    CannotConnect,
    InvalidAuth,
    NoSeaData,
    SeaReading,
    async_get_cco_buoys,
    async_get_cco_tides,
    async_get_ndbc_buoys,
    async_get_open_meteo,
    buoy_change_24h,
    combine,
    nearest_buoy,
    nearest_tide_station,
)
from .const import (
    BUOY_MAX_AGE,
    CONF_BUOY_MAX_KM,
    CONF_CCO_DOMAIN,
    CONF_CCO_KEY,
    CONF_USE_NDBC,
    DEFAULT_BUOY_MAX_KM,
    DOMAIN,
    TIDE_STATION_MAX_KM,
    UPDATE_INTERVAL,
    USER_AGENT,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# Keep a little over a day of buoy readings to work out the 24-hour change.
BUOY_HISTORY_KEEP = timedelta(hours=26)
STORAGE_VERSION = 1

CARD_URL = f"/{DOMAIN}/sea-temperature-card.js"
CARD_FILE = Path(__file__).parent / "frontend" / "sea-temperature-card.js"

type SeaTemperatureConfigEntry = ConfigEntry[SeaTemperatureCoordinator]


class SeaTemperatureCoordinator(DataUpdateCoordinator[SeaReading]):
    """Fetches readings for one location."""

    config_entry: SeaTemperatureConfigEntry

    def __init__(self, hass: HomeAssistant, entry: SeaTemperatureConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=UPDATE_INTERVAL,
        )
        self._latitude = entry.data[CONF_LATITUDE]
        self._longitude = entry.data[CONF_LONGITUDE]
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.buoy_history"
        )
        # Buoy name -> [(observed_at, temperature)], oldest first.
        self._buoy_history: dict[str, list[tuple[datetime, float]]] | None = None

    async def _async_load_history(self) -> None:
        stored = await self._store.async_load() or {}
        history: dict[str, list[tuple[datetime, float]]] = {}
        for station, rows in (stored.get("buoys") or {}).items():
            try:
                history[station] = [(datetime.fromisoformat(t), float(v)) for t, v in rows]
            except (TypeError, ValueError):
                continue
        self._buoy_history = history

    def _record_buoy(
        self, station: str, observed_at: datetime, temperature: float
    ) -> list[tuple[datetime, float]]:
        """Add a buoy reading, drop old ones, save, and return that buoy's history."""
        assert self._buoy_history is not None
        cutoff = observed_at - BUOY_HISTORY_KEEP
        rows = [r for r in self._buoy_history.get(station, []) if r[0] >= cutoff]
        if all(r[0] != observed_at for r in rows):
            rows.append((observed_at, temperature))
            rows.sort(key=lambda r: r[0])
        # Only the current buoy matters; forget any we have moved away from.
        self._buoy_history = {station: rows}
        self._store.async_delay_save(self._history_to_store, 60)
        return rows

    def _history_to_store(self) -> dict[str, Any]:
        return {
            "buoys": {
                station: [(when.isoformat(), value) for when, value in rows]
                for station, rows in (self._buoy_history or {}).items()
            }
        }

    async def _async_update_data(self) -> SeaReading:
        session = async_get_clientsession(self.hass)

        model: SeaReading | None = None
        model_error: Exception | None = None
        try:
            model = await async_get_open_meteo(
                session, self._latitude, self._longitude, USER_AGENT
            )
        except (CannotConnect, NoSeaData) as err:
            model_error = err

        nearest = None
        official_tide = None
        options = self.config_entry.options
        if key := options.get(CONF_CCO_KEY):
            try:
                buoys = await async_get_cco_buoys(
                    session, key, options.get(CONF_CCO_DOMAIN, ""), USER_AGENT
                )
                nearest = nearest_buoy(
                    buoys,
                    self._latitude,
                    self._longitude,
                    options.get(CONF_BUOY_MAX_KM, DEFAULT_BUOY_MAX_KM),
                    BUOY_MAX_AGE,
                    datetime.now(timezone.utc),
                )
                official_tide = nearest_tide_station(
                    await async_get_cco_tides(
                        session, key, options.get(CONF_CCO_DOMAIN, ""), USER_AGENT
                    ),
                    self._latitude,
                    self._longitude,
                    TIDE_STATION_MAX_KM,
                    datetime.now(timezone.utc),
                )
            except InvalidAuth:
                _LOGGER.warning(
                    "The buoy API key or domain was rejected; using the model only. "
                    "Check them in the integration options"
                )
            except CannotConnect as err:
                _LOGGER.debug("Buoy data unavailable, using the model: %s", err)

        if nearest is None and options.get(CONF_USE_NDBC, True):
            try:
                nearest = nearest_buoy(
                    await async_get_ndbc_buoys(session, USER_AGENT),
                    self._latitude,
                    self._longitude,
                    options.get(CONF_BUOY_MAX_KM, DEFAULT_BUOY_MAX_KM),
                    BUOY_MAX_AGE,
                    datetime.now(timezone.utc),
                )
            except CannotConnect as err:
                _LOGGER.debug("NDBC data unavailable, using the model: %s", err)

        reading = combine(model, nearest, official_tide)
        if reading is None:
            raise UpdateFailed(str(model_error))
        if reading.station is not None:
            if self._buoy_history is None:
                await self._async_load_history()
            history = self._record_buoy(
                reading.station, reading.observed_at, reading.temperature
            )
            change = buoy_change_24h(history, reading.observed_at, reading.temperature)
            if change is not None:
                reading = replace(
                    reading, temperature_change_24h=change, temperature_change_source="buoy"
                )
        return reading


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the dashboard card and load it in every dashboard."""
    version = (await async_get_integration(hass, DOMAIN)).version
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(CARD_FILE), cache_headers=False)]
    )
    add_extra_js_url(hass, f"{CARD_URL}?v={version}")
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SeaTemperatureConfigEntry) -> bool:
    """Set up a location from a config entry."""
    coordinator = SeaTemperatureCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: SeaTemperatureConfigEntry) -> None:
    """Reload so new buoy options take effect."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_remove_entry(hass: HomeAssistant, entry: SeaTemperatureConfigEntry) -> None:
    """Delete the saved buoy history when a location is removed."""
    await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.buoy_history").async_remove()


async def async_unload_entry(hass: HomeAssistant, entry: SeaTemperatureConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
