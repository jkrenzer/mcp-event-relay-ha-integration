"""Validate the secret-free Home Assistant Supervisor discovery contract."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit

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
    return target, source, endpoint_unique_id(target, source)


def endpoint_unique_id(target, source):
    """Use one stable identity for manual and Supervisor discovery of a route."""
    parsed = urlsplit(target)
    scheme = parsed.scheme.lower()
    host = parsed.hostname.lower() if parsed.hostname else ""
    port = parsed.port or (8766 if scheme == "http" else 443)
    default_port = 8766 if scheme == "http" else 443
    authority = host if port == default_port else f"{host}:{port}"
    route = f"{scheme}://{authority}/webhooks/{source}"
    return "relay:" + hashlib.sha256(route.encode("ascii")).hexdigest()
