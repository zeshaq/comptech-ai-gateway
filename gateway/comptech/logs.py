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
   last-resort error printer: the last line of defence. A line the earlier layers missed has the name
   replaced by "[engine]", and the replacement is counted (``replacements()``). The image tests require
   that "[engine]" never appears. A few lines the engine prints itself are known and reworded cleanly.
"""

import io
import logging
import re
import sys
from typing import Final, TextIO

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

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5:
            _, method, path, version, status = args
            record.args = ("-", method, str(path).split("?", 1)[0], version, status)
        return True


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
    """Give every engine logger the EngineName filter (once). Call again after the engine is imported."""
    names = engine_logger_names()
    for name in names:
        logger = logging.getLogger(name)
        if not any(isinstance(f, EngineName) for f in logger.filters):
            logger.addFilter(EngineName())
    return names


def hide_details() -> None:
    rename_engine_loggers()
    for name in (*ENGINE_LOGGERS, "asyncio", "py.warnings"):
        logging.getLogger(name).addFilter(HideDetails())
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


def _last_resort(kind, value, traceback) -> None:
    """Python's printer of an error nobody caught: the error's type and its own sentence, cut short, never the
    traceback (it holds file paths). Such errors happen at start-up, before any call, so no prompt is in them;
    the sentence still passes the guarded stream."""
    name = _clean_kind(getattr(kind, "__name__", "Error"))
    sentence = " ".join(str(value).split())[:200]
    sys.stderr.write(f"comptech-gateway: stopped by an error nobody caught [{name}]: {sentence}\n")
    sys.stderr.flush()


def guard_output_streams() -> None:
    """Wrap both output streams, the log handlers that write to them, and the last-resort error printer.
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
