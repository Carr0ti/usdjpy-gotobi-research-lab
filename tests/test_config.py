
"""Tests for project configuration loading and paper-only safety."""

import pytest

from gotobi_lab.config import (
    ConfigurationError,
    load_project_config,
    validate_safety,
)


def test_project_configuration_loads():
    config = load_project_config()

    assert config["settings"]["research"]["symbol"] == "USDJPY"
    assert config["settings"]["research"]["fixing_time"] == "09:55"
    assert config["execution"]["mode"] == "paper"


def test_project_is_paper_only():
    config = load_project_config()

    assert config["settings"]["safety"]["paper_trading_only"] is True
    assert config["execution"]["safety"]["paper_trading_only"] is True
    assert config["settings"]["safety"]["allow_real_orders"] is False
    assert config["execution"]["safety"]["allow_real_orders"] is False


def test_real_orders_cannot_be_enabled():
    settings = {"safety": {"paper_trading_only": True, "allow_real_orders": True}}
    execution = {"mode": "paper", "safety": {"paper_trading_only": True}}

    with pytest.raises(ConfigurationError, match="allow_real_orders"):
        validate_safety(settings, execution)


def test_private_api_cannot_be_enabled():
    settings = {"safety": {"paper_trading_only": True}}
    execution = {
        "mode": "paper",
        "safety": {"paper_trading_only": True, "allow_private_api": True},
    }

    with pytest.raises(ConfigurationError, match="allow_private_api"):
        validate_safety(settings, execution)


def test_non_paper_mode_is_rejected():
    settings = {"safety": {"paper_trading_only": True}}
    execution = {"mode": "live", "safety": {"paper_trading_only": True}}

    with pytest.raises(ConfigurationError, match="paper"):
        validate_safety(settings, execution)
