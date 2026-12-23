"""Koordinator for Kirkevarme: hent feed, beregn tilstand, bruk setpunkter."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from functools import partial
import logging
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant, Event, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CLIMATE_ENTITY,
    CONF_COMFORT_TEMP,
    CONF_DELAY_OFF_MINUTES,
    CONF_ECO_TEMP,
    CONF_ICS_URL,
    CONF_LEAD_HOURS,
    CONF_LOCATION,
    CONF_MAPPING_ID,
    CONF_MAPPINGS,
    CONF_NOTIFY_TRANSITIONS,
    CONF_OFFLINE_GRACE_MINUTES,
    CONF_UPDATE_INTERVAL,
    CONF_WEATHER_ENTITY,
    DEFAULT_DELAY_OFF_MINUTES,
    DEFAULT_OFFLINE_GRACE_MINUTES,
    DEFAULT_UPDATE_INTERVAL,
    DELETED_MAX_POINTS,
    EVENT_TRANSITION,
    HEATING_DATA_MAX_POINTS,
    MAX_HEATING_SESSION_SECONDS,
    merged_entry_data,
)
from .heating_model import estimate_minutes as model_estimate_minutes
from .heating_model import extract_sessions
from .ics import Event, parse_events
from .schedule import compute_state, evaluate_reported, location_matches, valid_stored_states

MANUAL_EVENT = "church_heating_manual_change"
DELIVERY_EVENT = "church_heating_delivery_issue"
PENDING_GRACE_SECONDS = 900  # 15 min overføringsvindu etter egen kommando

# Persistert siste tilstand eldre enn dette regnes som utdatert ved oppstart
# (da varsles modusen på nytt) — dvs. HA må ha vært nede lengre enn dette
LAST_APPLIED_MAX_AGE = 24 * 3600  # 24 timer

_LOGGER = logging.getLogger(__name__)


class ChurchHeatingCoordinator(DataUpdateCoordinator[list[Event]]):
    """Én koordinator per config entry (feed).

    Doble dedup-nivåer som i RoomClimateCoordinator:
      - last_applied[entity_id] = (modus, temp) — siste kommando vi sendte
      - vi leser ikke 'temperature'-attributtet som dedup-kilde: DeviReg
        rapporterer romtemperatur, ikke setpunkt, så state-sjekk ville
        gitt evige gjenforsøk.
    """

    def __init__(self, hass: HomeAssistant, entry) -> None:
        self.entry = entry
        self.last_applied: dict[str, tuple[str, float]] = {}
        self.states: dict[str, dict[str, Any]] = {}
        self.pending_apply: dict[str, tuple[float, datetime]] = {}
        self.notified_manual: dict[str, tuple[float | None, str | None]] = {}
        self.notified_delivery: dict[str, str] = {}
        self._unsub_timer: asyncio.TimerHandle | None = None
        self._unsub_climate_listeners = None
        # Persistert «sist kommanderte tilstand» — gjør at restart uten
        # reell tilstandsendring ikke varsler på nytt
        self._store = Store(hass, 1, f"church_heating.last_applied.{entry.entry_id}")
        self._store_loaded = False
        # Oppvarmingsdata for auto-lead (på sikt): fullførte målinger +
        # pågående oppvarmingsøkt per sted
        self._data_store = Store(
            hass, 1, f"church_heating.heating_data.{entry.entry_id}"
        )
        self.heating_data: list[dict[str, Any]] = []
        # Persistert register over slettede perioder: slettinger skal
        # aldri hentes inn på nytt av historikk-utvinningen
        self.deleted_periods: list[dict[str, Any]] = []
        self.heating_start: dict[str, Any] = {}
        # Grønnsgrense for utilgjengelighet: korte devismart-blipp skal
        # ikke varsle — offline_since settes ved første observerte svikt,
        # varsel først når grønnsgrensen er overskredet
        self.offline_since: dict[str, Any] = {}
        self._offline_timers: dict[str, Any] = {}
        # Historikk-utvinning: kjøres ved oppstart og deretter hver 12. time
        self._last_mine = None
        # Værprognose pr vær-entitet: {"ts": dt, "temp": float, "wind": float|None}
        self.forecasts: dict[str, list[dict[str, Any]]] = {}
        update_interval = timedelta(
            minutes=merged_entry_data(entry).get(
                CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL
            )
        )
        super().__init__(
            hass,
            _LOGGER,
            name=f"church_heating_{entry.entry_id}",
            update_interval=update_interval,
        )

    async def async_load_last_applied(self) -> None:
        """Gjenopprett sist kommanderte tilstand fra disk (ved HA-oppstart).

        Tilstander nyere enn LAST_APPLIED_MAX_AGE gjenopprettes, så første
        gjenberegning ser dem som «allerede brukt» og sender ingen varsel
        med mindre den ønskede tilstanden faktisk har endret seg.
        """
        if self._store_loaded:
            return
        self._store_loaded = True
        try:
            stored = await self._store.async_load()
        except Exception as err:  # noqa: BLE001 — korrupt fil skal ikke stoppe oppstart
            _LOGGER.warning(
                "%s: kunne ikke lese lagret tilstand (%s) — starter uten",
                self.entry.title,
                err,
            )
            return
        if not stored:
            return
        restored = valid_stored_states(stored, dt_util.now(), LAST_APPLIED_MAX_AGE)
        self.last_applied.update(restored)
        _LOGGER.debug(
            "%s: gjenopprettet %d lagrede tilstander", self.entry.title, len(restored)
        )

    async def _persist_last_applied(self) -> None:
        """Lagre sist kommanderte tilstand til disk (brukes ved restart)."""
        try:
            await self._store.async_save(
                {
                    entity_id: {
                        "mode": mode,
                        "temp": temp,
                        "ts": dt_util.now().isoformat(),
                    }
                    for entity_id, (mode, temp) in self.last_applied.items()
                }
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("%s: kunne ikke lagre tilstand: %s", self.entry.title, err)

    async def async_load_heating_data(self) -> None:
        """Gjenopprett innsamlede oppvarmingsmålinger fra disk."""
        try:
            stored = await self._data_store.async_load()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("%s: kunne ikke lese oppvarmingsdata: %s", self.entry.title, err)
            return
        raw = list((stored or {}).get("points", []))
        # Rydd degenererte punkter lagret før 0.10.1 (0-min «temp nådd»)
        points = [
            p
            for p in raw
            if not (p.get("reached") is True and (p.get("duration_min") or 0) < 5)
        ]
        # Status (rå/bekreftet) backfilles for punkter lagret før 0.14.0
        for p in points:
            if not p.get("status"):
                p["status"] = (
                    "bekreftet" if p.get("kilde") != "historikk" else "rå"
                )
        self.heating_data = list(points[-HEATING_DATA_MAX_POINTS:])
        # Slettede perioder: grunnlaget for at mining aldri henter inn
        # slettede registreringer på nytt
        self.deleted_periods = list((stored or {}).get("deleted", []))
        if len(points) != len(raw):
            await self._persist_heating_data()
            _LOGGER.info(
                "%s: ryddet %d degenererte oppvarmingspunkter",
                self.entry.title,
                len(raw) - len(points),
            )

    async def _persist_heating_data(self) -> None:
        try:
            await self._data_store.async_save(
                {"points": self.heating_data, "deleted": self.deleted_periods}
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("%s: kunne ikke lagre oppvarmingsdata: %s", self.entry.title, err)

    def confirmed_sessions(self, location: str | None = None) -> list[dict[str, Any]]:
        """Kun bekreftede registreringer — datakilden for estimatene.

        Målte økter er alltid bekreftet; historikkøkter må bekreftes i
        admin-UI før de teller. Rå registreringer skal aldri drive
        estimatet alene. Med location angitt returneres kun økter fra
        det stedet — Hidra sin rate skal ikke drive Bakke sitt estimat.
        """
        return [
            p
            for p in self.heating_data
            if (
                p.get("status") == "bekreftet"
                or (not p.get("status") and p.get("kilde") != "historikk")
            )
            and (location is None or p.get("location") == location)
        ]

    def _crossref_event(
        self, location: str | None, s_start, s_end
    ) -> dict[str, Any] | None:
        """Tidsbasert kalenderkobling for en økt (samme sted).

        Arrangement som overlapper økten, eller starter rett etter
        (innen 6 t). Koblingen PERSISTERES på punktet mens arrangementet
        fortsatt er synlig i feeden — feeden sletter gamle avtaler, og
        da skal lenken allerede være lagret.
        """
        if not location:
            return None
        for m in self.mappings:
            if m[CONF_LOCATION] != location:
                continue
            kandidater = []
            for ev in self.data or []:
                if not location_matches(m[CONF_LOCATION], ev.location or ""):
                    continue
                if ev.start <= s_end and ev.end >= s_start:
                    kandidater.append((ev.start, ev))
                elif s_end <= ev.start <= s_end + timedelta(hours=6):
                    kandidater.append((ev.start, ev))
            if kandidater:
                kandidater.sort(key=lambda t: t[0])
                _, ev = kandidater[0]
                return {
                    "summary": ev.summary,
                    "start": ev.start.isoformat(),
                    "end": ev.end.isoformat(),
                }
        return None

    async def async_merge_points(self, start_ts_list: list[str]) -> int:
        """Slå sammen registrerte økt-deler til én økt.

        Typisk bruk: integrasjonen har delt én oppvarming i påfølgende
        perioder (f.eks. 10→19 og 19,5→20,5). Alle deler må tilhøre
        samme sted. Returnerer antall sammenslåtte deler (0 = feil).
        """
        if len(start_ts_list) < 2:
            return 0
        punkter = [
            p for p in self.heating_data if p.get("start_ts") in start_ts_list
        ]
        if len(punkter) < 2:
            return 0
        steder = {p.get("location") for p in punkter if p.get("location")}
        if len(steder) > 1:
            return 0
        punkter.sort(key=lambda p: p.get("start_ts") or "")

        def _slutt(p: dict[str, Any]):
            s = dt_util.parse_datetime(p.get("start_ts") or "")
            if s is None:
                return None
            return s + timedelta(minutes=p.get("duration_min") or 0)

        basis = dict(punkter[0])
        start_dt = dt_util.parse_datetime(basis["start_ts"])
        slutter = [_slutt(p) for p in punkter]
        slutter = [s for s in slutter if s is not None]
        if start_dt is None or not slutter:
            return 0
        siste_slutt = max(slutter)
        basis["duration_min"] = round(
            (siste_slutt - start_dt).total_seconds() / 60, 1
        )
        starter = [p.get("indoor_start") for p in punkter if p.get("indoor_start") is not None]
        ender = [p.get("indoor_end") for p in punkter if p.get("indoor_end") is not None]
        if starter:
            basis["indoor_start"] = min(starter)
        if ender:
            basis["indoor_end"] = max(ender)
        # Utetemp/vind: varighetsvektet snitt
        tot = sum(p.get("duration_min") or 0 for p in punkter) or 1
        for nokkel in ("outdoor_temp", "outdoor_avg", "wind_avg"):
            verdier = [
                (p.get(nokkel), p.get("duration_min") or 0)
                for p in punkter
                if p.get(nokkel) is not None
            ]
            if verdier:
                basis[nokkel] = round(
                    sum(v * w for v, w in verdier) / sum(w for _, w in verdier), 1
                )
        basis["plateau"] = any(p.get("plateau") for p in punkter)
        basis["reached"] = any(p.get("reached") for p in punkter)
        if not basis.get("comfort_temp"):
            for p in reversed(punkter):
                if p.get("comfort_temp") is not None:
                    basis["comfort_temp"] = p["comfort_temp"]
                    break
        basis["kilde"] = (
            "målt" if any(p.get("kilde") == "målt" for p in punkter) else "historikk"
        )
        basis["status"] = "bekreftet"  # brukersammenslått = kuratert
        if not basis.get("event"):
            basis["event"] = next(
                (p.get("event") for p in punkter if p.get("event")), None
            )
        # Fjern delene (IKKE i slett-registret — de er slått sammen, ikke slettet;
        # periode-overlappsvakten hindrer at miningen gjenoppbygger dem)
        for p in punkter:
            if p.get("start_ts") != basis["start_ts"]:
                self.heating_data.remove(p)
        for i, p in enumerate(self.heating_data):
            if p.get("start_ts") == basis["start_ts"]:
                self.heating_data[i] = basis
                break
        await self._persist_heating_data()
        self.async_update_listeners()
        return len(punkter)

    def forecast_at(self, weather_entity: str, when):
        """Nærmeste prognoserad (temp, vind) for et tidspunkt — eller None."""
        best, best_dt = None, None
        for row in self.forecasts.get(weather_entity) or []:
            if row.get("ts") is None:
                continue
            d = abs((row["ts"] - when).total_seconds())
            if best_dt is None or d < best_dt:
                best, best_dt = row, d
        if best is None:
            return None
        return best.get("temp"), best.get("wind")

    async def _refresh_forecasts(self) -> None:
        """Hent time-for-time-prognose fra alle vær-entiteter i bruk."""
        weather_entities = sorted(
            {
                m.get(CONF_WEATHER_ENTITY)
                for m in self.mappings
                if m.get(CONF_WEATHER_ENTITY)
            }
        )
        if not weather_entities:
            return
        try:
            resp = await self.hass.services.async_call(
                "weather",
                "get_forecasts",
                {"entity_id": weather_entities, "type": "hourly"},
                blocking=True,
                return_response=True,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("%s: værprognose utilgjengelig: %s", self.entry.title, err)
            return
        for eid, rows in (resp or {}).items():
            parsed: list[dict[str, Any]] = []
            for row in rows or []:
                try:
                    ts = dt_util.parse_datetime(row.get("datetime"))
                    temp = float(row.get("temperature"))
                except (TypeError, ValueError, AttributeError):
                    continue
                try:
                    wind = float(row.get("wind_speed"))
                except (TypeError, ValueError):
                    wind = None
                parsed.append({"ts": ts, "temp": temp, "wind": wind})
            self.forecasts[eid] = parsed

    def _outdoor_temp(self, mapping: dict[str, Any]) -> float | None:
        """Utetemp fra mappingens vær-entitet (None hvis ikke konfigurert/tilgjengelig)."""
        weather = mapping.get(CONF_WEATHER_ENTITY)
        if not weather:
            return None
        ws = self.hass.states.get(weather)
        if ws is None:
            return None
        try:
            return float(ws.attributes.get("temperature"))
        except (TypeError, ValueError):
            return None

    def _start_heating_tracking(
        self, mapping: dict[str, Any], entity_state, temp: float
    ) -> None:
        """Snapshot ved komfortstart: utetemp, innetemp, mål."""
        self.heating_start[mapping[CONF_CLIMATE_ENTITY]] = {
            "start_ts": dt_util.now(),
            "indoor_start": entity_state.attributes.get("current_temperature"),
            "outdoor_temp": self._outdoor_temp(mapping),
            "weather_entity": mapping.get(CONF_WEATHER_ENTITY),
            "comfort_temp": temp,
            "location": mapping[CONF_LOCATION],
        }

    def _finalize_heating_session(
        self,
        entity_id: str,
        track: dict[str, Any],
        now,
        current: float | None,
        reason: str,
    ) -> None:
        """Registrer en oppvarmingsøkt — fullført ELLER uten temp nådd.

        Ufullstendige økter (reached=False) holdes i dataene med sluttårsak
        slik at auto-lead-modellen på sikt kan skille «nådde målet» fra
        «varmetapet vant».
        """
        reached = current is not None and current >= track["comfort_temp"] - 0.5
        duration_min = round((now - track["start_ts"]).total_seconds() / 60, 1)
        if reached and duration_min < 5:
            # Temp var allerede på (eller over) målet da økten startet —
            # 0-min «måling» uten datapunktverdi, hopp over
            self.heating_start.pop(entity_id, None)
            _LOGGER.debug(
                "%s: økt for %s startet allerede på målet — ingen måling lagres",
                self.entry.title,
                entity_id,
            )
            return
        point: dict[str, Any] = {
            "start_ts": track["start_ts"].isoformat(),
            "outdoor_temp": track["outdoor_temp"],
            "indoor_start": track["indoor_start"],
            "indoor_end": current,
            "comfort_temp": track["comfort_temp"],
            "duration_min": duration_min,
            "reached": reached,
            "sluttarsak": reason if not reached else "temp nådd",
            "kilde": "målt",
            "status": "bekreftet",
            "location": track.get("location"),
        }
        # Kalenderkobling persisteres mens arrangementet fortsatt er synlig
        ev = self._crossref_event(
            track.get("location"), track["start_ts"], dt_util.now()
        )
        if ev:
            point["event"] = ev
        self.heating_data.append(point)
        self.heating_start.pop(entity_id, None)
        self.heating_data[:] = self.heating_data[-HEATING_DATA_MAX_POINTS:]
        self.hass.async_create_task(self._persist_heating_data())
        # Berik punktet med utetemp-historikk fra recorder (gjennomsnitt,
        # min og maks gjennom økten) — utover snapshotet ved start
        if track.get("weather_entity"):
            self.hass.async_create_task(
                self._enrich_outdoor_history(track["weather_entity"], point)
            )
        if reached:
            _LOGGER.debug(
                "%s: oppvarmingsmåling %s: %.1f min (temp nådd)",
                self.entry.title,
                entity_id,
                duration_min,
            )
        else:
            _LOGGER.info(
                "%s: oppvarming %s nådde ikke målet (%.1f min, mål %.1f °C, "
                "slutt %.1f °C, ute %.1f °C) — registrert med reached=false",
                self.entry.title,
                entity_id,
                duration_min,
                track["comfort_temp"],
                current if current is not None else -99.0,
                track["outdoor_temp"] if track["outdoor_temp"] is not None else -99.0,
            )

    async def _enrich_outdoor_history(
        self, weather_entity: str, point: dict[str, Any]
    ) -> None:
        """Hent utetemp-historikk for økten fra HA recorder.

        Vær-entitetens `temperature`-attributt endrer seg over tid; recorder
        lagrer hver tilstandsendring. Vi henter målingene i øktvinduet og
        lagrer gjennomsnitt/min/maks på datapunktet — et bedre grunnlag for
        auto-lead enn bare snapshotet ved oppvarmingsstart.
        """
        try:
            from homeassistant.components.recorder import get_instance  # noqa: F401

            start = dt_util.parse_datetime(point["start_ts"])
            if start is None:
                return
            states = await self._query_states([weather_entity], start, dt_util.now())
            temps = []
            for st in states.get(weather_entity, []):
                try:
                    temps.append(float(st.attributes.get("temperature")))
                except (TypeError, ValueError):
                    continue
            if temps:
                point["outdoor_avg"] = round(sum(temps) / len(temps), 1)
                point["outdoor_min"] = min(temps)
                point["outdoor_max"] = max(temps)
                await self._persist_heating_data()
                _LOGGER.debug(
                    "%s: utetemp-historikk for økt: snitt %.1f (%.1f–%.1f, n=%d)",
                    self.entry.title,
                    point["outdoor_avg"],
                    point["outdoor_min"],
                    point["outdoor_max"],
                    len(temps),
                )
        except ImportError:
            _LOGGER.debug("%s: recorder/historikk utilgjengelig", self.entry.title)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "%s: kunne ikke hente utetemp-historikk: %s", self.entry.title, err
            )

    async def _query_states(self, entity_ids: list[str], start, end):
        """Recorder-søk per entitet — ALLE tilstandsrader inkl. attributtendringer.

        Bruker get_significant_states med significant_changes_only=False:
        state_changes_during_period returnerer bare rader der selve
        state-verdien endret seg — settpunkt-/inntemp-endringer (attri-
        better) mens entiteten forblir i «heat» ville gått tapt, og
        oppvarmingsøkter som aldri bytter modus ville aldri blitt funnet.
        """
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.history import (
                get_significant_states,
            )
        except ImportError:
            return {}
        inst = get_instance(self.hass)
        try:
            rows = await inst.async_add_executor_job(
                partial(
                    get_significant_states,
                    self.hass,
                    start,
                    end,
                    entity_ids,
                    significant_changes_only=False,
                    no_attributes=False,
                )
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "%s: recorder-søk feilet for %s: %s",
                self.entry.title,
                entity_ids,
                err,
            )
            return {}
        return {eid: rows.get(eid, []) for eid in entity_ids}

    async def _mine_history(self) -> None:
        """Utvinn oppvarmingsøkter fra recorder-historikk (klima + vær).

        Fanger både varmestyrte og manuelle oppvarminger — alt som gir
        en inntemp-stigning. Dedupliseres mot selvregistrerte punkter.
        """
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.history import (
                state_changes_during_period,
            )
        except ImportError:
            return
        now = dt_util.now()
        start = now - timedelta(days=10)
        eksisterende = []
        for p in self.heating_data:
            try:
                eksisterende.append(dt_util.parse_datetime(p.get("start_ts")))
            except (TypeError, ValueError):
                continue
        eksisterende = [e for e in eksisterende if e is not None]
        mined = 0
        for mapping in self.mappings:
            climate = mapping[CONF_CLIMATE_ENTITY]
            weather = mapping.get(CONF_WEATHER_ENTITY)
            entity_ids = [climate] + ([weather] if weather else [])
            try:
                states = await self._query_states(entity_ids, start, now)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning(
                    "%s: historikk-utvinning feilet for %s: %s",
                    self.entry.title,
                    mapping[CONF_LOCATION],
                    err,
                )
                continue
            indoor = []
            for st in states.get(climate, []):
                try:
                    t = float(st.attributes.get("current_temperature"))
                except (TypeError, ValueError):
                    continue
                indoor.append((st.last_updated, t))
            wx = []
            if weather:
                for st in states.get(weather, []):
                    try:
                        t = float(st.attributes.get("temperature"))
                    except (TypeError, ValueError):
                        continue
                    try:
                        w = float(st.attributes.get("wind_speed"))
                    except (TypeError, ValueError):
                        w = None
                    wx.append((st.last_updated, t, w))
            # SATT TEMPERATUR SOM UTLØSER: climate-entitetens settpunkt
            # (attributes.temperature, forward-fill) oppdateres uavhengig
            # av hvem som endrer den — integrasjon, DeviReg eller manuell
            # justering. Perioder der settpunktet er hevet over øko-nivå
            # er oppvarmingsperioder; kun økter som ligger i/overlapper
            # en slik periode hentes inn som historiske datapunkt.
            try:
                eco = float(mapping.get(CONF_ECO_TEMP, 10.0))
            except (TypeError, ValueError):
                eco = 10.0
            terskel = eco + 3.0
            hevede = []  # (t0, t1, settpunkt)
            periode_start = None
            periode_sp = None
            for st in states.get(climate, []):
                try:
                    v = float(st.attributes.get("temperature"))
                except (TypeError, ValueError):
                    continue
                hevet = v > terskel
                if hevet and periode_start is None:
                    periode_start = st.last_updated
                    periode_sp = v
                elif not hevet and periode_start is not None:
                    hevede.append((periode_start, st.last_updated, periode_sp))
                    periode_start = None
            if periode_start is not None:
                hevede.append((periode_start, now, periode_sp))
            if not hevede:
                continue
            _LOGGER.debug(
                "%s/%s: %d perioder med hevet settpunkt (> %.1f °C)",
                self.entry.title,
                mapping[CONF_LOCATION],
                len(hevede),
                terskel,
            )
            tol = timedelta(minutes=10)
            for s in extract_sessions(indoor, wx):
                s_start = s.pop("_start_dt")
                s.pop("_end_dt", None)
                # Kun økter i/med overlapp mot en hevet-settpunkt-periode
                s_end = s_start + timedelta(minutes=s.get("duration_min") or 0)
                match = next(
                    (
                        (a, b, spv)
                        for a, b, spv in hevede
                        if s_start < b + tol and a - tol < s_end
                    ),
                    None,
                )
                if match is None:
                    continue
                # Settpunktet i perioden gir måltemp og «temp nådd»-status
                s["comfort_temp"] = match[2]
                s["reached"] = (
                    s.get("indoor_end") is not None
                    and s["indoor_end"] >= match[2] - 0.5
                )
                # Kalenderkobling persisteres mens arrangementet fortsatt
                # er synlig i feeden
                ev = self._crossref_event(mapping[CONF_LOCATION], s_start, s_end)
                if ev:
                    s["event"] = ev
                # Koble eksisterende punkter til denne økten. Samme
                # starttid KAN tilhøre et annet sted (samtidig oppvarming),
                # så inntemp ved start må også stemme (±0,5 °C) — samme
                # serie re-utvinnes fra samme recorder-data.
                def _samme_okkt(p):
                    e = dt_util.parse_datetime(p.get("start_ts"))
                    if e is None or abs((e - s_start).total_seconds()) >= 900:
                        return False
                    a, b = p.get("indoor_start"), s.get("indoor_start")
                    return a is None or b is None or abs(a - b) < 0.5

                oppdatert = False
                for p in self.heating_data:
                    if not _samme_okkt(p):
                        continue
                    p["location"] = mapping[CONF_LOCATION]
                    if p.get("kilde") == "historikk":
                        # Minet punkt: oppdater med nyere/fullstendigere
                        # data — en pågående økt vokser med over restarts
                        p.update(s)
                        p["start_ts"] = s_start.isoformat()
                        p["location"] = mapping[CONF_LOCATION]
                    # Målte punkter dupliseres aldri, men får sted utfylt
                    oppdatert = True
                    break
                if oppdatert:
                    mined += 1
                    continue
                # Ny økt: sjekk slettede perioder (skal aldri hentes inn
                # på nytt) og eksisterende registreringer (ingen
                # dobbeltregistrering av målt/ny-minet i samme periode)
                s_end = s_start + timedelta(minutes=s.get("duration_min") or 0)
                loc = mapping[CONF_LOCATION]
                if self._period_overlap_deleted(s_start, s_end, loc):
                    continue
                if self._period_overlap_registered(s_start, s_end, loc):
                    continue
                s["start_ts"] = s_start.isoformat()
                s["status"] = "rå"
                s["location"] = mapping[CONF_LOCATION]
                self.heating_data.append(s)
                eksisterende.append(s_start)
                mined += 1
        # Backfill: fyll kalenderlenke på punkter som mangler den —
        # lenken kan bare fanges mens arrangementet fortsatt er i feeden
        backfill = 0
        for p in self.heating_data:
            if p.get("event") or not p.get("location"):
                continue
            p_start = dt_util.parse_datetime(p.get("start_ts") or "")
            if p_start is None:
                continue
            p_end = p_start + timedelta(minutes=p.get("duration_min") or 0)
            ev = self._crossref_event(p["location"], p_start, p_end)
            if ev:
                p["event"] = ev
                backfill += 1
        if mined or backfill:
            self.heating_data[:] = self.heating_data[-HEATING_DATA_MAX_POINTS:]
            await self._persist_heating_data()
            _LOGGER.info(
                "%s: minet %d oppvarmingsøkter fra historikk, %d kalenderlenker "
                "(%d punkter totalt)",
                self.entry.title,
                mined,
                backfill,
                len(self.heating_data),
            )
            self.async_update_listeners()

    async def async_delete_heating_point(self, start_ts: str) -> bool:
        """Slett ett registrert oppvarmingspunkt (web-UI).

        Perioden huskes i et persistert register, slik at
        historikk-utvinningen aldri henter den inn på nytt.
        """
        for i, p in enumerate(self.heating_data):
            if p.get("start_ts") == start_ts:
                del self.heating_data[i]
                self._record_deleted_period(p)
                await self._persist_heating_data()
                self.async_update_listeners()
                return True
        return False

    def _record_deleted_period(self, p: dict[str, Any]) -> None:
        """Husk en slettet økts periode (persistert)."""
        start = dt_util.parse_datetime(p.get("start_ts") or "")
        if start is None:
            return
        dur = p.get("duration_min") or 0
        self.deleted_periods.append(
            {
                "start_ts": p["start_ts"],
                "end_ts": (start + timedelta(minutes=dur)).isoformat(),
                "location": p.get("location"),
                "kilde": p.get("kilde"),
                "deleted_at": dt_util.now().isoformat(),
            }
        )
        self.deleted_periods = self.deleted_periods[-DELETED_MAX_POINTS:]

    def _period_overlap_deleted(self, s_start, s_end, location) -> bool:
        """Sann hvis perioden kolliderer med en slettet registrering på stedet."""
        tol = timedelta(minutes=15)
        for d in self.deleted_periods:
            if location and d.get("location") and d["location"] != location:
                continue
            d_start = dt_util.parse_datetime(d.get("start_ts") or "")
            d_end = dt_util.parse_datetime(d.get("end_ts") or "")
            if d_start is None or d_end is None:
                continue
            if s_start < d_end + tol and d_start - tol < s_end:
                return True
        return False

    def _period_overlap_registered(self, s_start, s_end, location) -> bool:
        """Sann hvis perioden allerede er dekket av en registrert økt.

        Hindrer dobbeltregistrering: en økt funnet i historikken skal
        ikke legges til hvis en eksisterende registrering (målt, minet
        eller bekreftet) allerede dekker samme periode på stedet.
        """
        tol = timedelta(minutes=15)
        for p in self.heating_data:
            if location and p.get("location") and p["location"] != location:
                continue
            p_start = dt_util.parse_datetime(p.get("start_ts") or "")
            if p_start is None:
                continue
            dur = p.get("duration_min") or 0
            p_end = p_start + timedelta(minutes=dur)
            if p_end <= p_start:
                p_end = p_start + timedelta(minutes=60)
            if s_start < p_end + tol and p_start - tol < s_end:
                return True
        return False

    async def async_confirm_heating_point(self, start_ts: str) -> bool:
        """Bekreft en registrering (rå → bekreftet)."""
        return await self.async_set_point_status(start_ts, "bekreftet")

    async def async_restore_deleted_period(self, start_ts: str) -> bool:
        """Fjern en periode fra slett-registret og miner på nytt.

        Brukes når en registrering er slettet ved en feil — neste
        historikk-utvinning kan da hente økten tilbake (hvis den fortsatt
        ligger i recorder-vinduet).
        """
        before = len(self.deleted_periods)
        self.deleted_periods = [
            d for d in self.deleted_periods if d.get("start_ts") != start_ts
        ]
        if len(self.deleted_periods) == before:
            return False
        await self._persist_heating_data()
        # Tving umiddelbar utvinning slik at økten kommer tilbake nå
        self._last_mine = None
        self.hass.async_create_task(self._mine_history())
        self.async_update_listeners()
        return True

    async def async_set_point_status(self, start_ts: str, status: str) -> bool:
        """Sett status på en registrering ('bekreftet' eller 'rå')."""
        for p in self.heating_data:
            if p.get("start_ts") == start_ts:
                p["status"] = status
                await self._persist_heating_data()
                self.async_update_listeners()
                return True
        return False

    async def async_delete_mined_points(self) -> int:
        """Slett alle minedede økter (historikk) for denne entryen."""
        before = len(self.heating_data)
        self.heating_data = [
            p for p in self.heating_data if p.get("kilde") != "historikk"
        ]
        removed = before - len(self.heating_data)
        if removed:
            await self._persist_heating_data()
            self.async_update_listeners()
        return removed

    @property
    def mappings(self) -> list[dict[str, Any]]:
        return list(merged_entry_data(self.entry).get(CONF_MAPPINGS, []))

    async def _async_update_data(self) -> list[Event]:
        url = merged_entry_data(self.entry)[CONF_ICS_URL]
        session = async_get_clientsession(self.hass)
        try:
            resp = await session.get(url, timeout=aiohttp.ClientTimeout(total=60))
            resp.raise_for_status()
            text = await resp.text()
        except aiohttp.ClientError as err:
            raise UpdateFailed(f"Kunne ikke hente ICS-feed: {err}") from err
        raw_events = await self.hass.async_add_executor_job(parse_events, text)
        # Dropp alt som er ferdig for mer enn ett døgn siden
        cutoff = dt_util.now() - timedelta(days=1)
        return [e for e in raw_events if e.end > cutoff]

    async def recalculate(self) -> None:
        """Beregn tilstand per mapping og bruk endringer på climate-entitetene."""
        if self.data is None:
            return
        now = dt_util.now()
        next_changes: list[datetime] = []
        had_missing = False
        # Historikk-utvinning: ved oppstart og deretter hver 12. time
        if self.data is not None and (
            self._last_mine is None
            or (now - self._last_mine).total_seconds() > 12 * 3600
        ):
            self._last_mine = now
            self.hass.async_create_task(self._mine_history())
        # Sikkerhet: økter eldre enn maks øktid avsluttes som «temp ikke nådd»
        for entity_id, track in list(self.heating_start.items()):
            if (now - track["start_ts"]).total_seconds() > MAX_HEATING_SESSION_SECONDS:
                st = self.hass.states.get(entity_id)
                self._finalize_heating_session(
                    entity_id,
                    track,
                    now,
                    st.attributes.get("current_temperature") if st else None,
                    "maks øktid overskredet",
                )
        # Værprognose (time-for-time) til estimering av kommende oppvarminger
        await self._refresh_forecasts()
        for mapping in self.mappings:
            mid = mapping[CONF_MAPPING_ID]
            state = compute_state(
                self.data,
                mapping[CONF_LOCATION],
                now,
                float(mapping.get(CONF_LEAD_HOURS, 2.0)),
                float(mapping.get(CONF_COMFORT_TEMP, 21.0)),
                float(mapping.get(CONF_ECO_TEMP, 10.0)),
                float(
                    mapping.get(CONF_DELAY_OFF_MINUTES, DEFAULT_DELAY_OFF_MINUTES)
                ),
            )
            self.states[mid] = state
            applied = await self._apply(mapping, state)
            if not applied:
                had_missing = True
            if state["next_change"] is not None and state["next_change"] > now:
                next_changes.append(state["next_change"])
        if had_missing and (
            not next_changes or min(next_changes) > now + timedelta(seconds=60)
        ):
            # Climate-entitet manglet (f.eks. DeviReg registreres sent under
            # oppstart) — prøv igjen om 60 s i stedet for å vente på neste poll
            next_changes.append(now + timedelta(seconds=60))
        self.async_update_listeners()
        self._schedule_next(min(next_changes) if next_changes else None, now)

    async def _apply(
        self, mapping: dict[str, Any], state: dict[str, Any]
    ) -> bool:
        """Bruk setpunkt; returner False hvis levering til climate feilet."""
        entity_id = mapping[CONF_CLIMATE_ENTITY]
        mid = mapping[CONF_MAPPING_ID]
        mode = state["mode"]
        temp = state["target_temp"]

        entity_state = self.hass.states.get(entity_id)
        if entity_state is None:
            self._mark_offline(
                mapping, "climate-entiteten finnes ikke i Home Assistant", dt_util.now()
            )
            return False
        if entity_state.state in ("unavailable", "unknown"):
            self._mark_offline(
                mapping, "climate-entiteten er utilgjengelig", dt_util.now()
            )
            return False

        last = self.last_applied.get(entity_id)
        if last == (mode, temp):
            # Allerede kommandert — men hvis vi nylig varslet en leverings-
            # feil, bekreft at alt er i drift igjen
            self._clear_offline(entity_id)
            if entity_id in self.notified_delivery:
                self._notify_delivery_ok(mapping)
            return True

        prev = last

        # Komfort: sørg for at thermostaten er i heat-modus før setpunkt
        try:
            if mode == "komfort" and entity_state.state == "off":
                await self.hass.services.async_call(
                    "climate",
                    "set_hvac_mode",
                    {"entity_id": entity_id, "hvac_mode": "heat"},
                    blocking=True,
                )
            await self.hass.services.async_call(
                "climate",
                "set_temperature",
                {"entity_id": entity_id, "temperature": temp},
                blocking=True,
            )
        except (HomeAssistantError, asyncio.TimeoutError) as err:
            self._notify_delivery_issue(
                mapping, f"kommandoen feilet: {err}"
            )
            return False
        self.last_applied[entity_id] = (mode, temp)
        await self._persist_last_applied()
        self._clear_offline(entity_id)
        # Oppvarmingsdata: avslutt pågående økt ved komfortslutt/senket mål
        # (registreres selv om temp ikke ble nådd), start ny økt ved
        # komfortstart eller hevet mål
        track = self.heating_start.get(entity_id)
        current = entity_state.attributes.get("current_temperature")
        now = dt_util.now()
        if track is not None and (
            mode != "komfort" or temp < track["comfort_temp"] - 0.05
        ):
            self._finalize_heating_session(
                entity_id, track, now, current, "komfort slutt"
            )
            track = None
        if mode == "komfort" and (
            prev is None
            or prev[0] != "komfort"
            or temp > prev[1] + 0.05
        ):
            if track is not None:
                self._finalize_heating_session(
                    entity_id, track, now, current, "nytt mål"
                )
            self._start_heating_tracking(mapping, entity_state, temp)
        # Pending-apply-vindu: rapporter som matcher temp bekrefter kommandoen;
        # avvik innenfor grace-vinduet er ekko/overføring, ikke manuell endring
        self.pending_apply[entity_id] = (temp, dt_util.now())
        self.notified_manual.pop(entity_id, None)
        _LOGGER.debug(
            "%s: %s → %s (%.1f °C)", self.entry.title, entity_id, mode, temp
        )
        self._announce_transition(mapping, state, prev is not None)
        # Leveringsfeil-episode avsluttet: kommandoen gikk endelig frem
        self._notify_delivery_ok(mapping)
        return True

    @callback
    def _async_on_climate_change(self, event) -> None:
        """Klima-entiteten endret seg — sjekk for eksterne (manuelle) endringer."""
        entity_id = event.data["entity_id"]
        new_state = event.data.get("new_state")
        if new_state is None:
            return
        mapping = next(
            (
                m
                for m in self.mappings
                if m[CONF_CLIMATE_ENTITY] == entity_id
            ),
            None,
        )
        if mapping is None:
            return
        if new_state.state in ("unavailable", "unknown"):
            # Entiteten rapporterer ikke lenger — varsle først når
            # grønnsgrensen er overskredet (korte blipp skal være stille)
            self._mark_offline(
                mapping, "climate-entiteten er utilgjengelig", dt_util.now()
            )
            return

        old_state = event.data.get("old_state")
        if old_state is not None and old_state.state in ("unavailable", "unknown"):
            # Entiteten kom tilbake — avbryt grace-episode og gjenberegning
            # NÅ slik at «i drift igjen»-bekreftelsen (kun hvis varsel var
            # sendt) og evt. manglende kommandoer ikke venter på neste poll
            self._clear_offline(entity_id)
            self.hass.async_create_task(self.recalculate())
            return

        reported_temp = new_state.attributes.get("temperature")
        reported_hvac = new_state.state
        now = dt_util.now()
        expected = self.last_applied.get(entity_id)
        expected_mode, expected_temp = expected if expected else (None, None)

        external, new_pending = evaluate_reported(
            expected_mode,
            expected_temp,
            self.pending_apply.get(entity_id),
            reported_temp,
            reported_hvac,
            now,
            PENDING_GRACE_SECONDS,
        )
        if new_pending is None:
            self.pending_apply.pop(entity_id, None)
        else:
            self.pending_apply[entity_id] = new_pending

        # Oppvarmingsmåling: registrer fullføring når innetempen når målet
        track = self.heating_start.get(entity_id)
        if track is not None:
            current = new_state.attributes.get("current_temperature")
            if current is not None and current >= track["comfort_temp"] - 0.5:
                self._finalize_heating_session(
                    entity_id, track, now, current, "temp nådd"
                )

        # Fersk current_temperature m.m. til sensorene — ellers blir
        # temp-attributten stående inntil neste poll (30 min)
        self.async_update_listeners()

        if not external:
            return
        signature = (reported_temp, reported_hvac)
        if self.notified_manual.get(entity_id) == signature:
            return  # allerede varslet om akkurat denne endringen
        self.notified_manual[entity_id] = signature
        self._announce_manual_change(
            mapping, expected_mode, expected_temp, reported_temp, reported_hvac
        )

    def _grace_seconds(self) -> float:
        return (
            float(
                merged_entry_data(self.entry).get(
                    CONF_OFFLINE_GRACE_MINUTES,
                    DEFAULT_OFFLINE_GRACE_MINUTES,
                )
            )
            * 60
        )

    @callback
    def _make_offline_check(self, entity_id: str):
        """Sjekk ved grace-utløp: fortsatt utilgjengelig? → varsel via _apply."""

        def _check(_now) -> None:
            self._offline_timers.pop(entity_id, None)
            self.hass.async_create_task(self.recalculate())

        return _check

    def _mark_offline(self, mapping: dict[str, Any], detail: str, now) -> None:
        """Registrer utilgjengelighet og varsle først etter grønnsgrensen."""
        entity_id = mapping[CONF_CLIMATE_ENTITY]
        if entity_id not in self.offline_since:
            self.offline_since[entity_id] = now
            self._cancel_offline_timer(entity_id)
            self._offline_timers[entity_id] = async_call_later(
                self.hass, self._grace_seconds() + 1, self._make_offline_check(entity_id)
            )
        elapsed = (now - self.offline_since[entity_id]).total_seconds()
        if elapsed >= self._grace_seconds():
            self._notify_delivery_issue(mapping, detail)

    def _cancel_offline_timer(self, entity_id: str) -> None:
        unsub = self._offline_timers.pop(entity_id, None)
        if unsub is not None:
            unsub()

    def _clear_offline(self, entity_id: str) -> None:
        """Entiteten er tilgjengelig igjen — avbryt grace-timer/episode."""
        self._cancel_offline_timer(entity_id)
        self.offline_since.pop(entity_id, None)

    def _notify_delivery_issue(self, mapping: dict[str, Any], detail: str) -> None:
        """Varsle om at klima-entiteten ikke kan oppdateres/lese (throttlet)."""
        entity_id = mapping[CONF_CLIMATE_ENTITY]
        mid = mapping[CONF_MAPPING_ID]
        location = mapping[CONF_LOCATION]
        if self.notified_delivery.get(entity_id) == detail:
            return  # samme episode allerede varslet
        self.notified_delivery[entity_id] = detail
        msg = (
            f"🚨 {location}: Kirkevarme kan ikke oppdatere klima-entiteten — "
            f"{detail}. Oppfølgingen er MIDLERDIGTIDIG STANSET for stedet og "
            "prøves igjen automatisk (60 s intervall). Frostvernet er ikke garantert. "
            f"(Varslet utløses først etter {self._grace_seconds() / 60:.0f} minutter "
            "sammenhengende utilgjengelighet.)"
        )
        tittel = f"Kirkevarme: leveringsfeil {location}"
        _LOGGER.warning("%s: %s", self.entry.title, msg)
        self.hass.bus.async_fire(
            DELIVERY_EVENT,
            {
                "location": location,
                "mapping_id": mid,
                "climate_entity": entity_id,
                "detail": detail,
            },
        )
        self._push_notification(
            tittel,
            msg,
            notification_id=f"church_heating_delivery_{mid}",
            tag=f"church_heating_delivery_{mid}",
        )

    def _notify_delivery_ok(self, mapping: dict[str, Any]) -> None:
        """Bekreft at klima-entiteten er i drift igjen etter leveringsfeil."""
        entity_id = mapping[CONF_CLIMATE_ENTITY]
        mid = mapping[CONF_MAPPING_ID]
        location = mapping[CONF_LOCATION]
        detail = self.notified_delivery.pop(entity_id, None)
        if detail is None:
            return
        msg = (
            f"✅ {location}: klima-entiteten er i drift igjen "
            f"(tidligere problem: {detail}). Normal oppfølging fortsetter."
        )
        tittel = f"Kirkevarme: {location} i drift igjen"
        _LOGGER.info("%s: %s", self.entry.title, msg)
        self._push_notification(
            tittel,
            msg,
            notification_id=f"church_heating_delivery_{mid}",
            tag=f"church_heating_delivery_{mid}",
        )

    def _push_notification(
        self, tittel: str, msg: str, notification_id: str, tag: str
    ) -> None:
        """Persistent notification + push til alle companion apps."""
        self.hass.async_create_task(
            self.hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "title": tittel,
                    "message": msg,
                    "notification_id": notification_id,
                },
                blocking=False,
            )
        )
        mobile_targets = [
            name
            for name in self.hass.services.async_services().get("notify", {})
            if name.startswith("mobile_app_")
        ]
        for target in mobile_targets:
            self.hass.async_create_task(
                self.hass.services.async_call(
                    "notify",
                    target,
                    {"title": tittel, "message": msg, "data": {"tag": tag}},
                    blocking=False,
                )
            )

    def _announce_manual_change(
        self,
        mapping: dict[str, Any],
        expected_mode: str | None,
        expected_temp: float | None,
        reported_temp: float | None,
        reported_hvac: str | None,
    ) -> None:
        """Varsle om ekstern endring av klima-entiteten under aktiv periode."""
        location = mapping[CONF_LOCATION]
        mid = mapping[CONF_MAPPING_ID]
        forventet_txt = f"{expected_temp:.1f} °C" if expected_temp is not None else "?"
        if reported_hvac == "off":
            endret_txt = "thermostaten er skrudd helt AV"
        else:
            endret_txt = (
                f"setpunkt endret til {reported_temp:.1f} °C"
                if reported_temp is not None
                else "tilstand endret"
            )
        msg = (
            f"⚠️ {location}: ekstern endring oppdaget mens oppfølgingen er aktiv — "
            f"{endret_txt} (Kirkevarme forventet {forventet_txt}). "
            "Endringen respekteres; normal plan gjenopptas ved neste modusskifte."
        )
        tittel = f"Kirkevarme: manuell endring på {location}"
        _LOGGER.info("%s: %s", self.entry.title, msg)

        self.hass.bus.async_fire(
            MANUAL_EVENT,
            {
                "location": location,
                "mapping_id": mid,
                "climate_entity": mapping[CONF_CLIMATE_ENTITY],
                "expected_mode": expected_mode,
                "expected_temp": expected_temp,
                "reported_temp": reported_temp,
                "reported_hvac": reported_hvac,
            },
        )
        self._push_notification(
            tittel,
            msg,
            notification_id=f"church_heating_manual_{mid}",
            tag=f"church_heating_manual_{mid}",
        )

    @callback
    def async_register_climate_listeners(self) -> None:
        """Lytt på klima-entitetene for eksterne endringer (én gang per entry)."""
        if self._unsub_climate_listeners is not None:
            return
        entity_ids = [m[CONF_CLIMATE_ENTITY] for m in self.mappings]
        if not entity_ids:
            return
        self._unsub_climate_listeners = async_track_state_change_event(
            self.hass, entity_ids, self._async_on_climate_change
        )

    def _announce_transition(
        self, mapping: dict[str, Any], state: dict[str, Any], reapply: bool
    ) -> None:
        """Kunngjør modusskifte: HA-event (alltid) + persistent notification."""
        location = mapping[CONF_LOCATION]
        mode = state["mode"]
        temp = state["target_temp"]
        active = state.get("current_event")
        nxt = state.get("next_event")
        payload = {
            "location": location,
            "climate_entity": mapping[CONF_CLIMATE_ENTITY],
            "mapping_id": mapping[CONF_MAPPING_ID],
            "mode": mode,
            "target_temp": temp,
            "active_event": active.summary if active else None,
            "event_start": active.start.isoformat() if active else None,
            "event_end": active.end.isoformat() if active else None,
            "next_event": nxt.summary if nxt else None,
            "reapply": reapply,
        }
        self.hass.bus.async_fire(EVENT_TRANSITION, payload)

        if not merged_entry_data(self.entry).get(CONF_NOTIFY_TRANSITIONS, True):
            return
        if mode == "komfort":
            til = f" til {active.summary}" if active else ""
            slutt = (
                f" (slutter {active.end.astimezone(self._tz):%H:%M})"
                if active
                else ""
            )
            msg = f"🔥 Varmen er skrudd PÅ på {location} ({temp:.1f} °C){til}{slutt}."
            tittel = f"Kirkevarme: {location} på"
        else:
            nxt_txt = (
                f" Neste: {nxt.summary} {nxt.start.astimezone(self._tz):%d.%m kl. %H:%M}."
                if nxt
                else " Ingen kommende arrangementer i feeden."
            )
            msg = f"❄️ Varmen er skrudd NED på {location} ({temp:.1f} °C).{nxt_txt}"
            tittel = f"Kirkevarme: {location} ned"

        # Samme notification_id per sted → kortet oppdateres i stedet for å dupliseres
        self._push_notification(
            tittel,
            msg,
            notification_id=f"church_heating_{mapping[CONF_MAPPING_ID]}",
            tag=f"church_heating_{mapping[CONF_MAPPING_ID]}",
        )

    @property
    def _tz(self):
        return dt_util.DEFAULT_TIME_ZONE

    @callback
    def _schedule_next(
        self, next_change: datetime | None, now: datetime
    ) -> None:
        """Planlegg nøyaktig gjenberegning ved neste modusskifte."""
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None
        if next_change is None:
            return
        delay = (next_change - now).total_seconds() + 2
        if delay <= 0:
            delay = 2
        # Timeroverløp: datetime-maks er uendelig langt unna i praksis,
        # men loop.call_later begrenser til ~68 år — godt nok.
        self._unsub_timer = async_call_later(
            self.hass, delay, self._async_timer_fired
        )

    @callback
    def _async_timer_fired(self, _now) -> None:
        self._unsub_timer = None
        self.hass.async_create_task(self.recalculate())

    @callback
    def async_force_recalc(self) -> None:
        self.hass.async_create_task(self.recalculate())

    async def async_shutdown(self) -> None:
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None
        for entity_id in list(self._offline_timers):
            self._cancel_offline_timer(entity_id)
        if self._unsub_climate_listeners is not None:
            self._unsub_climate_listeners()
            self._unsub_climate_listeners = None
        await super().async_shutdown()


class UpdateFailed(Exception):
    """Feil ved henting av feed."""
