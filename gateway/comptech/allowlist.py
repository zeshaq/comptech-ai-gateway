"""The routes the Comptech gateway answers. Exact paths only, no prefixes.

Anything not listed answers 404, at every request (see request_filter.py). Add a path
only when a caller needs it, with a test in tests/comptech/.
"""

from typing import Final

COMPTECH_EXACT_PATHS: Final[frozenset[str]] = frozenset(
    {
        # Model calls (OpenAI-compatible)
        "/v1/chat/completions",
        "/chat/completions",
        "/v1/completions",
        "/completions",
        "/v1/embeddings",
        "/embeddings",
        "/v1/models",
        "/models",
        # Probes for the container platform. No other /health/... path.
        "/health/liveliness",
        "/health/liveness",
        "/health/readiness",
    }
)


def is_allowed(path: str) -> bool:
    """True only for an exact match. A trailing slash or a double slash is not a match."""
    return path in COMPTECH_EXACT_PATHS
