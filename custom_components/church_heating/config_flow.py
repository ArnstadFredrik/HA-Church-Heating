"""Config flow for Kirkevarme.

Steg 1 (user): ICS-URL + oppdateringsintervall.
Options flow:  legg til / fjern sted-mappings, endre feedinnstillinger.
"""
from __future__ import annotations

from typing import Any
import uuid

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)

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
    DEFAULT_COMFORT_TEMP,
    DEFAULT_DELAY_OFF_MINUTES,
    DEFAULT_ECO_TEMP,
    DEFAULT_LEAD_HOURS,
    DEFAULT_OFFLINE_GRACE_MINUTES,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    merged_entry_data,
)


def _mapping_schema(mapping: dict[str, Any] | None = None) -> vol.Schema:
    m = mapping or {}
    fields = {
        vol.Required(
            CONF_LOCATION, default=m.get(CONF_LOCATION, "")
        ): TextSelector(),
        vol.Required(
            CONF_CLIMATE_ENTITY, default=m.get(CONF_CLIMATE_ENTITY)
        ): EntitySelector(EntitySelectorConfig(domain="climate")),
        vol.Required(
            CONF_COMFORT_TEMP,
            default=m.get(CONF_COMFORT_TEMP, DEFAULT_COMFORT_TEMP),
        ): NumberSelector(NumberSelectorConfig(min=5, max=35, step=0.5)),
        vol.Required(
            CONF_ECO_TEMP,
            default=m.get(CONF_ECO_TEMP, DEFAULT_ECO_TEMP),
        ): NumberSelector(NumberSelectorConfig(min=0, max=20, step=0.5)),
        vol.Required(
            CONF_LEAD_HOURS,
            default=m.get(CONF_LEAD_HOURS, DEFAULT_LEAD_HOURS),
        ): NumberSelector(NumberSelectorConfig(min=0.5, max=24, step=0.5)),
        vol.Required(
            CONF_DELAY_OFF_MINUTES,
            default=m.get(
                CONF_DELAY_OFF_MINUTES, DEFAULT_DELAY_OFF_MINUTES
            ),
        ): NumberSelector(NumberSelectorConfig(min=0, max=720, step=15)),
    }
    weather = m.get(CONF_WEATHER_ENTITY)
    if weather:
        fields[vol.Optional(CONF_WEATHER_ENTITY, default=weather)] = EntitySelector(
            EntitySelectorConfig(domain="weather")
        )
    else:
        # Ingen default → nøkkelen utelates hvis brukeren ikke velger noe
        fields[vol.Optional(CONF_WEATHER_ENTITY)] = EntitySelector(
            EntitySelectorConfig(domain="weather")
        )
    return vol.Schema(fields)


class ChurchHeatingConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Opprett en ny feed-entry."""

    VERSION = 1

    async def async_step_user(self, user_input=None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url: str = user_input[CONF_ICS_URL].strip()
            if not url.lower().startswith(("http://", "https://", "webcal://")):
                errors[CONF_ICS_URL] = "invalid_url"
            else:
                if url.lower().startswith("webcal://"):
                    url = "https://" + url[len("webcal://") :]
                # Unike entrys per URL
                await self.async_set_unique_id(url)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Kirkevarme",
                    data={
                        CONF_ICS_URL: url,
                        CONF_UPDATE_INTERVAL: user_input.get(
                            CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL
                        ),
                        CONF_MAPPINGS: [],
                    },
                )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ICS_URL): TextSelector(),
                    vol.Required(
                        CONF_UPDATE_INTERVAL, default=DEFAULT_UPDATE_INTERVAL
                    ): NumberSelector(NumberSelectorConfig(min=5, max=720, step=5)),
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> ChurchHeatingOptionsFlow:
        # HA injiserer config_entry selv (read-only property siden 2024.12) —
        # aldri sett den manuelt i OptionsFlow.__init__
        return ChurchHeatingOptionsFlow()


class ChurchHeatingOptionsFlow(config_entries.OptionsFlow):
    """Administrer sted-mappings og feedinnstillinger."""

    def __init__(self) -> None:
        self._pending: dict[str, Any] | None = None
        self._edit_id: str | None = None

    async def async_step_init(self, user_input=None) -> FlowResult:
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "add_location",
                "edit_location",
                "remove_location",
                "feed_settings",
            ],
        )

    async def async_step_edit_location(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        merged = merged_entry_data(self.config_entry)
        mappings = list(merged.get(CONF_MAPPINGS, []))
        if not mappings:
            return self.async_abort(reason="no_mappings")

        # Steg 1: velg hvilket sted som skal redigeres
        if self._edit_id is None:
            if user_input is not None:
                self._edit_id = user_input["mapping_id"]
                return await self.async_step_edit_location()
            choices = [
                {
                    "value": m[CONF_MAPPING_ID],
                    "label": f"{m[CONF_LOCATION]} → {m[CONF_CLIMATE_ENTITY]}",
                }
                for m in mappings
            ]
            return self.async_show_form(
                step_id="edit_location",
                data_schema=vol.Schema(
                    {
                        vol.Required("mapping_id"): SelectSelector(
                            SelectSelectorConfig(
                                options=choices,
                                multiple=False,
                                mode=SelectSelectorMode.DROPDOWN,
                            )
                        )
                    }
                ),
            )

        target = next(
            (m for m in mappings if m[CONF_MAPPING_ID] == self._edit_id), None
        )
        if target is None:
            self._edit_id = None
            return self.async_abort(reason="no_mappings")

        # Steg 2: forhåndsfylt skjema; lagre erstatter mappingen (samme id).
        # {**target, ...} bevarer felter som ikke er i skjemaet (f.eks. weather_entity)
        if user_input is not None and CONF_LOCATION in user_input:
            updated = {
                **target,
                CONF_LOCATION: user_input[CONF_LOCATION],
                CONF_CLIMATE_ENTITY: user_input[CONF_CLIMATE_ENTITY],
                CONF_COMFORT_TEMP: float(user_input[CONF_COMFORT_TEMP]),
                CONF_ECO_TEMP: float(user_input[CONF_ECO_TEMP]),
                CONF_LEAD_HOURS: float(user_input[CONF_LEAD_HOURS]),
                CONF_DELAY_OFF_MINUTES: float(user_input[CONF_DELAY_OFF_MINUTES]),
                CONF_WEATHER_ENTITY: user_input.get(CONF_WEATHER_ENTITY),
            }
            mappings = [
                updated if m[CONF_MAPPING_ID] == self._edit_id else m
                for m in mappings
            ]
            self._edit_id = None
            return self._save(mappings)
        return self.async_show_form(
            step_id="edit_location", data_schema=_mapping_schema(target)
        )

    async def async_step_add_location(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            merged = merged_entry_data(self.config_entry)
            mappings = list(merged.get(CONF_MAPPINGS, []))
            mappings.append(
                {
                    CONF_MAPPING_ID: uuid.uuid4().hex[:12],
                    CONF_LOCATION: user_input[CONF_LOCATION],
                    CONF_CLIMATE_ENTITY: user_input[CONF_CLIMATE_ENTITY],
                    CONF_COMFORT_TEMP: float(user_input[CONF_COMFORT_TEMP]),
                    CONF_ECO_TEMP: float(user_input[CONF_ECO_TEMP]),
                    CONF_LEAD_HOURS: float(user_input[CONF_LEAD_HOURS]),
                    CONF_DELAY_OFF_MINUTES: float(
                        user_input[CONF_DELAY_OFF_MINUTES]
                    ),
                    CONF_WEATHER_ENTITY: user_input.get(CONF_WEATHER_ENTITY),
                }
            )
            return self._save(mappings)
        return self.async_show_form(
            step_id="add_location", data_schema=_mapping_schema()
        )

    async def async_step_remove_location(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        mappings = list(merged_entry_data(self.config_entry).get(CONF_MAPPINGS, []))
        if not mappings:
            return self.async_abort(reason="no_mappings")
        if user_input is not None:
            to_remove = set(user_input[CONF_MAPPINGS])
            mappings = [
                m for m in mappings if m[CONF_MAPPING_ID] not in to_remove
            ]
            return self._save(mappings)
        choices = [
            {
                "value": m[CONF_MAPPING_ID],
                "label": f"{m[CONF_LOCATION]} → {m[CONF_CLIMATE_ENTITY]}",
            }
            for m in mappings
        ]
        return self.async_show_form(
            step_id="remove_location",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_MAPPINGS): SelectSelector(
                        SelectSelectorConfig(
                            options=choices,
                            multiple=True,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            description_placeholders={
                "choices": "\n".join(
                    f"{m[CONF_LOCATION]} → {m[CONF_CLIMATE_ENTITY]}"
                    for m in mappings
                ),
            },
        )

    async def async_step_feed_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            merged = merged_entry_data(self.config_entry)
            new_data = {**merged}
            new_data[CONF_ICS_URL] = user_input[CONF_ICS_URL].strip()
            new_data[CONF_UPDATE_INTERVAL] = int(
                user_input[CONF_UPDATE_INTERVAL]
            )
            new_data[CONF_NOTIFY_TRANSITIONS] = bool(
                user_input.get(CONF_NOTIFY_TRANSITIONS, True)
            )
            new_data[CONF_OFFLINE_GRACE_MINUTES] = float(
                user_input[CONF_OFFLINE_GRACE_MINUTES]
            )
            return self.async_create_entry(title="", data=new_data)
        return self.async_show_form(
            step_id="feed_settings",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_ICS_URL,
                        default=merged_entry_data(self.config_entry)[CONF_ICS_URL],
                    ): TextSelector(),
                    vol.Required(
                        CONF_UPDATE_INTERVAL,
                        default=merged_entry_data(self.config_entry).get(
                            CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL
                        ),
                    ): NumberSelector(NumberSelectorConfig(min=5, max=720, step=5)),
                    vol.Required(
                        CONF_NOTIFY_TRANSITIONS,
                        default=merged_entry_data(self.config_entry).get(
                            CONF_NOTIFY_TRANSITIONS, True
                        ),
                    ): BooleanSelector(),
                    vol.Required(
                        CONF_OFFLINE_GRACE_MINUTES,
                        default=merged_entry_data(self.config_entry).get(
                            CONF_OFFLINE_GRACE_MINUTES,
                            DEFAULT_OFFLINE_GRACE_MINUTES,
                        ),
                    ): NumberSelector(NumberSelectorConfig(min=1, max=60, step=1)),
                }
            ),
        )

    def _save(self, mappings: list[dict[str, Any]]) -> FlowResult:
        new_data = {
            **merged_entry_data(self.config_entry),
            CONF_MAPPINGS: mappings,
        }
        return self.async_create_entry(title="", data=new_data)
