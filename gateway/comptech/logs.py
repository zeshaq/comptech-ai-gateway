"""Log lines without prompt text, addresses, tracebacks or the engine's name.

The engine's warnings and errors can quote the model server's answer (which may echo the prompt), the
model's address, or a traceback; uvicorn's access line holds the caller's address and any query
string. ``hide_details()`` installs filters that keep where something happened and the error's type,
never the text. uvicorn's own messages (start-up, ports) are kept; only their tracebacks are dropped.

The engine is the LiteLLM code inside the gateway. Its name is kept out of every line an operator reads
(plan-no-litellm-name.md), in four layers:

1. the gateway's own sentences name it "the engine";
2. ``rename_engine_loggers()`` gives every logger of the engine the name "engine", and hides the file name
   and line of each of its records;
3. ``HideDetails`` prints no file name, and no error type that holds the name;
4. ``guard_output_streams()`` wraps both output streams, every log handler that writes to them, and Python's
   printers of errors nobody caught (in the main thread, in other threads, and errors Python ignores): the last
   line of defence. A line the earlier layers missed has the name replaced by "[engine]", and the replacement
   is counted (``replacements()``). The image tests require that "[engine]" never appears. A few lines the
   engine prints itself are known and reworded cleanly.

Two kinds of line are the gateway's own and are written straight to the real stream, past the last layer, so
that what they report is exact. Nothing else is: the wrapper itself trusts no line by its text, so another
writer cannot get a line through by starting it like one of these.

- **refusals to start** (``guard.stop``). They may name a setting the operator gave (``LITELLM_...``) so that
  it can be removed;
- **the gateway's own security lines**, written with ``own_line()``, each starting with one of ``OWN_PREFIXES``:
  the connection check, sign-in, records, events, and the request filter's refusals. A refused lookup of a name
  holding the engine's name, or a caller named ``berri-reports``, is shown as it was.
"""

import io
import logging
import re
import sys
from typing import Final, TextIO

from gateway.comptech.allowlist import is_allowed

ENGINE_LOGGER: Final = "engine"
# The engine's name, and its maker's, in any letter case. "[engine]" in a line means a layer missed it.
_NAME: Final = re.compile(r"litellm|berri", re.IGNORECASE)
MISSED_MARK: Final = "[engine]"
# Lines the engine prints itself (print(), not logging), reworded cleanly. Each pattern is the start of the line.
# The engine colours some lines: an optional colour code may come first, and is kept.
_COLOUR: Final = r"((?:\x1b\[[0-9;]*m)*)"
KNOWN_LINES: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (re.compile(_COLOUR + r"LiteLLM: Proxy initialized with Config, Set models:"), r"\1engine: settings loaded; models:"),
    (re.compile(_COLOUR + r"LiteLLM Proxy:"), r"\1engine:"),
    (re.compile(_COLOUR + r"LiteLLM:"), r"\1engine:"),
)


# The starts of the gateway's own security lines, which own_line() writes past the last layer (see the
# module's note). The image tests' search (docker_stack.engine_name_lines) takes the same list.
OWN_PREFIXES: Final = ("comptech-egress:", "comptech-signin:", "comptech-records:", "comptech-event:",
                       "comptech-gateway: refused")


def _clean_kind(kind: str | None) -> str | None:
    if kind and _NAME.search(kind):
        return "EngineError"
    return kind


class HideDetails(logging.Filter):
    """The engine's warnings and errors can quote the model server's answer (which may echo the prompt),
    the model's address, or a traceback. Keep which logger and the error's type, never the text.
    uvicorn's own messages (start-up, ports) are kept; only tracebacks are dropped from them."""

    def __init__(self, keep_message: bool = False) -> None:
        super().__init__()
        self.keep_message = keep_message

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.WARNING or record.exc_info:
            kind = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else None
            kind = _clean_kind(kind)
            if not self.keep_message:
                record.msg = (f"{record.levelname.lower()} in {record.name}; "
                              "details hidden: they may hold prompt text or addresses")
                record.args = None
            if kind:
                record.msg = f"{record.getMessage() if self.keep_message else record.msg} [{kind}]"
                record.args = None
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True


class AccessLineWithoutDetails(logging.Filter):
    """uvicorn's access line, without the caller's address or any query string."""

    def filter(self, record: logging.LogRecord) -> logging.LogRecord | bool:
        args: Final = record.args
        if sys.version_info < (3, 12) or not isinstance(args, tuple) or len(args) != 5:
            return False
        _, method, path, version, status = args
        known: Final = ("GET", "POST", "OPTIONS", "HEAD", "PUT", "PATCH", "DELETE")
        safe_method: Final = method if method in known else "-"
        route: Final = str(path).split("?", 1)[0]
        safe: Final = ("-", safe_method, route if is_allowed(route) else "-", version, status)
        return logging.makeLogRecord({**vars(record), "args": safe})


class EngineName(logging.Filter):
    """A record of one of the engine's loggers: named "engine", with no file name, path or line."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.name = ENGINE_LOGGER
        record.filename = record.module = ENGINE_LOGGER
        record.pathname = ENGINE_LOGGER
        record.funcName = ENGINE_LOGGER
        record.lineno = 0
        return True


# The engine's three loggers, named before it is imported, so its very first lines are covered.
ENGINE_LOGGERS: Final = ("LiteLLM", "LiteLLM Proxy", "LiteLLM Router")


def engine_logger_names() -> list[str]:
    """Every logger whose name holds the engine's name: its three own, and any its modules made."""
    names = set(ENGINE_LOGGERS)
    names |= {n for n in logging.root.manager.loggerDict if _NAME.search(n)}
    return sorted(names)


def rename_engine_loggers() -> list[str]:
    """Give every engine logger the EngineName and HideDetails filters (once each). Call again after the engine
    is imported: its modules make loggers of their own, and each must hide details as its three main ones do."""
    names = engine_logger_names()
    for name in names:
        logger = logging.getLogger(name)
        if not any(isinstance(f, EngineName) for f in logger.filters):
            logger.addFilter(EngineName())
        if not any(isinstance(f, HideDetails) for f in logger.filters):
            logger.addFilter(HideDetails())
    return names


def hide_details() -> None:
    rename_engine_loggers()
    for transport in ("httpx", "httpcore.http11", "httpcore.connection"):
        logging.getLogger(transport).disabled = True
    for name in ("asyncio", "py.warnings"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, HideDetails) for f in logger.filters):
            logger.addFilter(HideDetails())
    logging.getLogger("uvicorn.error").addFilter(HideDetails(keep_message=True))
    logging.getLogger("uvicorn.access").addFilter(AccessLineWithoutDetails())
    logging.captureWarnings(True)  # Python warnings go through "py.warnings", filtered above


# ----- layer 4: the output streams -----
_count = 0


def replacements() -> int:
    """How many times the last line of defence had to replace the engine's name."""
    return _count


def scrub(text: str) -> str:
    """The text with known engine lines reworded, then any other mention replaced by "[engine]" and counted."""
    global _count
    if not _NAME.search(text):
        return text
    lines = []
    for line in text.split("\n"):
        for pattern, replacement in KNOWN_LINES:
            if pattern.match(line):
                line = pattern.sub(replacement, line, count=1)
                break
        line, n = _NAME.subn(MISSED_MARK, line)
        _count += n
        lines.append(line)
    return "\n".join(lines)


class GuardedStream(io.TextIOBase):
    """A text stream that scrubs everything written to it, then writes it to the real stream."""

    def __init__(self, inner: TextIO) -> None:
        self.inner = inner

    def write(self, text: str) -> int:
        self.inner.write(scrub(text))
        return len(text)

    def flush(self) -> None:
        self.inner.flush()

    def fileno(self) -> int:
        return self.inner.fileno()

    def isatty(self) -> bool:
        return self.inner.isatty()

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return getattr(self.inner, "encoding", "utf-8")

    def writable(self) -> bool:
        return True


def _point_handlers_at(streams: dict[int, GuardedStream]) -> None:
    """Every log handler writing to a real output stream writes through its guarded copy instead.
    uvicorn sets up its handlers before the gateway is imported, so they hold the real streams."""
    loggers = [logging.root, *(l for l in logging.root.manager.loggerDict.values() if isinstance(l, logging.Logger))]
    for logger in loggers:
        for handler in logger.handlers:
            stream = getattr(handler, "stream", None)
            if isinstance(handler, logging.StreamHandler) and id(stream) in streams:
                handler.setStream(streams[id(stream)])


def real_stream(stream: TextIO) -> TextIO:
    """The stream under the wrapper, for the gateway's own refusals (see the module's note)."""
    return stream.inner if isinstance(stream, GuardedStream) else stream  # type: ignore[return-value]


def own_line(text: str) -> None:
    """Write one of the gateway's own security lines to the real error stream, past the last layer, so that a
    refused name or a caller's name is shown exactly. Only a line that starts with one of OWN_PREFIXES; any other
    text goes through the wrapper as usual. Never raises: a line that cannot be written must not stop anything."""
    try:
        stream = real_stream(sys.stderr) if text.startswith(OWN_PREFIXES) else sys.stderr
        stream.write(text + "\n")
        stream.flush()
    except Exception:
        pass


# The engine's maker as a whole name ("Berri AI", "BerriAI", "berri_ai"), reworded before the single words.
_MAKER: Final = re.compile(r"berri[\s_-]*ai\b", re.IGNORECASE)


def engine_worded(text: str) -> str:
    """The text with the engine's name, and its maker's, reworded: "the engine's maker" for the maker's whole
    name, "engine" for the rest. For text the gateway expects to hold it (a start-up traceback's file paths,
    a callback's module path), so it is not counted as missed."""
    return _NAME.sub("engine", _MAKER.sub("the engine's maker", text))


_serving = False


def serving_started() -> None:
    """Called by main.py once the gateway serves calls. From then on, an error nobody caught may come from a
    call's work, so its text could hold a prompt or a setting's value: only its type is printed."""
    global _serving
    _serving = True


def _last_resort(kind, value, tb) -> None:
    """Python's printer of an error nobody caught in the main thread. Before the gateway serves calls (start-up),
    no prompt can be in it, so the whole traceback is kept, for the operator to fix the cause, with the engine's
    name reworded. Once serving has started, only its type (Fable's verification review, finding 8)."""
    import traceback

    name = _clean_kind(getattr(kind, "__name__", "Error"))
    err = real_stream(sys.stderr)
    if _serving:
        err.write(f"comptech-gateway: stopped by an error nobody caught [{name}]\n")
    else:
        text = engine_worded("".join(traceback.format_exception(kind, value, tb)))
        err.write(f"comptech-gateway: stopped by an error nobody caught [{name}]:\n{text}")
    err.flush()


def _thread_error(args) -> None:
    """An error nobody caught in another thread. Threads run while calls are served, so its text could hold a
    prompt: only its type is printed, never its sentence or traceback."""
    if args.exc_type is SystemExit:
        return
    name = _clean_kind(getattr(args.exc_type, "__name__", "Error"))
    thread = engine_worded(getattr(args.thread, "name", "") or "a thread")
    sys.stderr.write(f"comptech-gateway: {thread} stopped by an error nobody caught [{name}]\n")
    sys.stderr.flush()


def _ignored_error(unraisable) -> None:
    """An error Python could not raise (in a destructor or at shut-down): its type only, as for threads."""
    name = _clean_kind(getattr(unraisable.exc_type, "__name__", "Error"))
    sys.stderr.write(f"comptech-gateway: an error was ignored [{name}]\n")
    sys.stderr.flush()


def guard_output_streams() -> None:
    """Wrap both output streams, the log handlers that write to them, and the printers of errors nobody caught.
    Safe to call more than once: call it again after the engine is imported, which adds handlers."""
    real = {}
    for attr in ("stdout", "stderr"):
        stream = getattr(sys, attr)
        if not isinstance(stream, GuardedStream):
            guarded = GuardedStream(stream)
            setattr(sys, attr, guarded)
            real[id(stream)] = guarded
        else:
            real[id(stream.inner)] = stream
    _point_handlers_at(real)
    sys.excepthook = _last_resort
    import threading

    threading.excepthook = _thread_error
    sys.unraisablehook = _ignored_error
