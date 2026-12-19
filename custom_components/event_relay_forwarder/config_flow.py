"""User-confirmed local Supervisor discovery and manual Relay setup."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers import selector

from .const import DOMAIN
from .discovery import endpoint_unique_id, supervisor_target
from .sender import PUBLIC_HTTPS, TARGET_PROFILES, configured_private_ip, validate_target_url
from .payload import rule_options, rules_mapping, saved_rules


def _secret_selector():
    return selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))


def _rules_selector():
    return selector.ObjectSelector()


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
                destination = _destination_settings(user_input, target, source)
                _validate_secret(user_input["secret"])
                rules = _rules_for_input(user_input)
                await self.async_set_unique_id(_manual_unique_id(target))
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Event Relay",
                    data={"target_url": target, "source": source, "secret": user_input["secret"],
                          **destination},
                    options=rules,
                )
            except _InvalidDestination as exc:
                errors[exc.field] = str(exc)
            except _InvalidRules:
                errors["event_rules_yaml"] = "invalid_rules"
            except ValueError:
                errors["base"] = "invalid_configuration"
        return self.async_show_form(
            step_id="user", data_schema=_manual_schema(), errors=errors,
        )

    async def async_step_reconfigure(self, user_input=None):
        """Change the security profile or address pin for the existing route."""
        entry = self._get_reconfigure_entry()
        errors = {}
        if user_input is not None:
            try:
                destination = _destination_settings(
                    user_input, entry.data["target_url"], entry.data["source"],
                )
            except _InvalidDestination as exc:
                errors[exc.field] = str(exc)
            else:
                return self.async_update_reload_and_abort(entry, data_updates=destination)
        return self.async_show_form(
            step_id="reconfigure", data_schema=vol.Schema(_destination_schema(entry.data)),
            description_placeholders={"target": entry.data["target_url"]}, errors=errors,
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
                rules = _rules_for_input(user_input)
                return self.async_create_entry(
                    title=getattr(self._discovery, "name", "Event Relay"),
                    data={"target_url": self._target, "source": self._source,
                          "secret": user_input["secret"]},
                    options=rules,
                )
            except _InvalidRules:
                errors["event_rules_yaml"] = "invalid_rules"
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
                options = self.config_entry.options | rule_options(saved_rules(user_input))
                return self.async_create_entry(title="", data=options)
            except ValueError:
                errors["event_rules_yaml"] = "invalid_rules"
        try:
            current = rules_mapping(saved_rules(self.config_entry.options))
        except ValueError:
            current = {}
            errors.setdefault("event_rules_yaml", "invalid_rules")
        return self.async_show_form(
            step_id="init", data_schema=vol.Schema({
                vol.Optional("event_rules_yaml", default=current): _rules_selector(),
            }), errors=errors,
        )


def _manual_schema():
    return vol.Schema({
        vol.Required("target_url"): selector.TextSelector(),
        **_destination_schema({}),
        vol.Required("source", default="homeassistant"): selector.TextSelector(),
        vol.Required("secret"): _secret_selector(),
        vol.Optional("event_rules_yaml", default={}): _rules_selector(),
    })


class _InvalidRules(ValueError):
    """The YAML forwarding map is not valid."""


def _rules_for_input(user_input):
    try:
        return rule_options(saved_rules(user_input))
    except ValueError as exc:
        raise _InvalidRules from exc


class _InvalidDestination(ValueError):
    def __init__(self, field, reason):
        self.field = field
        super().__init__(reason)


def _destination_schema(existing):
    return {
        vol.Required("destination_profile", default=existing.get("destination_profile", PUBLIC_HTTPS)):
            selector.SelectSelector(selector.SelectSelectorConfig(
                options=list(TARGET_PROFILES), translation_key="destination_profile")),
        vol.Optional("private_ip", default=existing.get("private_ip", "")): selector.TextSelector(),
    }


def _destination_settings(user_input, target, source):
    profile = user_input.get("destination_profile", PUBLIC_HTTPS)
    value = user_input.get("private_ip", "")
    try:
        private = configured_private_ip(profile, value)
    except ValueError as exc:
        reason = "private_ip_not_allowed" if profile == PUBLIC_HTTPS else "invalid_private_ip"
        raise _InvalidDestination("private_ip", reason) from exc
    private_ip = str(private) if private is not None else ""
    try:
        validate_target_url(target, source, profile=profile, private_ip=private_ip)
    except ValueError as exc:
        raise _InvalidDestination("destination_profile", "invalid_destination_url") from exc
    return {"destination_profile": profile, "private_ip": private_ip}


def _confirmation_schema():
    return vol.Schema({
        vol.Required("secret"): _secret_selector(),
        vol.Optional("event_rules_yaml", default={}): _rules_selector(),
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
