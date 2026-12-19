"""Bounded Home Assistant event listener and retry queue."""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import datetime
from time import monotonic

from .const import MAX_QUEUE
from .payload import InvalidEvent, parse_rules, project_event
from .sender import TargetDNSRejected

LOG = logging.getLogger(__name__)
DNS_WARNING_INTERVAL = 300


MAX_PREFIX_ROUTES = 32


class PrefixRouter:
    """One bounded MATCH_ALL callback, only while prefix routes are active."""

    def __init__(self):
        self._routes = {}
        self._bindings = ()
        self._unsubscribe = None

    def add(self, bus, mark_threadsafe, forwarder, prefixes):
        if (forwarder in self._routes
                or len(self._bindings) + len(prefixes) > MAX_PREFIX_ROUTES):
            raise ValueError("Too many active Event Relay wildcard prefixes")
        if self._unsubscribe is None:
            def route(event):
                self._route(event)

            self._unsubscribe = bus.async_listen("*", mark_threadsafe(route))
        self._routes[forwarder] = prefixes
        self._rebuild()

        def remove():
            self._routes.pop(forwarder, None)
            self._rebuild()
            if not self._bindings and self._unsubscribe is not None:
                self._unsubscribe()
                self._unsubscribe = None

        return remove

    def _rebuild(self):
        self._bindings = tuple(
            (prefix, forwarder, fields)
            for forwarder, prefixes in self._routes.items()
            for prefix, fields in prefixes
        )

    def _route(self, event):
        name = getattr(event, "event_type", None)
        if not isinstance(name, str) or name == "state_reported":
            return
        name = str.__str__(name)
        for prefix, forwarder, fields in self._bindings:
            if len(name) > len(prefix) and name.startswith(prefix) and name not in forwarder.rules:
                forwarder.capture_event(event, fields)


class EventForwarder:
    def __init__(self, *, source, target_url, secret, rules, sender, executor, create_task,
                 capacity=MAX_QUEUE, attempts=3, sleep=asyncio.sleep, delivery_health=None,
                 prefix_router=None):
        if not 1 <= capacity <= MAX_QUEUE or not 1 <= attempts <= 3:
            raise ValueError("invalid bounded forwarder settings")
        self.source = source
        self.target_url = target_url
        self.secret = secret
        self.rules = rules
        self.sender = sender
        self.executor = executor
        self.create_task = create_task
        self.capacity = capacity
        self.attempts = attempts
        self.sleep = sleep
        self.delivery_health = delivery_health
        self.prefix_router = prefix_router
        self._queue = asyncio.Queue(maxsize=capacity)
        self._seen: deque[str] = deque(maxlen=MAX_QUEUE)
        self._ids: set[str] = set()
        self._unsubscribers = []
        self._worker = None
        self._stopping = False
        self._dns_warnings = {}

    async def async_start(self, bus, mark_threadsafe):
        if not self.rules:
            return
        self._stopping = False
        def capture(event):
            self.capture_event(event)

        listener = mark_threadsafe(capture)
        try:
            prefixes = tuple((name[:-1], fields) for name, fields in self.rules.items()
                             if name.endswith("*"))
            for event_type in self.rules:
                if event_type.endswith("*"):
                    continue
                unsubscribe = bus.async_listen(event_type, listener)
                if not callable(unsubscribe):
                    raise RuntimeError("Home Assistant returned an invalid listener cleanup handle")
                self._unsubscribers.append(unsubscribe)
            if prefixes:
                if self.prefix_router is None:
                    raise ValueError("Event Relay wildcard router is not configured")
                self._unsubscribers.append(self.prefix_router.add(bus, mark_threadsafe, self, prefixes))
            worker_coroutine = self._run()
            try:
                worker = self.create_task(worker_coroutine)
            except BaseException:
                worker_coroutine.close()
                raise
            if worker is None:
                worker_coroutine.close()
                raise RuntimeError("Home Assistant did not create the background worker")
            self._worker = worker
        except BaseException:
            for unsubscribe in reversed(self._unsubscribers):
                unsubscribe()
            self._unsubscribers.clear()
            if self._worker is not None:
                cancel = getattr(self._worker, "cancel", None)
                if callable(cancel):
                    cancel()
                self._worker = None
            raise
        LOG.info("Started event forwarding for %d allowlisted event type(s)", len(self.rules))

    def capture_event(self, event, fields=None):
        LOG.debug("Received event on an allowlisted Home Assistant listener")
        event_type = getattr(event, "event_type", None)
        if not isinstance(event_type, str):
            return
        # Home Assistant uses a str subclass (EventType) for built-in events.
        event_type = str.__str__(event_type)
        try:
            if self._stopping or event_type == "state_reported":
                return
            identity, body = project_event(
                event_type, getattr(event, "data", None), getattr(event, "time_fired", None),
                getattr(getattr(event, "context", None), "id", None), self.rules[event_type] if fields is None else fields,
            )
        except (InvalidEvent, KeyError, TypeError, ValueError):
            LOG.debug("Dropped Home Assistant event: stage=projection")
            return
        if identity is None or identity in self._ids:
            return
        if self._queue.full():
            LOG.warning("Dropped Home Assistant event: stage=queue_full")
            return
        self._ids.add(identity)
        self._queue.put_nowait((identity, body))

    async def _run(self):
        while not self._stopping:
            identity, body = await self._queue.get()
            delivered = False
            rejected_dns = False
            for attempt in range(self.attempts):
                try:
                    await self.executor(self.sender, self.target_url, body, self.secret, identity)
                    delivered = True
                    break
                except TargetDNSRejected as exc:
                    rejected_dns = True
                    now = monotonic()
                    if now >= self._dns_warnings.get(exc.reason, 0):
                        self._dns_warnings[exc.reason] = now + DNS_WARNING_INTERVAL
                        LOG.warning("Relay delivery blocked (%s): %s", exc.reason, exc)
                    if exc.reason != "dns_unavailable":
                        break
                    if attempt + 1 < self.attempts and not self._stopping:
                        await self.sleep(2**attempt)
                except (OSError, TimeoutError, ValueError):
                    if attempt + 1 < self.attempts and not self._stopping:
                        LOG.debug("Home Assistant event delivery retry scheduled: attempt=%d",
                                  attempt + 2)
                        await self.sleep(2**attempt)
            if delivered:
                if len(self._seen) == self._seen.maxlen:
                    self._ids.discard(self._seen[0])
                self._seen.append(identity)
                LOG.debug("Forwarded Home Assistant event: source=%s", self.source)
            else:
                self._ids.discard(identity)
                if not rejected_dns:
                    LOG.warning("Home Assistant event delivery failed after bounded retries")
            if self.delivery_health is not None:
                self.delivery_health.observe(delivered)
            self._queue.task_done()

    async def async_stop(self):
        self._stopping = True
        for unsubscribe in self._unsubscribers:
            unsubscribe()
        self._unsubscribers.clear()
        if self._worker is not None:
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass
            self._worker = None
        while not self._queue.empty():
            try:
                identity, _ = self._queue.get_nowait()
                self._ids.discard(identity)
                self._queue.task_done()
            except asyncio.QueueEmpty:
                break
