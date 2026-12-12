"""The usage recorder: a LiteLLM callback (MIT ``CustomLogger``) registered at start-up.

For every report LiteLLM makes about a call (success or failure: LiteLLM retries
failed calls, so one call can report more than once), it reads the real token
count from LiteLLM's record of the call and hands it to the limiter, matched by
the reservation number our sign-in hook put in the identity's metadata:

- ``standard_logging_object["total_tokens"]``
- ``standard_logging_object["metadata"]["user_api_key_auth_metadata"]["comptech_reservation"]``

It reads numbers only: no prompt or answer text.
"""

from litellm.integrations.custom_logger import CustomLogger

from gateway.comptech.limits import Limiter, reservation_and_tokens

class UsageRecorder(CustomLogger):
    def __init__(self, limiter: Limiter) -> None:
        super().__init__()
        self.limiter = limiter

    def _record(self, kwargs: object) -> None:
        try:
            rid, tokens = reservation_and_tokens(kwargs)
            self.limiter.report(rid, tokens)
        except Exception:
            pass  # a report that cannot be read leaves the reservation at its estimate

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time) -> None:
        self._record(kwargs)

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time) -> None:
        self._record(kwargs)
