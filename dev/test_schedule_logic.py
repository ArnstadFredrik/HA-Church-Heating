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

# ---------- tette arrangementer (regresjon: rapportert av Fredrik) ----------
# Scenario: gudstjeneste ons 12:00–16:00 + tor 12:00–16:00, lead 24 t.
# Fryktet feil: skru PÅ ons 12:00 (vindu for torsdagen), men skru AV
# ons 16:00 (onsdagen slutter) → torsdagen blir kald. Med union-vinduer
# skal komforten vare uavbrutt fra ti 12:00 til tor 16:00.
print("tette arrangementer (ons 12–16 + tor 12–16, lead 24 t):")
def d(day, h, m=0):
    return datetime(2026, 12, day, h, m, tzinfo=OSLO)

onsdag = ev(d(16, 12), d(16, 16), "Bakke kirke", "Konsert onsdag")
torsdag = ev(d(17, 12), d(17, 16), "Bakke kirke", "Gudstjeneste torsdag")
events2 = [onsdag, torsdag]

def state_at(day, h, m=0):
    return schedule.compute_state(events2, "Bakke", d(day, h, m), 24.0, 21.0, 10.0)

s = state_at(16, 12)  # onsdag 12:00 — vinduet for torsdagen åpner NÅ
# (24 t før tor 12:00 = ons 12:00; onsdagens eget arrangement starter samtidig)
check("ons 12:00 → komfort (vindu for torsdagen åpner)", s["mode"] == "komfort")
check("ons 12:00 → neste skifte = tor 16:00", s["next_change"] == d(17, 16))

s = state_at(15, 11, 59)
check("ti 11:59 → fortsatt øko (vinduet for onsdagen åpner ti 12:00)", s["mode"] == "øko")
check("ti 11:59 → neste skifte = ti 12:00", s["next_change"] == d(15, 12))

s = state_at(16, 11, 59)
# onsdagens eget vindu (24 t lead) åpnet ti 12:00 — torsdagens åpner nå;
# de to vinduene fletter seg → komfort løper uavbrutt ti 12:00 → tor 16:00
check("ons 11:59 → komfort (vinduene er flettet sammen)", s["mode"] == "komfort")
check(
    "ons 11:59 → neste gjenberegning ons 16:00 (modus flippes ikke: torsdag har overdratt)",
    s["next_change"] == d(16, 16),
)

for dag, label in ((16, "ons"), (17, "tor")):
    for t_ in ((12, 0), (13, 0), (16, 0), (16, 1)):
        s = state_at(dag, *t_)
        # tor 16:00/16:01 er ETTER arrangementsslutt (end er eksklusiv) → øko
        forventet = "komfort" if not (dag == 17 and t_[0] >= 16) else "øko"
        check(
            f"{label} {t_[0]:02d}:{t_[1]:02d} → {forventet} (aldri av i mellomrommet)",
            s["mode"] == forventet,
        )
        if s["mode"] == "komfort":
            check(
                f"{label} {t_[0]:02d}:{t_[1]:02d} → neste skifte = tor 16:00",
                s["next_change"] == d(17, 16),
            )

# kommandosporet: simuler koordinatoren hvert minutt — ingen øko-kommando
# mellom på og av; komfortvinduet er nøyaktig ons 12:00 → tor 16:00
sist = None
flips = []
tt = d(15, 0)
while tt < d(18, 0):
    st = schedule.compute_state(events2, "Bakke", tt, 24.0, 21.0, 10.0)
    if st["mode"] != sist:
        flips.append((tt, st["mode"]))
        sist = st["mode"]
    tt += timedelta(minutes=1)
komfort = [f for f in flips if f[1] == "komfort"]
check(
    "kommandospor: komfort kun ti 12:00 → tor 16:00 (ingen av imellom)",
    len(komfort) == 1
    and komfort[0][0] == d(15, 12)
    and flips[-1] == (d(17, 16), "øko")
    and len(flips) == 3,
)

# kortere lead med luft mellom: eco i mellomrommet er riktig
konsert = ev(d(16, 12), d(16, 16), "Gyland kirke")
morgen = ev(d(17, 9), d(17, 10), "Gyland kirke")
s = schedule.compute_state([konsert, morgen], "Gyland", d(16, 18), 2.0, 21.0, 10.0)
check("luft mellom vinduene → øko i mellomrommet (riktig)", s["mode"] == "øko")
check("øko → neste skifte = tor 07:00 (2 t før morgen)", s["next_change"] == d(17, 7))

# ---------- ekstern endring av klima-entitet (evaluate_reported) ----------
print("evaluate_reported (manuell endring):")
ti_min = d(15, 12)
ti_plus_5 = ti_min + timedelta(minutes=5)
ti_plus_20 = ti_min + timedelta(minutes=20)

# Ingen pending: rapport samsvarer med kommandert → ikke ekstern
ext, p = schedule.evaluate_reported("komfort", 21.0, None, 21.0, "heat", ti_min)
check("samsvar → ikke ekstern", not ext and p is None)

# Ingen pending: avvik i setpunkt → ekstern
ext, p = schedule.evaluate_reported("komfort", 21.0, None, 15.0, "heat", ti_min)
check("setpunkt 15 vs 21 → ekstern", ext)

# Ingen pending: hvac off → ekstern (uansett modus, frostvern borte)
ext, p = schedule.evaluate_reported("komfort", 21.0, None, 21.0, "off", ti_min)
check("hvac off i komfort → ekstern", ext)
ext, p = schedule.evaluate_reported("øko", 10.0, None, 10.0, "off", ti_min)
check("hvac off i øko → ekstern (frostvern borte)", ext)

# Ingen forventning ennå (vi har ikke kommandert) → aldri ekstern
ext, p = schedule.evaluate_reported(None, None, None, 15.0, "heat", ti_min)
check("ingen forventning → ikke ekstern", not ext)

# Pending: rapport matcher pending → bekreftet, pending tømmes
ext, p = schedule.evaluate_reported(
    "komfort", 21.0, (10.0, ti_min), 10.0, "heat", ti_plus_5
)
check("pending bekreftet → ikke ekstern, pending tømt", not ext and p is None)

# Pending: avvik innenfor grace → ekko/overføring, ignoreres, beholdes
ext, p = schedule.evaluate_reported(
    "komfort", 21.0, (10.0, ti_min), 15.0, "heat", ti_plus_5
)
check("avvik i grace-vinduet → ignoreres (ekko)", not ext and p == (10.0, ti_min))

# Pending: avvik ETTER grace → pending tømmes; denne ignoreres, neste telles
ext, p = schedule.evaluate_reported(
    "komfort", 21.0, (10.0, ti_min), 15.0, "heat", ti_plus_20
)
check("avvik etter grace → pending tømt", not ext and p is None)
ext, p = schedule.evaluate_reported("komfort", 21.0, None, 15.0, "heat", ti_plus_20)
check("nytt avvik etter utløpt vindu → ekstern", ext)

# ---------- persistert tilstand ved restart (valid_stored_states) ----------
print("valid_stored_states (restart uten ny varsel):")
naa = d(17, 12)
lagret_aksell = {
    "climate.bakke": {"mode": "øko", "temp": 10.0, "ts": (naa - timedelta(minutes=10)).isoformat()},
}
ut = schedule.valid_stored_states(lagret_aksell, naa, 24 * 3600)
check("fersk tilstand gjenopprettes", ut == {"climate.bakke": ("øko", 10.0)})

lagret_gammel = {
    "climate.bakke": {"mode": "komfort", "temp": 21.0, "ts": (naa - timedelta(hours=30)).isoformat()},
}
ut = schedule.valid_stored_states(lagret_gammel, naa, 24 * 3600)
check("tilstand eldre enn 24 t droppes (varsles på nytt)", ut == {})

ut = schedule.valid_stored_states(
    {"climate.bakke": {"mode": "øko", "temp": "ikke-tall", "ts": naa.isoformat()}},
    naa,
    24 * 3600,
)
check("korrupt oppføring droppes uten krasj", ut == {})

naiv = {"climate.bakke": {"mode": "øko", "temp": 10.0, "ts": "2026-12-11T12:00:00"}}
ut = schedule.valid_stored_states(naiv, naa, 24 * 3600)
check("naive tidsstempel (uten tz) droppes", ut == {})

ut = schedule.valid_stored_states(None, naa, 24 * 3600)
check("tom/None store → tomt resultat", ut == {})

# ---------- estimering av oppvarmingstid (grunnlag for auto-lead) ----------
print("estimate_heating_minutes:")
punkter = [
    {"outdoor_temp": 0.0, "duration_min": 120.0},
    {"outdoor_temp": 10.0, "duration_min": 90.0},
    {"outdoor_temp": 20.0, "duration_min": 60.0},
]
check("< 3 målinger → None", schedule.estimate_heating_minutes(punkter[:2], 5.0) is None)
# lineær: -3 min per °C over 10 → ved 5 °C: 105 min
check("regresjon ved 5 °C → 105 min", schedule.estimate_heating_minutes(punkter, 5.0) == 105.0)
check("regresjon ved -10 °C → 150 min", schedule.estimate_heating_minutes(punkter, -10.0) == 150.0)
check("uten utetemp → gjennomsnitt (90)", schedule.estimate_heating_minutes(punkter, None) == 90.0)
check("målinger uten værdata → gjennomsnitt", schedule.estimate_heating_minutes(
    [{"duration_min": 60.0}, {"duration_min": 60.0}, {"duration_min": 60.0}], 5.0
) == 60.0)
check("klemmes til minst 10 min", schedule.estimate_heating_minutes(
    [{"outdoor_temp": 20.0, "duration_min": 1.0},
     {"outdoor_temp": 20.1, "duration_min": 2.0},
     {"outdoor_temp": 20.2, "duration_min": 1.0}], 25.0
) == 10.0)
check("klemmes til maks 1440 min", schedule.estimate_heating_minutes(
    [{"outdoor_temp": 0.0, "duration_min": 2000.0},
     {"outdoor_temp": 1.0, "duration_min": 2000.0},
     {"outdoor_temp": 2.0, "duration_min": 2000.0}], -10.0
) == 1440.0)
check("nesten like utetemper → gjennomsnitt", schedule.estimate_heating_minutes(
    [{"outdoor_temp": 5.0, "duration_min": 60.0},
     {"outdoor_temp": 5.05, "duration_min": 62.0},
     {"outdoor_temp": 5.1, "duration_min": 64.0}], 5.0
) == 62.0)
check("reached=False utelates fra grunnlaget", schedule.estimate_heating_minutes(
    [{"outdoor_temp": 0.0, "duration_min": 120.0, "reached": False},
     {"outdoor_temp": 10.0, "duration_min": 90.0},
     {"outdoor_temp": 20.0, "duration_min": 60.0}], 5.0
) is None)
check("miks: kun reached-tellende påvirker estimat", schedule.estimate_heating_minutes(
    [{"outdoor_temp": 0.0, "duration_min": 120.0},
     {"outdoor_temp": 10.0, "duration_min": 90.0},
     {"outdoor_temp": 20.0, "duration_min": 60.0},
     {"outdoor_temp": -5.0, "duration_min": 800.0, "reached": False}], 5.0
) == 105.0)
check("outdoor_avg foretrekkes fremfor start-snapshot", schedule.estimate_heating_minutes(
    [{"outdoor_temp": 5.0, "outdoor_avg": 0.0, "duration_min": 120.0},
     {"outdoor_temp": 5.0, "outdoor_avg": 10.0, "duration_min": 90.0},
     {"outdoor_temp": 5.0, "outdoor_avg": 20.0, "duration_min": 60.0}], 0.0
) == 120.0)
check("miks av avg og snapshot fungerer", schedule.estimate_heating_minutes(
    [{"outdoor_avg": 0.0, "duration_min": 120.0},
     {"outdoor_temp": 10.0, "duration_min": 90.0},
     {"outdoor_avg": 20.0, "duration_min": 60.0}], 0.0
) == 120.0)

# ---------- delay off (ettervarme) ----------
print("compute_state med delay_off_minutes:")
arr = ev(d(10, 10), d(10, 14), "Bakke")  # onsdag 10:00–14:00

# 30 min etter slutt, 60 min ettervarme → fortsatt komfort
s = schedule.compute_state([arr], "Bakke", d(10, 14, 30), 2.0, 21.0, 10.0, 60.0)
check("ettervarme: komfort 30 min etter slutt", s["mode"] == "komfort")
# 59 min etter slutt → fortsatt komfort (end eksklusiv)
s = schedule.compute_state([arr], "Bakke", d(10, 14, 59), 2.0, 21.0, 10.0, 60.0)
check("ettervarme: komfort 59 min etter slutt", s["mode"] == "komfort")
check("next_change = slutt + ettervarme", s["next_change"] == d(10, 15, 0))
# 60 min etter slutt → øko (end eksklusiv)
s = schedule.compute_state([arr], "Bakke", d(10, 15, 0), 2.0, 21.0, 10.0, 60.0)
check("ettervarme: øko 60 min etter slutt", s["mode"] == "øko")
# 0 ettervarme → øko straks (regresjon mot tidligere oppførsel)
s = schedule.compute_state([arr], "Bakke", d(10, 14, 1), 2.0, 21.0, 10.0, 0.0)
check("ettervarme 0: øko 1 min etter slutt", s["mode"] == "øko")
# standardverdi i compute_state-signaturen er 0 (bakoverkompatibelt)
s = schedule.compute_state([arr], "Bakke", d(10, 14, 1), 2.0, 21.0, 10.0)
check("mangler parameter → ingen ettervarme (bakoverkompatibelt)", s["mode"] == "øko")
# ettervarme flettes med neste vindu: arr 10-14 + arr 14-17 (neste dag kortere gap)
arr2 = ev(d(10, 12), d(10, 16), "Bakke")  # slutter 16:00
arr3 = ev(d(10, 16, 30), d(10, 17, 30), "Bakke")  # 16:30-17:30
s = schedule.compute_state([arr2, arr3], "Bakke", d(10, 16, 10), 2.0, 21.0, 10.0, 60.0)
check("ettervarme + neste arrangement: ingen øko-bru", s["mode"] == "komfort")
check("next_change = neste slutt + ettervarme", s["next_change"] == d(10, 18, 30))
# lead-regresjon: neste vindu starter FØR ettervarmen slutter → komfort fortsetter
arr4 = ev(d(10, 15), d(10, 17), "Bakke")  # slutter 17:00
arr5 = ev(d(11, 13), d(11, 14), "Bakke")  # torsdag 13:00-14:00, lead 24h → vindu fra ons 13:00
s = schedule.compute_state([arr4, arr5], "Bakke", d(10, 17, 30), 24.0, 21.0, 10.0, 60.0)
check("ettervarme møter lead-vindu: komfort uten avbrudd", s["mode"] == "komfort")

# ---------- oppsummering ----------
print()
if FAILURES:
    print(f"{len(FAILURES)} FEIL:")
    for f in FAILURES:
        print(f" - {f}")
    sys.exit(1)
print("Alle tester bestått.")
