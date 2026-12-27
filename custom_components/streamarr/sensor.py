"""Personal game status and an optional action for one specific session."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import StreamarrError
from .const import DOMAIN, GAME_END, GAME_STATUS
from .coordinator import StreamarrCoordinator, StreamarrEntry


async def async_setup_entry(
    hass: HomeAssistant, entry: StreamarrEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    if GAME_STATUS in entry.runtime_data.client.scopes:
        async_add_entities([GameSessions(entry.runtime_data)])


class GameSessions(CoordinatorEntity[StreamarrCoordinator], SensorEntity):
    """Count running games, including those with no attached devices."""

    _attr_has_entity_name = True
    _attr_translation_key = "game_sessions"
    _attr_icon = "mdi:gamepad-variant"

    def __init__(self, coordinator: StreamarrCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry_id}-game-sessions"

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.games is not None

    async def async_end_game(self, session: str, confirmed: bool) -> None:
        if not self.available or GAME_END not in self.coordinator.client.scopes:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unsupported")
        if not confirmed or not any(
            game["session"] == session for game in self.coordinator.data.games or []
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_session"
            )
        try:
            await self.coordinator.end_game(session)
        except StreamarrError:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_failed"
            ) from None

    @property
    def native_value(self) -> int | None:
        games = self.coordinator.data.games
        return len(games) if games is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        games = self.coordinator.data.games or []
        active = sum(row["status"] == "active" for row in games)
        return {"active": active, "parked": len(games) - active, "sessions": games}
