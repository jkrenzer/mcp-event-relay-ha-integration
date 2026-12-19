"""Report sustained delivery failures without an active health check."""
from __future__ import annotations

from inspect import Parameter, signature
from time import monotonic

from .const import DOMAIN

MIN_FAILED_DELIVERIES = 3
MIN_FAILURE_SECONDS = 300


def _issue_id(entry_id):
    return f"delivery_failed_{entry_id}"


class DeliveryHealth:
    """Track final delivery outcomes for exactly one config entry."""

    def __init__(self, *, raise_issue, clear_issue, clock=monotonic, issue_active=False):
        self._raise_issue = raise_issue
        self._clear_issue = clear_issue
        self._clock = clock
        self._first_failure = None
        self._failures = 0
        self._issue_active = issue_active

    def observe(self, delivered):
        """Observe one event after its last attempt, not each retry."""
        if delivered:
            self.clear()
            return
        if self._issue_active:
            return

        now = self._clock()
        if self._first_failure is None:
            self._first_failure = now
        self._failures = min(self._failures + 1, MIN_FAILED_DELIVERIES)
        if (self._failures >= MIN_FAILED_DELIVERIES
                and now - self._first_failure >= MIN_FAILURE_SECONDS):
            self._raise_issue()
            self._issue_active = True

    def clear(self):
        """Forget the failure streak and remove any warning we created."""
        self._first_failure = None
        self._failures = 0
        if self._issue_active:
            self._clear_issue()
            self._issue_active = False


def delivery_health_for_entry(hass, entry):
    """Use Repairs where available; don't block forwarding otherwise."""
    try:
        from homeassistant.helpers.issue_registry import (
            IssueSeverity,
            async_create_issue,
            async_delete_issue,
            async_get,
        )
    except ImportError:
        return None

    issue_id = _issue_id(entry.entry_id)
    existing = async_get(hass).async_get_issue(DOMAIN, issue_id)

    # Older issues APIs cannot associate a config entry. Avoid passing an
    # unsupported keyword, without quietly swallowing unrelated registry errors.
    try:
        association = signature(async_create_issue).parameters.get("config_entry_id")
    except (TypeError, ValueError):
        association = None
    issue_scope = (
        {"config_entry_id": entry.entry_id}
        if association is not None and association.kind in (
            Parameter.KEYWORD_ONLY, Parameter.POSITIONAL_OR_KEYWORD,
        )
        else {}
    )

    def raise_issue():
        async_create_issue(
            hass, DOMAIN, issue_id,
            is_fixable=False,
            severity=IssueSeverity.WARNING,
            translation_key="delivery_failed",
            translation_placeholders={"source": entry.data["source"]},
            **issue_scope,
        )

    def clear_issue():
        async_delete_issue(hass, DOMAIN, issue_id)

    return DeliveryHealth(
        raise_issue=raise_issue, clear_issue=clear_issue,
        issue_active=bool(getattr(existing, "active", False)),
    )


def clear_delivery_issue(hass, entry_id):
    """Clear the issue when the operator pauses or removes this entry."""
    try:
        from homeassistant.helpers.issue_registry import async_delete_issue
    except ImportError:
        return
    async_delete_issue(hass, DOMAIN, _issue_id(entry_id))
