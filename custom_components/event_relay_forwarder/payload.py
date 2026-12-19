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


MAX_RULE_TEXT = 8192
MAX_EVENT_PREFIXES = 4
MAX_WILDCARD_SCAN = 64
_EVENT_PREFIX = re.compile(r"[a-z][a-z0-9_]{6,60}_\Z", re.ASCII)
_RESERVED_PREFIX_FAMILIES = (
    "homeassistant_", "state_", "call_service", "service_", "component_",
    "automation_", "script_",
)


def _paths_overlap(left, right):
    """Reject ancestor/descendant, exact/wildcard and wildcard/wildcard overlap."""
    for first, second in zip(left, right):
        first_wild, second_wild = first.endswith("*"), second.endswith("*")
        if first_wild and second_wild:
            a, b = first[:-1], second[:-1]
            return a.startswith(b) or b.startswith(a)
        if first_wild:
            return second.startswith(first[:-1])
        if second_wild:
            return first.startswith(second[:-1])
        if first != second:
            return False
    return True


def _legacy_input(value):
    """Read the exact-rule text used before the YAML options editor."""
    if len(value) > MAX_RULE_TEXT:
        raise ValueError("Event rules exceed the text limit")
    rules = {}
    for line in value.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.count(":") != 1:
            raise ValueError("Invalid legacy event rule")
        event_type, raw_fields = (part.strip() for part in line.split(":", 1))
        if event_type in rules or len(rules) >= MAX_EVENTS or "*" in line:
            raise ValueError("Invalid legacy event rule")
        rules[event_type] = [part.strip() for part in raw_fields.split(",")]
    return rules


def parse_rules(value) -> dict[str, tuple[tuple[str, ...], ...]]:
    """Compile bounded YAML/JSON mappings or previously saved exact-rule text."""
    if type(value) is str:
        value = _legacy_input(value)
    if type(value) is not dict or len(value) > MAX_EVENTS:
        raise ValueError("Use a mapping of event names to field lists")
    rules = {}
    prefixes = []
    text_size = -1
    for event_type, raw_fields in value.items():
        if type(event_type) is not str or len(event_type) > 63:
            raise ValueError("Invalid event name")
        if event_type.endswith("*"):
            prefix = event_type[:-1]
            if (not _EVENT_PREFIX.fullmatch(prefix)
                    or prefix.startswith(_RESERVED_PREFIX_FAMILIES)
                    or len(prefixes) >= MAX_EVENT_PREFIXES
                    or any(prefix.startswith(other) or other.startswith(prefix) for other in prefixes)):
                raise ValueError("Use non-overlapping trailing prefixes for custom event names")
            prefixes.append(prefix)
        elif not _EVENT.fullmatch(event_type) or event_type == "state_reported":
            raise ValueError("Invalid or unsupported event name")
        if type(raw_fields) is not list or not 1 <= len(raw_fields) <= MAX_FIELDS:
            raise ValueError("Use nonempty field lists within the field limit")

        text_size += len(event_type) + 1
        fields = []
        for field in raw_fields:
            if type(field) is not str or not 1 <= len(field) <= 259:
                raise ValueError("Invalid field path")
            text_size += len(field) + 1
            if text_size > MAX_RULE_TEXT:
                raise ValueError("Event rules exceed the text limit")
            path = tuple(field.split("."))
            if not 1 <= len(path) <= 4:
                raise ValueError("Invalid field path")
            for index, key in enumerate(path):
                if key.endswith("*"):
                    prefix = key[:-1]
                    if index != len(path) - 1 or len(prefix) < 3 or len(prefix) >= 64:
                        raise ValueError("Use a trailing key prefix only in the final field segment")
                    key = prefix
                if not _FIELD.fullmatch(key) or _sensitive(key):
                    raise ValueError("Invalid or sensitive field name")
            if any(_paths_overlap(path, other) for other in fields):
                raise ValueError("Selected field paths must not overlap")
            fields.append(path)
        rules[event_type] = tuple(fields)
    return rules


def rules_mapping(value):
    """Return canonical JSON-compatible dict[str, list[str]] for the editor."""
    return {event: [".".join(path) for path in fields]
            for event, fields in parse_rules(value).items()}


def rule_options(value):
    """Store canonical YAML rules and a narrower exact-only downgrade mirror."""
    rules = rules_mapping(value)
    legacy = []
    for event, fields in rules.items():
        if event.endswith("*"):
            continue
        exact = [field for field in fields if not field.endswith("*")]
        if exact:
            legacy.append(f"{event}:{','.join(exact)}")
    return {"event_rules_yaml": rules, "event_rules": "\n".join(legacy)}


def saved_rules(options):
    if "event_rules_yaml" not in options:
        return options.get("event_rules", "")
    rules = options["event_rules_yaml"]
    if type(rules) is not dict:
        raise ValueError("The YAML rule editor requires an event-to-list mapping")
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
    selected = 0

    def add(path, value):
        nonlocal selected
        selected += 1
        if selected > MAX_FIELDS:
            raise InvalidEvent("matched fields exceed projection limit")
        _put_path(projected, path, _safe(value, budget=budget))

    for path in fields:
        current = data
        wild = path[-1].endswith("*")
        for key in path[:-1] if wild else path:
            current = _state_mapping(current)
            if not isinstance(current, Mapping) or key not in current:
                current = None
                break
            current = current[key]
        if current is None:
            continue
        if not wild:
            add(path, current)
            continue
        if type(current) is not dict and (
                HomeAssistantReadOnlyDict is None or type(current) is not HomeAssistantReadOnlyDict):
            raise InvalidEvent("a wildcard must select keys of a bounded map")
        if len(current) > MAX_WILDCARD_SCAN:
            raise InvalidEvent("wildcard input map exceeds scan limit")
        prefix = path[-1][:-1]
        for key, value in current.items():
            if type(key) is not str or not key.startswith(prefix) or _sensitive(key):
                continue
            if not _FIELD.fullmatch(key):
                raise InvalidEvent("wildcard matched an invalid field name")
            if value is not None and type(value) not in (str, bool, int, float):
                raise InvalidEvent("wildcard fields must be scalar")
            if value is not None:
                add((*path[:-1], key), value)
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
