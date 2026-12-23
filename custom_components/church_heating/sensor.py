"""Sensorer per sted-mapping.

Fire entiteter per sted:
  - status            — 'komfort' / 'øko' (+ attributter om aktiv/neste hendelse)
  - neste arrangement — navn på neste hendelse (+ start/slutt/oppvarmingsstart)
  - måltemperatur     — ønsket setpunkt nå (°C)
  - neste endring     — timestamp for neste planlagte modusskifte
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_CLIMATE_ENTITY,
    CONF_COMFORT_TEMP,
    CONF_ECO_TEMP,
    CONF_LEAD_HOURS,
    CONF_LOCATION,
    CONF_MAPPING_ID,
    CONF_MAPPINGS,
    CONF_WEATHER_ENTITY,
    DOMAIN,
    UNIT_TEMP,
    merged_entry_data,
)
from .coordinator import ChurchHeatingCoordinator
from .heating_model import estimate_minutes as model_estimate_minutes
from .schedule import estimate_heating_minutes


def _fmt(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: ChurchHeatingCoordinator = hass.data["church_heating"][
        entry.entry_id
    ]
    entities: list[SensorEntity] = []
    for mapping in merged_entry_data(entry).get(CONF_MAPPINGS, []):
        entities.extend(
            [
                ChurchHeatingStatusSensor(coordinator, entry, mapping),
                ChurchHeatingNextEventSensor(coordinator, entry, mapping),
                ChurchHeatingTargetTempSensor(coordinator, entry, mapping),
                ChurchHeatingNextChangeSensor(coordinator, entry, mapping),
                ChurchHeatingEstimateSensor(coordinator, entry, mapping),
                ChurchHeatingDataSensor(coordinator, entry, mapping),
                ChurchHeatingNextHeatingSensor(coordinator, entry, mapping),
            ]
        )
    async_add_entities(entities)


class _ChurchHeatingBase(CoordinatorEntity[ChurchHeatingCoordinator], SensorEntity):
    """Felles: per-mapping oppslag i koordinatorens tilstander."""

    _attr_has_entity_name = True
    _suffix: str
    # Settes True av estimatsensorene (timer-enhet) — ingen _attr_-oppslag
    # på basisklassen (de fleste sensorer definerer dem ikke)
    _suggest_hours_unit = False

    def __init__(
        self,
        coordinator: ChurchHeatingCoordinator,
        entry: ConfigEntry,
        mapping: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._mapping = mapping
        self._mid = mapping[CONF_MAPPING_ID]
        self._attr_unique_id = f"{entry.entry_id}-{self._mid}-{self._suffix}"
        self._attr_translation_key = self._suffix
        self._attr_translation_placeholders = {"location": mapping[CONF_LOCATION]}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}-{self._mid}")},
            name=mapping[CONF_LOCATION],
            manufacturer="Kirkevarme",
            model="Varmestyrt sted",
            # NB: via_device_id krever en registrert device-id og avviser
            # enheter når forelderen er registrert via identifiers — det
            # brakk alle sensorene i 0.14.5. via_device (identifiers) er
            # deprecated men fungerer; bytt først når HA 2027.8 krever det.
            via_device=(DOMAIN, entry.entry_id),
        )

    def _state(self) -> dict[str, Any] | None:
        return self.coordinator.states.get(self._mid)

    def _outdoor_now(self) -> float | None:
        """Utetemp fra mappingens vær-entitet (None hvis ikke tilgjengelig)."""
        weather = self._mapping.get(CONF_WEATHER_ENTITY)
        if not weather:
            return None
        ws = self.hass.states.get(weather)
        if ws is None:
            return None
        try:
            return float(ws.attributes.get("temperature"))
        except (TypeError, ValueError):
            return None

    def _wind_now(self) -> float | None:
        """Vind fra mappingens vær-entitet (None hvis ikke tilgjengelig)."""
        weather = self._mapping.get(CONF_WEATHER_ENTITY)
        if not weather:
            return None
        ws = self.hass.states.get(weather)
        if ws is None:
            return None
        try:
            return float(ws.attributes.get("wind_speed"))
        except (TypeError, ValueError):
            return None

    def _current_indoor(self) -> float | None:
        """Inntemp fra klima-entiteten (None hvis ikke tilgjengelig)."""
        climate = self.hass.states.get(self._mapping[CONF_CLIMATE_ENTITY])
        if climate is None:
            return None
        try:
            return float(climate.attributes.get("current_temperature"))
        except (TypeError, ValueError):
            return None

    def _hours(self, minutes: float | None) -> float | None:
        """Minutter → timer avrundet til nærmeste halvtime."""
        if minutes is None:
            return None
        return round(minutes / 60 * 2) / 2

    async def async_added_to_hass(self) -> None:
        """Sikre at HA foreslår timer for estimatene (gamle entiteter pinnet min)."""
        await super().async_added_to_hass()
        if not self._suggest_hours_unit:
            return
        registry = er.async_get(self.hass)
        registry.async_update_entity_options(
            self.entity_id,
            "sensor.private",
            {"suggested_unit_of_measurement": "h"},
        )


class ChurchHeatingStatusSensor(_ChurchHeatingBase):
    _suffix = "status"

    @property
    def native_value(self) -> StateType:
        state = self._state()
        return state["mode"] if state else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        mapping = self._mapping
        state = self._state()
        attrs: dict[str, Any] = {
            "location": mapping[CONF_LOCATION],
            "climate_entity": mapping[CONF_CLIMATE_ENTITY],
            "comfort_temp": float(mapping.get(CONF_COMFORT_TEMP, 21.0)),
            "eco_temp": float(mapping.get(CONF_ECO_TEMP, 10.0)),
            "lead_hours": float(mapping.get(CONF_LEAD_HOURS, 2.0)),
        }
        # Aktuell temp fra klima-entiteten — vises på dashbord-tiles
        climate = self.hass.states.get(mapping[CONF_CLIMATE_ENTITY])
        if climate is not None:
            try:
                attrs["current_temperature"] = float(
                    climate.attributes.get("current_temperature")
                )
            except (TypeError, ValueError):
                pass
        if state:
            current = state.get("current_event")
            nxt = state.get("next_event")
            attrs["current_event"] = current.summary if current else None
            attrs["current_event_start"] = _fmt(current.start) if current else None
            attrs["current_event_end"] = _fmt(current.end) if current else None
            attrs["next_event"] = nxt.summary if nxt else None
            attrs["next_event_start"] = _fmt(nxt.start) if nxt else None
            attrs["heating_starts"] = _fmt(state.get("next_change"))
        return attrs

    @property
    def icon(self) -> str:
        state = self._state()
        if state and state["mode"] == "komfort":
            return "mdi:radiator"
        return "mdi:snowflake"


class ChurchHeatingNextEventSensor(_ChurchHeatingBase):
    _suffix = "next_event"

    @property
    def native_value(self) -> StateType:
        state = self._state()
        if not state:
            return None
        nxt = state.get("next_event")
        return nxt.summary if nxt else "Ingen planlagt"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._state()
        if not state:
            return {}
        nxt = state.get("next_event")
        if nxt is None:
            return {}
        return {
            "start": _fmt(nxt.start),
            "end": _fmt(nxt.end),
            "location": nxt.location,
            "categories": nxt.categories,
            "heating_starts": _fmt(state.get("next_change")),
        }

    @property
    def icon(self) -> str:
        return "mdi:calendar-clock"


class ChurchHeatingTargetTempSensor(_ChurchHeatingBase):
    _suffix = "target_temp"

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UNIT_TEMP

    @property
    def native_value(self) -> StateType:
        state = self._state()
        return state["target_temp"] if state else None

    @property
    def icon(self) -> str:
        return "mdi:thermometer"


class ChurchHeatingEstimateSensor(_ChurchHeatingBase):
    _suffix = "estimate"

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = "h"
    # Foreslå timer til HA (registeret pinnet tidligere «min» på gamle
    # entiteter); brukerens eget enhetsvalg har alltid forrang
    _attr_suggested_unit_of_measurement = "h"
    _suggest_hours_unit = True

    def _outdoor_now(self) -> float | None:
        """Utetemp nå — arvet fra basisklassen."""
        return super()._outdoor_now()

    def _wind_now(self) -> float | None:
        return super()._wind_now()

    def _current_indoor(self) -> float | None:
        return super()._current_indoor()

    def _model(self) -> dict[str, Any] | None:
        """Vindu/rate-modellen når grunnlaget finnes.

        Datakilde: KUN bekreftede registreringer (målte + brukerbekreftede
        historikkøkter) — rå registreringer skal ikke drive estimatet.
        """
        return model_estimate_minutes(
            self.coordinator.confirmed_sessions(
                self._mapping.get(CONF_LOCATION)
            ),
            cur_indoor=self._current_indoor(),
            target=float(self._mapping.get(CONF_COMFORT_TEMP, 21.0)),
            outdoor_now=self._outdoor_now(),
            wind_now=self._wind_now(),
        )

    def _hours(self, minutes: float | None) -> float | None:
        """Minutter → timer avrundet til nærmeste halvtime."""
        if minutes is None:
            return None
        return round(minutes / 60 * 2) / 2

    @property
    def native_value(self) -> StateType:
        model = self._model()
        if model is not None:
            return self._hours(model["minutes"])
        # Fallback: gammel regresjon (kun selvregistrerte målinger)
        return self._hours(
            estimate_heating_minutes(
                self.coordinator.heating_data, self._outdoor_now()
            )
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.heating_data
        completed = [
            p
            for p in data
            if p.get("duration_min") is not None and p.get("reached") is not False
        ]
        uten = [p for p in data if p.get("reached") is False]
        mined = [p for p in data if p.get("kilde") == "historikk"]
        model = self._model()
        attrs: dict[str, Any] = {
            "antall_målinger": len(completed),
            "uten_temp_nådd": len(uten),
            "minet_fra_historikk": len(mined),
            "modell": model["modell"] if model else "regresjon",
            "weather_entity": self._mapping.get(CONF_WEATHER_ENTITY),
            "utetemp_nå": self._outdoor_now(),
            "inntemp_nå": self._current_indoor(),
        }
        if model:
            attrs["rate_per_time"] = model.get("rate")
            attrs["estimat_minutter"] = model.get("minutes")
            attrs["estimert_maks_temp"] = model.get("maks_temp")
            attrs["modell_grunnlag"] = model.get("grunnlag")
            attrs["konfidens"] = model.get("konfidens")
            attrs["vind_justert"] = model.get("vind_med")
            attrs["utetemp_justert"] = model.get("utetemp_justert")
        if completed:
            siste = completed[-1]
            attrs["siste_måling"] = siste
        if self.coordinator.heating_start.get(self._mapping[CONF_CLIMATE_ENTITY]):
            attrs["pågående_måling"] = True
        return attrs

    @property
    def icon(self) -> str:
        return "mdi:heating-coil"


class ChurchHeatingDataSensor(_ChurchHeatingBase):
    _suffix = "heating_data"

    @property
    def native_value(self) -> StateType:
        return len(
            [
                p
                for p in self.coordinator.heating_data
                if p.get("duration_min") is not None and p.get("reached") is not False
            ]
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.heating_data
        uten = [p for p in data if p.get("reached") is False]
        return {
            "målinger": data[-5:],
            "uten_temp_nådd": len(uten),
            "pågående_økt": self.coordinator.heating_start.get(
                self._mapping[CONF_CLIMATE_ENTITY]
            ),
        }

    @property
    def icon(self) -> str:
        return "mdi:database-outline"


class ChurchHeatingNextHeatingSensor(_ChurchHeatingBase):
    _suffix = "neste_oppvarming"

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = "h"
    _attr_suggested_unit_of_measurement = "h"
    _suggest_hours_unit = True

    @property
    def _next_state(self) -> dict[str, Any] | None:
        state = self._state()
        if state and state["mode"] == "øko" and state.get("next_change"):
            return state
        return None

    @property
    def native_value(self) -> StateType:
        state = self._next_state
        if not state:
            return None
        heating_start = state["next_change"]
        weather = self._mapping.get(CONF_WEATHER_ENTITY)
        fc = self.coordinator.forecast_at(weather, heating_start) if weather else None
        outdoor = fc[0] if fc else self._outdoor_now()
        wind = fc[1] if fc else self._wind_now()
        model = model_estimate_minutes(
            self.coordinator.confirmed_sessions(
                self._mapping.get(CONF_LOCATION)
            ),
            cur_indoor=float(self._mapping.get(CONF_ECO_TEMP, 10.0)),
            target=float(self._mapping.get(CONF_COMFORT_TEMP, 21.0)),
            outdoor_now=outdoor,
            wind_now=wind,
        )
        return self._hours(model["minutes"]) if model else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._next_state
        if not state:
            return {}
        heating_start = state["next_change"]
        event = state.get("next_event")
        weather = self._mapping.get(CONF_WEATHER_ENTITY)
        fc = self.coordinator.forecast_at(weather, heating_start) if weather else None
        outdoor = fc[0] if fc else self._outdoor_now()
        wind = fc[1] if fc else self._wind_now()
        eco = float(self._mapping.get(CONF_ECO_TEMP, 10.0))
        comfort = float(self._mapping.get(CONF_COMFORT_TEMP, 21.0))
        model = model_estimate_minutes(
            self.coordinator.confirmed_sessions(
                self._mapping.get(CONF_LOCATION)
            ),
            cur_indoor=eco,
            target=comfort,
            outdoor_now=outdoor,
            wind_now=wind,
        )
        attrs: dict[str, Any] = {
            "kilde": "prognose" if fc else "vær-nå",
            "prognose_utetemp_ved_oppstart": outdoor,
            "prognose_vind_ved_oppstart": wind,
            "antatt_inntemp_ved_oppstart": eco,
            "varmeplan_start": _fmt(heating_start),
        }
        if event is not None:
            attrs["arrangement"] = event.summary
            attrs["arrangement_start"] = _fmt(event.start)
        if model:
            attrs["konfidens"] = model.get("konfidens")
            attrs["estimert_maks_temp"] = model.get("maks_temp")
            attrs["bekreftede_registreringer"] = len(
                self.coordinator.confirmed_sessions(
                    self._mapping.get(CONF_LOCATION)
                )
            )
            if event is not None:
                anbefalt = event.start - timedelta(minutes=model["minutes"])
                attrs["anbefalt_oppstart"] = _fmt(anbefalt)
        return attrs

    @property
    def icon(self) -> str:
        return "mdi:clock-fast"


class ChurchHeatingNextChangeSensor(_ChurchHeatingBase):
    _suffix = "next_change"

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        state = self._state()
        return state.get("next_change") if state else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._state()
        if not state:
            return {}
        nxt = state.get("next_event")
        return {
            "next_mode": "øko" if state["mode"] == "komfort" else "komfort",
            "next_event": nxt.summary if nxt else None,
        }

    @property
    def icon(self) -> str:
        return "mdi:clock-outline"
