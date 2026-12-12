"""Log lines without prompt text, addresses or tracebacks.

LiteLLM's warnings and errors can quote the model server's answer (which may echo the prompt), the
model's address, or a traceback; uvicorn's access line holds the caller's address and any query
string. ``hide_details()`` installs filters that keep where something happened and the error's type,
never the text. uvicorn's own messages (start-up, ports) are kept; only their tracebacks are dropped.
"""

import logging

class HideDetails(logging.Filter):
    """LiteLLM's warnings and errors can quote the model server's answer (which may echo the prompt),
    the model's address, or a traceback. Keep where it happened and the error's type, never the text.
    uvicorn's own messages (start-up, ports) are kept; only tracebacks are dropped from them."""

    def __init__(self, keep_message: bool = False) -> None:
        super().__init__()
        self.keep_message = keep_message

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.WARNING or record.exc_info:
            kind = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else None
            if not self.keep_message:
                record.msg = (f"{record.levelname.lower()} in {record.name} ({record.module}:{record.lineno}); "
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




def hide_details() -> None:
    for name in ("LiteLLM", "LiteLLM Proxy", "LiteLLM Router", "asyncio", "py.warnings"):
        logging.getLogger(name).addFilter(HideDetails())
    logging.getLogger("uvicorn.error").addFilter(HideDetails(keep_message=True))
    logging.getLogger("uvicorn.access").addFilter(AccessLineWithoutDetails())
    logging.captureWarnings(True)  # Python warnings go through "py.warnings", filtered above
