"""Unit tests for the Comptech allow-list (plan point 3)."""

from gateway.comptech.allowlist import COMPTECH_EXACT_PATHS, is_allowed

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
