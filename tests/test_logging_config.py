
"""Tests for centralized logging configuration."""

import logging

import pytest

from gotobi_lab.logging_config import configure_logging


def test_configure_logging_accepts_valid_level():
    configure_logging("DEBUG")

    assert logging.getLogger().level == logging.DEBUG


def test_configure_logging_rejects_invalid_level():
    with pytest.raises(ValueError, match="Invalid logging level"):
        configure_logging("NOT_A_LEVEL")
