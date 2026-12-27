"""One account snapshot shared by all players and the optional game sensor."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import uuid4

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers.aiohttp_client import async_create_clientsession, async_get_clientsession
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    AuthenticationError,
    CertificateError,
    CommandError,
    StreamarrClient,
    StreamarrError,
)
from .const import (
    CONF_EXPIRES,
    CONF_FINGERPRINT,
    CONF_OWNER,
    CONF_REFRESH_TOKEN,
    DOMAIN,
    FALLBACK_INTERVAL,
    GAME_STATUS,
    UPDATE_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)
type StreamarrEntry = ConfigEntry[StreamarrCoordinator]
type Report = dict[str, Any]


@dataclass(frozen=True)
class Snapshot:
    devices: dict[str, Report]
    games: list[Report] | None
    sampled_at: datetime = field(default_factory=dt_util.utcnow, compare=False)


async def _no_redirect(request, handler):
    """A WebSocket upgrade must stay on the configured endpoint."""
    response = await handler(request)
    if 300 <= response.status < 400:
        response.close()
        raise StreamarrError("Unexpected redirect")
    return response


class StreamarrCoordinator(DataUpdateCoordinator[Snapshot]):
    """Share one subscription per account with a refresh after reconnect."""

    def __init__(self, hass: HomeAssistant, entry: StreamarrEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=FALLBACK_INTERVAL,
            always_update=False,
            request_refresh_debouncer=Debouncer(hass, _LOGGER, cooldown=0.4, immediate=True),
        )
        self.entry_id = entry.entry_id
        self._entry = entry
        self._sessions: dict[str, str] = {}

        def save_tokens(credentials: dict) -> None:
            hass.config_entries.async_update_entry(entry, data={**entry.data, **credentials})

        self.client = StreamarrClient(
            async_get_clientsession(hass),
            entry.data[CONF_URL],
            entry.data.get(CONF_ACCESS_TOKEN) or entry.data.get(CONF_API_KEY, ""),
            entry.data.get(CONF_FINGERPRINT, ""),
            refresh_token=entry.data.get(CONF_REFRESH_TOKEN),
            expires_at=entry.data.get(CONF_EXPIRES, 0),
            on_tokens=save_tokens,
        )

    def start_listening(self) -> None:
        session = async_create_clientsession(self.hass, middlewares=(_no_redirect,))
        self._entry.async_create_background_task(
            self.hass,
            self._listen(session),
            "Streamarr player events",
        )

    async def _listen(self, session) -> None:
        delay = 1
        while True:
            try:
                async for _event in self.client.events(session):
                    delay = 1
                    self.update_interval = UPDATE_INTERVAL
                    await self.async_request_refresh()
            except AuthenticationError:
                self._entry.async_start_reauth(self.hass)
                return
            except StreamarrError:
                _LOGGER.debug("Streamarr notifications interrupted, reconnecting")
            self.update_interval = FALLBACK_INTERVAL
            # Re-arm the normal coordinator timer on failure as well as reconnect.
            if delay == 1:
                await self.async_request_refresh()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def _async_setup(self) -> None:
        try:
            await self.client.initialize()
            if self._entry.data.get(CONF_OWNER, self.client.owner) != self.client.owner:
                raise AuthenticationError
        except AuthenticationError:
            raise ConfigEntryAuthFailed from None
        except CertificateError:
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="certificate"
            ) from None
        except StreamarrError:
            raise UpdateFailed("Cannot reach Streamarr") from None

    async def _games(self) -> list[Report] | None:
        if GAME_STATUS not in self.client.scopes:
            return None
        try:
            views = []
            sessions = {}
            for row in await self.client.games():
                sid = row.get("session_id")
                if not (
                    isinstance(sid, str)
                    and sid
                    and isinstance(row.get("title"), str)
                    and isinstance(row.get("devices"), int)
                ):
                    continue
                # A non-secret, local handle identifies exactly one session, even
                # when the same title is running twice. Never expose the server ID.
                handle = self._sessions.get(sid) or uuid4().hex
                sessions[sid] = handle
                views.append(
                    {
                        "title": row["title"],
                        "session": handle,
                        "status": "active" if row["devices"] else "parked",
                        "connected_devices": row["devices"],
                    }
                )
            self._sessions = sessions
            return views
        except AuthenticationError:
            raise
        except StreamarrError:
            # A temporary gaming outage must not mark the media players offline.
            return None

    async def end_game(self, handle: str) -> None:
        if self.data.games is not None:
            for sid, candidate in self._sessions.items():
                if handle == candidate:
                    await self.client.end_game(sid)
                    await self.async_request_refresh()
                    return
        raise CommandError

    async def _async_update_data(self) -> Snapshot:
        try:
            devices, games = await asyncio.gather(self.client.devices(), self._games())
            return Snapshot(devices, games)
        except AuthenticationError:
            raise ConfigEntryAuthFailed from None
        except CertificateError:
            raise UpdateFailed(translation_domain=DOMAIN, translation_key="certificate") from None
        except StreamarrError:
            raise UpdateFailed("Unable to refresh Streamarr devices") from None
