"""Konstanter for Kirkevarme."""
from __future__ import annotations

DOMAIN = "church_heating"

CONF_ICS_URL = "ics_url"
CONF_UPDATE_INTERVAL = "update_interval"
CONF_NOTIFY_TRANSITIONS = "notify_transitions"
CONF_MAPPINGS = "mappings"

# Felt i hver mapping
CONF_MAPPING_ID = "id"
CONF_LOCATION = "location"
CONF_CLIMATE_ENTITY = "climate_entity"
CONF_WEATHER_ENTITY = "weather_entity"
CONF_DELAY_OFF_MINUTES = "delay_off_minutes"
CONF_COMFORT_TEMP = "comfort_temp"
CONF_ECO_TEMP = "eco_temp"
CONF_LEAD_HOURS = "lead_hours"

DEFAULT_UPDATE_INTERVAL = 30  # minutter mellom feed-henting
DEFAULT_COMFORT_TEMP = 21.0
DEFAULT_ECO_TEMP = 10.0
DEFAULT_LEAD_HOURS = 2.0

UNIT_TEMP = "°C"

# Maks antall oppvarmingsmålinger som beholdes per entry
HEATING_DATA_MAX_POINTS = 200
# Persistert register over slettede perioder — hindrer at mining
# henter inn slettede registreringer på nytt
DELETED_MAX_POINTS = 200

# Standard ettervarme etter arrangementslutt, pr sted (minutter)
DEFAULT_DELAY_OFF_MINUTES = 60.0

# Grønnsgrense før «climate-entitet utilgjengelig»-varsel (minutter):
# korte devismart-blipp / sakenhetsregistrering under oppstart skal
# ikke varsle — varsel først når utilgjengeligheten varer lenger enn dette
CONF_OFFLINE_GRACE_MINUTES = "offline_grace_minutes"
DEFAULT_OFFLINE_GRACE_MINUTES = 5.0

# Sikkerhetsgrense: oppvarmingsøkter eldre enn dette avsluttes og
# registreres som «temp ikke nådd» (f.eks. hvis vinduet aldri sluttet rent)
MAX_HEATING_SESSION_SECONDS = 36 * 3600

# Tilstandsverdier for sensorene (norsk, følger HA-Room-Climate-konvensjonen)
MODE_COMFORT = "komfort"
MODE_ECO = "øko"

EVENT_TRANSITION = "church_heating_transition"


def merged_entry_data(entry) -> dict:
    """Flett entry.data og entry.options — options vinner.

    Options flow skriver til entry.options, config flow til entry.data.
    Koordinator/sensorer skal alltid lese den flettede visningen, ellers
    forsvinner verdier som er satt via options flow.
    """
    return {**entry.data, **entry.options}
