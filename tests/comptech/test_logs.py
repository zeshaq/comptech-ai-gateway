"""Unit tests for gateway/comptech/logs.py: log lines without prompt text, addresses or tracebacks."""

import logging
import sys

from gateway.comptech.logs import AccessLineWithoutDetails, HideDetails


def record(name, level, msg, args=None, exc=None):
    exc_info = None
    if exc is not None:
        try:
            raise exc
        except Exception:
            exc_info = sys.exc_info()
    return logging.LogRecord(name, level, "litellm_logging.py", 42, msg, args, exc_info)


def test_litellm_errors_keep_only_where_and_the_type():
    r = record("LiteLLM Proxy", logging.ERROR, "model said %s", ("echo: canary-prompt",), ValueError("canary-prompt"))
    assert HideDetails().filter(r)
    line = r.getMessage()
    assert "canary" not in line and "LiteLLM Proxy" in line and "[ValueError]" in line
    assert r.exc_info is None and r.exc_text is None


def test_info_lines_pass_unchanged():
    r = record("LiteLLM Proxy", logging.INFO, "started")
    HideDetails().filter(r)
    assert r.getMessage() == "started"


def test_uvicorn_messages_are_kept_without_tracebacks():
    r = record("uvicorn.error", logging.ERROR, "[Errno 98] address already in use", exc=OSError(98, "in use"))
    HideDetails(keep_message=True).filter(r)
    assert r.getMessage() == "[Errno 98] address already in use [OSError]" and r.exc_info is None


def test_access_lines_drop_the_address_and_query():
    r = record("uvicorn.access", logging.INFO, '%s - "%s %s HTTP/%s" %d',
               ("10.1.2.3:5555", "POST", "/v1/chat/completions?note=canary", "1.1", 404))
    AccessLineWithoutDetails().filter(r)
    line = r.getMessage()
    assert "10.1.2.3" not in line and "canary" not in line and "/v1/chat/completions" in line
