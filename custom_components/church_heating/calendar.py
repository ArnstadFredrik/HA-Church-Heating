"""Kalender-plattform for Kirkevarme.

To kalender-entiteter per feed:
- «Kirkearrangementer» — de ekte ICS-hendelsene; beskrivelsen inneholder
  varmeplanen pr arrangement (mappet sted, komfortvindu, øko etterpå)
- «Varmeplan» — syntetiske hendelser som viser selve oppvarmingsvinduet
  (fra lead-tiden før start til arrangementsslutt) pr mappede sted

Begge vises i HAs kalenderkort og kan brukes i automasjoner.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    CONF_COMFORT_TEMP,
    CONF_ECO_TEMP,
    CONF_LEAD_HOURS,
    CONF_LOCATION,
    CONF_MAPPING_ID,
    CONF_MAPPINGS,
    DOMAIN,
    merged_entry_data,
)
from .coordinator import ChurchHeatingCoordinator
from .schedule import location_matches


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: ChurchHeatingCoordinator = hass.data["church_heating"][
        entry.entry_id
    ]
    async_add_entities(
        [
            ChurchEventsCalendar(coordinator, entry),
            ChurchPlanCalendar(coordinator, entry),
        ]
    )


class _ChurchCalendarBase(CoordinatorEntity[ChurchHeatingCoordinator], CalendarEntity):
    """Felles: mappings, plan-tekst og rangesjekk."""

    _attr_has_entity_name = True
    _suffix: str

    def __init__(
        self, coordinator: ChurchHeatingCoordinator, entry: ConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}-{self._suffix}"
        self._attr_translation_key = self._suffix
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Kirkevarme-feed",
            manufacturer="Kirkevarme",
            model="ICS-kalenderfeed",
        )
        self._mappings = list(merged_entry_data(entry).get(CONF_MAPPINGS, []))

    def _mapping_for(self, event) -> dict[str, Any] | None:
        for m in self._mappings:
            if location_matches(m[CONF_LOCATION], event.location):
                return m
        return None

    def _plan_description(self, event) -> str:
        m = self._mapping_for(event)
        if m is None:
            return (
                f"Sted: {event.location or '(ikke angitt)'}\n"
                "Ingen varmestyring for dette stedet."
            )
        comfort = float(m.get(CONF_COMFORT_TEMP, 21.0))
        eco = float(m.get(CONF_ECO_TEMP, 10.0))
        lead = float(m.get(CONF_LEAD_HOURS, 2.0))
        heat_start = event.start - timedelta(hours=lead)
        return (
            f"🔥 Kirkevarme-plan for {m[CONF_LOCATION]}\n"
            f"Komfort {comfort:.1f} °C fra "
            f"{heat_start:%a %d.%m kl. %H:%M} ({lead:g} t før start)\n"
            f"Øko/frost {eco:.1f} °C etter arrangementet."
        )

    @staticmethod
    def _overlaps(ev, start_date: datetime, end_date: datetime) -> bool:
        return ev.start < end_date and ev.end > start_date


class ChurchEventsCalendar(_ChurchCalendarBase):
    """De ekte feed-hendelsene, med varmeplan i beskrivelsen."""

    _suffix = "events"

    def _to_calendar_event(self, ev) -> CalendarEvent:
        return CalendarEvent(
            start=ev.start,
            end=ev.end,
            summary=ev.summary,
            location=ev.location or None,
            description=self._plan_description(ev),
            uid=ev.uid or None,
        )

    @property
    def event(self) -> CalendarEvent | None:
        now = dt_util.now()
        upcoming = [e for e in (self.coordinator.data or []) if e.end > now]
        if not upcoming:
            return None
        return self._to_calendar_event(min(upcoming, key=lambda e: e.start))

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        return [
            self._to_calendar_event(e)
            for e in (self.coordinator.data or [])
            if self._overlaps(e, start_date, end_date)
        ]

    @property
    def icon(self) -> str:
        return "mdi:church"


class ChurchPlanCalendar(_ChurchCalendarBase):
    """Syntetiske hendelser: oppvarmingsvinduet pr arrangement."""

    _suffix = "plan"

    def _plan_events(self) -> list[CalendarEvent]:
        out: list[CalendarEvent] = []
        for e in self.coordinator.data or []:
            m = self._mapping_for(e)
            if m is None:
                continue
            lead = float(m.get(CONF_LEAD_HOURS, 2.0))
            temp = float(m.get(CONF_COMFORT_TEMP, 21.0))
            out.append(
                CalendarEvent(
                    start=e.start - timedelta(hours=lead),
                    end=e.end,
                    summary=f"🔥 {m[CONF_LOCATION]} – komfort {temp:.0f} °C",
                    location=e.location or None,
                    description=(
                        f"Oppvarming for «{e.summary}».\n"
                        f"Arrangementet starter {e.start:%a %d.%m kl. %H:%M}."
                    ),
                    uid=e.uid or None,
                )
            )
        return out

    @property
    def event(self) -> CalendarEvent | None:
        now = dt_util.now()
        upcoming: list[CalendarEvent] = [
            e for e in self._plan_events() if e.end > now
        ]
        if not upcoming:
            return None
        return min(upcoming, key=lambda e: e.start)

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        return [
            e for e in self._plan_events() if self._overlaps(e, start_date, end_date)
        ]

    @property
    def icon(self) -> str:
        return "mdi:calendar-clock"
