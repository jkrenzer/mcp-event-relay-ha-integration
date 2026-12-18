"""Bounded Home Assistant event listener and retry queue."""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import datetime

from .const import MAX_QUEUE
from .payload import InvalidEvent, parse_rules, project_event

LOG = logging.getLogger(__name__)


class EventForwarder:
    def __init__(self, *, source, target_url, secret, rules, sender, executor, create_task,
                 capacity=MAX_QUEUE, attempts=3, sleep=asyncio.sleep):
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
        self._queue = asyncio.Queue(maxsize=capacity)
        self._seen: deque[str] = deque(maxlen=MAX_QUEUE)
        self._ids: set[str] = set()
        self._unsubscribers = []
        self._worker = None
        self._stopping = False

    async def async_start(self, bus, mark_threadsafe):
        if not self.rules:
            return
        self._stopping = False
        def capture(event):
            self.capture_event(event)

        listener = mark_threadsafe(capture)
        try:
            for event_type in self.rules:
                unsubscribe = bus.async_listen(event_type, listener)
                if not callable(unsubscribe):
                    raise RuntimeError("Home Assistant returned an invalid listener cleanup handle")
                self._unsubscribers.append(unsubscribe)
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

    def capture_event(self, event):
        LOG.debug("Received event on an allowlisted Home Assistant listener")
        event_type = getattr(event, "event_type", None)
        try:
            identity, body = project_event(
                event_type, getattr(event, "data", None), getattr(event, "time_fired", None),
                getattr(getattr(event, "context", None), "id", None), self.rules[event_type],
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
            for attempt in range(self.attempts):
                try:
                    await self.executor(self.sender, self.target_url, body, self.secret, identity)
                    delivered = True
                    break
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
                LOG.warning("Home Assistant event delivery failed after bounded retries")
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
