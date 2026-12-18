"""Bounded, field-allowlisted projection of a Home Assistant event."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import re
from collections.abc import Mapping

try:
    from homeassistant.core import State as HomeAssistantState
except ImportError:
    HomeAssistantState = None
try:
    from homeassistant.util.read_only_dict import ReadOnlyDict as HomeAssistantReadOnlyDict
except ImportError:
    HomeAssistantReadOnlyDict = None

from .const import MAX_BODY, MAX_EVENTS, MAX_FIELDS

_EVENT = re.compile(r"[a-z0-9_][a-z0-9_.-]{0,62}\Z", re.ASCII)
# Match Relay's payload-key contract, excluding dots because this config uses
# dots to separate nested path components.
_FIELD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z", re.ASCII)
_SENSITIVE_NAMES = {"auth", "authorization", "cookie", "credential", "credentials", "password",
                    "passwd", "secret", "token", "apikey", "privatekey"}
MAX_PROJECTED_NODES = 256
MAX_PROJECTED_TEXT_BYTES = 4096


def _sensitive(key):
    normalized = re.sub(r"([a-z])([A-Z])", r"\1_\2", key).lower()
    compact = re.sub(r"[^a-z]", "", normalized)
    parts = re.split(r"[_\-.]+", normalized)
    return (any(part in _SENSITIVE_NAMES for part in parts) or compact in _SENSITIVE_NAMES or compact.endswith(
        ("token", "password", "passwd", "secret", "credential", "credentials", "apikey", "privatekey"))
    )


class InvalidEvent(ValueError):
    """The configured projection cannot safely represent this event."""


def parse_rules(value: str) -> dict[str, tuple[tuple[str, ...], ...]]:
    if type(value) is not str or len(value) > 8192:
        raise ValueError("Event rules must be bounded text")
    rules: dict[str, tuple[tuple[str, ...], ...]] = {}
    for line in value.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.count(":") != 1:
            raise ValueError("Use one event name, a colon, then comma-separated data fields")
        event_type, raw_fields = (part.strip() for part in line.split(":", 1))
        fields = [part.strip().split(".") for part in raw_fields.split(",")]
        if (not _EVENT.fullmatch(event_type) or event_type == "state_reported"
                or event_type in rules or not raw_fields
                or not 1 <= len(fields) <= MAX_FIELDS
                or any(not 1 <= len(path) <= 4 or any(not _FIELD.fullmatch(key) for key in path)
                       for path in fields)
                or any(_sensitive(key) for path in fields for key in path)
                or len({tuple(path) for path in fields}) != len(fields)
                or any(left == right[:len(left)] or right == left[:len(right)]
                       for index, left in enumerate(fields) for right in fields[index + 1:])):
            raise ValueError(
                "Use unique supported event names and non-overlapping selected fields; "
                "state_reported is not supported until entity filters are available"
            )
        rules[event_type] = tuple(tuple(path) for path in fields)
        if len(rules) > MAX_EVENTS:
            raise ValueError("At most 16 event rules are allowed")
    return rules


def _state_mapping(value):
    """Expose a deliberately small set of fields from a real HA State object."""
    if HomeAssistantState is None or type(value) is not HomeAssistantState:
        return value
    attributes = value.attributes
    fields = {"entity_id": value.entity_id, "state": value.state,
              "attributes": attributes}
    for name in ("last_changed", "last_updated", "last_reported"):
        item = getattr(value, name, None)
        if item is not None:
            if not isinstance(item, datetime) or item.tzinfo is None:
                raise InvalidEvent("state timestamp is invalid")
            fields[name] = item.isoformat()
    return fields


def _safe(value, depth=0, budget=None):
    if depth > 4:
        raise InvalidEvent("payload nesting exceeds limit")
    if budget is None:
        budget = [0, 0]
    budget[0] += 1
    if budget[0] > MAX_PROJECTED_NODES:
        raise InvalidEvent("payload node count exceeds limit")
    value = _state_mapping(value)
    if HomeAssistantReadOnlyDict is not None and type(value) is HomeAssistantReadOnlyDict:
        if len(value) > 16:
            raise InvalidEvent("payload map exceeds member limit")
        value = {key: value[key] for key in value}
    if value is None or type(value) is bool:
        return value
    if type(value) is int and abs(value) <= 2**53 - 1:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if type(value) is str and len(value) <= 256:
        try:
            byte_count = len(value.encode("utf-8"))
        except UnicodeError:
            raise InvalidEvent("payload contains invalid text") from None
        budget[1] += byte_count
        if budget[1] > MAX_PROJECTED_TEXT_BYTES:
            raise InvalidEvent("payload text exceeds aggregate limit")
        return value
    if type(value) is list and len(value) <= 16:
        return [_safe(item, depth + 1, budget) for item in value]
    if type(value) is dict and len(value) <= 16:
        result = {}
        for key, item in value.items():
            if type(key) is not str or not _FIELD.fullmatch(key):
                raise InvalidEvent("payload contains an invalid field name")
            budget[1] += len(key.encode("utf-8"))
            if budget[1] > MAX_PROJECTED_TEXT_BYTES:
                raise InvalidEvent("payload text exceeds aggregate limit")
            if _sensitive(key):
                continue
            result[key] = _safe(item, depth + 1, budget)
        return result
    raise InvalidEvent("payload contains an unsupported value")


def _put_path(target, path, value):
    node = target
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value


def project_event(event_type, data, occurred_at, context_id, fields):
    if (type(event_type) is not str or not _EVENT.fullmatch(event_type)
            or type(data) is not dict or len(data) > 256 or type(fields) is not tuple):
        raise InvalidEvent("event shape is invalid")
    projected = {}
    budget = [0, 0]
    for path in fields:
        current = data
        for key in path:
            current = _state_mapping(current)
            if not isinstance(current, Mapping) or key not in current:
                current = None
                break
            current = current[key]
        if current is not None:
            _put_path(projected, path, _safe(current, budget=budget))
    if not projected:
        return None
    if (not isinstance(occurred_at, datetime) or occurred_at.tzinfo is None
            or occurred_at.utcoffset() is None):
        raise InvalidEvent("event timestamp is invalid")
    timestamp = occurred_at.astimezone(timezone.utc).isoformat(timespec="auto").replace("+00:00", "Z")
    safe_payload = _safe(projected)
    safe_context = (context_id if type(context_id) is str and len(context_id) <= 128
                    and context_id.isascii() and re.fullmatch(r"[A-Za-z0-9_.-]*", context_id) else "")
    identity = json.dumps([event_type, safe_context,
                           timestamp, safe_payload], ensure_ascii=True, sort_keys=True,
                          separators=(",", ":")).encode("ascii")
    message_id = hashlib.sha256(identity).hexdigest()
    body = json.dumps({"type": "ha.event", "timestamp": timestamp,
                       "payload": {"event_type": event_type, "data": safe_payload}},
                      ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_BODY:
        raise InvalidEvent("projected event exceeds size limit")
    return message_id, body
