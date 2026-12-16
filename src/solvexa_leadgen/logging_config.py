"""Consistent console and file logging configuration."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from solvexa_leadgen.config import get_settings


def configure_logging(log_dir: Path | str | None = None) -> logging.Logger:
    """Configure console and rotating file logging for the application."""
    resolved_dir = Path(log_dir or get_settings().log_dir)
    resolved_dir.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("solvexa_leadgen")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    file_handler = RotatingFileHandler(
        resolved_dir / "leadgen.log",
        maxBytes=5_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(console_handler)
    logger.addHandler(file_handler)
    return logger
