"""User-confirmed local Supervisor discovery and manual Relay setup."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers import selector

from .const import DOMAIN
from .discovery import endpoint_unique_id, supervisor_target
from .sender import validate_target_url
from .payload import parse_rules


def _secret_selector():
    return selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))


def _rules_selector():
    return selector.TextSelector(selector.TextSelectorConfig(multiline=True))


class EventRelayConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self):
        self._discovery = None
        self._target = None
        self._source = None
        self._unique_id = None

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                target, source = user_input["target_url"], user_input["source"]
                _validate_source(source)
                validate_target_url(target, source)
                _validate_secret(user_input["secret"])
                parse_rules(user_input["event_rules"])
                await self.async_set_unique_id(_manual_unique_id(target))
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Event Relay",
                    data={"target_url": target, "source": source, "secret": user_input["secret"]},
                    options={"event_rules": user_input["event_rules"]},
                )
            except ValueError:
                errors["base"] = "invalid_configuration"
        return self.async_show_form(
            step_id="user", data_schema=_manual_schema(), errors=errors,
        )

    async def async_step_hassio(self, discovery_info):
        try:
            target, source, unique_id = supervisor_target(discovery_info)
        except (AttributeError, TypeError, ValueError):
            return self.async_abort(reason="invalid_discovery")
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        self._discovery = discovery_info
        self._target = target
        self._source = source
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                _validate_secret(user_input["secret"])
                parse_rules(user_input["event_rules"])
                return self.async_create_entry(
                    title=getattr(self._discovery, "name", "Event Relay"),
                    data={"target_url": self._target, "source": self._source,
                          "secret": user_input["secret"]},
                    options={"event_rules": user_input["event_rules"]},
                )
            except ValueError:
                errors["base"] = "invalid_configuration"
        return self.async_show_form(
            step_id="hassio_confirm", data_schema=_confirmation_schema(), errors=errors,
            description_placeholders={"target": self._target, "app_name": getattr(self._discovery, "name", "Event Relay")},
        )

    @staticmethod
    def async_get_options_flow(config_entry):
        return EventRelayOptionsFlow()


class EventRelayOptionsFlow(config_entries.OptionsFlowWithReload):
    async def async_step_init(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                parse_rules(user_input["event_rules"])
                return self.async_create_entry(title="", data=user_input)
            except ValueError:
                errors["base"] = "invalid_rules"
        return self.async_show_form(
            step_id="init", data_schema=vol.Schema({
                vol.Required("event_rules", default=self.config_entry.options.get("event_rules", "")):
                    _rules_selector(),
            }), errors=errors,
        )


def _manual_schema():
    return vol.Schema({
        vol.Required("target_url"): selector.TextSelector(),
        vol.Required("source", default="homeassistant"): selector.TextSelector(),
        vol.Required("secret"): _secret_selector(),
        vol.Required("event_rules", default=""): _rules_selector(),
    })


def _confirmation_schema():
    return vol.Schema({
        vol.Required("secret"): _secret_selector(),
        vol.Required("event_rules", default=""): _rules_selector(),
    })


def _validate_source(source):
    if type(source) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", source):
        raise ValueError("invalid Relay source")


def _validate_secret(value):
    if (type(value) is not str or not 32 <= len(value) <= 64 or not value.isascii()
            or any(not 33 <= ord(char) <= 126 for char in value)):
        raise ValueError("enter a 32 to 64 character printable ASCII shared key")


def _manual_unique_id(target):
    parsed = urlsplit(target)
    source = parsed.path.removeprefix("/webhooks/")
    return endpoint_unique_id(target, source)
