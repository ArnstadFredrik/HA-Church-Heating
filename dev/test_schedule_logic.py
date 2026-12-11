"""Frittstående tester for Kirkevarme-logikk (ingen HA-instans kreves).

Kjør: python3 dev/test_schedule_logic.py
Laster ics.py + schedule.py fra custom_components/church_heating via en
dummy-pakke i sys.modules (relativ import fungerer da), samme mønster
som HA-Room-Climate sin dev-test.
"""
from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path
import sys
import types

REPO = Path(__file__).resolve().parent.parent
COMPONENT_DIR = REPO / "custom_components" / "church_heating"

# --- last komponenten som ekte pakke uten HA ---
pkg = types.ModuleType("church_heating")
pkg.__path__ = [str(COMPONENT_DIR)]
sys.modules["church_heating"] = pkg


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"church_heating.{name}", COMPONENT_DIR / f"{name}.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"church_heating.{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


ics = _load("ics")
schedule = _load("schedule")

OSLO = ics.OSLO
FAILURES = []


def check(label: str, cond: bool):
    print(("  OK  " if cond else "  FEIL") + f"  {label}")
    if not cond:
        FAILURES.append(label)


def ev(start, end, location, summary="Test", all_day=False):
    return ics.Event(
        uid="x",
        summary=summary,
        location=location,
        categories=[],
        start=start,
        end=end,
        all_day=all_day,
    )


def t(h, m=0):
    return datetime(2026, 12, 13, h, m, tzinfo=OSLO)


# ---------- location_matches ----------
print("location_matches:")
check("eksakt", schedule.location_matches("Bakke kirke", "Bakke kirke"))
check("delstreng (mapping ⊆ event)", schedule.location_matches("Bakke", "Bakke kirke"))
check("case-insensitiv", schedule.location_matches("bakke KIRKE", "bakke kirke"))
check("hva som helst matcher ikke tomt sted", not schedule.location_matches("Bakke", ""))
check("tomt mapping matcher ikke", not schedule.location_matches("", "Bakke kirke"))
check("énveis: event ⊆ mapping matcher IKKE", not schedule.location_matches("Bakke kirke – hovedsal", "Bakke"))

# ---------- compute_state ----------
print("compute_state:")
gudtjeneste = ev(t(17), t(18), "Gyland kirke", "Gudstjeneste")

s = schedule.compute_state([gudtjeneste], "Gyland kirke", t(16), 2.0, 21.0, 10.0)
check("2t før start → komfort", s["mode"] == "komfort" and s["target_temp"] == 21.0)
check("neste skifte = hendelsesslutt", s["next_change"] == t(18))

s = schedule.compute_state([gudtjeneste], "Gyland kirke", t(14, 59), 2.0, 21.0, 10.0)
check("2t+1s før start → øko", s["mode"] == "øko" and s["target_temp"] == 10.0)
check("neste skifte = start minus lead", s["next_change"] == t(15))

s = schedule.compute_state([gudtjeneste], "Gyland kirke", t(18, 0, 1) if False else t(18, 1), 2.0, 21.0, 10.0)
check("etter slutt → øko", s["mode"] == "øko")

s = schedule.compute_state([gudtjeneste], "Bakke kirke", t(16), 2.0, 21.0, 10.0)
check("annet sted → øko, ingen neste", s["mode"] == "øko" and s["next_change"] is None)

# overlappende hendelser: varm til den sist slutter
konsert = ev(t(19), t(21), "Bakke kirke", "Julekonsert")
lang = ev(t(19, 30), t(22), "Bakke kirke", "Bygging etter konsert")
s = schedule.compute_state([konsert, lang], "Bakke", t(20), 2.0, 21.0, 10.0)
check("overlap → komfort", s["mode"] == "komfort")
check("overlap → neste skifte = sist slutt", s["next_change"] == t(22))

# hendelse pågår allerede når lead-vinduet åpner for neste
morgen = ev(t(8), t(10), "Gyland kirke", "Skolegudstjeneste")
s = schedule.compute_state([morgen, gudtjeneste], "Gyland", t(9), 2.0, 21.0, 10.0)
check("aktiv hendelse + kommende → komfort nå", s["mode"] == "komfort")

# ---------- ics parsing mot ekte ChurchHub-feed ----------
print("ics.parse_events (ekte feed):")
raw = (REPO / "dev" / "sample_feed.ics").read_text(encoding="utf-8")
events = ics.parse_events(raw)
# 53 VEVENT i feeden minus 4 null-lengde-hendelser (3× Tekstgjennomgang,
# 1× PRIVATE) som droppes — en hendelse uten varighet varmer ingenting
check("49 hendelser parseres (4 null-lengde filtreres)", len(events) == 49)

bakke = [e for e in events if schedule.location_matches("Bakke kirke", e.location)]
check("9 hendelser på Bakke kirke", len(bakke) == 9)

julekonsert = next(e for e in events if e.summary == "Julekonsert")
check(
    "TZID-tid tolket som Europe/Oslo (10.12 19:00)",
    julekonsert.start.utcoffset() == timedelta(hours=1)
    and julekonsert.start == datetime(2026, 12, 10, 19, 0, tzinfo=OSLO),
)

tjenesteuke = next(e for e in events if e.summary == "Tjenesteuke Fredrik")
check("heldagshendelse flagget", tjenesteuke.all_day)
check(
    "heldag DTSTART + timet DTEND (05.12 → 11.12 00:30)",
    tjenesteuke.start == datetime(2026, 12, 5, 0, 0, tzinfo=OSLO)
    and tjenesteuke.end == datetime(2026, 12, 11, 0, 30, tzinfo=OSLO),
)

tomme = [e for e in events if e.location == ""]
check("27 hendelser uten sted beholdes (filtreres i schedule)", len(tomme) == 27)

# komfortvindu for en faktisk gudstjeneste
lys = next(e for e in events if e.summary == "Lysvåken Gudstjeneste")
s = schedule.compute_state(events, "Bakke kirke", lys.start - timedelta(hours=1), 2.0, 21.0, 10.0)
check("komfort 1t før Lysvåken-gudstjeneste på Bakke", s["mode"] == "komfort")
s = schedule.compute_state(events, "Gyland", lys.start - timedelta(hours=1), 2.0, 21.0, 10.0)
check("Gyland øko samtidig som Bakke har gudstjeneste", s["mode"] == "øko")

# ---------- oppsummering ----------
print()
if FAILURES:
    print(f"{len(FAILURES)} FEIL:")
    for f in FAILURES:
        print(f" - {f}")
    sys.exit(1)
print("Alle tester bestått.")
