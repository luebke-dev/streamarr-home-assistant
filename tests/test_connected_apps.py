"""Home Assistant transport and action tests using an isolated HTTPS server."""

import asyncio
from uuid import uuid4

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.event import async_track_state_change_event

from custom_components.streamarr.const import FALLBACK_INTERVAL, UPDATE_INTERVAL

from . import GAMES, PLAYER, configure, service
from .conftest import ITEM, SOURCE


async def wait_for_event(event):
    await asyncio.wait_for(event.wait(), timeout=5)


async def test_device_grant_refresh_and_disconnect(hass, api):
    flow = hass.config_entries.flow
    result = await flow.async_init(
        "streamarr",
        context={"source": SOURCE_USER},
        data={"url": api.url, "certificate_sha256": api.pin},
    )
    assert result["step_id"] == "link"
    assert result["description_placeholders"]["code"] == api.user_code
    assert api.device_code not in repr(result)
    result = await flow.async_configure(result["flow_id"], {})
    assert result["errors"] == {"base": "authorization_pending"}
    api.approved = True
    result = await flow.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.data["user_guid"] == api.owner
    assert entry.data["refresh_token"] == api.refresh
    assert "api_key" not in entry.data
    client = entry.runtime_data.client
    client._expires = 1
    old = api.refresh
    await asyncio.gather(client.games(), client.browse("local", 1), client.devices())
    assert api.refreshed == 1
    assert old != entry.data["refresh_token"] == api.refresh
    assert entry.data["access_token"] == api.token
    await hass.config_entries.async_remove(entry.entry_id)
    assert api.revoked


async def test_streaming_changes_reconnect_and_unload(hass, api):
    entry = await configure(hass, api)
    await wait_for_event(api.ready)
    await wait_for_event(api.snapshot_after_connect)
    assert entry.runtime_data.update_interval == UPDATE_INTERVAL
    changed = asyncio.Event()
    remove = async_track_state_change_event(hass, [PLAYER], lambda _event: changed.set())
    try:
        api.playbacks[0]["state"] = "paused"
        await api.sockets[-1].send_json({"event": "changed"})
        await wait_for_event(changed)
        assert hass.states.get(PLAYER).state == "paused"

        api.snapshot_after_connect.clear()
        api.ready.clear()
        await api.sockets[-1].close()
        await wait_for_event(api.snapshot_after_connect)
        assert entry.runtime_data.update_interval == FALLBACK_INTERVAL
        await hass.async_block_till_done()
        changed.clear()
        api.playbacks[0]["state"] = "playing"
        await wait_for_event(api.ready)
        await wait_for_event(changed)
        assert len(api.sockets) > 1
        assert hass.states.get(PLAYER).state == "playing"
        assert await hass.config_entries.async_unload(entry.entry_id)
        await wait_for_event(api.closed)
        assert api.sockets[-1].closed
    finally:
        remove()


async def test_socket_no_redirect(hass, api):
    api.redirect_ws = True
    entry = await configure(hass, api)
    await wait_for_event(api.snapshot_after_connect)
    assert api.ws_requests and not api.sockets and not api.unexpected
    assert entry.runtime_data.update_interval == FALLBACK_INTERVAL


async def test_game_start_uses_selected_player_and_resolution(hass, api):
    api.scopes.add("game_start")
    api.rows = [
        {
            "guid": ITEM,
            "title": "Saved game",
            "media_type": "GAMES",
            "availability_status": "available",
        }
    ]
    await configure(hass, api)
    results = await service(hass, "search_media", search_query="Saved")
    assert results.result[0].can_play
    await service(hass, "play_media", media_content_id=ITEM, media_content_type="game")
    await service(hass, "start_game", game=ITEM, resolution="1920x1080")
    assert api.writes == [
        (
            f"/devices/{SOURCE}/commands",
            {"command": "play_game", "payload": {"media_guid": ITEM, "resolution": "auto"}},
        ),
        (
            f"/devices/{SOURCE}/commands",
            {"command": "play_game", "payload": {"media_guid": ITEM, "resolution": "1920x1080"}},
        ),
    ]
    with pytest.raises(ServiceValidationError):
        await service(hass, "start_game", game=ITEM, resolution="wrong")
    with pytest.raises(ServiceValidationError):
        await service(hass, "end_game", GAMES, session="any", confirmed=True)
    assert len(api.writes) == 2


async def test_end_only_selected_session_with_explicit_confirmation(hass, api):
    api.scopes.add("game_end")
    api.games[1]["title"] = api.games[0]["title"]
    entry = await configure(hass, api)
    first, second = hass.states.get(GAMES).attributes["sessions"]
    assert first["session"] != second["session"]
    assert "private" not in repr(second)
    with pytest.raises(ServiceValidationError):
        await service(hass, "start_game", game=ITEM)
    with pytest.raises(ServiceValidationError):
        await service(hass, "end_game", GAMES, session=first["session"], confirmed=False)
    with pytest.raises(ServiceValidationError):
        await service(hass, "end_game", GAMES, session=uuid4().hex, confirmed=True)
    assert not api.writes
    await service(hass, "end_game", GAMES, session=second["session"], confirmed=True)
    assert api.writes == [
        ("/coordinator/sessions/stop", {"session_id": "private2", "confirmed": True})
    ]
    api.games.pop()
    await entry.runtime_data.async_refresh()
    with pytest.raises(ServiceValidationError):
        await service(hass, "end_game", GAMES, session=second["session"], confirmed=True)
    assert len(api.writes) == 1
