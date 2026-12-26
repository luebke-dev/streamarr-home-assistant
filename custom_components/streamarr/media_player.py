"""One standard media player for each device returned by the user's account."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerEntity,
    MediaPlayerState,
    MediaType,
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

from .api import StreamarrError
from .const import DOMAIN
from .coordinator import Report, StreamarrCoordinator, StreamarrEntry
from .media_browser import SHELVES, StreamarrBrowser, content_type, playable_id

CONTROLS = {
    "pause": Feature.PAUSE,
    "resume": Feature.PLAY,
    "stop": Feature.STOP,
    "previous": Feature.PREVIOUS_TRACK,
    "next": Feature.NEXT_TRACK,
    "seek": Feature.SEEK,
    "volume": Feature.VOLUME_SET,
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
    def _current(self) -> Report:
        return self.coordinator.data.players.get(self.device, {})

    @property
    def available(self) -> bool:
        return super().available and self._device.get("online") is True

    @property
    def state(self) -> MediaPlayerState:
        return MediaPlayerState(self._current.get("state", MediaPlayerState.IDLE))

    @property
    def media_content_id(self) -> str | None:
        return self._current.get("media_guid")

    @property
    def media_content_type(self) -> MediaType | str | None:
        kind = self._current.get("media_type")
        return content_type(kind) if kind else None

    @property
    def media_title(self) -> str | None:
        return self._current.get("title")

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
        return _number(self._current.get("duration_seconds"))

    @property
    def media_position(self) -> int | None:
        return _number(self._current.get("position_seconds"))

    @property
    def media_position_updated_at(self) -> datetime | None:
        return self.coordinator.data.sampled_at if self.media_position is not None else None

    @property
    def supported_features(self) -> Feature:
        features = Feature(0)
        tools = self.coordinator.client.tools
        if tools.intersection(SHELVES.values()):
            features |= Feature.BROWSE_MEDIA
        if "search_library" in tools:
            features |= Feature.SEARCH_MEDIA
        if "play_on_device" in tools and self._device.get("start_playback"):
            features |= Feature.PLAY_MEDIA
        if "control_playback" in tools:
            for action in self._device.get("controls", []):
                if action != "volume" or self._device.get("volume"):
                    features |= CONTROLS.get(action, Feature(0))
        return features

    @property
    def _browser(self) -> StreamarrBrowser:
        return StreamarrBrowser(
            self.coordinator.client,
            play=bool(self.supported_features & Feature.PLAY_MEDIA),
            queue=bool(self._device.get("queue")),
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
        await self._control("seek", seconds=seconds)

    async def async_set_volume_level(self, volume: float) -> None:
        if not 0 <= volume <= 1:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_volume"
            )
        await self._control("volume", volume=volume)

    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        if not self.supported_features & Feature.PLAY_MEDIA or media_type in (
            MediaType.GAME,
            MediaType.URL,
        ):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unsupported")
        try:
            media, playlist = playable_id(media_id)
        except StreamarrError:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_media"
            ) from None
        if playlist and not self._device.get("queue"):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unsupported")
        async with self._command():
            await self.coordinator.client.play(self.device, media, playlist=playlist)

    async def async_transfer_to(self, destination: str) -> None:
        target = er.async_get(self.hass).async_get(destination)
        if (
            target is None
            or target.platform != DOMAIN
            or target.domain != "media_player"
            or target.config_entry_id != self.coordinator.entry_id
            or target.disabled
            or target.unique_id == self.unique_id
            or self.state != MediaPlayerState.PLAYING
            or "transfer_playback" not in self.coordinator.client.tools
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_transfer"
            )
        for device, info in self.coordinator.data.devices.items():
            if (
                target.unique_id == f"{self.coordinator.entry_id}-{device}"
                and info.get("online")
                and ("receive_playback" in info.get("controls", []))
            ):
                async with self._command():
                    await self.coordinator.client.transfer(self.device, device)
                return
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_transfer")
