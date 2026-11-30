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
