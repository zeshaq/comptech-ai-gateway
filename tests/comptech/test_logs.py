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
    import threading

    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(sys, "unraisablehook", sys.unraisablehook)
    try:
        logs.guard_output_streams()
        logs.guard_output_streams()  # twice is safe
        print("printed litellm")
        logger.warning("logged Berri")
        assert isinstance(sys.stdout, logs.GuardedStream) and not isinstance(sys.stdout.inner, logs.GuardedStream)
        assert real_out.getvalue() == "printed [engine]\n" and real_err.getvalue() == "logged [engine]\n"
        sys.excepthook(ModuleNotFoundError, ModuleNotFoundError("No module named 'uvloop'"), None)
        assert real_err.getvalue().endswith("stopped by an error nobody caught [ModuleNotFoundError]:\n"
                                            "ModuleNotFoundError: No module named 'uvloop'\n")
        sys.excepthook(RuntimeError, RuntimeError("in /app/litellm/proxy/x.py"), None)
        assert real_err.getvalue().endswith("[RuntimeError]:\nRuntimeError: in /app/engine/proxy/x.py\n")
    finally:
        logger.removeHandler(handler)


def raise_from_engine_path():
    """An error whose traceback runs through a file of the engine (its path holds the name)."""
    code = compile("def boom():\n    raise RuntimeError('settings in /app/litellm/proxy/x.py are wrong')\n",
                   "/app/litellm/proxy/proxy_server.py", "exec")
    space = {}
    exec(code, space)
    try:
        space["boom"]()
    except RuntimeError:
        return sys.exc_info()


def test_a_start_up_crash_keeps_its_traceback_with_the_name_reworded(monkeypatch):
    """Fable's review of the no-name build, finding 9: the operator needs the traceback to fix a start-up crash."""
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", logs.GuardedStream(err))
    before = logs.replacements()
    logs._last_resort(*raise_from_engine_path())
    text = err.getvalue()
    assert text.startswith("comptech-gateway: stopped by an error nobody caught [RuntimeError]:\nTraceback")
    assert 'File "/app/engine/proxy/proxy_server.py", line 2, in boom' in text
    assert "RuntimeError: settings in /app/engine/proxy/x.py are wrong" in text
    # Reworded on purpose, so not counted as missed, and no "[engine]" mark for the tests to find.
    assert "litellm" not in text.lower() and "[engine]" not in text and logs.replacements() == before


def test_errors_in_threads_and_ignored_errors_print_their_type_only(monkeypatch):
    import threading

    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(sys, "unraisablehook", sys.unraisablehook)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    logs.guard_output_streams()
    assert threading.excepthook is logs._thread_error and sys.unraisablehook is logs._ignored_error

    def work():
        raise ValueError("canary-prompt from a call")

    thread = threading.Thread(target=work, name="worker-1")
    thread.start()
    thread.join()

    class Unraisable:
        exc_type, exc_value, exc_traceback, err_msg, object = KeyError, KeyError("canary-prompt"), None, None, None

    sys.unraisablehook(Unraisable())
    text = err.getvalue()
    assert "comptech-gateway: worker-1 stopped by an error nobody caught [ValueError]" in text
    assert "comptech-gateway: an error was ignored [KeyError]" in text and "canary" not in text


def test_the_gateways_own_lines_pass_the_last_layer_unchanged():
    """Finding 4: a refused lookup of the licence server is shown exactly, as are sign-in, record and event lines."""
    before = logs.replacements()
    for line in ("comptech-egress: refused lookup 'license.litellm.ai'",
                 "comptech-signin: refused a token for caller berri-reports",
                 "comptech-records: keeper http://keeper:9 did not answer",
                 'comptech-event: {"caller": "a/berri"}'):
        assert logs.scrub(line + "\n") == line + "\n"
    assert logs.replacements() == before
    # Any other line holding the name is still caught and counted, even next to an own line.
    assert logs.scrub("comptech-egress: ok\nLiteLLM said x") == "comptech-egress: ok\n[engine] said x"
    assert logs.replacements() == before + 1


def test_a_refusal_to_start_is_printed_on_the_real_stream_unchanged(monkeypatch):
    from gateway.comptech import guard

    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", logs.GuardedStream(err))
    with pytest.raises(SystemExit):
        guard.stop(["LITELLM_OFFLINE_MODE is set from outside the gateway. Remove it."])
    assert err.getvalue() == ("Comptech AI Gateway will not start:\n"
                              "- LITELLM_OFFLINE_MODE is set from outside the gateway. Remove it.\n")


def test_every_engine_logger_hides_details():
    """Finding 9: loggers the engine's modules make get HideDetails, as its three main ones do."""
    name = "litellm.some_module_made_after_import"
    logging.getLogger(name)
    logs.rename_engine_loggers()
    logger = logging.getLogger(name)
    assert any(isinstance(f, HideDetails) for f in logger.filters)
    assert any(isinstance(f, logs.EngineName) for f in logger.filters)
    logs.rename_engine_loggers()  # once each, however often it is called
    assert sum(isinstance(f, HideDetails) for f in logger.filters) == 1
