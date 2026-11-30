"""Environment settings used at the application's composition root."""

from collections.abc import Mapping
from os import environ
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    @classmethod
    def from_env(cls, environment: Mapping[str, str] | None = None) -> Self:
        values = environ if environment is None else environment
        log_level = values.get("QUANTCORE_LOG_LEVEL", "INFO").strip().upper()
        return cls.model_validate({"log_level": log_level})
