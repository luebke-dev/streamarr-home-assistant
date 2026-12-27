"""One Streamarr account per HTTPS server with a browser-based device flow."""

from __future__ import annotations

import contextlib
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
    DeviceError,
    DeviceRequest,
    StreamarrClient,
    StreamarrError,
    fingerprint,
    server_url,
)
from .const import CONF_FINGERPRINT, CONF_OWNER, DOMAIN


def _reason(exc: StreamarrError) -> str:
    if isinstance(exc, DeviceError):
        return exc.reason
    if isinstance(exc, AccessError):
        return "missing_activity"
    if isinstance(exc, AuthenticationError):
        return "invalid_auth"
    if isinstance(exc, CertificateError):
        return "certificate"
    return "cannot_connect"


class StreamarrConfigFlow(ConfigFlow, domain=DOMAIN):
    """The device code stays in memory. Credentials are stored after approval only."""

    VERSION = 1

    _client: StreamarrClient
    _pending: DeviceRequest
    _entry: ConfigEntry | None = None
    _pin = ""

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

    async def _finish(self) -> ConfigFlowResult:
        client = self._client
        try:
            await client.initialize()
            entry = self._entry
            if entry and entry.data.get(CONF_OWNER, client.owner) != client.owner:
                raise DeviceError("wrong_account")
            await client.devices()
        except StreamarrError:
            with contextlib.suppress(StreamarrError):
                await client.revoke()
            raise
        data = {
            CONF_URL: client.url,
            CONF_FINGERPRINT: self._pin,
            CONF_OWNER: client.owner,
            **client.credentials,
        }
        if entry:
            # Discard the previous token, including an old MCP key, on reconnect.
            old = getattr(entry, "runtime_data", None)
            if old:
                with contextlib.suppress(StreamarrError):
                    await old.client.revoke()
            return self.async_update_reload_and_abort(entry, data=data)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=client.url.removeprefix("https://"), data=data)

    async def async_step_link(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            try:
                await self._client.exchange(self._pending)
                return await self._finish()
            except DeviceError as exc:
                if exc.reason not in ("authorization_pending", "slow_down"):
                    return self.async_abort(reason=exc.reason)
                errors["base"] = exc.reason
            except StreamarrError as exc:
                return self.async_abort(reason=_reason(exc))
        return self.async_show_form(
            step_id="link",
            data_schema=vol.Schema({}),
            description_placeholders={"url": self._pending.url, "code": self._pending.code},
            errors=errors,
        )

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
                key = values.get(CONF_API_KEY, "").strip()
                await self.async_set_unique_id(url)
                if not entry:
                    self._abort_if_unique_id_configured()
                self._entry = entry
                self._pin = pin
                self._client = StreamarrClient(async_get_clientsession(self.hass), url, key, pin)
                if key:
                    return await self._finish()
                self._pending = await self._client.begin()
                return await self.async_step_link()
            except ValueError as exc:
                errors[CONF_FINGERPRINT if str(exc) == "bad_fingerprint" else CONF_URL] = (
                    "bad_fingerprint" if str(exc) == "bad_fingerprint" else "invalid_url"
                )
            except StreamarrError as exc:
                errors["base"] = _reason(exc)

        schema = {}
        if not entry:
            schema[vol.Required(CONF_URL)] = TextSelector(
                TextSelectorConfig(type=TextSelectorType.URL)
            )
        schema[vol.Optional(CONF_FINGERPRINT, default="")] = str
        schema[vol.Optional(CONF_API_KEY)] = TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        )
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(schema), {CONF_URL: url, CONF_FINGERPRINT: pin}
            ),
            description_placeholders={"server": url} if entry else None,
            errors=errors,
        )
