"""Browse local content and personal lists through HA's media player actions."""

import pytest
from homeassistant.components.media_player import BrowseError, SearchError

from . import configure, service
from .conftest import ITEM, LIST


def latest_browse(api):
    return next(
        row for row in reversed(api.calls) if row[0] not in {"/devices/me", "/coordinator/sessions"}
    )


async def test_navigation(hass, api):
    await configure(hass, api)
    root = await service(hass, "browse_media")
    assert root.can_search
    assert {row.title for row in root.children} == {
        "Continue",
        "Favourites",
        "My lists",
        "On the server",
    }
    for key, tool in (
        ("favorites", "/favorites"),
        ("local", "/media"),
        ("continue", "/viewing-history/continue-watching"),
    ):
        page = await service(hass, "browse_media", media_content_id=key)
        assert page.children[0].can_play
        assert page.children[0].media_content_id == ITEM
        assert latest_browse(api) == (
            tool,
            {"limit": 25}
            if key == "continue"
            else {
                "per_page": 25,
                "page": 1,
                **({"availability": "local"} if key == "local" else {}),
            },
        )
    page = await service(hass, "browse_media", media_content_id="lists")
    playlist = page.children[0]
    assert playlist.can_expand and playlist.can_play
    assert playlist.media_content_id == "playlist:" + LIST
    await service(hass, "browse_media", media_content_id=playlist.media_content_id)
    assert latest_browse(api) == (f"/lists/{LIST}/items", {"per_page": 25, "page": 1})
    api.rows = [{"guid": ITEM, "title": "Show", "media_type": "SHOWS"}] * 27
    first = await service(hass, "browse_media", media_content_id="favorites")
    assert first.children[0].can_expand
    assert first.children[-1].title == "Next page"
    second = await service(
        hass, "browse_media", media_content_id=first.children[-1].media_content_id
    )
    assert len(second.children) == 2
    await service(hass, "browse_media", media_content_id=second.children[0].media_content_id)
    assert latest_browse(api) == (
        "/media",
        {
            "per_page": 25,
            "page": 1,
            "parent_guid": ITEM,
            "include_children": "true",
            "order_by": "sequence_number",
            "order_desc": "false",
        },
    )
    hass.config.language = "de"
    root = await service(hass, "browse_media")
    assert root.children[0].title == "Weitermachen"


async def test_search_and_local_availability(hass, api):
    api.rows.extend(
        [
            {
                "guid": ITEM,
                "title": "Test song",
                "media_type": "SONGS",
                "availability_status": "available",
                "url": "https://example.org",
            },
            {
                "guid": ITEM,
                "title": "Unavailable",
                "media_type": "MOVIES",
                "availability_status": "downloadable",
            },
            {
                "guid": ITEM,
                "title": "Game",
                "media_type": "GAMES",
                "availability_status": "available",
            },
        ]
    )
    await configure(hass, api)
    result = await service(hass, "search_media", search_query=" Test ")
    assert latest_browse(api) == (
        "/media",
        {
            "search_term": "Test",
            "page": 1,
            "per_page": 25,
            "include_children": "true",
            "availability": "local",
        },
    )
    assert [row.can_play for row in result.result] == [True, True, False, False]
    assert "example.org" not in repr(result.as_dict())
    filtered = await service(
        hass, "search_media", search_query="Test", media_filter_classes=["track"]
    )
    assert [v.title for v in filtered.result] == ["Test song"]
    with pytest.raises(SearchError):
        await service(hass, "search_media", search_query="a" * 201)
    for media_id in ("../path", "https://example.org/test", "local/0", "list:fake", "local/-2"):
        with pytest.raises(BrowseError):
            await service(hass, "browse_media", media_content_id=media_id)


async def test_episode_and_game(hass, api):
    api.extra["/viewing-history/continue-watching"] = [
        {
            "media_item": {"guid": ITEM, "title": "Preview", "media_type": "EPISODES"},
            "content_type": "episode",
            "show_title": "Series",
            "episode_number": 3,
            "season_number": 2,
        },
        {"media_item": {"guid": ITEM, "title": "Example", "media_type": "GAMES"}},
        {"title": "No access"},
    ]
    await configure(hass, api)
    page = await service(hass, "browse_media", media_content_id="continue")
    assert len(page.children) == 2
    assert page.children[0].title == "Series S2E3 · Preview"
    assert page.children[0].can_play
    assert not page.children[1].can_play
