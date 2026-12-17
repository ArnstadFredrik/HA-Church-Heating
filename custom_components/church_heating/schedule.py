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
    delay_off_minutes: float = 0.0,
) -> dict:
    """Beregn ønsket tilstand for ett sted akkurat nå.

    Returnerer dict med:
      mode            — 'komfort' eller 'øko'
      target_temp     — ønsket setpunkt nå
      active_events   — hendelser som varer nå (innenfor vinduet)
      current_event   — tidligste aktive hendelse (None hvis øko)
      next_event      — neste kommende hendelse (None hvis ingen)
      next_change     — datetime for neste planlagte skifte (None hvis ukjent)

    delay_off_minutes: ettervarme — komfort beholdes så lenge etter
    arrangementslutt (0 = øko straks hendelsen er over).
    """
    lead = timedelta(hours=lead_hours)
    ettervarme = timedelta(minutes=delay_off_minutes)
    relevant = relevant_events(events, mapping_location)

    active = [e for e in relevant if e.start - lead <= now < e.end + ettervarme]
    upcoming = [e for e in relevant if e.end + ettervarme > now and e not in active]

    if active:
        # Flere overlappende hendelser: varm til den SISTE slutter (+ ettervarme)
        end = max(e.end for e in active) + ettervarme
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


def evaluate_reported(
    expected_mode: str | None,
    expected_temp: float | None,
    pending: tuple[float, datetime] | None,
    reported_temp: float | None,
    reported_hvac: str | None,
    now: datetime,
    grace_seconds: float = 900,
) -> tuple[bool, tuple[float, datetime] | None]:
    """Vurder rapportert klimatilstand mot det vi kommanderte.

    Returnerer (external_change, ny_pending).

    - pending = (forventet temp, tidsstempel) etter vår egen kommando:
      rapporter som matcher bekrefter og tømmer; avvik innenfor
      grace-vinduet behandles som ekko/overføring og ignoreres; etter
      utløp tømmes pending og fremtidige avvikelser telles som eksterne.
    - Uten pending: avvik i setpunkt, eller hvac 'off' (frostvern borte!),
      er en ekstern endring.
    """
    delta = 0.05
    if pending is not None:
        ptemp, pts = pending
        if reported_temp is not None and abs(reported_temp - ptemp) < delta:
            return False, None  # vår kommando bekreftet
        if (now - pts).total_seconds() < grace_seconds:
            return False, pending  # fortsatt i overføring — ignorer
        return False, None  # vinduet utløp — ignorer denne, følgende telles

    if expected_temp is None:
        return False, None
    if reported_temp is not None and abs(reported_temp - expected_temp) >= delta:
        return True, None
    if reported_hvac == "off":
        return True, None  # thermostaten er skrudd helt av — alltid verdt å varsle
    return False, None


def valid_stored_states(
    stored: dict | None, now: datetime, max_age_seconds: float
) -> dict[str, tuple[str, float]]:
    """Filtrer persistert last_applied: dropp ødelagte og for gamle oppføringer.

    Brukes ved oppstart for å gjenopprette «siste kommanderte tilstand» —
    hvis ønsket tilstand ved oppstart er lik den persisterte (og den ikke
    er for gammel), skal det INGEN modusskifte-varsel.
    """
    out: dict[str, tuple[str, float]] = {}
    for entity_id, rec in (stored or {}).items():
        try:
            ts = datetime.fromisoformat(rec["ts"])
            mode = rec["mode"]
            temp = float(rec["temp"])
        except (KeyError, TypeError, ValueError):
            continue
        if ts.tzinfo is None:
            continue
        if (now - ts).total_seconds() <= max_age_seconds:
            out[entity_id] = (mode, temp)
    return out


def estimate_heating_minutes(
    points: list[dict] | None, outdoor_now: float | None
) -> float | None:
    """Estimert minutter til komforttemp, basert på innsamlede målinger.

    points: dicts med duration_min (float) og valgfri outdoor_temp (float).
    outdoor_avg (økt-gjennomsnitt fra vær-historikk) brukes fremfor
    outdoor_temp (snapshot ved start) når den finnes.
    Målinger der målet ikke ble nådd (reached=False) utelater — varigheten
    deres er avkortet og vil underdrive.
    - Færre enn 3 fullførte målinger → None (for lite grunnlag).
    - Med ≥3 målinger med utetemp: lineær regresjon duration = a + b·utetemp,
      evaluert ved outdoor_now. Hvis utetempene varierer mindre enn ~0,2 °C
      (sxx < 0,01) brukes gjennomsnittet.
    - Uten værdata (eller outdoor_now): gjennomsnittlig varighet.
    - Resultatet begrenses til [10, 1440] minutter.
    """
    completed = [
        p
        for p in points or []
        if p.get("duration_min") is not None and p.get("reached", True)
    ]
    if len(completed) < 3:
        return None
    durations = [p["duration_min"] for p in completed]
    with_weather = [
        (p.get("outdoor_avg", p.get("outdoor_temp")), p["duration_min"])
        for p in completed
        if p.get("outdoor_avg", p.get("outdoor_temp")) is not None
    ]
    est: float
    if outdoor_now is not None and len(with_weather) >= 3:
        n = len(with_weather)
        mx = sum(x for x, _ in with_weather) / n
        my = sum(y for _, y in with_weather) / n
        sxx = sum((x - mx) ** 2 for x, _ in with_weather)
        if sxx > 0.01:  # ellers: utetempene ~like → regresjon gir støy
            b = sum((x - mx) * (y - my) for x, y in with_weather) / sxx
            est = my + b * (outdoor_now - mx)
        else:
            est = my
    else:
        est = sum(durations) / len(durations)
    return round(min(max(est, 10.0), 1440.0), 1)
