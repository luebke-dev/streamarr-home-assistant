"""Verify artwork and music features through the HA media player platform."""

from uuid import uuid4

import pytest
from homeassistant.components.media_player import (
    MediaPlayerEntityFeature as Feature,
)
from homeassistant.components.media_player.const import DATA_COMPONENT
from homeassistant.exceptions import HomeAssistantError

from . import PLAYER, configure, service
from .conftest import ITEM, LIST, SOURCE

ART = str(uuid4())


def music(api):
    api.devices[0]["controls"].append("playback_options")
    api.playbacks[0] = {
        "device_guid": SOURCE,
        "media_guid": ITEM,
        "title": "First track",
        "media_type": "SONGS",
        "state": "playing",
        "artist": "Artist",
        "album": "A test album",
        "track": 7,
        "artwork_guid": ART,
        "artwork_updated_at": "2026-03-01T10:00:00Z",
        "playback_updated_at": "2026-03-01T11:00:00Z",
        "volume": 0.0,
        "position_seconds": 19,
        "duration_seconds": 120,
        "queue_state": {
            "current_index": 1,
            "count": 7,
            "shuffle": False,
            "repeat_mode": "one",
        },
    }


async def test_music_state_and_controls(hass, api):
    music(api)
    entry = await configure(hass, api)
    attrs = hass.states.get(PLAYER).attributes
    assert attrs["media_title"] == "First track"
    assert attrs["media_artist"] == "Artist"
    assert attrs["media_album_name"] == "A test album"
    assert attrs["media_track"] == 7
    assert attrs["media_position_updated_at"].hour == 11
    assert attrs["volume_level"] == 0
    assert "is_volume_muted" not in attrs
    assert attrs["shuffle"] is False
    assert attrs["repeat"] == "one"
    assert attrs["queue_position"] == 2 and attrs["queue_size"] == 7
    features = attrs["supported_features"]
    for feature in (
        Feature.MEDIA_ENQUEUE,
        Feature.REPEAT_SET,
        Feature.SHUFFLE_SET,
        Feature.VOLUME_STEP,
    ):
        assert features & feature
    await service(hass, "shuffle_set", shuffle=True)
    await service(hass, "repeat_set", repeat="all")
    await service(hass, "volume_up")
    assert [p for _, p in api.writes[:2]] == [
        {"command": "playback_options", "payload": {"shuffle": True}},
        {"command": "playback_options", "payload": {"repeat": "all"}},
    ]
    assert api.writes[-1][1]["command"] == "volume"
    assert 0 < api.writes[-1][1]["payload"]["level"] < 1
    # Reflect the device's report rather than guessing that a sent command succeeded.
    assert hass.states.get(PLAYER).attributes["shuffle"] is False
    api.playbacks[0]["queue_state"].update(shuffle=True, repeat_mode="all")
    api.playbacks[0]["volume"] = 0.75
    await entry.runtime_data.async_refresh()
    attrs = hass.states.get(PLAYER).attributes
    assert attrs["shuffle"] is True and attrs["repeat"] == "all" and attrs["volume_level"] == 0.75


async def test_queue_modes_and_rejections(hass, api):
    music(api)
    await configure(hass, api)
    for enqueue, cmd in [
        ("add", "play_last"),
        ("next", "play_next"),
        ("replace", "play_now"),
        ("play", "play_now"),
    ]:
        await service(
            hass, "play_media", media_content_type="track", media_content_id=ITEM, enqueue=enqueue
        )
        expected = {"item_ids": [ITEM], "play_command": cmd}
        if enqueue == "play":
            expected["keep_queue"] = True
        assert api.writes[-1] == (
            f"/devices/{SOURCE}/commands",
            {"command": "play_command", "payload": expected},
        )
    await service(
        hass,
        "play_media",
        media_content_type="playlist",
        media_content_id="playlist:" + LIST,
        enqueue="next",
    )
    assert api.writes[-1][1]["payload"] == {"playlist_guid": LIST, "play_command": "play_next"}
    for kind, kwargs in [
        ("movie", {"enqueue": "add"}),
        ("game", {"enqueue": "next"}),
        ("music", {"announce": True}),
    ]:
        with pytest.raises(HomeAssistantError):
            await service(
                hass, "play_media", media_content_type=kind, media_content_id=ITEM, **kwargs
            )
    assert len(api.writes) == 5


@pytest.mark.parametrize("reason", ["read_only", "no_queue", "unknown_options", "video"])
async def test_music_feature_negotiation(hass, api, reason):
    music(api)
    if reason == "read_only":
        api.scopes.remove("control")
    elif reason == "no_queue":
        api.devices[0]["queue"] = False
        api.devices[0]["controls"].remove("playback_options")
    elif reason == "unknown_options":
        api.playbacks[0]["queue_state"] = {}
    else:
        api.playbacks[0].update(media_type="MOVIES", queue_state=None)
    await configure(hass, api)
    features = hass.states.get(PLAYER).attributes["supported_features"]
    assert not features & (Feature.REPEAT_SET | Feature.SHUFFLE_SET)
    assert not features & Feature.MEDIA_ENQUEUE
    with pytest.raises(HomeAssistantError):
        await service(
            hass, "play_media", media_content_type="track", media_content_id=ITEM, enqueue="next"
        )
    assert not api.writes


async def test_poster_proxies_and_cache_key(hass, api):
    music(api)
    entry = await configure(hass, api)
    player = hass.data[DATA_COMPONENT].get_entity(PLAYER)
    url = hass.states.get(PLAYER).attributes["entity_picture"]
    assert url.startswith("/api/media_player_proxy/" + PLAYER + "?")
    assert api.url not in url and api.token not in url
    assert not any(path.endswith("/proxy") for path, _ in api.calls)
    assert await player.async_get_media_image() == (api.image, api.image_type)
    assert (
        f"/media/{ART}/images/poster/proxy",
        {
            "fallback": "true",
            "max_width": "640",
            "max_height": "640",
            "format": "jpg",
        },
    ) in api.calls
    page = await service(hass, "browse_media", media_content_id="local")
    thumb = page.children[0].thumbnail
    assert thumb.startswith(f"/api/media_player_proxy/{PLAYER}/browse_media/movie/{ITEM}?")
    result = await service(hass, "search_media", search_query="Test")
    assert result.result[0].thumbnail == thumb
    assert await player.async_get_browse_image("movie", ITEM) == (api.image, api.image_type)
    count = api.headers_seen
    assert await player.async_get_browse_image("movie", "https://example.org/no") == (None, None)
    assert api.headers_seen == count
    api.image_type = "image/svg+xml"
    assert await player.async_get_media_image() == (None, None)
    api.image_type = "image/jpeg"
    api.image = b"<html>"
    assert await player.async_get_media_image() == (None, None)
    api.playbacks[0]["position_seconds"] += 3
    await entry.runtime_data.async_refresh()
    assert hass.states.get(PLAYER).attributes["entity_picture"] == url
    api.playbacks[0]["artwork_updated_at"] = "2026-03-02T00:00:00Z"
    await entry.runtime_data.async_refresh()
    assert hass.states.get(PLAYER).attributes["entity_picture"] != url
    api.playbacks.clear()
    await entry.runtime_data.async_refresh()
    assert "entity_picture" not in hass.states.get(PLAYER).attributes
    assert await player.async_get_media_image() == (None, None)


async def test_device_queue_in_play_order_with_duplicates(hass, api):
    music(api)
    entry = await configure(hass, api)
    song = str(uuid4())
    current = api.playbacks[0]
    current["queue_state"].update(count=3, current_index=0, shuffle=True, play_order_index=1)
    await entry.runtime_data.async_refresh()
    assert hass.states.get(PLAYER).attributes["queue_position"] == 2
    path = f"/music/queue/{ITEM}"
    api.extra[path] = {
        "index": 0,
        "order": [2, 0, 1],
        "tracks": [
            {"guid": ITEM, "media_type": "SONGS", "title": "Played", "artist": "Artist"},
            {"guid": song, "media_type": "SONGS", "title": "Other"},
            {"guid": ITEM, "media_type": "SONGS", "title": "Played", "artist": "Artist"},
        ],
    }
    root = await service(hass, "browse_media")
    assert root.children[0].media_content_id == "queue"
    assert not any(url == path for url, _ in api.calls)
    page = await service(hass, "browse_media", media_content_id="queue")
    assert (path, {"device_guid": SOURCE}) in api.calls
    assert [row.title for row in page.children] == [
        "1. Played · Artist",
        "2. Played · Artist (Current track)",
        "3. Other",
    ]
    first = page.children[0]
    assert first.can_play and first.media_content_id != page.children[1].media_content_id
    await service(
        hass,
        "play_media",
        media_content_type=first.media_content_type,
        media_content_id=first.media_content_id,
    )
    assert api.writes[-1][1] == {
        "command": "play_command",
        "payload": {
            "item_ids": [ITEM],
            "keep_queue": True,
            "start_index": 2,
            "play_command": "play_now",
        },
    }
    current["queue_state"].update(count=4)
    await entry.runtime_data.async_refresh()
    page = await service(hass, "browse_media", media_content_id="queue")
    assert not any(row.can_play for row in page.children)
    api.extra[path] = None
    page = await service(hass, "browse_media", media_content_id="queue")
    assert page.children == []
