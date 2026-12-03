"""Structured JSON logging.

Only metadata is logged (stage, repo, branch, file, rule_id, outcome, counts). File
contents, diffs and credentials are never passed to the logger.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

LOGGER_NAME = "aapconv"
ALLOWED_FIELDS = ("stage", "repo", "branch", "file", "rule_id", "outcome", "count", "detail")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)),
            "level": record.levelname.lower(),
            "event": record.getMessage(),
        }
        fields = getattr(record, "fields", {})
        for key in ALLOWED_FIELDS:
            if key in fields and fields[key] is not None:
                entry[key] = fields[key]
        return json.dumps(entry, sort_keys=False)


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def configure(log_file: Path | None, verbose: bool = False) -> None:
    logger = get_logger()
    logger.handlers.clear()
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(JsonFormatter())
        fh.setLevel(logging.DEBUG)
        logger.addHandler(fh)
    if verbose:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(JsonFormatter())
        sh.setLevel(logging.INFO)
        logger.addHandler(sh)


def event(name: str, level: int = logging.INFO, **fields: Any) -> None:
    get_logger().log(level, name, extra={"fields": fields})
