"""Environment settings used at the application's composition root."""

from collections.abc import Mapping
from os import environ
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator


class BinanceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    timeout_seconds: Annotated[float, Field(gt=0, le=120)] = 10.0
    max_retries: Annotated[int, Field(ge=0, le=8)] = 3
    initial_backoff_seconds: Annotated[float, Field(gt=0, le=120)] = 0.5
    max_backoff_seconds: Annotated[float, Field(gt=0, le=120)] = 30.0
    weight_per_minute: Annotated[int, Field(ge=20, le=6000)] = 600

    @model_validator(mode="after")
    def validate_backoff(self) -> Self:
        if self.initial_backoff_seconds > self.max_backoff_seconds:
            raise ValueError("initial backoff must not exceed maximum backoff")
        return self


class ApiSettings(BaseModel):
    """Loopback API: the token comes from the environment and is never printed."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    token: SecretStr | None = None
    web_dir: str | None = "web/dist"
    data_dir: str = "data"
    candles_db: str | None = None
    paper_dir: str | None = None
    registry: str | None = None
    log_dir: str | None = None
    rate_per_second: Annotated[float, Field(gt=0, le=1000)] = 20.0
    burst: Annotated[int, Field(ge=1, le=10_000)] = 60
    max_streams: Annotated[int, Field(ge=1, le=64)] = 8


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    binance: BinanceSettings = Field(default_factory=BinanceSettings)
    api: ApiSettings = Field(default_factory=ApiSettings)

    @classmethod
    def from_env(cls, environment: Mapping[str, str] | None = None) -> Self:
        values = environ if environment is None else environment
        log_level = values.get("QUANTCORE_LOG_LEVEL", "INFO").strip().upper()
        binance = {
            name: values[variable]
            for name in BinanceSettings.model_fields
            if (variable := f"QUANTCORE_BINANCE_{name.upper()}") in values
        }
        api = {
            name: values[variable]
            for name in ApiSettings.model_fields
            if (variable := f"QUANTCORE_API_{name.upper()}") in values
        }
        return cls.model_validate({"log_level": log_level, "binance": binance, "api": api})
