"""Personal Streamarr media players for Home Assistant."""

from __future__ import annotations

from typing import TYPE_CHECKING

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_platform_entity_service
from homeassistant.helpers.typing import ConfigType

from .const import ATTR_DESTINATION, DOMAIN, PLATFORMS, SERVICE_TRANSFER
from .coordinator import StreamarrCoordinator, StreamarrEntry

if TYPE_CHECKING:
    from .media_player import StreamarrPlayer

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


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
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
    return True


async def async_unload_entry(hass: HomeAssistant, entry: StreamarrEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
