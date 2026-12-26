"""Configure one personal Streamarr connection per server."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .api import (
    AccessError,
    AuthenticationError,
    CertificateError,
    StreamarrClient,
    StreamarrError,
    fingerprint,
    server_url,
)
from .const import CONF_FINGERPRINT, DOMAIN


class StreamarrConfigFlow(ConfigFlow, domain=DOMAIN):
    """Check permissions before storing a key. Never send a secret back to the form."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._form("user", user_input)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._form("reauth_confirm", user_input, self._get_reauth_entry())

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._form("reconfigure", user_input, self._get_reconfigure_entry())

    async def _form(
        self, step: str, user_input: dict[str, Any] | None, entry: ConfigEntry | None = None
    ) -> ConfigFlowResult:
        errors = {}
        values = user_input or {}
        url = entry.data[CONF_URL] if entry else values.get(CONF_URL, "")
        pin = values.get(CONF_FINGERPRINT, entry.data.get(CONF_FINGERPRINT, "") if entry else "")
        if user_input is not None:
            try:
                url = server_url(url)
                pin = fingerprint(pin)
                key = values[CONF_API_KEY].strip()
                await self.async_set_unique_id(url)
                if not entry:
                    self._abort_if_unique_id_configured()
                client = StreamarrClient(async_get_clientsession(self.hass), url, key, pin)
                await client.initialize()
                await client.devices()
            except ValueError as exc:
                errors[CONF_FINGERPRINT if str(exc) == "bad_fingerprint" else CONF_URL] = (
                    "bad_fingerprint" if str(exc) == "bad_fingerprint" else "invalid_url"
                )
            except AccessError:
                errors["base"] = "missing_activity"
            except AuthenticationError:
                errors["base"] = "invalid_auth"
            except CertificateError:
                errors["base"] = "certificate"
            except StreamarrError:
                errors["base"] = "cannot_connect"
            else:
                data = {CONF_URL: url, CONF_API_KEY: key, CONF_FINGERPRINT: pin}
                if entry:
                    return self.async_update_reload_and_abort(entry, data=data)
                return self.async_create_entry(title=url.removeprefix("https://"), data=data)

        schema = {}
        if not entry:
            schema[vol.Required(CONF_URL)] = TextSelector(
                TextSelectorConfig(type=TextSelectorType.URL)
            )
        schema[vol.Required(CONF_API_KEY)] = TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        )
        schema[vol.Optional(CONF_FINGERPRINT, default="")] = str
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(schema), {CONF_URL: url, CONF_FINGERPRINT: pin}
            ),
            description_placeholders={"server": url} if entry else None,
            errors=errors,
        )
