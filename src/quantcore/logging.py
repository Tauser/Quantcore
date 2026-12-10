"""Structured application events on standard error."""

import json
import logging
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, UTC)
        entry = {
            "timestamp": timestamp.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        if "fields" in record.__dict__:
            entry["fields"] = record.__dict__["fields"]
        return json.dumps(entry)


def create_logger(level: str, log_dir: str | None = None) -> logging.Logger:
    """Structured events on standard error, and in a size-rotated file when ``log_dir`` is set."""

    logger = logging.Logger("quantcore", level)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_dir:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(
                Path(log_dir) / "quantcore.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8"
            )
        )
    for handler in handlers:
        handler.setFormatter(_JsonFormatter())
        logger.addHandler(handler)
    return logger
