"""Heap-based discrete-event loop. Deterministic given the same seed and schedule."""

from __future__ import annotations

import heapq
import threading
from collections.abc import Callable
from typing import Any

from gyrfalcon.core.clock import Clock
from gyrfalcon.core.event_bus import EventBus
from gyrfalcon.core.rng import StreamRng

Callback = Callable[..., None]


class Simulator:
    def __init__(self, seed: int = 1) -> None:
        self.clock = Clock()
        self.rng = StreamRng(seed)
        self.bus = EventBus(self.clock)
        self._heap: list[tuple[float, int, Callback, tuple[Any, ...]]] = []
        self._seq = 0
        self.stopped = False
        # The UDP path receives on its own thread and posts work here. The lock makes the
        # heap and sequence number safe to touch from that thread; callbacks still only run
        # on the thread that calls `step`/`run`.
        self._lock = threading.Lock()

    def now(self) -> float:
        return self.clock.now()

    def schedule(self, delay: float, fn: Callback, *args: Any) -> None:
        """Queue a callback. Safe to call from another thread.

        A sender thread may schedule while the simulation thread is stepping. The callback
        itself is never run until `step` pops it on the owning thread, so shared protocol
        state stays single-threaded.
        """
        if delay < 0:
            raise ValueError("delay must be >= 0")
        with self._lock:
            # Read the clock under the same lock `step` uses to advance it. Otherwise a post
            # could be timestamped before the event the simulator just popped, and the next
            # step would try to move the clock backwards.
            when = self.clock.now() + delay
            self._seq += 1
            heapq.heappush(self._heap, (when, self._seq, fn, args))

    def stop(self) -> None:
        self.stopped = True

    @property
    def pending(self) -> int:
        """Events still queued. Lets a caller tell "idle" from "finished"."""
        with self._lock:
            return len(self._heap)

    @property
    def finished(self) -> bool:
        with self._lock:
            return not self._heap

    def step(self, max_events: int = 1000, until: float | None = None) -> int:
        """Run at most `max_events` queued events and return how many ran.

        The live dashboard needs to advance the simulation in slices so it can ship events to
        a socket in between. This is the same loop `run` uses, unchanged in ordering, RNG
        consumption, and time setting -- slicing changes only how often control returns, so a
        log from a stepped simulation is identical to one from an unstepped run of the same seed.

        The heap is popped under the same lock `schedule` takes, but callbacks run outside it:
        a callback is allowed to schedule more work, and another thread must be able to post
        while a callback is running. The clock is advanced before the lock is released so a
        packet posted from another thread can never be timestamped in the past.
        """
        n = 0
        while not self.stopped and n < max_events:
            with self._lock:
                if not self._heap:
                    break
                t, seq, fn, args = self._heap[0]
                if until is not None and t > until:
                    self.clock.set(until)
                    break
                heapq.heappop(self._heap)
                self.clock.set(t)
            fn(*args)
            n += 1
        return n

    def run(self, until: float | None = None, max_events: int = 2_000_000) -> None:
        self.stopped = False
        total = 0
        while not self.stopped and total < max_events:
            n = self.step(max_events - total, until=until)
            total += n
            if n == 0:
                return
