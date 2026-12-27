"""Personal Streamarr media players for Home Assistant."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_platform_entity_service
from homeassistant.helpers.typing import ConfigType

from .api import StreamarrClient, StreamarrError
from .const import (
    ATTR_DESTINATION,
    CONF_FINGERPRINT,
    CONF_REFRESH_TOKEN,
    DOMAIN,
    PLATFORMS,
    SERVICE_END_GAME,
    SERVICE_START_GAME,
    SERVICE_TRANSFER,
)
from .coordinator import StreamarrCoordinator, StreamarrEntry

if TYPE_CHECKING:
    from .media_player import StreamarrPlayer
    from .sensor import GameSessions

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def _transfer(entity: StreamarrPlayer, call: ServiceCall) -> None:
    """HA checks access to the source entity. Check the destination as well."""
    destination = call.data[ATTR_DESTINATION]
    if user_id := call.context.user_id:
        user = await entity.hass.auth.async_get_user(user_id)
        if user is None or not user.permissions.check_entity(destination, POLICY_CONTROL):
            raise Unauthorized(
                context=call.context, entity_id=destination, permission=POLICY_CONTROL
            )
    await entity.async_transfer_to(destination)


async def _start_game(entity: StreamarrPlayer, call: ServiceCall) -> None:
    await entity.async_start_game(call.data["game"], call.data["resolution"])


async def _end_game(entity: GameSessions, call: ServiceCall) -> None:
    await entity.async_end_game(call.data["session"], call.data["confirmed"])


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_START_GAME,
        entity_domain="media_player",
        schema={
            vol.Required("game"): cv.string,
            vol.Optional("resolution", default="auto"): cv.string,
        },
        func=_start_game,
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_END_GAME,
        entity_domain="sensor",
        schema={vol.Required("session"): cv.string, vol.Required("confirmed"): cv.boolean},
        func=_end_game,
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_TRANSFER,
        entity_domain="media_player",
        schema={vol.Required(ATTR_DESTINATION): cv.entity_id},
        func=_transfer,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: StreamarrEntry) -> bool:
    coordinator = StreamarrCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.start_listening()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: StreamarrEntry) -> None:
    """Disconnect a browser grant when removing the integration, never during reload."""
    if refresh := entry.data.get(CONF_REFRESH_TOKEN):
        client = StreamarrClient(
            async_get_clientsession(hass),
            entry.data[CONF_URL],
            certificate=entry.data.get(CONF_FINGERPRINT, ""),
            refresh_token=refresh,
        )
        with contextlib.suppress(StreamarrError):
            await client.revoke()


async def async_unload_entry(hass: HomeAssistant, entry: StreamarrEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
