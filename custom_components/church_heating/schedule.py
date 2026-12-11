"""Ren tidslogikk for Kirkevarme — ingen HA-importer (testbar frittstående).

Regler (bekreftet med Fredrik 2026-12-11):
- Alle hendelser på mappede steder styrer varme (ingen kategorifilter).
- Komfortvarme fra `lead_hours` før hendelsesstart til hendelsesslutt.
- Utenfor vinduet: øko/frost-temperatur (default 10 °C, konfigurerbar per sted).
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from .ics import Event

# - kommuniserer bare med stdlib-typer og Event (dataclass) — trygt å teste


def location_matches(mapping_location: str, event_location: str) -> bool:
    """Mapping-teksten er en del av hendelsens sted (case-insensitiv).

    Énveis matching (mapping ⊆ event) — 'Bakke' matcher 'Bakke kirke'
    (også 'Bakke kirke' matcher 'Bakke kirke – sal'), men et mapping kalt
    'Bakke kirke' matcher IKKE 'Bakkeveien 5'.
    """
    m = mapping_location.strip().casefold()
    e = event_location.strip().casefold()
    return bool(m) and m in e


def relevant_events(
    events: Sequence[Event], mapping_location: str
) -> list[Event]:
    return [e for e in events if location_matches(mapping_location, e.location)]


def compute_state(
    events: Sequence[Event],
    mapping_location: str,
    now: datetime,
    lead_hours: float,
    comfort_temp: float,
    eco_temp: float,
) -> dict:
    """Beregn ønsket tilstand for ett sted akkurat nå.

    Returnerer dict med:
      mode            — 'komfort' eller 'øko'
      target_temp     — ønsket setpunkt nå
      active_events   — hendelser som varer nå (innenfor vinduet)
      current_event   — tidligste aktive hendelse (None hvis øko)
      next_event      — neste kommende hendelse (None hvis ingen)
      next_change     — datetime for neste planlagte skifte (None hvis ukjent)
    """
    lead = timedelta(hours=lead_hours)
    relevant = relevant_events(events, mapping_location)

    active = [e for e in relevant if e.start - lead <= now < e.end]
    upcoming = [e for e in relevant if e.end > now and e not in active]

    if active:
        # Flere overlappende hendelser: varm til den SISTE slutter
        end = max(e.end for e in active)
        next_event = min(upcoming, key=lambda e: e.start) if upcoming else None
        next_change = end
        return {
            "mode": "komfort",
            "target_temp": comfort_temp,
            "active_events": sorted(active, key=lambda e: e.start),
            "current_event": min(active, key=lambda e: e.start),
            "next_event": next_event,
            "next_change": next_change,
        }

    if upcoming:
        nxt = min(upcoming, key=lambda e: e.start)
        return {
            "mode": "øko",
            "target_temp": eco_temp,
            "active_events": [],
            "current_event": None,
            "next_event": nxt,
            "next_change": nxt.start - lead,
        }

    return {
        "mode": "øko",
        "target_temp": eco_temp,
        "active_events": [],
        "current_event": None,
        "next_event": None,
        "next_change": None,
    }
