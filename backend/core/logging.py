"""Structured JSON logging with automatic secret redaction."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from datetime import UTC, datetime

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(Bearer\s+)[^\s\"']+", re.IGNORECASE),
    re.compile(r"(apikey[:=]\s*)[^\s\"']+", re.IGNORECASE),
    re.compile(r"(sb_(?:secret|publishable)_[A-Za-z0-9_-]+)"),
    re.compile(r"(postgres(?:ql)?://[^:\s]+:)([^@\s]+)(@)"),
    re.compile(r"(AIza[0-9A-Za-z_-]{10,})"),
    re.compile(r"(AQ\.[0-9A-Za-z_-]{10,})"),
)


def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub known secret tokens and database passwords from log strings."""
    redacted = text
    for secret in extra_secrets:
        if secret and len(secret) >= 4:
            redacted = redacted.replace(secret, "[REDACTED]")
    redacted = _SECRET_PATTERNS[0].sub(r"\1[REDACTED]", redacted)
    redacted = _SECRET_PATTERNS[1].sub(r"\1[REDACTED]", redacted)
    redacted = _SECRET_PATTERNS[2].sub("[REDACTED]", redacted)
    redacted = _SECRET_PATTERNS[3].sub(r"\1[REDACTED]\3", redacted)
    redacted = _SECRET_PATTERNS[4].sub("[REDACTED]", redacted)
    redacted = _SECRET_PATTERNS[5].sub("[REDACTED]", redacted)
    return redacted


class SecretRedactingFilter(logging.Filter):
    """Logging filter that redacts secrets from messages and formatted args."""

    def __init__(self, extra_secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._extra_secrets = tuple(s for s in extra_secrets if s)

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        record.msg = redact_secrets(message, self._extra_secrets)
        record.args = ()
        return True


class JsonFormatter(logging.Formatter):
    """Minimal structured JSON log formatter."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        return json.dumps(payload, ensure_ascii=True)


def configure_logging(level: str = "INFO", extra_secrets: Iterable[str] = ()) -> None:
    """Configure root logger with structured JSON output and secret redaction."""
    root = logging.getLogger()
    root.setLevel(level.upper())
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    handler.addFilter(SecretRedactingFilter(extra_secrets=extra_secrets))
    root.handlers.clear()
    root.addHandler(handler)
