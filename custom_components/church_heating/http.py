"""HTTP API + statisk web-UI for Kirkevarme-administrasjon.

Samme mønster som samsung-frametv-artchanger: aiohttp-views på hass.http
(krever innlogging i HA) + statiske filer under /church_heating/www +
iframe-panel i sidepanelet.
"""
from __future__ import annotations

import logging

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

from .const import (
    CONF_CLIMATE_ENTITY,
    CONF_COMFORT_TEMP,
    CONF_DELAY_OFF_MINUTES,
    CONF_ECO_TEMP,
    CONF_LEAD_HOURS,
    CONF_LOCATION,
    CONF_MAPPING_ID,
    CONF_MAPPINGS,
    CONF_WEATHER_ENTITY,
    DOMAIN,
    merged_entry_data,
)
from .coordinator import ChurchHeatingCoordinator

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
            sessions = sorted(
                obj.heating_data,
                key=lambda p: p.get("start_ts") or "",
                reverse=True,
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
            entries.append(
                {
                    "entry_id": entry_id,
                    "title": obj.entry.title,
                    "update_interval_min": int(
                        merged.get("update_interval", 30)
                    ),
                    "mappings": mappings,
                    "states": states,
                    "sessions": sessions,
                }
            )
        return web.json_response({"entries": entries})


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
    hass.http.register_view(ChurchHeatingDeletePointView())
    hass.http.register_view(ChurchHeatingDeleteMinedView())
    hass.http.register_view(ChurchHeatingRecalculateView())
    _LOGGER.info("Kirkevarme web-API registrert på %s", BASE_URL)
