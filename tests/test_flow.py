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
    api.scopes.remove("activity")
    result = await flow.async_configure(result["flow_id"], api.settings)
    assert result["errors"] == {"base": "missing_activity"}
    api.scopes.add("activity")
    result = await flow.async_configure(result["flow_id"], api.settings)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    duplicate = await flow.async_init(
        "streamarr",
        context={"source": SOURCE_USER},
        data={**api.settings, "url": api.url + "/api"},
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


async def test_existing_mcp_entry_prompts_for_device_login_and_keeps_entities(hass, api):
    entry = await configure(hass, api)
    original_players = set(hass.states.async_entity_ids("media_player"))
    assert await hass.config_entries.async_unload(entry.entry_id)
    legacy = "pmcp_" + uuid4().hex
    hass.config_entries.async_update_entry(
        entry,
        data={"url": api.url, "certificate_sha256": api.pin, "api_key": legacy},
    )
    before = api.headers_seen
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert api.headers_seen == before
    flow = hass.config_entries.flow
    reconnect = next(
        item
        for item in flow.async_progress_by_handler("streamarr")
        if item["context"]["source"] == SOURCE_REAUTH
    )
    assert legacy not in repr(reconnect)
    flow_id = reconnect["flow_id"]
    result = await flow.async_configure(flow_id, {"certificate_sha256": api.pin})
    assert result["step_id"] == "link"
    api.approved = True
    result = await flow.async_configure(flow_id, {})
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.state == ConfigEntryState.LOADED
    assert entry.data["user_guid"] == api.owner
    assert entry.data["refresh_token"] == api.refresh
    assert "api_key" not in entry.data
    assert set(hass.states.async_entity_ids("media_player")) == original_players
    assert len(hass.config_entries.async_entries("streamarr")) == 1
