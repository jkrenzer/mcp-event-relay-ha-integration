"""Validate the secret-free Home Assistant Supervisor discovery contract."""
from __future__ import annotations

import re

from .sender import validate_target_url

_APP_SLUG = re.compile(r"(?:local|core|[0-9a-f]{8})_event_relay\Z", re.ASCII)
_SOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z", re.ASCII)


def supervisor_target(discovery_info):
    """Return the validated Relay endpoint, source and stable app identity."""
    config = getattr(discovery_info, "config", None)
    slug = getattr(discovery_info, "slug", None)
    if type(config) is not dict or set(config) != {"addon", "host", "port", "source"}:
        raise ValueError("invalid Supervisor discovery config")
    host, port, source = config["host"], config["port"], config["source"]
    if (config["addon"] != "Event Relay" or type(slug) is not str
            or not _APP_SLUG.fullmatch(slug) or host != slug.replace("_", "-")
            or type(port) is not int or port != 8766
            or type(source) is not str or not _SOURCE.fullmatch(source)):
        raise ValueError("invalid Supervisor Relay identity")
    target = f"http://{host}:8766/webhooks/{source}"
    validate_target_url(target, source)
    return target, source, f"supervisor:{slug}:{source}"
