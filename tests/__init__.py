"""Helpers for exercising the integration through Home Assistant."""

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType

PLAYER = "media_player.player_one"
OTHER = "media_player.player_two"
GAMES = "sensor.streamarr_game_sessions"


async def configure(hass, api):
    flow = hass.config_entries.flow
    result = await flow.async_init("streamarr", context={"source": SOURCE_USER})
    assert result["type"] == FlowResultType.FORM
    result = await flow.async_configure(result["flow_id"], api.settings)
    assert result["type"] == FlowResultType.CREATE_ENTRY, result.get("errors")
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.state == ConfigEntryState.LOADED
    return entry


async def service(hass, action, entity_id=PLAYER, **params):
    response = action in {"browse_media", "search_media"}
    result = await hass.services.async_call(
        "streamarr"
        if action in {"transfer_playback", "start_game", "end_game"}
        else "media_player",
        action,
        {"entity_id": entity_id, **params},
        blocking=True,
        return_response=response,
    )
    if response:
        return result[entity_id]
    return None
