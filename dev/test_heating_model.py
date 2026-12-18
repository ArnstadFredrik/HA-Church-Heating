"""Tester for heating_model (ren logikk, HA-fri).

Kjør: python3 dev/test_heating_model.py
"""
from __future__ import annotations

from datetime import datetime, timedelta
import sys
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parent.parent / "custom_components" / "church_heating")
)
import heating_model as hm  # noqa: E402

FAILURES = []


def check(label: str, cond: bool):
    print(("  OK  " if cond else "  FEIL") + f"  {label}")
    if not cond:
        FAILURES.append(label)


T0 = datetime(2026, 12, 15, 6, 0)


def serie(start: float, slutt: float, timer: float, steg_min: int = 30):
    """Jevn inntemp-stigning start→slutt over timer."""
    n = int(timer * 60 / steg_min)
    return [(T0 + timedelta(minutes=i * steg_min), start + (slutt - start) * i / n) for i in range(n + 1)]


def vser(ts_liste, temp, vind=None):
    return [(ts, temp, vind) for ts in ts_liste]


# ---------- extract_sessions ----------
print("extract_sessions:")
# Økt 1: 8 → 18.5 på 6 t, deretter platå 2 t (Fredriks vintermønster)
indoor = serie(8.0, 18.5, 6.0) + [(T0 + timedelta(hours=6 + i / 4), 18.5 - 0.05 * (i % 2)) for i in range(8)]
wx_ts = [T0 + timedelta(minutes=m) for m in range(0, 8 * 60, 30)]
weather = vser(wx_ts, -5.0, 3.0)
sess = hm.extract_sessions(indoor, weather)
check("fant 1 økt", len(sess) == 1)
s = sess[0]
check("indoor_start ≈ 8", abs(s["indoor_start"] - 8.0) < 0.3)
check("indoor_end ≈ 18.5 (topp, ikke platåmålingene)", abs(s["indoor_end"] - 18.5) < 0.3)
check("duration ≈ 360 min (avsluttet på toppen)", 330 <= s["duration_min"] <= 380)
check("plateau=True", s["plateau"] is True)
check("utetemp-snitt -5", s["outdoor_temp"] == -5.0)
check("vind-snitt 3", s["wind_avg"] == 3.0)
check("kilde=historikk", s["kilde"] == "historikk")

# Fall etter topp (ingen platå): oppvarming 8→16 på 3 t, deretter fall
indoor2 = serie(8.0, 16.0, 3.0, steg_min=15) + [(T0 + timedelta(hours=3 + i / 4), 16.0 - i * 0.5) for i in range(1, 6)]
sess2 = hm.extract_sessions(indoor2, [])
check("økt 2 funnet", len(sess2) == 1)
check("økt 2: topp 16, plateau=False", sess2[0]["indoor_end"] == 16.0 and sess2[0]["plateau"] is False)

# Manuell oppvarming fanges likt (ingen filter på årsak — samme serie)
check("manuell økt = samme utvinning", sess2[0]["kilde"] == "historikk")

# Ingen økt i flat serie
flat = [(T0 + timedelta(minutes=m), 10.0) for m in range(0, 600, 30)]
check("flat serie → ingen økter", hm.extract_sessions(flat, []) == [])

# For kort stigning (< rise_min på 1 °C) ignoreres
liten = [(T0 + timedelta(minutes=30 * i), 10.0 + 0.1 * i) for i in range(10)]
check("stigning < 1 °C ignoreres (støy)", hm.extract_sessions(liten, []) == [])

# Liten men ekte stigning (1,35 °C over 2,25 t) fanges — inkluderende mining
liten_ok = [(T0 + timedelta(minutes=15 * i), 16.0 + 0.15 * i) for i in range(10)]
sess_liten = hm.extract_sessions(liten_ok, [])
check("stigning 1,35 °C fanges (inkluderende mining)", len(sess_liten) == 1 and abs(sess_liten[0]["indoor_start"] - 16.0) < 0.3)

# Moderne stigning (2-3 °C) — varm etterfølgende oppvarming — fanges
varm = [(T0 + timedelta(minutes=30 * i), 16.0 + 0.2 * i) for i in range(12)]
sess_varm = hm.extract_sessions(varm, [])
check("stigning 2,2 °C fanges (varm etterfølgende økt)", len(sess_varm) == 1 and abs(sess_varm[0]["indoor_start"] - 16.0) < 0.3)

# ---------- estimate_minutes ----------
print("estimate_minutes:")
# Tre økter: kald ute → treg, mild ute → rask. Rate = (18.5-8)/timer
økter = [
    {"indoor_start": 8.0, "indoor_end": 18.5, "duration_min": 360.0, "outdoor_temp": -10.0, "wind_avg": 2.0, "plateau": True},
    {"indoor_start": 8.0, "indoor_end": 18.5, "duration_min": 270.0, "outdoor_temp": 0.0, "wind_avg": 2.0, "plateau": True},
    {"indoor_start": 8.0, "indoor_end": 18.5, "duration_min": 180.0, "outdoor_temp": 10.0, "wind_avg": 2.0, "plateau": True},
]
r = hm.estimate_minutes(økter, cur_indoor=8.0, target=21.0, outdoor_now=-10.0, wind_now=2.0)
check("modell finnes", r is not None)
check("modell=vindu", r["modell"] == "vindu")
check("maks_temp ≈ 18.5 (platå-median)", abs(r["maks_temp"] - 18.5) < 0.01)
# target_eff = min(21, 18.7) = 18.7 → (18.7-8)/rate(-10)
# rate(-10): regressjon rate vs utetemp: rater = 10.5/6, 10.5/4.5, 10.5/3 = 1.75, 2.333, 3.5
# lineær gjennom punktene: rate = 3.5 + (u-10)*(2.333-3.5)/10 → ved -10: 3.5 - 1.167*2 ≈ 2.13 (avrundet)
forventet = (18.7 - 8.0) / r["rate"] * 60
check("minutes = (18.7-8)/rate*60 (±1 min pga rate-avrunding)", abs(r["minutes"] - forventet) <= 1.0)
check("utetemp_justert=True", r["utetemp_justert"] is True)
check("grunnlag=3", r["grunnlag"] == 3)

# Allerede på nivå → 0 min
r0 = hm.estimate_minutes(økter, cur_indoor=18.8, target=21.0, outdoor_now=0.0, wind_now=2.0)
check("over platå → 0 min", r0["minutes"] == 0.0)

# Under 3 økter → provisorisk estimat (konfidens lav)
r2 = hm.estimate_minutes(
    [økter[0], økter[1]], cur_indoor=8.0, target=21.0, outdoor_now=0.0, wind_now=2.0
)
check("2 økter → provisorisk estimat (konfidens lav)", r2 is not None and r2["konfidens"] == "lav")
check("1 økt → None", hm.estimate_minutes(økter[:1], cur_indoor=8.0, target=21.0) is None)
check("konfidens stiger med grunnlag", hm.estimate_minutes(
    økter + [dict(økter[0]), dict(økter[1]), dict(økter[2]), dict(økter[0])],
    cur_indoor=8.0, target=21.0,
)["konfidens"] == "høy")

# Vind-faktor: rask ved lav vind, treg ved høy vind
økter_vind = [
    {"indoor_start": 8.0, "indoor_end": 18.0, "duration_min": 240.0, "outdoor_temp": 0.0, "wind_avg": 1.0, "plateau": True},
    {"indoor_start": 8.0, "indoor_end": 18.0, "duration_min": 240.0, "outdoor_temp": 0.0, "wind_avg": 1.5, "plateau": True},
    {"indoor_start": 8.0, "indoor_end": 18.0, "duration_min": 240.0, "outdoor_temp": 0.0, "wind_avg": 2.0, "plateau": True},
    {"indoor_start": 8.0, "indoor_end": 18.0, "duration_min": 360.0, "outdoor_temp": 0.0, "wind_avg": 9.0, "plateau": True},
    {"indoor_start": 8.0, "indoor_end": 18.0, "duration_min": 360.0, "outdoor_temp": 0.0, "wind_avg": 9.5, "plateau": True},
    {"indoor_start": 8.0, "indoor_end": 18.0, "duration_min": 360.0, "outdoor_temp": 0.0, "wind_avg": 10.0, "plateau": True},
]
r_lave = hm.estimate_minutes(økter_vind, cur_indoor=8.0, target=19.0, outdoor_now=0.0, wind_now=1.0)
r_hoye = hm.estimate_minutes(økter_vind, cur_indoor=8.0, target=19.0, outdoor_now=0.0, wind_now=10.0)
check("vind_med=True ved vinddata", r_lave["vind_med"] is True and r_hoye["vind_med"] is True)
check("høy vind → lengre tid", r_hoye["minutes"] > r_lave["minutes"])

# Uten vindnow → ingen vindjustering
r_uv = hm.estimate_minutes(økter_vind, cur_indoor=8.0, target=19.0, outdoor_now=0.0, wind_now=None)
check("uten wind_now → vind_med=False", r_uv["vind_med"] is False)

# gammelt format (kun outdoor_temp, ingen indoor_end) gir ikke grunnlag
gamle = [{"outdoor_temp": 0.0, "duration_min": 300.0, "reached": True}] * 5
check("punkter uten indoor_end hoppes over", hm.estimate_minutes(gamle, cur_indoor=8.0, target=21.0) is None)

# Del-slices (restarts/konfig-endringer) holdes ut av grunnlaget
delslices = [
    {"indoor_start": 7.2, "indoor_end": 19.0, "duration_min": 1318.1, "outdoor_temp": 2.6, "wind_avg": 18.3, "plateau": False},
    {"indoor_start": 8.1, "indoor_end": 10.6, "duration_min": 88.0, "outdoor_temp": 6.2, "wind_avg": 15.2, "plateau": False},
    {"indoor_start": 12.2, "indoor_end": 14.6, "duration_min": 137.5, "outdoor_temp": 4.6, "wind_avg": 4.4, "plateau": False},
]
r_slice = hm.estimate_minutes(delslices, cur_indoor=8.0, target=21.0, outdoor_now=3.0, wind_now=5.0)
check("1 full økt + 2 del-slices → None (del-slices holdes ut)", r_slice is None)
check("grunnlaget teller kun full-vindus-økter", hm.estimate_minutes(
    delslices + [{"indoor_start": 6.0, "indoor_end": 18.0, "duration_min": 300.0, "outdoor_temp": 0.0, "wind_avg": 5.0, "plateau": True}],
    cur_indoor=8.0, target=21.0,
)["grunnlag"] == 2)

# Platåøkter telles alltid uansett dekning: start→platå er primærsignalet
plataa_lav = [
    {"indoor_start": 16.0, "indoor_end": 18.5, "duration_min": 120.0, "outdoor_temp": -3.0, "wind_avg": 6.0, "plateau": True},
    {"indoor_start": 17.0, "indoor_end": 18.5, "duration_min": 90.0, "outdoor_temp": -2.0, "wind_avg": 5.0, "plateau": True},
    {"indoor_start": 8.1, "indoor_end": 10.6, "duration_min": 88.0, "outdoor_temp": 6.2, "wind_avg": 15.2, "plateau": False},
]
r_pl = hm.estimate_minutes(plataa_lav, cur_indoor=8.0, target=21.0, outdoor_now=-2.0, wind_now=5.0)
check("platåøkter telles uansett dekning (maks ≈ 18,5)", r_pl is not None and abs(r_pl["maks_temp"] - 18.5) < 0.01)
check("del-slice uten platå holdes fortsatt ute", r_pl["grunnlag"] == 2)

# Relevans-vektet rate: med <3 obs skal økten nærmest prognosens utetemp
# veie tyngst (her: +10-gradersøkten veier, -10-økten nesten ikke)
import math as _math
rel_a = {"indoor_start": 8.0, "indoor_end": 18.0, "duration_min": 600.0, "outdoor_temp": -10.0, "wind_avg": 5.0}  # rate 1,0
rel_b = {"indoor_start": 8.0, "indoor_end": 18.0, "duration_min": 300.0, "outdoor_temp": 10.0, "wind_avg": 5.0}   # rate 2,0
r_rel = hm.estimate_minutes([rel_a, rel_b], cur_indoor=8.0, target=21.0, outdoor_now=9.0)
w_a = _math.exp(-((-10.0 - 9.0) / 4.0) ** 2)
w_b = _math.exp(-((10.0 - 9.0) / 4.0) ** 2)
forventet_rate = (1.0 * w_a + 2.0 * w_b) / (w_a + w_b)
forventet_min = round(min(max((21.0 - 8.0) / forventet_rate * 60.0, 10.0), 2160.0), 1)
check("relevans-vektet rate: nær-prognose-økt dominerer", r_rel is not None and abs(r_rel["rate"] - forventet_rate) < 0.1 and abs(r_rel["minutes"] - forventet_min) < 2)
check("relevans-vektet: skarp vinterøkt alene gir lavere rate", hm.estimate_minutes(
    [rel_a, rel_b], cur_indoor=8.0, target=21.0, outdoor_now=-10.0
)["rate"] < r_rel["rate"])

# ---------- oppsummering ----------
print()
if FAILURES:
    print(f"{len(FAILURES)} FEIL:")
    for f in FAILURES:
        print(f" - {f}")
    sys.exit(1)
print("Alle heating_model-tester bestått.")
