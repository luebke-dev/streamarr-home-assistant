"""One account snapshot shared by all players and the optional game sensor."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    AuthenticationError,
    CertificateError,
    StreamarrClient,
    StreamarrError,
    guid,
    records,
)
from .const import CONF_FINGERPRINT, DOMAIN, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)
type StreamarrEntry = ConfigEntry[StreamarrCoordinator]
type Report = dict[str, Any]


@dataclass(frozen=True)
class Snapshot:
    devices: dict[str, Report]
    players: dict[str, Report]
    games: list[Report] | None
    sampled_at: datetime = field(default_factory=dt_util.utcnow, compare=False)


class StreamarrCoordinator(DataUpdateCoordinator[Snapshot]):
    """Share polling across entities, including accounts with no devices yet."""

    def __init__(self, hass: HomeAssistant, entry: StreamarrEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=UPDATE_INTERVAL,
            always_update=False,
        )
        self.entry_id = entry.entry_id
        self.client = StreamarrClient(
            async_get_clientsession(hass),
            entry.data[CONF_URL],
            entry.data[CONF_API_KEY],
            entry.data.get(CONF_FINGERPRINT, ""),
        )

    async def _async_setup(self) -> None:
        try:
            await self.client.initialize()
        except AuthenticationError:
            raise ConfigEntryAuthFailed from None
        except CertificateError:
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="certificate"
            ) from None
        except StreamarrError:
            raise UpdateFailed("Cannot reach Streamarr") from None

    async def _games(self) -> list[Report] | None:
        if "my_game_sessions" not in self.client.tools:
            return None
        try:
            games = records(await self.client.read("my_game_sessions"))
            # Session IDs and companion playback never become entity attributes.
            return [
                {
                    "title": row["title"],
                    "status": "active" if row["connected_devices"] else "parked",
                    "connected_devices": row["connected_devices"],
                }
                for row in games
                if isinstance(row.get("title"), str)
                and isinstance(row.get("connected_devices"), int)
            ]
        except AuthenticationError:
            raise
        except StreamarrError:
            # A temporary gaming outage must not mark the media players offline.
            return None

    async def _async_update_data(self) -> Snapshot:
        try:
            devices, active, games = await asyncio.gather(
                self.client.devices(), self.client.read("active_playbacks"), self._games()
            )
            players = {
                device_id: item
                for item in records(active)
                if item.get("state") in ("playing", "paused")
                and (device_id := guid(item.get("device_guid"))) in devices
            }
            return Snapshot(devices, players, games)
        except AuthenticationError:
            raise ConfigEntryAuthFailed from None
        except CertificateError:
            raise UpdateFailed(translation_domain=DOMAIN, translation_key="certificate") from None
        except StreamarrError:
            raise UpdateFailed("Unable to refresh Streamarr devices") from None
