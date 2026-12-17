"""Auto-generert Lovelace-dashboard for Kirkevarme.

Samme tekniske mønster som HA-Room-Climate: Lovelace eksponerer ikke sin
DashboardsCollection via hass.data, men klassen bruker samme Store-nøkkel —
så vi instansierer vår egen, oppretter dashboard-item-et og replikerer det
lovelace selv gjør i storage_dashboard_changed().

Struktur (sections-visninger):
- Hovedside: tile per sted (status-sensoren — radiator/snofnugg-ikon) +
  oversikt over kommende arrangementer
- Én visning per sted: termostat, status/måltemp/neste endring, historikk
- Arrangementer: neste hendelse per sted i én liste
"""
from __future__ import annotations

import logging
import unicodedata
from typing import Any

from homeassistant.components import frontend
from homeassistant.components.lovelace import _register_panel
from homeassistant.components.lovelace import const as lovelace_const
from homeassistant.components.lovelace.dashboard import (
    DashboardsCollection,
    LovelaceStorage,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry

from .const import (
    CONF_CLIMATE_ENTITY,
    CONF_LOCATION,
    CONF_MAPPING_ID,
    CONF_MAPPINGS,
    CONF_WEATHER_ENTITY,
    DOMAIN,
    merged_entry_data,
)
_LOGGER = logging.getLogger(__name__)

DASHBOARD_URL_PATH = "kirke-varme"
DASHBOARD_TITLE = "Kirkevarme"
DASHBOARD_ICON = "mdi:radiator"

HOME_PATH = "hjem"
EVENTS_PATH = "arrangementer"

_SENSOR_SUFFIXES = ("status", "next_event", "target_temp", "next_change", "estimate", "heating_data", "neste_oppvarming")


def _calendar_entities(hass: HomeAssistant) -> list[str]:
    """Entity-id for kalender-entitetene (events + plan per entry)."""
    reg = entity_registry.async_get(hass)
    out: list[str] = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.disabled_by:
            continue
        for suffix in ("plan",):
            eid = reg.async_get_entity_id(
                "calendar", DOMAIN, f"{entry.entry_id}-{suffix}"
            )
            if eid:
                out.append(eid)
    return out


def _slug(text: str) -> str:
    """URL-trygt, ascii-sluget navn («Bakke kirke» → «bakke-kirke»)."""
    replaced = (
        text.replace("æ", "ae")
        .replace("ø", "o")
        .replace("å", "a")
        .replace("Æ", "ae")
        .replace("Ø", "o")
        .replace("Å", "a")
    )
    ascii_name = (
        unicodedata.normalize("NFKD", replaced).encode("ascii", "ignore").decode()
    )
    slug = "".join(ch if ch.isalnum() else "-" for ch in ascii_name.lower())
    return "-".join(part for part in slug.split("-") if part) or "sted"


def _sensor_entities(hass: HomeAssistant, entry_id: str, mid: str) -> dict[str, str]:
    """Entity-id for stedets fire sensorer (de som er opprettet)."""
    reg = entity_registry.async_get(hass)
    out: dict[str, str] = {}
    for suffix in _SENSOR_SUFFIXES:
        eid = reg.async_get_entity_id("sensor", DOMAIN, f"{entry_id}-{mid}-{suffix}")
        if eid:
            out[suffix] = eid
    return out


def _grid(*cards: dict) -> dict:
    return {"type": "grid", "cards": [c for c in cards if c]}


def _locations(hass: HomeAssistant) -> list[dict]:
    """Samle alle steder på tvers av entries med sine entiteter."""
    reg = entity_registry.async_get(hass)
    steder: list[dict] = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.disabled_by:
            continue
        for mapping in merged_entry_data(entry).get(CONF_MAPPINGS, []):
            mid = mapping[CONF_MAPPING_ID]
            sensors = _sensor_entities(hass, entry.entry_id, mid)
            climate = mapping.get(CONF_CLIMATE_ENTITY, "")
            weather = mapping.get(CONF_WEATHER_ENTITY, "")
            steder.append(
                {
                    "name": mapping[CONF_LOCATION],
                    "mid": mid,
                    "sensors": sensors,
                    # Ikke gate på hass.states — DeviReg registreres sent
                    # under oppstart, og kortene skal ligge der fra start
                    "climate": climate,
                    "weather": weather,
                }
            )
    steder.sort(key=lambda s: s["name"].casefold())
    used: set[str] = set()
    for sted in steder:
        base = _slug(sted["name"]) or "sted"
        sted["path"] = base
        n = 2
        while sted["path"] in used:
            sted["path"] = f"{base}-{n}"
            n += 1
        used.add(sted["path"])
    return steder


def _tile(sted: dict, suffix: str, name: str, **extra) -> dict | None:
    eid = sted["sensors"].get(suffix)
    if not eid:
        return None
    card = {"type": "tile", "entity": eid, "name": name, "vertical": True}
    card.update(extra)
    return card


def _build_views(hass: HomeAssistant) -> list[dict]:
    steder = _locations(hass)

    # --- Hovedside ---
    tiles = [
        {
            "type": "tile",
            "entity": sted["sensors"]["status"],
            "name": sted["name"],
            "vertical": True,
            "state_content": ["state", "current_temperature"],
            "tap_action": {
                "action": "navigate",
                "navigation_path": f"/{DASHBOARD_URL_PATH}/{sted['path']}",
            },
        }
        for sted in steder
        if sted["sensors"].get("status")
    ]
    home_sections: list[dict] = []
    if tiles:
        home_sections.append(
            _grid({"type": "heading", "heading": "Kirker"}, *tiles)
        )
    else:
        home_sections.append(
            _grid(
                {
                    "type": "heading",
                    "heading": "Ingen steder konfigurert ennå — legg til under Konfigurer på integrasjonen",
                }
            )
        )

    # Kommende arrangementer (neste-hendelse-sensorene) også på hovedsiden
    neste = [sted["sensors"]["next_event"] for sted in steder if sted["sensors"].get("next_event")]
    if neste:
        home_sections.append(
            _grid(
                {"type": "heading", "heading": "Neste arrangement"},
                {"type": "entities", "entities": neste},
            )
        )

    # Kalendervisning: feed-hendelser med varmeplan + syntetiske varmevinduer
    calendars = _calendar_entities(hass)
    if calendars:
        home_sections.append(
            _grid(
                {"type": "heading", "heading": "Kalender"},
                {"type": "calendar", "entities": calendars, "initial_view": "listWeek"},
            )
        )

    home_view = {
        "type": "sections",
        "title": "Hjem",
        "path": HOME_PATH,
        "max_columns": 2,
        "sections": home_sections,
    }

    # --- Én visning per sted (mal: Fredriks Bakke-dashboard) ---
    sted_views: list[dict] = []
    for sted in steder:
        sections: list[dict] = []
        if sted["climate"]:
            sections.append(
                _grid(
                    {
                        "type": "heading",
                        "heading": "Temperatur",
                        "heading_style": "title",
                    },
                    {
                        "type": "tile",
                        "entity": sted["climate"],
                        "vertical": False,
                        "grid_options": {"columns": "full", "rows": "auto"},
                        "features": [{"type": "target-temperature"}],
                        "features_position": "bottom",
                    },
                )
            )
        status_cards = [
            card
            for card in (
                _tile(sted, "status", "Status"),
                _tile(sted, "target_temp", "Måltemperatur"),
                _tile(sted, "next_event", "Neste arrangement"),
                _tile(sted, "next_change", "Neste endring"),
            )
            if card
        ]
        if status_cards:
            heading: dict[str, Any] = {"type": "heading", "heading": "Status"}
            if sted.get("weather"):
                heading["badges"] = [
                    {
                        "type": "entity",
                        "show_state": True,
                        "show_icon": True,
                        "entity": sted["weather"],
                        "state_content": ["name", "temperature", "wind_speed", "state"],
                    }
                ]
            sections.append(_grid(heading, *status_cards))
        oppvarming = [
            card
            for card in (
                _tile(sted, "estimate", "Estimert tid (nå)"),
                _tile(sted, "neste_oppvarming", "Neste oppvarming (prognose)"),
                _tile(sted, "heating_data", "Oppvarmingsmålinger"),
            )
            if card
        ]
        if oppvarming:
            sections.append(
                _grid({"type": "heading", "heading": "Oppvarmingstid"}, *oppvarming)
            )
        historikk_cards = []
        if sted["sensors"].get("status"):
            historikk_cards.append(
                {
                    "type": "history-graph",
                    "entities": [sted["sensors"]["status"]],
                    "hours_to_show": 24,
                }
            )
        if sted["climate"]:
            historikk_cards.append(
                {
                    "type": "history-graph",
                    "entities": [{"entity": sted["climate"]}],
                    "hours_to_show": 48,
                    "show_names": True,
                    "logarithmic_scale": False,
                    "expand_legend": False,
                }
            )
        if historikk_cards:
            sections.append(
                _grid({"type": "heading", "heading": "Historikk (24 t)"}, *historikk_cards)
            )
        sted_views.append(
            {
                "type": "sections",
                "title": sted["name"],
                "path": sted["path"],
                "subview": True,
                "max_columns": 1,
                "badges": [
                    {
                        "type": "shortcut",
                        "label": "Tilbake",
                        "icon": "mdi:arrow-left",
                        "tap_action": {
                            "action": "navigate",
                            "navigation_path": f"/{DASHBOARD_URL_PATH}/{HOME_PATH}",
                        },
                    }
                ],
                "sections": sections
                or [_grid({"type": "heading", "heading": "Ingen entiteter"})],
            }
        )

    # --- Arrangementer ---
    events_tiles = [
        {
            "type": "tile",
            "entity": sted["sensors"]["next_event"],
            "name": sted["name"],
            "vertical": True,
        }
        for sted in steder
        if sted["sensors"].get("next_event")
    ]
    events_view = {
        "type": "sections",
        "title": "Arrangementer",
        "path": EVENTS_PATH,
        "max_columns": 2,
        "badges": [
            {
                "type": "shortcut",
                "label": "Tilbake",
                "icon": "mdi:arrow-left",
                "tap_action": {
                    "action": "navigate",
                    "navigation_path": f"/{DASHBOARD_URL_PATH}/{HOME_PATH}",
                },
            }
        ],
        "sections": [
            _grid(
                {"type": "heading", "heading": "Neste arrangement per sted"},
                *events_tiles,
            )
        ]
        if events_tiles
        else [_grid({"type": "heading", "heading": "Ingen kommende arrangementer"})],
    }

    return [home_view, *sted_views, events_view]


async def async_update_dashboard(hass: HomeAssistant) -> None:
    """Opprett (ved behov) og oppdater Kirkevarme-dashboardet, idempotent."""
    lovelace_data = hass.data.get(lovelace_const.LOVELACE_DATA)
    if lovelace_data is None:
        _LOGGER.warning("Lovelace ikke lastet — hopper over dashboard-oppdatering")
        return

    store = lovelace_data.dashboards.get(DASHBOARD_URL_PATH)
    if store is None:
        collection = DashboardsCollection(hass)
        await collection.async_load()
        item = {
            "url_path": DASHBOARD_URL_PATH,
            "title": DASHBOARD_TITLE,
            "icon": DASHBOARD_ICON,
            "show_in_sidebar": True,
            "require_admin": False,
            "mode": lovelace_const.MODE_STORAGE,
            "allow_single_word": False,
        }
        try:
            created = await collection.async_create_item(item)
        except Exception as err:  # noqa: BLE001 — rapporter, ikke krasj setup
            _LOGGER.warning("Kunne ikke opprette Kirkevarme-dashboard: %s", err)
            return
        # Replikerer lovelace sin storage_dashboard_changed(CHANGE_ADDED)
        store = LovelaceStorage(hass, created)
        lovelace_data.dashboards[DASHBOARD_URL_PATH] = store
        _register_panel(
            hass, DASHBOARD_URL_PATH, lovelace_const.MODE_STORAGE, created, False
        )

    try:
        await store.async_save({"views": _build_views(hass)})
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Kunne ikke oppdatere Kirkevarme-dashboard: %s", err)
