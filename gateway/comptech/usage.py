"""Deliver text usage reports to the limiter and ledger with the signed caller's reservation.
Reader accounts for its pinned model response directly.
"""

from litellm.integrations.custom_logger import CustomLogger

from gateway.comptech.limits import Limiter
from gateway.comptech.records import Ledger, record_usage


class UsageRecorder(CustomLogger):
    def __init__(self, limiter: Limiter, ledger: Ledger | None = None) -> None:
        super().__init__()
        self.limiter = limiter
        self.ledger = ledger  # records.Ledger (step 4)

    def _record(self, kwargs: object) -> None:
        try:
            record_usage(self.limiter, self.ledger, kwargs)
        except Exception as e:  # a report that cannot be read leaves the reservation at its estimate
            try:
                print(f"comptech-gateway: a usage report could not be read ({type(e).__name__})", flush=True)
            except Exception:
                pass

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time) -> None:
        self._record(kwargs)

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time) -> None:
        self._record(kwargs)
