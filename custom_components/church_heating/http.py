"""HTTP API + statisk web-UI for Kirkevarme-administrasjon.

Samme mønster som samsung-frametv-artchanger: aiohttp-views på hass.http
(krever innlogging i HA) + statiske filer under /church_heating/www +
iframe-panel i sidepanelet.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CLIMATE_ENTITY,
    CONF_COMFORT_TEMP,
    CONF_DELAY_OFF_MINUTES,
    CONF_ECO_TEMP,
    CONF_LEAD_HOURS,
    CONF_LOCATION,
    CONF_MAPPING_ID,
    CONF_MAPPINGS,
    CONF_NOTIFY_TRANSITIONS,
    CONF_OFFLINE_GRACE_MINUTES,
    CONF_UPDATE_INTERVAL,
    CONF_WEATHER_ENTITY,
    DOMAIN,
    merged_entry_data,
)
from .coordinator import ChurchHeatingCoordinator
from .schedule import location_matches

_LOGGER = logging.getLogger(__name__)

BASE_URL = "/api/church_heating"


def _coordinator(request: web.Request, entry_id: str) -> ChurchHeatingCoordinator | None:
    hass: HomeAssistant = request.app["hass"]
    coordinator = hass.data.get(DOMAIN, {}).get(entry_id)
    if isinstance(coordinator, ChurchHeatingCoordinator):
        return coordinator
    return None


class ChurchHeatingDataView(HomeAssistantView):
    """Full oversikt: konfig, tilstander og alle registrerte økter."""

    url = f"{BASE_URL}/data"
    name = "api:church_heating:data"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        entries = []
        for entry_id, obj in hass.data.get(DOMAIN, {}).items():
            if not isinstance(obj, ChurchHeatingCoordinator):
                continue
            merged = merged_entry_data(obj.entry)
            mappings = []
            for m in merged.get(CONF_MAPPINGS, []):
                mappings.append(
                    {
                        "mid": m[CONF_MAPPING_ID],
                        "location": m[CONF_LOCATION],
                        "climate": m[CONF_CLIMATE_ENTITY],
                        "weather": m.get(CONF_WEATHER_ENTITY),
                        "comfort": float(m.get(CONF_COMFORT_TEMP, 21.0)),
                        "eco": float(m.get(CONF_ECO_TEMP, 10.0)),
                        "lead_hours": float(m.get(CONF_LEAD_HOURS, 2.0)),
                        "delay_off_minutes": float(
                            m.get(CONF_DELAY_OFF_MINUTES, 60.0)
                        ),
                    }
                )
            states = []
            for m in merged.get(CONF_MAPPINGS, []):
                st = obj.states.get(m[CONF_MAPPING_ID])
                if st is None:
                    continue
                states.append(
                    {
                        "location": m[CONF_LOCATION],
                        "mode": st.get("mode"),
                        "target_temp": st.get("target_temp"),
                        "next_event": (
                            st["next_event"].summary
                            if st.get("next_event")
                            else None
                        ),
                        "next_change": (
                            st["next_change"].isoformat()
                            if st.get("next_change")
                            else None
                        ),
                    }
                )
            sessions = sorted(
                obj.heating_data,
                key=lambda p: p.get("start_ts") or "",
                reverse=True,
            )
            # Berik hver økt: stopptid + tidsbasert kalenderkobling.
            # Kirke-koblingen kommer fra location (satt ved kilden ut fra
            # klima-entitetens stedsmapping); kalender-koblingen er
            # uavhengig: arrangement som overlapper økten eller starter
            # rett etter (innen 6 t — forvarming som ble ferdig tidlig).
            events = obj.data or []
            for s in sessions:
                start = dt_util.parse_datetime(s.get("start_ts"))
                if start is None:
                    continue
                dur = s.get("duration_min") or 0
                end = start + timedelta(minutes=dur)
                s["end_ts"] = end.isoformat()
                if s.get("event"):
                    continue
                loc = s.get("location")
                if not loc:
                    continue
                kandidater = []
                for m in merged.get(CONF_MAPPINGS, []):
                    if m[CONF_LOCATION] != loc:
                        continue
                    for ev in events or []:
                        if not location_matches(m[CONF_LOCATION], ev.location or ""):
                            continue
                        # Overlapp: arrangementet ligger inne i
                        # oppvarmingsperioden (uansett retning)
                        if ev.start <= end and ev.end >= start:
                            kandidater.append((ev.start, ev))
                        # Rett etter oppvarmingen (forvarming ferdig tidlig)
                        elif end <= ev.start <= end + timedelta(hours=6):
                            kandidater.append((ev.start, ev))
                if kandidater:
                    kandidater.sort(key=lambda t: t[0])
                    _, ev = kandidater[0]
                    s["event"] = {
                        "summary": ev.summary,
                        "start": ev.start.isoformat(),
                        "end": ev.end.isoformat(),
                    }
            entries.append(
                {
                    "entry_id": entry_id,
                    "title": obj.entry.title,
                    "deleted": sorted(
                        obj.deleted_periods,
                        key=lambda d: d.get("start_ts") or "",
                        reverse=True,
                    ),
                    "update_interval_min": int(
                        merged.get("update_interval", 30)
                    ),
                    "notify_transitions": bool(
                        merged.get(CONF_NOTIFY_TRANSITIONS, True)
                    ),
                    "offline_grace_minutes": float(
                        merged.get(CONF_OFFLINE_GRACE_MINUTES, 5.0)
                    ),
                    "mappings": mappings,
                    "states": states,
                    "sessions": sessions,
                }
            )
        return web.json_response({"entries": entries})


class ChurchHeatingSettingsView(HomeAssistantView):
    """Lagre innstillinger: pr sted (temperaturer, lead, ettervarme) + feed."""

    url = f"{BASE_URL}/settings"
    name = "api:church_heating:settings"
    requires_auth = True
    methods = ["POST"]

    async def post(self, request: web.Request) -> web.Response:
        body = await request.json()
        hass: HomeAssistant = request.app["hass"]
        coordinator = _coordinator(request, body.get("entry_id"))
        if coordinator is None:
            return web.json_response({"error": "ukjent entry"}, status=404)
        entry = coordinator.entry
        merged = dict(merged_entry_data(entry))
        try:
            if "update_interval" in body:
                merged[CONF_UPDATE_INTERVAL] = int(body["update_interval"])
            if "notify_transitions" in body:
                merged[CONF_NOTIFY_TRANSITIONS] = bool(body["notify_transitions"])
            if "offline_grace_minutes" in body:
                merged[CONF_OFFLINE_GRACE_MINUTES] = float(
                    body["offline_grace_minutes"]
                )
            updates = {
                u.get("mid"): u for u in body.get("mappings", []) if u.get("mid")
            }
            new_maps = []
            for m in merged.get(CONF_MAPPINGS, []):
                u = updates.get(m[CONF_MAPPING_ID])
                if u:
                    m = {
                        **m,
                        CONF_COMFORT_TEMP: float(
                            u.get("comfort", m[CONF_COMFORT_TEMP])
                        ),
                        CONF_ECO_TEMP: float(u.get("eco", m[CONF_ECO_TEMP])),
                        CONF_LEAD_HOURS: float(
                            u.get("lead_hours", m[CONF_LEAD_HOURS])
                        ),
                        CONF_DELAY_OFF_MINUTES: float(
                            u.get(
                                "delay_off_minutes", m[CONF_DELAY_OFF_MINUTES]
                            )
                        ),
                    }
                new_maps.append(m)
            merged[CONF_MAPPINGS] = new_maps
        except (TypeError, ValueError) as err:
            return web.json_response({"error": f"ugyldige verdier: {err}"}, status=400)
        # Alternativer er den autoritative lagringen (options flow skriver dit)
        hass.config_entries.async_update_entry(entry, options=merged)
        return web.json_response(
            {"ok": True, "note": "Oppføringen lastes på nytt automatisk"}
        )


class ChurchHeatingDeletePointView(HomeAssistantView):
    """Slett ett registrert oppvarmingspunkt."""

    url = f"{BASE_URL}/delete_point"
    name = "api:church_heating:delete_point"
    requires_auth = True
    methods = ["POST"]

    async def post(self, request: web.Request) -> web.Response:
        body = await request.json()
        entry_id = body.get("entry_id")
        start_ts = body.get("start_ts")
        coordinator = _coordinator(request, entry_id)
        if coordinator is None or not start_ts:
            return web.json_response({"error": "ukjent entry eller start_ts"}, status=404)
        deleted = await coordinator.async_delete_heating_point(start_ts)
        return web.json_response({"deleted": deleted}, status=200 if deleted else 404)


class ChurchHeatingMergePointsView(HomeAssistantView):
    """Slå sammen markerte økt-deler til én registrering."""

    url = f"{BASE_URL}/merge_points"
    name = "api:church_heating:merge_points"
    requires_auth = True
    methods = ["POST"]

    async def post(self, request: web.Request) -> web.Response:
        body = await request.json()
        coordinator = _coordinator(request, body.get("entry_id"))
        ts_liste = body.get("start_ts")
        if coordinator is None or not isinstance(ts_liste, list):
            return web.json_response({"error": "ukjent entry eller start_ts"}, status=404)
        merged = await coordinator.async_merge_points(ts_liste)
        return web.json_response(
            {"merged": merged}, status=200 if merged else 400
        )


class ChurchHeatingConfirmPointView(HomeAssistantView):
    """Bekreft en registrering (rå → bekreftet) — eller tilbake til rå."""

    url = f"{BASE_URL}/confirm_point"
    name = "api:church_heating:confirm_point"
    requires_auth = True
    methods = ["POST"]

    async def post(self, request: web.Request) -> web.Response:
        body = await request.json()
        status = body.get("status") or "bekreftet"
        if status not in ("bekreftet", "rå"):
            return web.json_response({"error": "ugyldig status"}, status=400)
        coordinator = _coordinator(request, body.get("entry_id"))
        if coordinator is None or not body.get("start_ts"):
            return web.json_response({"error": "ukjent entry eller start_ts"}, status=404)
        confirmed = await coordinator.async_set_point_status(
            body["start_ts"], status
        )
        return web.json_response({"confirmed": confirmed}, status=200 if confirmed else 404)


class ChurchHeatingRestoreDeletedView(HomeAssistantView):
    """Gjenopprett en slettet periode (fjern fra slett-registret + re-mining)."""

    url = f"{BASE_URL}/restore_deleted"
    name = "api:church_heating:restore_deleted"
    requires_auth = True
    methods = ["POST"]

    async def post(self, request: web.Request) -> web.Response:
        body = await request.json()
        coordinator = _coordinator(request, body.get("entry_id"))
        if coordinator is None or not body.get("start_ts"):
            return web.json_response({"error": "ukjent entry eller start_ts"}, status=404)
        restored = await coordinator.async_restore_deleted_period(body["start_ts"])
        return web.json_response({"restored": restored}, status=200 if restored else 404)


class ChurchHeatingDeleteMinedView(HomeAssistantView):
    """Slett alle minedede økter (historikk) for én entry."""

    url = f"{BASE_URL}/delete_mined"
    name = "api:church_heating:delete_mined"
    requires_auth = True
    methods = ["POST"]

    async def post(self, request: web.Request) -> web.Response:
        body = await request.json()
        coordinator = _coordinator(request, body.get("entry_id"))
        if coordinator is None:
            return web.json_response({"error": "ukjent entry"}, status=404)
        removed = await coordinator.async_delete_mined_points()
        return web.json_response({"removed": removed})


class ChurchHeatingRecalculateView(HomeAssistantView):
    """Tving gjenberegning (ny les av feed, ny vurdering, nytt dashbord)."""

    url = f"{BASE_URL}/recalculate"
    name = "api:church_heating:recalculate"
    requires_auth = True
    methods = ["POST"]

    async def post(self, request: web.Request) -> web.Response:
        body = await request.json()
        coordinator = _coordinator(request, body.get("entry_id"))
        if coordinator is None:
            return web.json_response({"error": "ukjent entry"}, status=404)
        await coordinator.recalculate()
        return web.json_response({"ok": True})


def async_register_http_views(hass: HomeAssistant) -> None:
    hass.http.register_view(ChurchHeatingDataView())
    hass.http.register_view(ChurchHeatingSettingsView())
    hass.http.register_view(ChurchHeatingDeletePointView())
    hass.http.register_view(ChurchHeatingMergePointsView())
    hass.http.register_view(ChurchHeatingDeleteMinedView())
    hass.http.register_view(ChurchHeatingConfirmPointView())
    hass.http.register_view(ChurchHeatingRestoreDeletedView())
    hass.http.register_view(ChurchHeatingRecalculateView())
    _LOGGER.info("Kirkevarme web-API registrert på %s", BASE_URL)
