"""Exercise Home Assistant's service registry against the local test server."""

from uuid import uuid4

import pytest
from homeassistant import loader
from homeassistant.components.media_player import MediaPlayerEntityFeature as Feature
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers.service import _load_services_file

from . import GAMES, OTHER, PLAYER, configure, service
from .conftest import ITEM, LIST, SOURCE, TARGET, device


def writes(api):
    return api.writes


async def test_playback_and_controls(hass, api):
    await configure(hass, api)
    attrs = hass.states.get(PLAYER).attributes
    assert attrs["media_series_title"] == "Test series"
    assert attrs["media_season"] == "1"
    assert attrs["media_episode"] == "2"
    assert attrs["media_position"] == 90
    assert attrs["media_duration"] == 2500
    assert attrs["media_content_id"] == ITEM
    assert attrs["media_title"] == "Pilot"
    assert attrs["media_position_updated_at"]
    assert attrs["supported_features"] & Feature.PLAY_MEDIA
    for action, command, args, expected in [
        ("media_pause", "pause", {}, {}),
        ("media_play", "resume", {}, {}),
        ("media_seek", "seek", {"seek_position": 12.8}, {"position": 12}),
        ("volume_set", "volume", {"volume_level": 0.4}, {"level": 0.4}),
        ("media_next_track", "next", {}, {}),
        ("media_previous_track", "previous", {}, {}),
        ("media_stop", "stop", {}, {}),
    ]:
        await service(hass, action, **args)
        assert writes(api)[-1] == (
            f"/devices/{SOURCE}/commands",
            {"command": command, "payload": expected},
        )
    assert len(writes(api)) == 7
    assert hass.states.get(PLAYER).state == "playing"
    await service(hass, "play_media", media_content_id=ITEM, media_content_type="movie")
    assert writes(api)[-1] == (
        f"/devices/{SOURCE}/commands",
        {"command": "play_command", "payload": {"item_ids": [ITEM], "play_command": "play_now"}},
    )
    await service(
        hass, "play_media", media_content_id="playlist:" + LIST, media_content_type="playlist"
    )
    assert writes(api)[-1] == (
        f"/devices/{SOURCE}/commands",
        {"command": "play_command", "payload": {"playlist_guid": LIST, "play_command": "play_now"}},
    )
    for invalid in ("https://example.org/song", "../private", "list:" + LIST):
        with pytest.raises(ServiceValidationError):
            await service(hass, "play_media", media_content_id=invalid, media_content_type="music")
    with pytest.raises(ServiceValidationError):
        await service(hass, "play_media", media_content_id=ITEM, media_content_type="game")
    assert len(writes(api)) == 9


@pytest.mark.parametrize(
    ("kind", "reported"),
    [
        ("EPISODES", "episode"),
        ("BOOKS", "audiobook"),
        ("AUDIOBOOK_CHAPTERS", "audiobook"),
        ("SONGS", "track"),
    ],
)
async def test_transfer(hass, api, kind, reported):
    api.playbacks[0]["media_type"] = kind
    entry = await configure(hass, api)
    assert hass.states.get(PLAYER).attributes["media_content_type"] == reported
    integration = await loader.async_get_integration(hass, "streamarr")
    descriptions = await hass.async_add_executor_job(_load_services_file, integration)
    assert "destination" in descriptions["transfer_playback"]["fields"]
    await service(hass, "transfer_playback", destination=OTHER)
    assert writes(api) == [
        (
            f"/devices/{TARGET}/commands",
            {
                "command": "receive_playback",
                "payload": {"source_device_guid": SOURCE, "media_guid": ITEM},
            },
        )
    ]
    for target in (PLAYER, GAMES, "media_player.other"):
        with pytest.raises(ServiceValidationError):
            await service(hass, "transfer_playback", destination=target)
    api.playbacks[0]["state"] = "paused"
    await entry.runtime_data.async_refresh()
    assert hass.states.get(PLAYER).state == "paused"
    with pytest.raises(ServiceValidationError):
        await service(hass, "transfer_playback", destination=OTHER)
    api.playbacks[0]["state"] = "playing"
    api.devices[1]["online"] = False
    await entry.runtime_data.async_refresh()
    with pytest.raises(ServiceValidationError):
        await service(hass, "transfer_playback", destination=OTHER)
    assert len(writes(api)) == 1


async def test_target_acl(hass, api, monkeypatch):
    await configure(hass, api)
    from unittest.mock import AsyncMock, Mock

    user = Mock()
    user.permissions.check_entity.side_effect = lambda entity, permission: entity == PLAYER
    monkeypatch.setattr(type(hass.auth), "async_get_user", AsyncMock(return_value=user))
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            "streamarr",
            "transfer_playback",
            {"entity_id": PLAYER, "destination": OTHER},
            blocking=True,
            context=Context(user_id=uuid4().hex),
        )
    assert not writes(api)
    assert any(call.args[0] == OTHER for call in user.permissions.check_entity.call_args_list)


async def test_new_offline_removed_and_reconnected(hass, api):
    entry = await configure(hass, api)
    coordinator = entry.runtime_data
    api.devices.append(device(str(uuid4()), "New player"))
    api.devices[1]["online"] = False
    api.playbacks = []
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("media_player.new_player").state == "idle"
    assert hass.states.get(PLAYER).state == "idle"
    assert "media_title" not in hass.states.get(PLAYER).attributes
    assert hass.states.get(OTHER).state == STATE_UNAVAILABLE
    api.devices.pop(0)
    api.devices[0]["online"] = True
    await coordinator.async_refresh()
    assert hass.states.get(PLAYER).state == STATE_UNAVAILABLE
    assert hass.states.get(OTHER).state == "idle"
    api.status = 503
    await coordinator.async_refresh()
    assert hass.states.get(OTHER).state == STATE_UNAVAILABLE
    api.status = 200
    await coordinator.async_refresh()
    assert hass.states.get(OTHER).state == "idle"
    assert not writes(api)


async def test_minimum_key(hass, api):
    api.scopes.difference_update({"control", "game_status"})
    await configure(hass, api)
    assert hass.states.get(GAMES) is None
    assert (
        hass.states.get(PLAYER).attributes["supported_features"]
        == Feature.SEARCH_MEDIA | Feature.BROWSE_MEDIA
    )
    shelf = await service(hass, "browse_media", media_content_id="local")
    assert not shelf.children[0].can_play
    with pytest.raises(ServiceValidationError):
        await service(hass, "transfer_playback", destination=OTHER)
    assert not writes(api)
    assert all(call[0] != "/coordinator/sessions" for call in api.calls)


async def test_rejection_and_partial_failure(hass, api):
    entry = await configure(hass, api)
    api.commands = "failed"
    with pytest.raises(HomeAssistantError):
        await service(hass, "media_pause")
    api.reject.add("/coordinator/sessions")
    await entry.runtime_data.async_refresh()
    assert hass.states.get(GAMES).state == STATE_UNAVAILABLE
    assert hass.states.get(PLAYER).state == "playing"
    api.reject.clear()
    api.games = []
    await entry.runtime_data.async_refresh()
    assert hass.states.get(GAMES).state == "0"
    assert len(writes(api)) == 1
