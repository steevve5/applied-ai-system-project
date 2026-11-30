"""Logging setup and decision-trace files for the agent."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"


def get_logger(log_dir: Path | str = LOG_DIR) -> logging.Logger:
    """The "pawpal_ai" logger, writing INFO and up to logs/pawpal_ai.log (set up once)."""
    logger = logging.getLogger("pawpal_ai")
    if not any(getattr(h, "_pawpal", False) for h in logger.handlers):
        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(log_dir / "pawpal_ai.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        handler._pawpal = True
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger


def save_trace(result_dict: dict, log_dir: Path | str = LOG_DIR) -> Path:
    """Write one run's full decision trace to logs/traces/<time>-<request words>.json."""
    folder = Path(log_dir) / "traces"
    folder.mkdir(parents=True, exist_ok=True)
    slug = "-".join(re.findall(r"[a-z0-9]+", result_dict.get("request", "").lower())[:5]) or "request"
    path = folder / f"{datetime.now():%Y%m%d-%H%M%S-%f}-{slug}.json"
    path.write_text(json.dumps(result_dict, indent=2, default=str), encoding="utf-8")
    return path
