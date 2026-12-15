"""Events: what DataMesh must know about, as one JSON line each.

Every event goes through ``emit_event()``. Until step 4 adds the record keeper,
events are written to the gateway's log as ``comptech-event: {...}``; step 4
re-points ``set_sink()``. No prompt, token or key text is ever put in an event.

``RefusalEvents`` folds bursts: the first refusal for an application and limit
is sent at once; refusals in the next 10 seconds are folded into a count, and a
closing event carries that count once the burst has been quiet for 10 seconds.
"""

import json
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Final

from gateway.comptech.logs import own_line

FOLD_SECONDS: Final = 10.0

Sink = Callable[[dict], None]


def _log_sink(event: dict) -> None:
    try:
        own_line("comptech-event: " + json.dumps(event, sort_keys=True, ensure_ascii=True))
    except Exception:
        pass  # an event that cannot be written must not stop a call


_sink: Sink = _log_sink


def set_sink(sink: Sink) -> None:
    global _sink
    _sink = sink


def emit_event(event: dict) -> None:
    try:
        _sink(event)
    except Exception:
        pass  # an event that cannot be sent must never turn a refusal into an error


def utc_now_text(wall: float) -> str:
    return datetime.fromtimestamp(wall, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RefusalEvents:
    def __init__(self, clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.wall = wall
        # (caller, limit) -> [time of last event sent, refusals folded since, time of last refusal, limit value]
        self._bursts: dict[tuple[str, str], list] = {}

    def refused(self, caller: str, limit: str, limit_value: int, retry_after: int | None) -> None:
        now = self.clock()
        key = (caller, limit)
        burst = self._bursts.get(key)
        if burst is None or now - burst[0] >= FOLD_SECONDS:
            folded = burst[1] if burst else 0
            self._bursts[key] = [now, 0, now, limit_value]
            emit_event(
                {
                    "type": "limit_refused",
                    "caller": caller,
                    "limit": limit,
                    "limit_value": limit_value,
                    "retry_after_seconds": retry_after,
                    "folded": folded,
                    "at": utc_now_text(self.wall()),
                }
            )
        else:
            burst[1] += 1
            burst[2] = now

    def flush(self, everything: bool = False) -> None:
        """Send a closing event for each burst quiet for FOLD_SECONDS (or every burst, at shutdown), then forget it."""
        now = self.clock()
        for key, burst in list(self._bursts.items()):
            if not everything and now - burst[2] < FOLD_SECONDS:
                continue
            if burst[1] > 0:
                emit_event(
                    {
                        "type": "limit_refused_burst_ended",
                        "caller": key[0],
                        "limit": key[1],
                        "limit_value": burst[3],
                        "folded": burst[1],
                        "at": utc_now_text(self.wall()),
                    }
                )
            del self._bursts[key]
