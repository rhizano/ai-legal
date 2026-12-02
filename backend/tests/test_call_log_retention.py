"""Retention of the troubleshooting LLM/MCP call logs (APP_CALL_LOG_RETENTION_DAYS)."""

from __future__ import annotations

import logging
import logging.handlers

from app.config import Settings
from app.services import logging_utils
from app.services.logging_utils import _setup_logger


def _close(logger: logging.Logger) -> None:
    for h in list(logger.handlers):
        h.close()
        logger.removeHandler(h)


def test_default_setting_is_one_week():
    assert Settings().call_log_retention_days == 7


def test_daily_rotation_keeps_retention_days(tmp_path):
    logger = _setup_logger("ret_test", "ret.log", logs_dir=str(tmp_path), retention_days=7)
    try:
        handlers = [h for h in logger.handlers if isinstance(h, logging.handlers.TimedRotatingFileHandler)]
        assert len(handlers) == 1
        assert handlers[0].when == "MIDNIGHT"
        assert handlers[0].backupCount == 7
    finally:
        _close(logger)


def test_zero_disables_file_logging(tmp_path):
    logger = _setup_logger("off_test", "off.log", logs_dir=str(tmp_path), retention_days=0)
    try:
        logger.info("should not be written")
        assert not (tmp_path / "off.log").exists()
        assert all(isinstance(h, logging.NullHandler) for h in logger.handlers)
    finally:
        _close(logger)


def test_retention_read_from_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(logging_utils, "_call_log_retention_days", lambda: 3)
    logger = _setup_logger("cfg_test", "cfg.log", logs_dir=str(tmp_path))
    try:
        (handler,) = [h for h in logger.handlers if isinstance(h, logging.handlers.TimedRotatingFileHandler)]
        assert handler.backupCount == 3
    finally:
        _close(logger)
