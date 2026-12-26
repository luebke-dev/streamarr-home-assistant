"""Expose a count and a short, read-only view of the user's game sessions."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import StreamarrCoordinator, StreamarrEntry


async def async_setup_entry(
    hass: HomeAssistant, entry: StreamarrEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    if "my_game_sessions" in entry.runtime_data.client.tools:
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

    @property
    def native_value(self) -> int | None:
        games = self.coordinator.data.games
        return len(games) if games is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        games = self.coordinator.data.games or []
        active = sum(row["status"] == "active" for row in games)
        return {"active": active, "parked": len(games) - active, "sessions": games}
