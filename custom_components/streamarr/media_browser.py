"""Browse Streamarr via named, read-only MCP tools. IDs never contain URLs or keys."""

from __future__ import annotations

from typing import Any

from homeassistant.components.media_player import (
    BrowseError,
    BrowseMedia,
    MediaClass,
    MediaType,
    SearchError,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import async_get_translations

from .api import StreamarrClient, StreamarrError, guid, records
from .const import DOMAIN, PAGE_SIZE

# The activity feed uses singular names, the library uses MediaType values.
CLASSES = {
    "MOVIES": MediaClass.MOVIE,
    "SHOWS": MediaClass.TV_SHOW,
    "SEASONS": MediaClass.SEASON,
    "EPISODES": MediaClass.EPISODE,
    "SONGS": MediaClass.TRACK,
    "ARTISTS": MediaClass.ARTIST,
    "ALBUMS": MediaClass.ALBUM,
    "BOOKS": MediaClass.MUSIC,
    "AUDIOBOOK_CHAPTERS": MediaClass.TRACK,
    "GAMES": MediaClass.GAME,
    "AUTHORS": MediaClass.DIRECTORY,
}
ALIASES = {
    "MOVIE": "MOVIES",
    "SHOW": "SHOWS",
    "EPISODE": "EPISODES",
    "MUSIC": "SONGS",
    "SONG": "SONGS",
    "BOOK": "BOOKS",
    "AUDIOBOOK": "BOOKS",
    "GAME": "GAMES",
}
PARENTS = {"SHOWS", "SEASONS", "ARTISTS", "ALBUMS", "BOOKS", "AUTHORS"}
PLAYABLE = {
    "MOVIES",
    "SHOWS",
    "EPISODES",
    "SONGS",
    "ARTISTS",
    "ALBUMS",
    "BOOKS",
    "AUDIOBOOK_CHAPTERS",
}
SHELVES = {
    "continue": "continue_watching",
    "favorites": "my_favorites",
    "lists": "my_lists",
    "local": "local_titles",
}


def content_type(kind: str) -> MediaType | str:
    media_class = CLASSES.get(kind, MediaClass.DIRECTORY)
    return MediaType.TVSHOW if media_class == MediaClass.TV_SHOW else media_class.value


def playable_id(value: str) -> tuple[str, bool]:
    """Accept an item UUID or a playlist ID returned by this browser."""
    playlist = value.startswith("playlist:")
    return guid(value.removeprefix("playlist:")), playlist


def _item(row: dict[str, Any], play: bool, queue: bool) -> BrowseMedia:
    key = guid(row.get("guid"))
    if "name" in row:
        playlist = row.get("type") == "playlist"
        return BrowseMedia(
            title=str(row["name"]),
            media_class=MediaClass.PLAYLIST if playlist else MediaClass.DIRECTORY,
            media_content_type=MediaType.PLAYLIST if playlist else "list",
            media_content_id=f"playlist:{key}" if playlist else f"list:{key}",
            can_expand=True,
            can_play=playlist and play and queue,
        )
    kind = str(row.get("media_type") or row.get("content_type")).upper()
    kind = ALIASES.get(kind, kind)
    title = str(row.get("title") or "Streamarr")
    if show := row.get("show_title"):
        season, episode = row.get("season_number"), row.get("episode_number")
        suffix = f" S{season}E{episode}" if None not in (season, episode) else ""
        title = f"{show}{suffix} · {title}"
    elif kind == "MOVIES" and row.get("release_date"):
        title += f" ({str(row['release_date'])[:4]})"
    return BrowseMedia(
        title=title,
        media_class=CLASSES.get(kind, MediaClass.DIRECTORY),
        media_content_id=key,
        media_content_type=content_type(kind),
        can_expand=kind in PARENTS,
        can_play=play
        and kind in PLAYABLE
        and (queue or kind not in {"ALBUMS", "ARTISTS"})
        and row.get("availability") in (None, "available", "local"),
    )


def _folder(
    key: str, title: str, children: list[BrowseMedia] | None = None, *, search: bool = False
) -> BrowseMedia:
    return BrowseMedia(
        title=title,
        media_class=MediaClass.DIRECTORY,
        media_content_id=key,
        media_content_type="directory",
        can_play=False,
        can_expand=True,
        can_search=search,
        children=children,
    )


def _page(value: str) -> tuple[str, int]:
    key, _, raw = value.partition("/")
    if not raw and key == value:
        return key, 1
    if not raw.isdecimal() or len(raw) > 5 or not 1 <= int(raw) <= 10000:
        raise BrowseError("Invalid page")
    return key, int(raw)


class StreamarrBrowser:
    """Fetch one page on demand. Retain the server's library and parental filters."""

    def __init__(self, client: StreamarrClient, *, play: bool, queue: bool) -> None:
        self.client = client
        self.play = play
        self.queue = queue

    async def browse(self, hass: HomeAssistant, value: str | None) -> BrowseMedia:
        labels = await async_get_translations(hass, hass.config.language, "common", [DOMAIN])

        def label(name: str) -> str:
            return labels.get(f"component.{DOMAIN}.common.{name}", name.capitalize())

        if not value or value == "root":
            children = [
                _folder(key, label(key))
                for key, tool in SHELVES.items()
                if tool in self.client.tools
            ]
            return _folder(
                "root", "Streamarr", children, search="search_library" in self.client.tools
            )

        key, page = _page(value)
        args: dict[str, Any] = {"limit": PAGE_SIZE}
        title = label(key) if key in SHELVES else "Streamarr"
        try:
            if key in SHELVES:
                tool = SHELVES[key]
            elif key.startswith(("list:", "playlist:")):
                args["list_guid"] = guid(key.split(":", 1)[1])
                tool = "list_entries"
            else:
                args["guid"] = guid(key)
                tool = "browse_children"
            if tool != "continue_watching":
                args["page"] = page
            data = await self.client.read(tool, **args)
            children = [
                _item(row, self.play, self.queue) for row in records(data) if row.get("guid")
            ]
            if data.get("more") or (data.get("total") or 0) > page * PAGE_SIZE:
                children.append(_folder(f"{key}/{page + 1}", label("more")))
        except StreamarrError:
            raise BrowseError("Cannot open this Streamarr selection") from None
        return _folder(value, title, children)

    async def search(self, query: SearchMediaQuery) -> SearchMedia:
        text = query.search_query.strip()
        if not 1 <= len(text) <= 200:
            raise SearchError("Enter 1 to 200 characters")
        try:
            data = await self.client.read(
                "search_library", query=text, availability="local", page=1, limit=PAGE_SIZE
            )
            items = [_item(row, self.play, self.queue) for row in records(data)]
        except StreamarrError:
            raise SearchError("Streamarr search failed") from None
        if allowed := query.media_filter_classes:
            items = [item for item in items if item.media_class in allowed]
        return SearchMedia(result=items)
