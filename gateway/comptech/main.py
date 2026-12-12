"""Comptech gateway entry point: model-call routes only, no enterprise code.

Run with:
    uvicorn gateway.comptech.main:app --host 0.0.0.0 --port 4000

Order matters:
1. The guard runs first, before LiteLLM is imported (see guard.py).
2. ``gateway.main`` (upstream) builds the app and trims its routes at start-up.
   The guard runs again right after that import.
3. Our own start-up step trims again to the Comptech allow-list, then checks
   once more: the guard, paid features off, the checked settings file is the
   one LiteLLM loaded, and every model has an address. It logs the route table.
4. ``app`` is the request filter (request_filter.py): paths, methods, headers
   and body fields are checked at every request, before LiteLLM sees them.
"""

import json
import os
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from typing import Final

from gateway.comptech import guard

guard.enforce()

from starlette.applications import Starlette  # noqa: E402
from starlette.types import Lifespan  # noqa: E402

from gateway.comptech.allowlist import is_allowed  # noqa: E402
from gateway.comptech.request_filter import RequestFilter  # noqa: E402
from gateway.main import app as litellm_app  # noqa: E402

guard.enforce()


def route_paths(app: Starlette) -> list[str]:
    return sorted({getattr(r, "path", "?") for r in app.router.routes})


def after_start_up_problems() -> list[str]:
    from litellm.proxy import proxy_server

    problems = guard.collect_problems(os.environ)
    if proxy_server.premium_user is not False:
        problems.append("LiteLLM's paid features are on.")
    if proxy_server.user_config_file_path != os.environ.get("CONFIG_FILE_PATH"):
        problems.append("LiteLLM did not load the settings file the guard checked.")
    router = proxy_server.llm_router
    if router is None or not router.model_list:
        problems.append("No model was loaded from the settings file.")
    else:
        for deployment in router.model_list:
            params = deployment.get("litellm_params") or {}
            if not params.get("api_base"):
                problems.append(f"The model {deployment.get('model_name')!r} has no address after loading.")
    return problems


_inner_lifespan: Final = litellm_app.router.lifespan_context


@asynccontextmanager
async def _comptech_lifespan(
    app_: Starlette, lifespan: Lifespan[Starlette] = _inner_lifespan
) -> AsyncGenerator[Mapping[str, object], None]:
    async with lifespan(app_) as state:
        app_.router.routes = [r for r in app_.router.routes if is_allowed(getattr(r, "path", ""))]
        problems = after_start_up_problems()
        if problems:
            guard.stop(problems)
        print(
            "comptech-gateway: premium_user=False routes=" + json.dumps(route_paths(app_)),
            flush=True,
        )
        yield state if state is not None else {}


litellm_app.router.lifespan_context = _comptech_lifespan

app: Final = RequestFilter(litellm_app)
