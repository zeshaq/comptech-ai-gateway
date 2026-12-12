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
from gateway.comptech.checks import after_start_up_problems, callback_classes  # noqa: E402
from gateway.comptech.request_filter import RequestFilter  # noqa: E402
from gateway.main import app as litellm_app  # noqa: E402

guard.enforce()

MODEL_NAMES: Final = guard.model_names(guard.load_settings(os.environ["CONFIG_FILE_PATH"])[0])


def route_paths(app: Starlette) -> list[str]:
    return sorted({getattr(r, "path", "?") for r in app.router.routes})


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
        loop = asyncio.get_running_loop()
        if type(loop).__module__.split(".")[0] != "asyncio":
            problems.append(
                f"uvicorn runs on {type(loop).__module__}. Run it with --loop asyncio: other event loops open "
                "connections out of sight of the connection check."
            )
        if problems:
            guard.stop(problems)
        print(
            f"comptech-gateway: premium_user={proxy_server.premium_user!r} routes=" + json.dumps(route_paths(app_)),
            flush=True,
        )
        print("comptech-gateway: callbacks=" + json.dumps(sorted(callback_classes(litellm))), flush=True)
        app.ready = True
        yield state if state is not None else {}


litellm_app.router.lifespan_context = _comptech_lifespan

app: Final = RequestFilter(litellm_app, model_names=MODEL_NAMES, keys=frozenset({os.environ[guard.MASTER_KEY_ENV]}))
