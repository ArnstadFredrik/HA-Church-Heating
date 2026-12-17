"""Kirkevarme — varmestyring av kirker basert på ICS-kalenderfeed.

Én config entry per feed. Sted→climate-mappings ligger i entry-data/entry-options
(leses alltid via merged_entry_data) og administreres via options flow.
"""
from __future__ import annotations

import logging

from homeassistant.components import frontend
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.typing import ConfigType
from homeassistant.const import Platform

from .coordinator import ChurchHeatingCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.CALENDAR]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Sett opp integrasjonen (YAML-konfig støttes ikke)."""
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Sett opp én feed: hent koordinator, første refresh, plattformer."""
    coordinator = ChurchHeatingCoordinator(hass, entry)
    # Gjenopprett sist kommanderte tilstand FØR første gjenberegning,
    # ellers varsler restart om en uendret tilstand
    await coordinator.async_load_last_applied()
    await coordinator.async_load_heating_data()
    await coordinator.async_config_entry_first_refresh()
    await coordinator.recalculate()

    hass.data.setdefault("church_heating", {})[entry.entry_id] = coordinator

    # Web-UI + panel + HTTP-API registreres én gang (med første entry)
    if "web_ui_registered" not in hass.data["church_heating"]:
        from .web_ui import async_setup_web_ui

        await async_setup_web_ui(hass)
        hass.data["church_heating"]["web_ui_registered"] = True

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    # Opprett/oppdater dashboardet (idempotent) etter at sensorer er lagt til
    from .dashboard import async_update_dashboard

    await async_update_dashboard(hass)
    coordinator.async_register_climate_listeners()
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Options endret → last inn hele entryet (koordinator re-leser mappings)."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Fjern entry: stopp timer, unload plattformer."""
    coordinator: ChurchHeatingCoordinator = hass.data["church_heating"].pop(
        entry.entry_id
    )
    await coordinator.async_shutdown()
    # Siste entry? Fjern panel (web-UI uten coordinator er tomt).
    coordinators = [
        v for v in hass.data["church_heating"].values()
        if isinstance(v, ChurchHeatingCoordinator)
    ]
    if not coordinators and hass.data["church_heating"].get("web_ui_registered"):
        frontend.async_remove_panel(hass, "church_heating", warn_if_unknown=False)
        hass.data["church_heating"].pop("web_ui_registered", None)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
