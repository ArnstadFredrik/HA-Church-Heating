"""Ren analysemodell for oppvarmingsøkter (HA-fri, testbar).

To deler:
- extract_sessions: finn oppvarmingsøkter i en innetemp-serie (fra lokal
  lavpunkt til platå/stop) — fanger både varmestyrte og manuelle
  oppvarminger, og platået Fredrik beskriver (kirken flater ut på
  ~18-19 °C).
- estimate_minutes: estimér varighet fra nåværende innetemp til mål
  basert på klimbingsrate i 8→20-vinduet, justert mot utetemp og vind.

Rate-modell: rate = (sluttemp − maks(start, 8 °C)) / timer. Den er
korrekt også for avkortede økter (temp ved øktslutt tilsvarer varigheten),
og platåøkter gir nøyaktig den flate halen Fredrik vil modellere.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any

# Del-slices (restarts, konfig-endringer, varme oppstarter) holdes ut:
# økten må dekke denne andelen av vinduet (target − window_floor)
MIN_WINDOW_COVERAGE = 0.6

# Vinduet som skal modelleres (Fredrik: 8-10 °C → 18-19/20 °C er kritisk)
WINDOW_FLOOR = 8.0

# Sidelengde i modellestimat (timer) for vind-sammenligning


def _median(values: list[float]) -> float | None:
    vs = sorted(values)
    if not vs:
        return None
    mid = len(vs) // 2
    if len(vs) % 2:
        return vs[mid]
    return (vs[mid - 1] + vs[mid]) / 2


def extract_sessions(
    indoor: list[tuple[datetime, float | None]],
    weather: list[tuple[datetime, float | None, float | None]],
    *,
    rise_min: float = 1.0,
    min_minutes: float = 15.0,
    max_hours: float = 24.0,
    plateau_delta: float = 0.3,
    plateau_minutes: float = 90.0,
) -> list[dict[str, Any]]:
    """Finn oppvarmingsøkter i inntemp-serien.

    indoor:  [(ts, current_temperature|None), …]
    weather: [(ts, temperature|None, wind_speed|None), …]

    En økt starter ved et lavpunkt som følges av stigning og avsluttes ved:
    - platå: temp nesten uendret (≤ plateau_delta) i plateau_minutes
    - fall ≥ 0,5 °C under toppen (oppvarming skrudd av)
    - fall under startpunktet
    - maks øktid (max_hours)

    rise_min er bevisst lav (1 °C): brukeren kan selv slette feil-
    registreringer i admin-UI, så utvinningen skal være inkluderende —
    men unngår fortsatt klare feil (< 1 °C støy). Tiden fra start til
    platå registreres eksplisitt (plateau=True + duration) og er det
    viktigste signalet for estimatet.

    Returnerer dicts med nøkler som matcher heating_data-formatet:
    indoor_start, indoor_end, duration_min, outdoor_temp, wind_avg,
    plateau, kilde="historikk", _start_dt/_end_dt (datetime, fjernes av
    koordinatoren ved serialisering).
    """
    pts = sorted((ts, t) for ts, t in indoor if t is not None)
    wx = sorted((ts, t, w) for ts, t, w in weather if t is not None)

    def weather_avg(a: datetime, b: datetime) -> tuple[float | None, float | None]:
        temps = [t for ts, t, _ in wx if a <= ts <= b]
        winds = [w for ts, _, w in wx if a <= ts <= b and w is not None]
        out = round(sum(temps) / len(temps), 1) if temps else None
        wind = round(sum(winds) / len(winds), 1) if winds else None
        return out, wind

    sessions: list[dict[str, Any]] = []
    n = len(pts)
    i = 0
    while i < n - 1:
        start_ts, start_t = pts[i]
        # Lavpunkt-kandidat: neste måling høyere
        if pts[i + 1][1] <= start_t + 0.05:
            i += 1
            continue

        end_ts, end_t = start_ts, start_t
        peak_ts = start_ts
        plateau = False
        closed = False
        j = i + 1
        while j < n:
            ts_j, t_j = pts[j]
            if t_j < start_t - 0.5:
                # falt under start → økten var de siste toppen
                end_ts, end_t = peak_ts, end_t
                closed = True
                break
            if (ts_j - start_ts).total_seconds() > max_hours * 3600:
                closed = True
                break
            if t_j > end_t:
                end_ts, end_t, peak_ts = ts_j, t_j, ts_j
            # fall etter toppen: oppvarming avsluttet
            if end_t - start_t >= rise_min and t_j < end_t - 0.5:
                end_ts, end_t = peak_ts, end_t
                closed = True
                break
            # platå: nesten uendret temp lenge etter toppen
            if (
                end_t - start_t >= rise_min
                and (ts_j - peak_ts).total_seconds() >= plateau_minutes * 60
                and t_j >= end_t - plateau_delta
            ):
                end_ts, end_t = peak_ts, end_t
                plateau = True
                closed = True
                break
            j += 1

        if not closed:
            # serien slutter midt i en stigning — bruk siste topp
            end_ts, end_t = peak_ts, end_t
            closed = True

        duration_min = (end_ts - start_ts).total_seconds() / 60
        rise = end_t - start_t
        if rise < rise_min or duration_min < min_minutes:
            i = max(j, i + 1)
            continue

        out_avg, wind_avg = weather_avg(start_ts, end_ts)
        sessions.append(
            {
                "_start_dt": start_ts,
                "_end_dt": end_ts,
                "indoor_start": start_t,
                "indoor_end": end_t,
                "duration_min": round(duration_min, 1),
                "outdoor_temp": out_avg,
                "wind_avg": wind_avg,
                "plateau": plateau,
                "kilde": "historikk",
            }
        )
        i = max(j, i + 1)
    return sessions


def estimate_minutes(
    sessions: list[dict[str, Any]] | None,
    *,
    cur_indoor: float | None,
    target: float,
    outdoor_now: float | None = None,
    wind_now: float | None = None,
    window_floor: float = WINDOW_FLOOR,
    min_window_coverage: float = MIN_WINDOW_COVERAGE,
) -> dict[str, Any] | None:
    """Estimér minutter fra cur_indoor til target basert på målte økter.

    Rate per økt = (indoor_end − max(indoor_start, window_floor)) / timer —
    klimbingsraten i det viktige vinduet. Rate justeres lineært mot utetemp
    (≥3 observasjoner med variasjon) og med vind-faktor (≥6 observasjoner).
    Målet begrenses til estimert maks-temp (median av platåtemperaturer)
    — kirken kommer sjelden høyere enn platået.

    Allerede 2 økter gir et provisorisk estimat (konfidens: lav).
    Økter må normalt dekke ≥ min_window_coverage av vinduet
    (target − window_floor) — men **platåøkter** (temp flater ut) telles
    alltid uansett dekning: tiden fra start til platå er det viktigste
    signalet, og målet begrenses til platået uansett. Del-slices uten
    platå (restarts, konfigurasjonsendringer) holdes ut.
    Returnerer None ved for lite grunnlag (<2 brukbare økter), ellers:
    minutes, modell, rate, maks_temp, grunnlag, konfidens, vind_med,
    utetemp_justert.
    """
    window_span = max(target - window_floor, 1.0)
    brukbare = []
    for s in sessions or []:
        t_start = s.get("indoor_start")
        t_end = s.get("indoor_end")
        dur = s.get("duration_min")
        if t_start is None or t_end is None or dur is None or dur < 20:
            continue
        # Platåøkter (start → platå) er primærdata; øvrige må dekke
        # hoveddelen av vinduet, ellers gir de støy
        if (
            not s.get("plateau")
            and (t_end - max(t_start, window_floor)) < min_window_coverage * window_span
        ):
            continue
        brukbare.append(s)
    if len(brukbare) < 2:
        return None

    def _konfidens(n: int) -> str:
        if n < 3:
            return "lav"
        if n < 6:
            return "middels"
        return "høy"

    plateau_ends = [s["indoor_end"] for s in brukbare if s.get("plateau")]
    maks_est = _median(plateau_ends) if len(plateau_ends) >= 2 else None
    target_eff = min(target, maks_est + 0.2) if maks_est is not None else target

    if cur_indoor is None:
        cur_indoor = window_floor
    if cur_indoor >= target_eff - 0.5:
        return {
            "minutes": 0.0,
            "modell": "vindu",
            "rate": None,
            "maks_temp": maks_est,
            "grunnlag": len(brukbare),
            "konfidens": _konfidens(len(brukbare)),
            "vind_med": False,
            "utetemp_justert": False,
        }

    obs: list[tuple[float, float | None, float | None]] = []
    for s in brukbare:
        lo = max(s["indoor_start"], window_floor)
        if s["indoor_end"] - lo < 1.0:
            continue
        rate = (s["indoor_end"] - lo) / (s["duration_min"] / 60.0)
        obs.append((rate, s.get("outdoor_temp"), s.get("wind_avg")))
    if not obs:
        return None

    rate_used = _median([r for r, _, _ in obs]) or 0.0
    out_used = False
    vind_med = False

    # Relevans-vektet rate: økter med utetemp nærmest prognosen for
    # oppvarmingsstarten veier mest (gaussisk vekt, σ = 4 °C). Brukes som
    # grunnrate når regresjonen ikke har nok grunnlag (<3 obs) — slik at
    # relevante datakilder veier tyngre enn irrelevante.
    if outdoor_now is not None:
        vektet = [(r, o) for r, o, _ in obs if o is not None]
        if vektet:
            total = 0.0
            sum_r = 0.0
            for r, o in vektet:
                w = math.exp(-((o - outdoor_now) / 4.0) ** 2)
                total += w
                sum_r += r * w
            if total > 0:
                rate_used = max(sum_r / total, 0.05)
                out_used = True

    # Lineær rate vs. utetemp (overstyrer vektingen når grunnlaget finnes)
    w_obs = [(r, o) for r, o, _ in obs if o is not None]
    if outdoor_now is not None and len(w_obs) >= 3:
        xs = [o for _, o in w_obs]
        ys = [r for r, _ in w_obs]
        mx = sum(xs) / len(xs)
        my = sum(ys) / len(ys)
        sxx = sum((x - mx) ** 2 for x in xs)
        if sxx > 0.01:
            b = sum((x - mx) * (y - my) for x, y in w_obs) / sxx
            rate_used = max(my + b * (outdoor_now - mx), 0.05)
            out_used = True

    # Vind-faktor: forhold median rate ved lav vind vs. høy vind, klemt [0.75, 1.25]
    wind_obs = [(r, w) for r, _, w in obs if w is not None]
    if len(wind_obs) >= 6 and wind_now is not None:
        ws = [w for _, w in wind_obs]
        if max(ws) - min(ws) > 0.5:
            wind_split = _median(ws) or 0.0
            r_lave = [r for r, w in wind_obs if w <= wind_split]
            r_hoye = [r for r, w in wind_obs if w > wind_split]
            if r_lave and r_hoye:
                f = (_median(r_lave) or 0) / max(_median(r_hoye) or 1e-9, 1e-9)
                f = min(max(f, 0.75), 1.25)
                if wind_now > wind_split and f > 0:
                    rate_used = max(rate_used / f, 0.05)
                    vind_med = True
                elif wind_now < wind_split:
                    rate_used = max(rate_used * f, 0.05)
                    vind_med = True

    minutes = (target_eff - cur_indoor) / rate_used * 60.0
    minutes = round(min(max(minutes, 10.0), 2160.0), 1)
    return {
        "minutes": minutes,
        "modell": "vindu",
        "rate": round(rate_used, 2),
        "maks_temp": maks_est,
        "grunnlag": len(brukbare),
        "konfidens": _konfidens(len(brukbare)),
        "vind_med": vind_med,
        "utetemp_justert": out_used,
    }


def wind_note() -> str:
    """Hjelpetekst (brukes i attributter/README)."""
    return (
        "Vind-faktoren er en heuristikk: forholdet mellom klimbingsrate ved "
        "lav og høy vind, klemt til ±25 %."
    )


assert math  # hold importen eksplisitt for fremtidig bruk
