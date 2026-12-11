"""Minimal iCalendar-parser for VEVENT-utlesing.

Kun stdlib — ingen HA-importer, slik at modulen kan testes frittstående
(samme mønster som HA-Room-Climate sin testbare logikk).

Støtter det ChurchHub/LabOra Planner-produserer:
- linje-folding (RFC 5545 §3.1)
- DTSTART/DTEND med TZID (W. Europe Standard/Daylight Time → Europe/Oslo)
- UTC-tider ('Z')
- heldagshendelser (VALUE=DATE); DTEND på heldag er eksklusiv per RFC
- STATUS:CANCELLED filtreres ut
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import re

OSLO = ZoneInfo("Europe/Oslo")

# LabOra bruker Windows-tz-navn; de peker på samme sone for våre formål
TZID_MAP = {
    "W. Europe Standard Time": OSLO,
    "W. Europe Daylight Time": OSLO,
}


@dataclass
class Event:
    uid: str
    summary: str
    location: str
    categories: list[str]
    start: datetime  # alltid tz-aware
    end: datetime  # alltid tz-aware, eksklusiv
    all_day: bool


def unfold(raw: str) -> list[str]:
    """Fjern RFC 5545 linje-folding (fortsettelseslinjer starter med mellomrom/tab)."""
    lines: list[str] = []
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and lines:
            lines[-1] += line[1:]
        elif line:
            lines.append(line)
    return lines


def _tz_from_prop(prop: str) -> ZoneInfo:
    if "TZID=" in prop:
        m = re.search(r"TZID=([^:;]+)", prop)
        if m:
            return TZID_MAP.get(m.group(1).strip(), OSLO)
    return OSLO


def _parse_dt(value: str, prop: str) -> tuple[datetime | None, bool]:
    """Returner (aware datetime, all_day)."""
    value = value.strip()
    tz = _tz_from_prop(prop)
    if value.endswith("Z"):
        try:
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(
                tzinfo=timezone.utc
            ), False
        except ValueError:
            return None, False
    if "T" in value:
        try:
            return datetime.strptime(value, "%Y%m%dT%H%M%S").replace(tzinfo=tz), False
        except ValueError:
            return None, False
    try:
        d = datetime.strptime(value, "%Y%m%d")
        return d.replace(tzinfo=tz), True
    except ValueError:
        return None, False


def _get(props: list[tuple[str, str]], name: str) -> tuple[str, str] | None:
    for prop, value in props:
        if prop.split(";")[0].upper() == name:
            return (prop, value)
    return None


def _build_event(props: list[tuple[str, str]]) -> Event | None:
    status = _get(props, "STATUS")
    if status and status[1].strip().upper() == "CANCELLED":
        return None

    dtstart = _get(props, "DTSTART")
    if not dtstart:
        return None
    start, all_day = _parse_dt(dtstart[1], dtstart[0])
    if start is None:
        return None

    dtend = _get(props, "DTEND")
    if dtend:
        end, end_all_day = _parse_dt(dtend[1], dtend[0])
        if end is None:
            end = start + timedelta(days=1)
        elif end_all_day and not all_day:
            # Uekte: blandet formatering — behold som rapportert
            pass
        elif end_all_day and all_day:
            # DTEND på heldag er EKSKLUSIV (RFC 5545 §3.6.1) → allerede riktig
            pass
    elif all_day:
        end = start + timedelta(days=1)
    else:
        end = start + timedelta(hours=1)

    if end <= start:
        return None

    uid_pair = _get(props, "UID")
    summary_pair = _get(props, "SUMMARY")
    location_pair = _get(props, "LOCATION")
    categories_pair = _get(props, "CATEGORIES")

    return Event(
        uid=(uid_pair[1].strip() if uid_pair else ""),
        summary=(summary_pair[1].strip() if summary_pair else ""),
        location=(location_pair[1].strip() if location_pair else ""),
        categories=(
            [c.strip() for c in categories_pair[1].split(",") if c.strip()]
            if categories_pair
            else []
        ),
        start=start,
        end=end,
        all_day=all_day,
    )


def parse_events(raw: str) -> list[Event]:
    """Hent ut alle VEVENT fra en ICS-streng."""
    events: list[Event] = []
    in_event = False
    props: list[tuple[str, str]] = []
    for line in unfold(raw):
        stripped = line.strip().upper()
        if stripped == "BEGIN:VEVENT":
            in_event, props = True, []
        elif stripped == "END:VEVENT":
            in_event = False
            ev = _build_event(props)
            if ev is not None:
                events.append(ev)
        elif in_event and ":" in line:
            prop, _, value = line.partition(":")
            props.append((prop, value))
    return events
