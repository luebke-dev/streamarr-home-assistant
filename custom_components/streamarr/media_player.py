"""One standard media player for each device returned by the user's account."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from hashlib import sha256
from typing import Any

from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerEnqueue,
    MediaPlayerEntity,
    MediaPlayerState,
    MediaType,
    RepeatMode,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.components.media_player import MediaPlayerEntityFeature as Feature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import StreamarrError, guid
from .const import CONTROL, DOMAIN, GAME_START
from .coordinator import Report, StreamarrCoordinator, StreamarrEntry
from .media_browser import StreamarrBrowser, content_type, playable_id

CONTROLS = {
    "pause": Feature.PAUSE,
    "resume": Feature.PLAY,
    "stop": Feature.STOP,
    "previous": Feature.PREVIOUS_TRACK,
    "next": Feature.NEXT_TRACK,
    "seek": Feature.SEEK,
    "volume": Feature.VOLUME_SET,
}
QUEUE_MODES = {
    MediaPlayerEnqueue.ADD: "play_last",
    MediaPlayerEnqueue.NEXT: "play_next",
    MediaPlayerEnqueue.PLAY: "play_now",
    MediaPlayerEnqueue.REPLACE: "play_now",
}
MUSIC_TYPES = {
    MediaType.ALBUM,
    MediaType.ARTIST,
    MediaType.TRACK,
    MediaType.MUSIC,
    MediaType.PLAYLIST,
}


async def async_setup_entry(
    hass: HomeAssistant, entry: StreamarrEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def discover() -> None:
        new = coordinator.data.devices.keys() - known
        if new:
            known.update(new)
            async_add_entities(StreamarrPlayer(coordinator, device) for device in sorted(new))

    entry.async_on_unload(coordinator.async_add_listener(discover))
    discover()


def _number(value: Any) -> int | None:
    if isinstance(value, (int, float)) and 0 <= value <= 864000:
        return int(value)
    return None


class StreamarrPlayer(CoordinatorEntity[StreamarrCoordinator], MediaPlayerEntity):
    """Report only the observed player state, including remote command outcomes."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, coordinator: StreamarrCoordinator, device: str) -> None:
        super().__init__(coordinator, context=device)
        self.device = device
        self._attr_unique_id = f"{coordinator.entry_id}-{device}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._attr_unique_id)},
            name=self._device.get("name") or "Streamarr",
            manufacturer="Streamarr",
            model=self._device.get("platform"),
        )

    @property
    def _device(self) -> Report:
        return self.coordinator.data.devices.get(self.device, {})

    @property
    def _info(self) -> Report:
        return self._device.get("device_info") or {}

    @property
    def _capabilities(self) -> Report:
        return self._info.get("capabilities") or {}

    @property
    def _current(self) -> Report:
        return self._device.get("media_details") or {}

    @property
    def _queue(self) -> Report:
        return self._info.get("queue_state") or {}

    @property
    def available(self) -> bool:
        return (
            super().available
            and self._device.get("is_active") is True
            and self._device.get("is_ws_connected") is True
        )

    @property
    def state(self) -> MediaPlayerState:
        if not self.media_content_id:
            return MediaPlayerState.IDLE
        return (
            MediaPlayerState.PLAYING if self._device.get("is_playing") else MediaPlayerState.PAUSED
        )

    @property
    def media_content_id(self) -> str | None:
        return self._device.get("current_media_guid")

    @property
    def media_content_type(self) -> MediaType | str | None:
        kind = self._device.get("current_media_type")
        # Only the audio player broadcasts a book session. The library browser
        # can also show ebooks, so keep this distinction on the active player.
        if kind in {"BOOKS", "AUDIOBOOK_CHAPTERS"}:
            return "audiobook"
        return content_type(kind) if kind else None

    @property
    def media_title(self) -> str | None:
        return self._device.get("current_media_title")

    @property
    def media_artist(self) -> str | None:
        return self._current.get("artist")

    @property
    def media_album_name(self) -> str | None:
        return self._current.get("album")

    @property
    def media_track(self) -> int | None:
        return _number(self._current.get("track"))

    @property
    def media_image_hash(self) -> str | None:
        if not (art := self._current.get("artwork_guid")):
            return None
        version = self._current.get("artwork_updated_at") or ""
        return sha256(f"{art}:{version}".encode()).hexdigest()[:20]

    async def _artwork(self, media: str | None) -> tuple[bytes | None, str | None]:
        if media:
            try:
                return await self.coordinator.client.image(media)
            except StreamarrError:
                # A missing or restricted poster does not affect the player.
                pass
        return None, None

    async def async_get_media_image(self) -> tuple[bytes | None, str | None]:
        return await self._artwork(self._current.get("artwork_guid"))

    async def async_get_browse_image(
        self, media_content_type: str, media_content_id: str, media_image_id: str | None = None
    ) -> tuple[bytes | None, str | None]:
        return await self._artwork(media_content_id)

    @property
    def volume_level(self) -> float | None:
        value = self._info.get("playback_volume")
        return float(value) if type(value) in (float, int) and 0 <= value <= 1 else None

    @property
    def shuffle(self) -> bool | None:
        value = self._queue.get("shuffle")
        return value if isinstance(value, bool) else None

    @property
    def repeat(self) -> RepeatMode | None:
        value = self._queue.get("repeat_mode")
        return RepeatMode(value) if value in RepeatMode else None

    @property
    def extra_state_attributes(self) -> dict[str, int] | None:
        index = self._queue.get("play_order_index", self._queue.get("current_index"))
        count = self._queue.get("count")
        if type(index) is int and type(count) is int and 0 <= index < count:
            return {"queue_position": index + 1, "queue_size": count}
        return None

    @property
    def media_series_title(self) -> str | None:
        return self._current.get("show_title")

    @property
    def media_season(self) -> str | None:
        value = self._current.get("season")
        return str(value) if value is not None else None

    @property
    def media_episode(self) -> str | None:
        value = self._current.get("episode")
        return str(value) if value is not None else None

    @property
    def media_duration(self) -> int | None:
        return _number(self._device.get("current_playback_duration"))

    @property
    def media_position(self) -> int | None:
        return _number(self._device.get("current_playback_position"))

    @property
    def media_position_updated_at(self) -> datetime | None:
        if self.media_position is None:
            return None
        value = self._device.get("playback_updated_at")
        if isinstance(value, str) and (updated := dt_util.parse_datetime(value)):
            return dt_util.as_utc(updated)
        return self.coordinator.data.sampled_at

    @property
    def _can_launch(self) -> bool:
        return GAME_START in self.coordinator.client.scopes and bool(
            self._capabilities.get("game_resolutions")
        )

    @property
    def _can_play(self) -> bool:
        return CONTROL in self.coordinator.client.scopes and bool(
            self._capabilities.get("supports_remote_play_media")
        )

    @property
    def supported_features(self) -> Feature:
        features = Feature.BROWSE_MEDIA | Feature.SEARCH_MEDIA
        if self._can_play or self._can_launch:
            features |= Feature.PLAY_MEDIA
        if CONTROL in self.coordinator.client.scopes:
            commands = self._capabilities.get("supported_commands") or []
            for action in commands:
                if action != "volume" or self._capabilities.get("supports_volume_control"):
                    features |= CONTROLS.get(action, Feature(0))
            if features & Feature.VOLUME_SET and self.volume_level is not None:
                features |= Feature.VOLUME_STEP
            active_queue = self._device.get("current_media_type") == "SONGS" and bool(self._queue)
            if active_queue and self._can_play and self._capabilities.get("supports_play_queue"):
                features |= Feature.MEDIA_ENQUEUE
            if active_queue and "playback_options" in commands:
                if self.shuffle is not None:
                    features |= Feature.SHUFFLE_SET
                if self.repeat is not None:
                    features |= Feature.REPEAT_SET
        return features

    @property
    def _browser(self) -> StreamarrBrowser:
        return StreamarrBrowser(
            self.coordinator.client,
            play=self._can_play,
            games=self._can_launch,
            queue=bool(self._capabilities.get("supports_play_queue")),
            thumbnail=self.get_browse_image_url,
            device=self.device,
            current=self.media_content_id,
            queue_size=self._queue.get("count"),
        )

    async def async_browse_media(
        self, media_content_type: MediaType | str | None = None, media_content_id: str | None = None
    ) -> BrowseMedia:
        return await self._browser.browse(self.hass, media_content_id)

    async def async_search_media(self, query: SearchMediaQuery) -> SearchMedia:
        return await self._browser.search(query)

    @asynccontextmanager
    async def _command(self) -> AsyncIterator[None]:
        if not self.available:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="offline")
        try:
            yield
        except StreamarrError:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_failed"
            ) from None
        # A sent command is not yet a confirmed state transition.
        await self.coordinator.async_request_refresh()

    async def _control(self, action: str, **args: float) -> None:
        if not self.supported_features & CONTROLS[action]:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unsupported")
        async with self._command():
            await self.coordinator.client.control(self.device, action, **args)

    async def async_media_play(self) -> None:
        await self._control("resume")

    async def async_media_pause(self) -> None:
        await self._control("pause")

    async def async_media_stop(self) -> None:
        await self._control("stop")

    async def async_media_next_track(self) -> None:
        await self._control("next")

    async def async_media_previous_track(self) -> None:
        await self._control("previous")

    async def async_media_seek(self, position: float) -> None:
        if (seconds := _number(position)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_position"
            )
        await self._control("seek", position=seconds)

    async def async_set_volume_level(self, volume: float) -> None:
        if not 0 <= volume <= 1:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_volume"
            )
        await self._control("volume", level=volume)

    async def _music_option(self, feature: Feature, **options: Any) -> None:
        if not self.supported_features & feature:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unsupported")
        async with self._command():
            await self.coordinator.client.control(self.device, "playback_options", **options)

    async def async_set_shuffle(self, shuffle: bool) -> None:
        await self._music_option(Feature.SHUFFLE_SET, shuffle=shuffle)

    async def async_set_repeat(self, repeat: RepeatMode) -> None:
        await self._music_option(Feature.REPEAT_SET, repeat=repeat)

    async def async_start_game(self, game: str, resolution: str = "auto") -> None:
        if not self._can_launch or (
            resolution != "auto"
            and resolution not in self._capabilities.get("game_resolutions", [])
        ):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unsupported")
        try:
            item = guid(game)
        except StreamarrError:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_media"
            ) from None
        async with self._command():
            await self.coordinator.client.start_game(self.device, item, resolution)

    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        enqueue = kwargs.get("enqueue")
        if isinstance(enqueue, bool):
            enqueue = MediaPlayerEnqueue.ADD if enqueue else None
        if kwargs.get("announce") or (
            enqueue not in (None, MediaPlayerEnqueue.REPLACE)
            and (
                enqueue not in QUEUE_MODES
                or media_type not in MUSIC_TYPES
                or not self.supported_features & Feature.MEDIA_ENQUEUE
            )
        ):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unsupported")
        if media_type == MediaType.GAME:
            await self.async_start_game(media_id)
            return
        if not self._can_play or media_type == MediaType.URL:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unsupported")
        try:
            media, playlist, slot = playable_id(media_id)
        except StreamarrError:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_media"
            ) from None
        if slot is not None and (
            not self.supported_features & Feature.MEDIA_ENQUEUE or enqueue is not None
        ):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unsupported")
        if playlist and not self._capabilities.get("supports_play_queue"):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unsupported")
        async with self._command():
            await self.coordinator.client.play(
                self.device,
                media,
                playlist=playlist,
                mode=QUEUE_MODES.get(enqueue, "play_now"),
                keep_queue=slot is not None or enqueue == MediaPlayerEnqueue.PLAY,
                slot=slot,
            )

    async def async_transfer_to(self, destination: str) -> None:
        target = er.async_get(self.hass).async_get(destination)
        if (
            target is None
            or target.platform != DOMAIN
            or target.domain != "media_player"
            or target.config_entry_id != self.coordinator.entry_id
            or target.disabled
            or target.unique_id == self.unique_id
            or not self.media_content_id
            or self.state != MediaPlayerState.PLAYING
            or CONTROL not in self.coordinator.client.scopes
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_transfer"
            )
        for device, info in self.coordinator.data.devices.items():
            if (
                target.unique_id == f"{self.coordinator.entry_id}-{device}"
                and info.get("is_ws_connected")
                and info.get("is_active")
                and (
                    "receive_playback"
                    in info.get("device_info", {})
                    .get("capabilities", {})
                    .get("supported_commands", [])
                )
            ):
                async with self._command():
                    await self.coordinator.client.transfer(
                        self.device, device, self.media_content_id
                    )
                return
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_transfer")
