"""Forward selected Home Assistant events to an Event Relay."""
from __future__ import annotations

async def async_setup(hass, config):
    return True


async def async_setup_entry(hass, entry):
    from .const import DOMAIN
    from .runtime import EventForwarder, parse_rules
    from .sender import send_signed_event
    from homeassistant.core import callback

    rules = parse_rules(entry.options.get("event_rules", ""))
    forwarder = EventForwarder(
        source=entry.data["source"],
        target_url=entry.data["target_url"],
        secret=entry.data["secret"].encode("ascii"),
        rules=rules,
        sender=send_signed_event,
        executor=hass.async_add_executor_job,
        create_task=lambda coroutine: entry.async_create_background_task(
            hass, coroutine, "Event Relay Forwarder event delivery",
        ),
    )
    await forwarder.async_start(hass.bus, callback)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = forwarder
    return True


async def async_unload_entry(hass, entry):
    from .const import DOMAIN

    forwarder = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if forwarder is not None:
        await forwarder.async_stop()
    return True
