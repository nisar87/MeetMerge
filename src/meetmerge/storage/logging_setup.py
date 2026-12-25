"""Logging: one rotating file per process type in <data folder>/logs (Q-8). OWNER: B.

Logs hold ids, times, sizes and error text. Code must never log transcript text, summaries or titles.
As a second line of defence a filter masks anything that looks like a token or key, and every value
registered with `register_secret`.
"""
from __future__ import annotations

import logging
import re
import threading
from logging.handlers import RotatingFileHandler

from ..contracts.paths import AppPaths

PROCESS_NAMES = ("app", "recorder", "worker", "mcp")
MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 5
MASK = "[hidden]"

_PATTERNS = [
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)((?:token|api[_-]?key|apikey|password|passwd|secret|authorization)\"?\s*[=:]\s*\"?)[^\s\"',;&]{4,}"),
    re.compile(r"()\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"(/t/)[A-Za-z0-9_-]{16,}"),  # token-in-url form of the web connector
]
_secrets: set[str] = set()
_lock = threading.Lock()
_HANDLER_ATTR = "_meetmerge_handler"


def register_secret(value: str | None) -> None:
    """Make sure this exact value never appears in a log line of this process."""
    if value and len(value) >= 6:
        with _lock:
            _secrets.add(value)


def redact(text: str) -> str:
    with _lock:
        known = sorted(_secrets, key=len, reverse=True)
    for s in known:
        if s in text:
            text = text.replace(s, MASK)
    for pat in _PATTERNS:
        text = pat.sub(lambda m: m.group(1) + MASK, text)
    return text


class RedactingFormatter(logging.Formatter):
    """Masks secrets in the finished line, so the message, its arguments and any traceback are all covered."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logging(paths: AppPaths, process_name: str) -> None:
    """Send the logs of this process to <data folder>/logs/<process_name>.log. Safe to call again."""
    if process_name not in PROCESS_NAMES:
        raise ValueError(f"process_name must be one of {PROCESS_NAMES}")
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, _HANDLER_ATTR, False):
            root.removeHandler(h)
            h.close()
    handler = RotatingFileHandler(paths.logs_dir / f"{process_name}.log", maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8", delay=True)
    handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)-7s %(name)s [%(process)d] %(message)s"))
    setattr(handler, _HANDLER_ATTR, True)
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    for noisy in ("httpx", "httpcore", "huggingface_hub", "urllib3", "faster_whisper"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.captureWarnings(True)
