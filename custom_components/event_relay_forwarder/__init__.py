"""Forward selected Home Assistant events to an Event Relay."""
from __future__ import annotations

from functools import partial

async def async_setup(hass, config):
    return True


async def async_setup_entry(hass, entry):
    from .const import DOMAIN
    from .delivery_health import clear_delivery_issue, delivery_health_for_entry
    from .payload import parse_rules, saved_rules
    from .runtime import EventForwarder, PrefixRouter
    from .sender import PUBLIC_HTTPS, send_signed_event, validate_target_url
    from homeassistant.core import callback

    rules = parse_rules(saved_rules(entry.options))
    if not rules:
        clear_delivery_issue(hass, entry.entry_id)
    profile = entry.data.get("destination_profile", PUBLIC_HTTPS)
    private_ip = entry.data.get("private_ip", "")
    validate_target_url(entry.data["target_url"], entry.data["source"],
                        profile=profile, private_ip=private_ip)
    entry_state = hass.data.setdefault(DOMAIN, {})
    prefix_router = None
    if any(name.endswith("*") for name in rules):
        if (prefix_router := entry_state.get("_prefix_router")) is None:
            prefix_router = entry_state["_prefix_router"] = PrefixRouter()
    forwarder = EventForwarder(
        source=entry.data["source"],
        target_url=entry.data["target_url"],
        secret=entry.data["secret"].encode("ascii"),
        rules=rules,
        prefix_router=prefix_router,
        delivery_health=delivery_health_for_entry(hass, entry) if rules else None,
        sender=partial(send_signed_event, profile=profile, private_ip=private_ip),
        executor=hass.async_add_executor_job,
        create_task=lambda coroutine: entry.async_create_background_task(
            hass, coroutine, "Event Relay Forwarder event delivery",
        ),
    )
    await forwarder.async_start(hass.bus, callback)
    entry_state[entry.entry_id] = forwarder
    return True


async def async_unload_entry(hass, entry):
    from .const import DOMAIN

    forwarder = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if forwarder is not None:
        await forwarder.async_stop()
    if getattr(entry, "disabled_by", None) is not None:
        from .delivery_health import clear_delivery_issue

        clear_delivery_issue(hass, entry.entry_id)
    return True


async def async_remove_entry(hass, entry):
    """Discard a warning for a source the operator removed."""
    from .delivery_health import clear_delivery_issue

    clear_delivery_issue(hass, entry.entry_id)
