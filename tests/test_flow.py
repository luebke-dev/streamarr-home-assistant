"""Exercise Home Assistant's real config flow and entity setup."""

from uuid import uuid4

import pytest
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntryState,
)
from homeassistant.data_entry_flow import FlowResultType

from . import configure
from .conftest import KEY


async def test_setup(hass, api):
    entry = await configure(hass, api)
    assert len(hass.states.async_all("media_player")) == 2
    sessions = hass.states.get("sensor.streamarr_game_sessions")
    assert sessions is not None, hass.states.async_entity_ids("sensor")
    assert sessions.state == "2"
    assert sessions.attributes["active"] == 1
    assert sessions.attributes["parked"] == 1
    assert "private" not in repr(sessions.attributes)
    assert hass.states.get("media_player.player_one").state == "playing"
    assert hass.states.get("media_player.player_two").state == "idle"
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state == ConfigEntryState.NOT_LOADED
    assert all(state.state == "unavailable" for state in hass.states.async_all("media_player"))


async def test_validation_duplicate_and_credentials(hass, api):
    flow = hass.config_entries.flow
    result = await flow.async_init("streamarr", context={"source": SOURCE_USER})
    for changes, errors in [
        ({"url": "http://example.org"}, {"url": "invalid_url"}),
        ({"certificate_sha256": "aabb"}, {"certificate_sha256": "bad_fingerprint"}),
        ({"certificate_sha256": ""}, {"base": "certificate"}),
        ({"api_key": "wrong"}, {"base": "invalid_auth"}),
        ({"api_key": "pmcp_" + uuid4().hex}, {"base": "invalid_auth"}),
    ]:
        result = await flow.async_configure(result["flow_id"], {**api.settings, **changes})
        assert result["errors"] == errors
        assert KEY not in str(result)
    api.tools.remove("active_playbacks")
    result = await flow.async_configure(result["flow_id"], api.settings)
    assert result["errors"] == {"base": "missing_activity"}
    api.tools.add("active_playbacks")
    result = await flow.async_configure(result["flow_id"], api.settings)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    duplicate = await flow.async_init(
        "streamarr",
        context={"source": SOURCE_USER},
        data={**api.settings, "url": api.url + "/api/mcp"},
    )
    assert duplicate["type"] == FlowResultType.ABORT
    assert duplicate["reason"] == "already_configured"


@pytest.mark.parametrize("source", [SOURCE_REAUTH, SOURCE_RECONFIGURE])
async def test_renew_key_and_pin(hass, api, source):
    entry = await configure(hass, api)
    flow = hass.config_entries.flow
    result = await flow.async_init(
        "streamarr",
        context={"source": source, "entry_id": entry.entry_id},
        data=entry.data if source == SOURCE_REAUTH else None,
    )
    assert result["type"] == FlowResultType.FORM
    assert KEY not in str(result)
    assert result["step_id"] == ("reauth_confirm" if source == SOURCE_REAUTH else "reconfigure")
    result = await flow.async_configure(
        result["flow_id"], {"api_key": KEY, "certificate_sha256": api.pin}
    )
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == source + "_successful"
    await hass.async_block_till_done()
    assert entry.state == ConfigEntryState.LOADED
    assert len(hass.states.async_all("media_player")) == 2
