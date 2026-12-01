
"""Configuration loading and safety validation."""

from pathlib import Path
from typing import Any

import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_DIR = PROJECT_ROOT / "config"


class ConfigurationError(ValueError):
    """Raised when project configuration is invalid."""


def load_yaml(path: str | Path) -> dict[str, Any]:
    """Load a YAML file and require a mapping at its root."""
    file_path = Path(path)

    if not file_path.is_absolute():
        file_path = PROJECT_ROOT / file_path

    if not file_path.exists():
        raise ConfigurationError(f"Configuration file does not exist: {file_path}")

    try:
        with file_path.open("r", encoding="utf-8") as file:
            data = yaml.safe_load(file)
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"Invalid YAML in {file_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigurationError(f"Expected a YAML mapping in {file_path}")

    return data


def validate_safety(settings: dict[str, Any], execution: dict[str, Any]) -> None:
    """Reject any configuration that enables real trading capabilities."""
    settings_safety = settings.get("safety", {})
    execution_safety = execution.get("safety", {})

    if settings_safety.get("paper_trading_only") is not True:
        raise ConfigurationError("paper_trading_only must be true in settings.yaml")

    if execution_safety.get("paper_trading_only") is not True:
        raise ConfigurationError("paper_trading_only must be true in execution.yaml")

    forbidden_flags = (
        "allow_real_orders",
        "allow_private_trading_api",
        "allow_private_api",
        "allow_withdrawals",
    )

    for key in forbidden_flags:
        if settings_safety.get(key, False) is not False:
            raise ConfigurationError(f"Unsafe setting enabled in settings.yaml: {key}")

        if execution_safety.get(key, False) is not False:
            raise ConfigurationError(f"Unsafe setting enabled in execution.yaml: {key}")

    if execution.get("mode") != "paper":
        raise ConfigurationError("Execution mode must be 'paper'")


def load_project_config(config_dir: str | Path | None = None) -> dict[str, Any]:
    """Load all Phase 1 configuration files and validate safety."""
    directory = Path(config_dir) if config_dir else DEFAULT_CONFIG_DIR

    if not directory.is_absolute():
        directory = PROJECT_ROOT / directory

    filenames = (
        "settings.yaml",
        "instruments.yaml",
        "strategies.yaml",
        "execution.yaml",
        "calendar.yaml",
    )

    config = {
        filename.removesuffix(".yaml"): load_yaml(directory / filename)
        for filename in filenames
    }

    validate_safety(config["settings"], config["execution"])

    return config
