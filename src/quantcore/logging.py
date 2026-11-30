"""Structured application events on standard error."""

import json
import logging
from datetime import UTC, datetime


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


def create_logger(level: str) -> logging.Logger:
    logger = logging.Logger("quantcore", level)
    handler = logging.StreamHandler()
    handler.setFormatter(_JsonFormatter())
    logger.addHandler(handler)
    return logger
