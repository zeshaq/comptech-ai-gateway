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
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from typing import Final

from gateway.comptech import egress

egress.install()

from gateway.comptech import guard  # noqa: E402

guard.enforce()

from starlette.applications import Starlette  # noqa: E402
from starlette.types import Lifespan  # noqa: E402

from gateway.comptech.allowlist import is_allowed  # noqa: E402
from gateway.comptech.checks import after_start_up_problems, callback_classes, loop_problem  # noqa: E402
from gateway.comptech.request_filter import RequestFilter  # noqa: E402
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


def route_paths(app: Starlette) -> list[str]:
    return sorted({getattr(r, "path", "?") for r in app.router.routes})


def _refresher_ended(task: asyncio.Task) -> None:
    """A key-refresh task must run for the life of the gateway. If one ever ends, stop serving:
    the probes answer 503, so the container platform restarts the gateway."""
    app.ready = False
    print(f"comptech-gateway: the key refresh task {task.get_name()} ended; serving stopped.", flush=True)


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
        for task in refreshers:
            task.add_done_callback(_refresher_ended)
        app.ready = True
        try:
            yield state if state is not None else {}
        finally:
            for task in refreshers:
                task.remove_done_callback(_refresher_ended)
                task.cancel()
            await asyncio.gather(*refreshers, return_exceptions=True)


litellm_app.router.lifespan_context = _comptech_lifespan

app: Final = RequestFilter(litellm_app, model_names=MODEL_NAMES, signin=SIGNIN)
