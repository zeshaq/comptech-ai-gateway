"""Unit tests for the Comptech allow-list and the per-request filter (plan point 3)."""

from contextlib import asynccontextmanager

from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from gateway.comptech.allowlist import COMPTECH_EXACT_PATHS, AllowlistOnly, is_allowed

EXPECTED = {
    "/v1/chat/completions",
    "/chat/completions",
    "/v1/completions",
    "/completions",
    "/v1/embeddings",
    "/embeddings",
    "/v1/models",
    "/models",
    "/health/liveliness",
    "/health/liveness",
    "/health/readiness",
}


def test_allowlist_is_exactly_the_planned_paths():
    assert COMPTECH_EXACT_PATHS == EXPECTED


def test_only_exact_matches():
    assert is_allowed("/v1/chat/completions")
    for path in ["/v1/chat/completions/", "//v1/chat/completions", "/v1/chat", "/health", "/health/readiness/details", "/metrics", ""]:
        assert not is_allowed(path), path


def _ok(request):
    return PlainTextResponse("reached")


def test_filter_blocks_routes_added_after_start_up():
    inner = Starlette(routes=[Route("/v1/models", _ok), Route("/key/generate", _ok)])
    client = TestClient(AllowlistOnly(inner))
    assert client.get("/v1/models").text == "reached"
    assert client.get("/key/generate").status_code == 404
    # A route added later, the way LiteLLM loads features on first use:
    inner.router.routes.append(Route("/config_overrides", _ok))
    response = client.get("/config_overrides")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


def test_filter_lets_lifespan_through():
    events = []

    @asynccontextmanager
    async def lifespan(app):
        events.append("start")
        yield
        events.append("stop")

    with TestClient(AllowlistOnly(Starlette(lifespan=lifespan))):
        pass
    assert events == ["start", "stop"]
