"""The usage recorder: a LiteLLM callback (MIT ``CustomLogger``) registered at start-up.

For every report LiteLLM makes about a call (success or failure: LiteLLM retries
failed calls, so one call can report more than once), it reads the real token
count from LiteLLM's record of the call and hands it to the limiter, matched by
the reservation number our sign-in hook put in the identity's metadata:

- ``standard_logging_object["total_tokens"]``
- ``standard_logging_object["metadata"]["user_api_key_auth_metadata"]["comptech_reservation"]``

For the record of the call (step 4) it also hands the ledger LiteLLM's record: token counts, the
status, the assembled answer (fingerprinted there, kept as text only where a bank turned that on)
and the caller's name LiteLLM used.
"""

from litellm.integrations.custom_logger import CustomLogger

from gateway.comptech.limits import Limiter, reservation_and_tokens

class UsageRecorder(CustomLogger):
    def __init__(self, limiter: Limiter, ledger=None) -> None:
        super().__init__()
        self.limiter = limiter
        self.ledger = ledger  # records.Ledger (step 4)

    def _record(self, kwargs: object) -> None:
        try:
            rid, tokens = reservation_and_tokens(kwargs)
            self.limiter.report(rid, tokens)
            if self.ledger is not None:
                record = kwargs.get("standard_logging_object") or {}
                # Cost from LiteLLM's own value; 0.0 (any local model) is recorded as unknown (null).
                self.ledger.note_report(rid, record, kwargs.get("response_cost"))
        except Exception as e:  # a report that cannot be read leaves the reservation at its estimate
            try:
                print(f"comptech-gateway: a usage report could not be read ({type(e).__name__})", flush=True)
            except Exception:
                pass

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time) -> None:
        self._record(kwargs)

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time) -> None:
        self._record(kwargs)
