"""Browse the user library. IDs never contain URLs or keys."""

from __future__ import annotations

from collections.abc import Callable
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
SHELVES = ("continue", "favorites", "lists", "local")


def content_type(kind: str) -> MediaType | str:
    media_class = CLASSES.get(kind, MediaClass.DIRECTORY)
    return MediaType.TVSHOW if media_class == MediaClass.TV_SHOW else media_class.value


def playable_id(value: str) -> tuple[str, bool, int | None]:
    """Only play IDs returned by this browser. Queue slots distinguish repeats."""
    if value.startswith("queue:"):
        slot, _, key = value.removeprefix("queue:").partition(":")
        if not slot.isdecimal() or len(slot) > 4:
            raise StreamarrError("Invalid queue slot")
        return guid(key), False, int(slot)
    playlist = value.startswith("playlist:")
    return guid(value.removeprefix("playlist:")), playlist, None


def _item(
    row: dict[str, Any], play: bool, queue: bool, games: bool, thumbnail: Callable[[str, str], str]
) -> BrowseMedia:
    key = guid(row.get("guid"))
    if "name" in row:
        playlist = row.get("tags") == "streamarr:playlist"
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
        thumbnail=thumbnail(content_type(kind), key),
        can_expand=kind in PARENTS,
        can_play=(
            games
            if kind == "GAMES"
            else play and kind in PLAYABLE and (queue or kind not in {"ALBUMS", "ARTISTS"})
        )
        and row.get("availability_status") in (None, "available", "local"),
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

    def __init__(
        self,
        client: StreamarrClient,
        *,
        play: bool,
        queue: bool,
        thumbnail: Callable[[str, str], str],
        device: str,
        current: str | None,
        queue_size: int | None,
        games: bool = False,
    ) -> None:
        self.client = client
        self.play = play
        self.games = games
        self.queue = queue
        self.thumbnail = thumbnail
        self.device = device
        self.current = current
        self.queue_size = queue_size

    async def _queue_page(self, page: int, label: Callable[[str], str]) -> list[BrowseMedia]:
        if not self.current:
            return []
        data = await self.client.queue(self.device, self.current)
        tracks = records({"items": data.get("tracks")})
        if not tracks:
            return []
        order = data.get("order") or list(range(len(tracks)))
        if (
            not isinstance(order, list)
            or not all(type(i) is int for i in order)
            or sorted(order) != list(range(len(tracks)))
        ):
            raise StreamarrError("Invalid queue order")
        children = []
        # Missing local files are removed from the server response. Keep that
        # view read-only rather than mapping a filtered slot to another track.
        play = self.play and self.queue and len(tracks) == self.queue_size
        offset = (page - 1) * PAGE_SIZE
        for number, slot in enumerate(order[offset : offset + PAGE_SIZE], start=offset + 1):
            track = tracks[slot]
            item = _item(track, play, self.queue, False, self.thumbnail)
            item.media_content_id = f"queue:{slot}:{item.media_content_id}"
            item.title = f"{number}. {item.title}"
            if artist := track.get("artist"):
                item.title += f" · {artist}"
            if data.get("index") == slot:
                item.title += f" ({label('current')})"
            children.append(item)
        if len(order) > page * PAGE_SIZE:
            children.append(_folder(f"queue/{page + 1}", label("more")))
        return children

    async def browse(self, hass: HomeAssistant, value: str | None) -> BrowseMedia:
        labels = await async_get_translations(hass, hass.config.language, "common", [DOMAIN])

        def label(name: str) -> str:
            return labels.get(f"component.{DOMAIN}.common.{name}", name.capitalize())

        if not value or value == "root":
            children = [_folder(key, label(key)) for key in SHELVES]
            if self.current and self.queue_size:
                children.insert(0, _folder("queue", label("queue")))
            return _folder("root", "Streamarr", children, search=True)

        key, page = _page(value)
        title = label(key) if key in SHELVES else "Streamarr"
        try:
            if key == "queue":
                return _folder(value, label("queue"), await self._queue_page(page, label))
            data = await self.client.browse(key, page)
            children = [
                _item(row, self.play, self.queue, self.games, self.thumbnail)
                for row in records(data)
                if row.get("guid")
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
            data = await self.client.search(text)
            items = [
                _item(row, self.play, self.queue, self.games, self.thumbnail)
                for row in records(data)
            ]
        except StreamarrError:
            raise SearchError("Streamarr search failed") from None
        if allowed := query.media_filter_classes:
            items = [item for item in items if item.media_class in allowed]
        return SearchMedia(result=items)
