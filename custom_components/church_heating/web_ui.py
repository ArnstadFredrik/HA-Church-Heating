"""Oppsett av web-UI (statisk www + iframe-panel) for Kirkevarme.

Registreres én gang (med første entry), følger samme mønster som
samsung-frametv-artchanger: statiske filer under /church_heating/www,
panel i sidepanelet og HTTP-API under /api/church_heating/.
"""
from __future__ import annotations

from pathlib import Path

from homeassistant.components import frontend
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from . import http as church_heating_http

PANEL_URL_PATH = "church_heating"
PANEL_TITLE = "Kirkevarme-admin"
PANEL_ICON = "mdi:radiator"


async def async_setup_web_ui(hass: HomeAssistant) -> None:
    """Registrer statiske filer, sidepanel og HTTP-views (én gang)."""
    www_dir = Path(__file__).parent / "www"
    await hass.http.async_register_static_paths(
        [StaticPathConfig(f"/{PANEL_URL_PATH}/www", str(www_dir), cache_headers=False)]
    )
    frontend.async_register_built_in_panel(
        hass,
        component_name="custom",
        frontend_url_path=PANEL_URL_PATH,
        sidebar_title=PANEL_TITLE,
        sidebar_icon=PANEL_ICON,
        require_admin=False,
        config={
            "_panel_custom": {
                "name": "church-heating-admin-panel",
                "embed_iframe": True,
                "module_url": f"/{PANEL_URL_PATH}/www/panel.js",
                "url_path": f"/{PANEL_URL_PATH}/www/index.html",
                "sidebar_title": PANEL_TITLE,
                "sidebar_icon": PANEL_ICON,
            }
        },
    )
    church_heating_http.async_register_http_views(hass)
