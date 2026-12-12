"""Comptech gateway entry point: model-call routes only, no enterprise code.

Run with:
    uvicorn gateway.comptech.main:app --host 0.0.0.0 --port 4000

Order matters:
1. The guard runs first, before LiteLLM is imported (see guard.py).
2. ``gateway.main`` (upstream) builds the app and trims its routes at start-up.
3. We add our own start-up step: trim again to the Comptech allow-list, check
   that paid features are off, and log the final route table.
4. ``app`` is a thin wrapper that answers 404 for every path not on the
   allow-list, at every request. LiteLLM can add routes after start-up (it
   loads some features on first use), so the start-up trim alone is not enough.
"""

import json
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from typing import Final

from gateway.comptech import guard

guard.enforce()

from starlette.applications import Starlette  # noqa: E402
from starlette.types import Lifespan  # noqa: E402

from gateway.comptech.allowlist import AllowlistOnly, is_allowed  # noqa: E402
from gateway.main import app as litellm_app  # noqa: E402


def route_paths(app: Starlette) -> list[str]:
    return sorted({getattr(r, "path", "?") for r in app.router.routes})


def _premium_user() -> object:
    from litellm.proxy import proxy_server

    return proxy_server.premium_user


_inner_lifespan: Final = litellm_app.router.lifespan_context


@asynccontextmanager
async def _comptech_lifespan(
    app_: Starlette, lifespan: Lifespan[Starlette] = _inner_lifespan
) -> AsyncGenerator[Mapping[str, object], None]:
    async with lifespan(app_) as state:
        app_.router.routes = [r for r in app_.router.routes if is_allowed(getattr(r, "path", ""))]
        if _premium_user() is not False:
            raise RuntimeError("Comptech AI Gateway will not start: LiteLLM's paid features are on.")
        print(
            "comptech-gateway: premium_user=False routes=" + json.dumps(route_paths(app_)),
            flush=True,
        )
        yield state if state is not None else {}


litellm_app.router.lifespan_context = _comptech_lifespan

app: Final = AllowlistOnly(litellm_app)
