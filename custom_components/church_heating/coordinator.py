"""Koordinator for Kirkevarme: hent feed, beregn tilstand, bruk setpunkter."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CLIMATE_ENTITY,
    CONF_COMFORT_TEMP,
    CONF_ECO_TEMP,
    CONF_ICS_URL,
    CONF_LEAD_HOURS,
    CONF_LOCATION,
    CONF_MAPPING_ID,
    CONF_MAPPINGS,
    CONF_NOTIFY_TRANSITIONS,
    CONF_UPDATE_INTERVAL,
    DEFAULT_UPDATE_INTERVAL,
    EVENT_TRANSITION,
    merged_entry_data,
)
from .ics import Event, parse_events
from .schedule import compute_state

_LOGGER = logging.getLogger(__name__)


class ChurchHeatingCoordinator(DataUpdateCoordinator[list[Event]]):
    """Én koordinator per config entry (feed).

    Doble dedup-nivåer som i RoomClimateCoordinator:
      - last_applied[entity_id] = (modus, temp) — siste kommando vi sendte
      - vi leser ikke 'temperature'-attributtet som dedup-kilde: DeviReg
        rapporterer romtemperatur, ikke setpunkt, så state-sjekk ville
        gitt evige gjenforsøk.
    """

    def __init__(self, hass: HomeAssistant, entry) -> None:
        self.entry = entry
        self.last_applied: dict[str, tuple[str, float]] = {}
        self.states: dict[str, dict[str, Any]] = {}
        self._unsub_timer: asyncio.TimerHandle | None = None
        update_interval = timedelta(
            minutes=merged_entry_data(entry).get(
                CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL
            )
        )
        super().__init__(
            hass,
            _LOGGER,
            name=f"church_heating_{entry.entry_id}",
            update_interval=update_interval,
        )

    @property
    def mappings(self) -> list[dict[str, Any]]:
        return list(merged_entry_data(self.entry).get(CONF_MAPPINGS, []))

    async def _async_update_data(self) -> list[Event]:
        url = merged_entry_data(self.entry)[CONF_ICS_URL]
        session = async_get_clientsession(self.hass)
        try:
            resp = await session.get(url, timeout=aiohttp.ClientTimeout(total=60))
            resp.raise_for_status()
            text = await resp.text()
        except aiohttp.ClientError as err:
            raise UpdateFailed(f"Kunne ikke hente ICS-feed: {err}") from err
        raw_events = await self.hass.async_add_executor_job(parse_events, text)
        # Dropp alt som er ferdig for mer enn ett døgn siden
        cutoff = dt_util.now() - timedelta(days=1)
        return [e for e in raw_events if e.end > cutoff]

    async def recalculate(self) -> None:
        """Beregn tilstand per mapping og bruk endringer på climate-entitetene."""
        if self.data is None:
            return
        now = dt_util.now()
        next_changes: list[datetime] = []
        had_missing = False
        for mapping in self.mappings:
            mid = mapping[CONF_MAPPING_ID]
            state = compute_state(
                self.data,
                mapping[CONF_LOCATION],
                now,
                float(mapping.get(CONF_LEAD_HOURS, 2.0)),
                float(mapping.get(CONF_COMFORT_TEMP, 21.0)),
                float(mapping.get(CONF_ECO_TEMP, 10.0)),
            )
            self.states[mid] = state
            applied = await self._apply(mapping, state)
            if not applied:
                had_missing = True
            if state["next_change"] is not None and state["next_change"] > now:
                next_changes.append(state["next_change"])
        if had_missing and (
            not next_changes or min(next_changes) > now + timedelta(seconds=60)
        ):
            # Climate-entitet manglet (f.eks. DeviReg registreres sent under
            # oppstart) — prøv igjen om 60 s i stedet for å vente på neste poll
            next_changes.append(now + timedelta(seconds=60))
        self.async_update_listeners()
        self._schedule_next(min(next_changes) if next_changes else None, now)

    async def _apply(
        self, mapping: dict[str, Any], state: dict[str, Any]
    ) -> bool:
        """Bruk setpunkt; returner False hvis climate-entiteten mangler."""
        entity_id = mapping[CONF_CLIMATE_ENTITY]
        mid = mapping[CONF_MAPPING_ID]
        mode = state["mode"]
        temp = state["target_temp"]

        last = self.last_applied.get(entity_id)
        if last == (mode, temp):
            return True

        prev = self.last_applied.get(entity_id)
        entity_state = self.hass.states.get(entity_id)
        if entity_state is None:
            _LOGGER.warning(
                "%s: climate-entitet %s finnes ikke (mapping %s) — prøver igjen om 60 s",
                self.entry.title,
                entity_id,
                mid,
            )
            return False

        # Komfort: sørg for at thermostaten er i heat-modus før setpunkt
        if mode == "komfort" and entity_state.state == "off":
            await self.hass.services.async_call(
                "climate",
                "set_hvac_mode",
                {"entity_id": entity_id, "hvac_mode": "heat"},
                blocking=True,
            )
        await self.hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": entity_id, "temperature": temp},
            blocking=True,
        )
        self.last_applied[entity_id] = (mode, temp)
        _LOGGER.debug(
            "%s: %s → %s (%.1f °C)", self.entry.title, entity_id, mode, temp
        )
        self._announce_transition(mapping, state, prev is not None)
        return True

    def _announce_transition(
        self, mapping: dict[str, Any], state: dict[str, Any], reapply: bool
    ) -> None:
        """Kunngjør modusskifte: HA-event (alltid) + persistent notification."""
        location = mapping[CONF_LOCATION]
        mode = state["mode"]
        temp = state["target_temp"]
        active = state.get("current_event")
        nxt = state.get("next_event")
        payload = {
            "location": location,
            "climate_entity": mapping[CONF_CLIMATE_ENTITY],
            "mapping_id": mapping[CONF_MAPPING_ID],
            "mode": mode,
            "target_temp": temp,
            "active_event": active.summary if active else None,
            "event_start": active.start.isoformat() if active else None,
            "event_end": active.end.isoformat() if active else None,
            "next_event": nxt.summary if nxt else None,
            "reapply": reapply,
        }
        self.hass.bus.async_fire(EVENT_TRANSITION, payload)

        if not merged_entry_data(self.entry).get(CONF_NOTIFY_TRANSITIONS, True):
            return
        if mode == "komfort":
            til = f" til {active.summary}" if active else ""
            slutt = (
                f" (slutter {active.end.astimezone(self._tz):%H:%M})"
                if active
                else ""
            )
            msg = f"🔥 Varmen er skrudd PÅ på {location} ({temp:.1f} °C){til}{slutt}."
            tittel = f"Kirkevarme: {location} på"
        else:
            nxt_txt = (
                f" Neste: {nxt.summary} {nxt.start.astimezone(self._tz):%d.%m kl. %H:%M}."
                if nxt
                else " Ingen kommende arrangementer i feeden."
            )
            msg = f"❄️ Varmen er skrudd NED på {location} ({temp:.1f} °C).{nxt_txt}"
            tittel = f"Kirkevarme: {location} ned"

        # Samme notification_id per sted → kortet oppdateres i stedet for å dupliseres
        self.hass.async_create_task(
            self.hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "title": tittel,
                    "message": msg,
                    "notification_id": f"church_heating_{mapping[CONF_MAPPING_ID]}",
                },
                blocking=False,
            )
        )

        # Push til alle registrerte companion apps (mobile_app_*-tjenester).
        # Tag per sted → varselet erstatter seg selv på telefonen (som
        # notification_id gjør for kortet i UI-en).
        tag = f"church_heating_{mapping[CONF_MAPPING_ID]}"
        mobile_targets = [
            name
            for name in self.hass.services.async_services().get("notify", {})
            if name.startswith("mobile_app_")
        ]
        for target in mobile_targets:
            self.hass.async_create_task(
                self.hass.services.async_call(
                    "notify",
                    target,
                    {"title": tittel, "message": msg, "data": {"tag": tag}},
                    blocking=False,
                )
            )
        if not mobile_targets:
            _LOGGER.debug(
                "%s: ingen companion apps registrert — push hoppet over",
                self.entry.title,
            )

    @property
    def _tz(self):
        return dt_util.DEFAULT_TIME_ZONE

    @callback
    def _schedule_next(
        self, next_change: datetime | None, now: datetime
    ) -> None:
        """Planlegg nøyaktig gjenberegning ved neste modusskifte."""
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None
        if next_change is None:
            return
        delay = (next_change - now).total_seconds() + 2
        if delay <= 0:
            delay = 2
        # Timeroverløp: datetime-maks er uendelig langt unna i praksis,
        # men loop.call_later begrenser til ~68 år — godt nok.
        self._unsub_timer = async_call_later(
            self.hass, delay, self._async_timer_fired
        )

    @callback
    def _async_timer_fired(self, _now) -> None:
        self._unsub_timer = None
        self.hass.async_create_task(self.recalculate())

    @callback
    def async_force_recalc(self) -> None:
        self.hass.async_create_task(self.recalculate())

    async def async_shutdown(self) -> None:
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None
        await super().async_shutdown()


class UpdateFailed(Exception):
    """Feil ved henting av feed."""
