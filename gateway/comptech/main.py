"""Comptech gateway entry point: model-call routes only, no enterprise code.

Run with:
    uvicorn gateway.comptech.main:app --host 0.0.0.0 --port 4000

Order matters:
0. The connection check (egress.py) is installed before anything else, so every
   connection from here on is judged by its address.
1. The guard runs next, before LiteLLM is imported (see guard.py).
2. ``gateway.main`` (upstream) builds the app and trims its routes at start-up.
   The guard runs again right after that import.
3. Our own start-up step trims again to the Comptech allow-list, then checks
   what LiteLLM actually loaded (checks.py). It logs the real premium flag and
   the route table.
4. ``app`` is the request filter (request_filter.py): paths, methods, headers,
   body fields and values are checked at every request, before LiteLLM sees them.
"""

import asyncio
import json
import os
import time
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from typing import Final

from gateway.comptech import egress

egress.install()

from gateway.comptech import guard  # noqa: E402

guard.enforce()

import os as _os  # noqa: E402
import signal as _signal  # noqa: E402
import socket as _socket  # noqa: E402
import sys as _sys  # noqa: E402

# One process only: limits are counted in this process's memory (plan-step-3.md). The first
# process binds an abstract unix socket (a name that exists only inside the container's network
# space); any second process, such as a uvicorn or gunicorn worker, cannot, and stops everything.
_ONE_PROCESS = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
try:
    _ONE_PROCESS.bind("\0comptech-gw-one-process")
except OSError:
    print(
        "Comptech AI Gateway will not start:\n- Another gateway process is already running in this container. "
        "Run one process (no --workers): limits are counted in its memory.",
        file=_sys.stderr,
        flush=True,
    )
    # Stop the supervisor that started several workers. In a container it is often process 1;
    # a signal we may not send (outside a container) is simply ignored.
    try:
        if _os.getppid() not in (0, _os.getpid()):
            _os.kill(_os.getppid(), _signal.SIGTERM)
    except OSError:
        pass
    raise SystemExit(2)

import logging  # noqa: E402

from starlette.applications import Starlette  # noqa: E402


class _HideDetails(logging.Filter):
    """LiteLLM's and uvicorn's warnings and errors can quote the model server's answer (which may echo
    the prompt), the model's address, or a traceback. Keep only where it happened, never the text."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.WARNING or record.exc_info:
            record.msg = (f"{record.levelname.lower()} in {record.name} ({record.module}:{record.lineno}); "
                          "details hidden: they may hold prompt text or addresses")
            record.args = None
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True


for _name in ("LiteLLM", "LiteLLM Proxy", "LiteLLM Router", "uvicorn.error"):
    logging.getLogger(_name).addFilter(_HideDetails())
from starlette.types import Lifespan  # noqa: E402

from gateway.comptech.allowlist import is_allowed  # noqa: E402
from gateway.comptech.checks import after_start_up_problems, callback_classes, loop_problem  # noqa: E402
from gateway.comptech import events as _events  # noqa: E402
from gateway.comptech import records as _records  # noqa: E402
from gateway.comptech.events import RefusalEvents  # noqa: E402
from gateway.comptech.limits import Limiter  # noqa: E402
from gateway.comptech.request_filter import RequestFilter, stop_when_ended  # noqa: E402
from gateway.comptech.usage import UsageRecorder  # noqa: E402
from gateway.comptech.signin import SignIn, build_issuers, load_settings_file  # noqa: E402
from gateway.main import app as litellm_app  # noqa: E402

guard.enforce()

MODEL_NAMES: Final = guard.model_names(guard.load_settings(os.environ["CONFIG_FILE_PATH"])[0])
SIGNIN: Final = SignIn(
    build_issuers(
        load_settings_file(os.environ[guard.SIGNIN_FILE_ENV]),
        early_gap=float(os.environ.get(guard.EARLY_FETCH_ENV, "60")),
    ),
    master_key=os.environ[guard.MASTER_KEY_ENV],
)
REFUSAL_EVENTS: Final = RefusalEvents()
LIMITER: Final = Limiter(SIGNIN.limits_for, REFUSAL_EVENTS)


def _keeper(record: dict):
    if "file" in record:
        return _records.FileKeeper(record["file"])
    return _records.HttpKeeper(record["url"], os.environ[record["token_env"]], record.get("ca_file"))


START_UP_ID: Final = _records.new_start_up_id()
PLATFORMS: Final = {
    issuer.label: _records.PlatformRecords(
        issuer.label,
        _keeper(issuer.record),
        os.environ[issuer.record["key_env"]].encode(),
        issuer.record["key_id"],
        issuer.keep_text,
        issuer.record.get("on_keeper_failure", "refuse") == "refuse",
        START_UP_ID,
    )
    for issuer in SIGNIN.issuers.values()
}
LEDGER: Final = _records.Ledger(PLATFORMS)
_events.set_sink(_records.event_sink_for(LEDGER, _events._log_sink))  # events go to each platform's keeper
# The usage recorder reads real token counts from LiteLLM's record of each call (usage.py).
# Registered before start-up, so LiteLLM puts it in every callback list; checks.py requires it.
import litellm as _litellm  # noqa: E402

_litellm.callbacks.append(UsageRecorder(LIMITER, LEDGER))
# No retries by LiteLLM's router: each retry is model work that LiteLLM reports as 0 tokens.
# A caller that wants a retry sends the call again, and it is counted again.
_litellm.num_retries = 0
ONE_PROCESS_PID: Final = os.getpid()


def route_paths(app: Starlette) -> list[str]:
    return sorted({getattr(r, "path", "?") for r in app.router.routes})


async def _housekeeping() -> None:
    """Every few seconds: close finished calls' reservations and send closing events for refusal bursts.
    If three rounds in a row fail, it stops: the gateway then stops serving (stop_when_ended), because
    without it reservations are never closed and limits drift."""
    failures = 0
    while failures < 3:
        await asyncio.sleep(5)
        try:
            LIMITER.sweep()
            LIMITER.flush_unreported()
            REFUSAL_EVENTS.flush()
            LEDGER.sweep()
            failures = 0
        except Exception as e:
            failures += 1
            print(f"comptech-gateway: housekeeping round failed: {type(e).__name__}", flush=True)


_inner_lifespan: Final = litellm_app.router.lifespan_context


@asynccontextmanager
async def _comptech_lifespan(
    app_: Starlette, lifespan: Lifespan[Starlette] = _inner_lifespan
) -> AsyncGenerator[Mapping[str, object], None]:
    async with lifespan(app_) as state:
        import litellm
        from litellm.proxy import proxy_server

        app_.router.routes = [r for r in app_.router.routes if is_allowed(getattr(r, "path", ""))]
        problems = after_start_up_problems(proxy_server, os.environ, MODEL_NAMES, litellm)
        loop_reason = loop_problem(asyncio.get_running_loop())
        if loop_reason:
            problems.append(loop_reason)
        if os.getpid() != ONE_PROCESS_PID:  # a launcher that imported the gateway and then forked
            problems.append("The gateway was started in a forked process. Run one process: limits are counted in its memory.")
        # Each platform's record keeper must take a start note, or nothing could be recorded.
        if not problems:
            for platform in PLATFORMS.values():
                note = platform.make("gateway_started", start_up_id=START_UP_ID, on_keeper_failure=(
                    "refuse" if platform.refuse else "allow"), keep_text=sorted(platform.keep_text),
                    at=_records.utc_text(time.time()))
                if not await platform.write_now(note):
                    problems.append(f"The record keeper of the platform {platform.label!r} cannot be written.")
        # Keys from issuers' addresses: the first fetch must work, then they refresh in the background.
        if not problems:
            for fetcher in SIGNIN.fetchers():
                if not await fetcher.fetch():
                    problems.append(f"The keys of the issuer {fetcher.label!r} could not be fetched from its address.")
        if problems:
            guard.stop(problems)
        print(
            f"comptech-gateway: premium_user={proxy_server.premium_user!r} routes=" + json.dumps(route_paths(app_)),
            flush=True,
        )
        print("comptech-gateway: callbacks=" + json.dumps(sorted(callback_classes(litellm))), flush=True)
        refreshers = [asyncio.create_task(f.run(), name=f"keys-{f.label}") for f in SIGNIN.fetchers()]
        refreshers.append(asyncio.create_task(_housekeeping(), name="housekeeping"))
        refreshers += [asyncio.create_task(p.run(), name=f"records-{p.label}") for p in PLATFORMS.values()]
        app.ready = True
        for task in refreshers:
            # These tasks must run for the life of the gateway; if one ever ends, stop serving.
            stop_when_ended(task, app, f"the background task {task.get_name()!r}")
        try:
            yield state if state is not None else {}
        finally:
            app.ready = False
            for task in refreshers:
                task.cancel()
            await asyncio.gather(*refreshers, return_exceptions=True)
            REFUSAL_EVENTS.flush(everything=True)  # do not lose folded refusals at shutdown
            LIMITER.flush_unreported()
            LEDGER.stop_all()  # a final record for every open call
            LEDGER.flush_folds(everything=True)
            # All platforms drain together under one deadline, so one dead keeper does not use the others' time.
            await asyncio.gather(*(p.drain(_records.SHUTDOWN_DRAIN_SECONDS) for p in PLATFORMS.values()))
            for platform in PLATFORMS.values():
                await platform.write_now(platform.make("gateway_stopped", start_up_id=START_UP_ID,
                                                       waiting_left=platform.waiting(), at=_records.utc_text(time.time())),
                                         deadline=2.0)
                await platform.keeper.close()


litellm_app.router.lifespan_context = _comptech_lifespan

app: Final = RequestFilter(litellm_app, model_names=MODEL_NAMES, signin=SIGNIN, limiter=LIMITER, ledger=LEDGER)
