"""Central logging (spec §17).

A single 'phutchot' logger with a rotating file handler + console. UI code can
attach its own handler to mirror logs into a panel later.
"""
from __future__ import annotations

import logging
import pathlib
from logging.handlers import RotatingFileHandler

LOGGER_NAME = "phutchot"


def setup_logging(log_dir: str | pathlib.Path, level: int = logging.INFO) -> logging.Logger:
    log_dir = pathlib.Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False
    if logger.handlers:
        return logger  # already configured

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S")

    fh = RotatingFileHandler(log_dir / "app.log", maxBytes=5_000_000,
                             backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    logger.addHandler(ch)
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    base = logging.getLogger(LOGGER_NAME)
    return base.getChild(name) if name else base
