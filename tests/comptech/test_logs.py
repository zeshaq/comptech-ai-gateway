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


# ----- the engine's name (plan-no-litellm-name.md, point 3) -----
import io  # noqa: E402

import pytest  # noqa: E402

from gateway.comptech import logs  # noqa: E402


def test_hidden_details_name_no_file_and_no_engine_error_type():
    class LiteLLMUnknownProvider(Exception):
        pass

    r = record("LiteLLM", logging.ERROR, "x", exc=LiteLLMUnknownProvider("y"))
    logs.EngineName().filter(r)
    HideDetails().filter(r)
    line = r.getMessage()
    assert "litellm" not in line.lower() and "[EngineError]" in line and "engine" in line


def test_engine_loggers_are_named_engine_with_no_file():
    r = record("LiteLLM Router", logging.INFO, "routing")
    logs.EngineName().filter(r)
    text = logging.Formatter("%(asctime)s - %(name)s:%(levelname)s: %(filename)s:%(lineno)d - %(message)s").format(r)
    assert "litellm" not in text.lower() and r.name == "engine" and r.pathname == "engine"


def test_engine_loggers_are_listed_after_import_not_from_a_fixed_list():
    logging.getLogger("litellm.some.module")  # a module logger the engine makes when it loads
    names = logs.rename_engine_loggers()
    assert {"LiteLLM", "LiteLLM Proxy", "LiteLLM Router", "litellm.some.module"} <= set(names)
    assert any(isinstance(f, logs.EngineName) for f in logging.getLogger("litellm.some.module").filters)


def test_known_engine_lines_are_reworded_without_counting():
    before = logs.replacements()
    assert logs.scrub("LiteLLM: Proxy initialized with Config, Set models:\n") == "engine: settings loaded; models:\n"
    coloured = "\x1b[32mLiteLLM: Proxy initialized with Config, Set models:\x1b[0m"
    assert logs.scrub(coloured) == "\x1b[32mengine: settings loaded; models:\x1b[0m"
    assert logs.replacements() == before


@pytest.mark.parametrize("text", ["a /app/litellm/x.py b", "LITELLM said", "Berri AI", "litellm_logging"])
def test_the_last_line_of_defence_replaces_and_counts(text):
    before = logs.replacements()
    out = logs.scrub(text)
    assert "litellm" not in out.lower() and "berri" not in out.lower() and logs.MISSED_MARK in out
    assert logs.replacements() > before


def test_guarded_stream_and_handlers(monkeypatch):
    real_out, real_err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", real_out)
    monkeypatch.setattr(sys, "stderr", real_err)
    handler = logging.StreamHandler(real_err)  # made before the wrapping, as uvicorn's are
    logger = logging.getLogger("comptech-test-wrap")
    logger.addHandler(handler)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    try:
        logs.guard_output_streams()
        logs.guard_output_streams()  # twice is safe
        print("printed litellm")
        logger.warning("logged Berri")
        assert isinstance(sys.stdout, logs.GuardedStream) and not isinstance(sys.stdout.inner, logs.GuardedStream)
        assert real_out.getvalue() == "printed [engine]\n" and real_err.getvalue() == "logged [engine]\n"
        sys.excepthook(ModuleNotFoundError, ModuleNotFoundError("No module named 'uvloop'"), None)
        assert real_err.getvalue().endswith("stopped by an error nobody caught [ModuleNotFoundError]: No module named 'uvloop'\n")
        sys.excepthook(RuntimeError, RuntimeError("in /app/litellm/proxy/x.py"), None)
        assert real_err.getvalue().endswith("[RuntimeError]: in /app/[engine]/proxy/x.py\n")
    finally:
        logger.removeHandler(handler)
