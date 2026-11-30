"""Configuration is explicit, typed, and safe to report when invalid."""

import pytest
from pydantic import ValidationError

from quantcore.api import create_app
from quantcore.settings import Settings


def test_settings_use_defaults_and_read_only_named_environment_variables() -> None:
    assert Settings.from_env({}).log_level == "INFO"
    settings = Settings.from_env({"QUANTCORE_LOG_LEVEL": " warning ", "OTHER_LOG_LEVEL": "DEBUG"})
    assert settings.log_level == "WARNING"


@pytest.mark.synthetic
def test_invalid_setting_does_not_expose_its_value() -> None:
    sentinel = "synthetic-private-value"
    with pytest.raises(ValidationError) as exc:
        Settings.from_env({"QUANTCORE_LOG_LEVEL": sentinel})
    assert sentinel.upper() not in str(exc.value)


def test_factory_uses_environment_and_allows_settings_injection(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("QUANTCORE_LOG_LEVEL", "WARNING")
    create_app()
    assert capsys.readouterr().err == ""

    create_app(Settings(log_level="INFO"))
    assert "api_initialized" in capsys.readouterr().err


@pytest.mark.synthetic
def test_binance_settings_validate_environment_and_hide_invalid_values() -> None:
    config = Settings.from_env(
        {
            "QUANTCORE_BINANCE_TIMEOUT_SECONDS": "3.25",
            "QUANTCORE_BINANCE_MAX_RETRIES": "2",
            "QUANTCORE_BINANCE_WEIGHT_PER_MINUTE": "300",
        }
    ).binance
    assert config.timeout_seconds == 3.25
    assert config.max_retries == 2
    assert config.weight_per_minute == 300
    with pytest.raises(ValidationError) as failure:
        Settings.from_env({"QUANTCORE_BINANCE_TIMEOUT_SECONDS": "synthetic-private"})
    assert "synthetic-private" not in str(failure.value)
    with pytest.raises(ValidationError):
        Settings.from_env(
            {
                "QUANTCORE_BINANCE_INITIAL_BACKOFF_SECONDS": "30",
                "QUANTCORE_BINANCE_MAX_BACKOFF_SECONDS": "10",
            }
        )
