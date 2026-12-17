"""Comptech gateway entry point: model-call routes only, no enterprise code.

Run with:
    uvicorn gateway.comptech.main:app --host 0.0.0.0 --port 4000

Order matters:
0. The connection check (egress.py) is installed before anything else, so every
   connection from here on is judged by its address. Then the engine's own settings
   are set inside this process (engine_settings.py), after a copy of the environment
   as given from outside is kept for the guard.
1. The guard runs next, before LiteLLM is imported (see guard.py). Then both output
   streams are wrapped, so no line shows the engine's name (logs.py).
2. ``gateway.main`` (upstream) builds the app and trims its routes at start-up.
   The guard runs again right after that import. Then the settings and rules
   files are read once and checked again, traffic forwarding must be off, and
   the connection check is narrowed to the hosts those files name (step 6).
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

from gateway.comptech import engine_settings  # noqa: E402

engine_settings.apply()  # before the engine is imported: it reads these while it loads

from gateway.comptech import guard  # noqa: E402

guard.enforce()  # its refusals may name a setting the operator gave, so they print before the wrapping below

from gateway.comptech import logs as _logs  # noqa: E402

_logs.guard_output_streams()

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


from starlette.applications import Starlette  # noqa: E402


from gateway.comptech.logs import hide_details  # noqa: E402

hide_details()
from starlette.types import Lifespan  # noqa: E402

from gateway.comptech.allowlist import is_allowed  # noqa: E402
from gateway.comptech.checks import (  # noqa: E402
    after_start_up_problems, callback_classes, engine_settings_problems, loop_problem,
)
from gateway.comptech import events as _events  # noqa: E402
from gateway.comptech import records as _records  # noqa: E402
from gateway.comptech.events import RefusalEvents  # noqa: E402
from gateway.comptech.limits import Limiter  # noqa: E402
from gateway.comptech.model_rules import ModelRules  # noqa: E402
from gateway.comptech.reader_backend import build_backend  # noqa: E402  # Load the client after the egress guard.
from gateway.comptech.request_filter import MODEL_LIST_PATHS, RequestFilter, stop_when_ended  # noqa: E402
from gateway.comptech.usage import UsageRecorder  # noqa: E402
from gateway.comptech.signin import SignIn, build_issuers  # noqa: E402
from gateway.main import app as litellm_app  # noqa: E402

# The engine is loaded: name its new loggers and point its new log handlers at the guarded streams.
_logs.rename_engine_loggers()
_logs.guard_output_streams()
guard.enforce()

# Read both files once more and check exactly what was read, then build from it: a file rewritten during
# start-up must not give rules other than the ones checked. LiteLLM reads config.yaml itself; checks.py
# compares what it loaded with these names and hosts after start-up.
_SETTINGS, _read_problems = guard.load_settings(os.environ["CONFIG_FILE_PATH"])
RULES_FILE, _rules_read_problems = guard.load_signin_file(os.environ[guard.SIGNIN_FILE_ENV])
_problems = _read_problems + _rules_read_problems or guard.check_loaded(_SETTINGS, RULES_FILE, os.environ)
_problems += guard.forwarding_problems()
if _problems:
    guard.stop(_problems)
# From here on the gateway connects only to the model servers, key sets and record keepers just checked (step 6).
egress.restrict_to(guard.outgoing_endpoints(_SETTINGS, RULES_FILE, os.environ))
# Prove it: an unlisted private address must be refused (a UDP connect sends nothing). Then log the list.
_egress_problem = egress.self_test()
if _egress_problem:
    guard.stop([_egress_problem])
print(egress.summary(), file=_sys.stderr, flush=True)
MODEL_NAMES: Final = guard.model_names(_SETTINGS)
# Which models each application may call (step 5), worked out once.
RULES: Final = ModelRules(RULES_FILE)
READER: Final = (
    build_backend(
        host=RULES.reader.host, model=RULES.reader.model, api_key=os.environ[guard.MODEL_KEY],
        certificate=RULES.reader.certificate, certificate_sha256=RULES.reader.certificate_sha256,
    )
    if RULES.reader is not None else None
)
if RULES.reader is not None and READER is None:
    guard.stop(["The private Reader deployment or TLS certificate is invalid."])
try:
    _ISSUERS: Final = build_issuers(
        RULES_FILE,
        early_gap=float(os.environ.get(guard.EARLY_FETCH_ENV, "60")),
    )
except (OSError, ValueError):
    guard.stop(["The sign-in keys could not be loaded or Reader issuers share a signing key."])
SIGNIN: Final = SignIn(_ISSUERS, master_key=os.environ[guard.MASTER_KEY_ENV])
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

        # The model list is answered by the request filter from the model rules, so LiteLLM's own is removed.
        app_.router.routes = [r for r in app_.router.routes
                              if is_allowed(getattr(r, "path", "")) and getattr(r, "path", "") not in MODEL_LIST_PATHS]
        if proxy_server.llm_router is not None:
            # One local model: a cooldown after failures would only turn a model outage into "rate limit"
            # answers. The router's own setting; checks.py confirms it.
            proxy_server.llm_router.disable_cooldowns = True
            # Each model's deployment ids, so a final record can tell two models on one host and port apart.
            ids: dict[str, set[str]] = {}
            for deployment in proxy_server.llm_router.model_list or []:
                deployment_id = (deployment.get("model_info") or {}).get("id")
                if deployment_id:
                    ids.setdefault(deployment.get("model_name"), set()).add(str(deployment_id))
            LEDGER.deployment_ids = {name: frozenset(v) for name, v in ids.items()}
        problems: Final = after_start_up_problems(
            proxy_server, os.environ, MODEL_NAMES, litellm, expected_hosts=RULES.hosts, expected_reader=RULES.reader
        )
        from litellm.llms.custom_httpx import http_handler

        problems.extend(engine_settings_problems(os.environ, http_handler.headers))
        loop_reason = loop_problem(asyncio.get_running_loop())
        if loop_reason:
            problems.append(loop_reason)
        if os.getpid() != ONE_PROCESS_PID:  # a launcher that imported the gateway and then forked
            problems.append("The gateway was started in a forked process. Run one process: limits are counted in its memory.")
        if not problems and READER is not None and not await READER.ready():
            problems.append("The private Reader server did not confirm its approved model.")
        # Each platform's record keeper must take a start note, or nothing could be recorded.
        if not problems:
            for platform in PLATFORMS.values():
                note = platform.make("gateway_started", start_up_id=START_UP_ID, record_version=_records.RECORD_VERSION,
                                     on_keeper_failure=(
                    "refuse" if platform.refuse else "allow"), keep_text=sorted(platform.keep_text),
                    at=_records.utc_text(time.time()), **RULES.start_note(platform.label))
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
        # Class names only, without the engine's module paths.
        print("comptech-gateway: callbacks=" + json.dumps(sorted(c.rsplit(".", 1)[-1] for c in callback_classes(litellm))),
              flush=True)
        refreshers = [asyncio.create_task(f.run(), name=f"keys-{f.label}") for f in SIGNIN.fetchers()]
        refreshers.append(asyncio.create_task(_housekeeping(), name="housekeeping"))
        refreshers += [asyncio.create_task(p.run(), name=f"records-{p.label}") for p in PLATFORMS.values()]
        app.ready = True
        _logs.serving_started()  # an error nobody caught is printed by type only from now on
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
            # All platforms drain together under one deadline, so one dead keeper does not use the others' time;
            # the stop notes go together too.
            await asyncio.gather(*(p.drain(_records.SHUTDOWN_DRAIN_SECONDS) for p in PLATFORMS.values()))
            await asyncio.gather(*(
                p.write_now(p.make("gateway_stopped", start_up_id=START_UP_ID, waiting_left=p.waiting(),
                                   at=_records.utc_text(time.time())), deadline=2.0)
                for p in PLATFORMS.values()
            ))
            for platform in PLATFORMS.values():
                await platform.keeper.close()


litellm_app.router.lifespan_context = _comptech_lifespan

app: Final = RequestFilter(
    litellm_app, rules=RULES, signin=SIGNIN, limiter=LIMITER, ledger=LEDGER, reader_backend=READER
)
