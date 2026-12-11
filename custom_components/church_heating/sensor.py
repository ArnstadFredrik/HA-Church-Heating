"""Sensor per sted-mapping: nåværende modus og neste hendelse."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_CLIMATE_ENTITY,
    CONF_COMFORT_TEMP,
    CONF_ECO_TEMP,
    CONF_LEAD_HOURS,
    CONF_LOCATION,
    CONF_MAPPING_ID,
    CONF_MAPPINGS,
    DOMAIN,
)
from .coordinator import ChurchHeatingCoordinator


def _fmt(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: ChurchHeatingCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [
        ChurchHeatingStatusSensor(coordinator, entry, mapping)
        for mapping in entry.data.get(CONF_MAPPINGS, [])
    ]
    async_add_entities(entities)


class ChurchHeatingStatusSensor(CoordinatorEntity[ChurchHeatingCoordinator], SensorEntity):
    """Status for ett sted: komfort / øko, aktiv og neste hendelse."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ChurchHeatingCoordinator,
        entry: ConfigEntry,
        mapping: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._mapping = mapping
        self._mid = mapping[CONF_MAPPING_ID]
        self._attr_unique_id = f"{entry.entry_id}-{self._mid}"
        self._attr_name = mapping[CONF_LOCATION]

    @property
    def native_value(self) -> str | None:
        state = self.coordinator.states.get(self._mid)
        if state is None:
            return None
        return state["mode"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        mapping = self._mapping
        state = self.coordinator.states.get(self._mid)
        attrs: dict[str, Any] = {
            "location": mapping[CONF_LOCATION],
            "climate_entity": mapping[CONF_CLIMATE_ENTITY],
            "comfort_temp": float(mapping.get(CONF_COMFORT_TEMP, 21.0)),
            "eco_temp": float(mapping.get(CONF_ECO_TEMP, 10.0)),
            "lead_hours": float(mapping.get(CONF_LEAD_HOURS, 2.0)),
        }
        if state:
            current = state.get("current_event")
            nxt = state.get("next_event")
            attrs["current_event"] = current.summary if current else None
            attrs["current_event_start"] = _fmt(current.start) if current else None
            attrs["current_event_end"] = _fmt(current.end) if current else None
            attrs["next_event"] = nxt.summary if nxt else None
            attrs["next_event_start"] = _fmt(nxt.start) if nxt else None
            attrs["heating_starts"] = _fmt(state.get("next_change"))
        return attrs

    @property
    def icon(self) -> str:
        state = self.coordinator.states.get(self._mid)
        if state and state["mode"] == "komfort":
            return "mdi:radiator"
        return "mdi:snowflake"
