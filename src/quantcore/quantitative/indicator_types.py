"""Contracts shared by the technical indicator families."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import (
    NonnegativeVolume,
    PositivePrice,
    UTCTimestamp,
)

type Parameter = int | Decimal


class WarmUp(ValueError):
    """The visible segment is shorter than the formula requires."""


class MissingInput(ValueError):
    """A required source field or known anchor is unavailable."""


class IndicatorBar(BaseModel):
    """One qualified final candle, available only from its durable receipt."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    open_at: UTCTimestamp
    end_at: UTCTimestamp
    available_at: UTCTimestamp
    open: PositivePrice
    high: PositivePrice
    low: PositivePrice
    close: PositivePrice
    base_volume: NonnegativeVolume
    quote_volume: NonnegativeVolume | None = None
    reference: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_bar(self) -> Self:
        if not self.open_at < self.end_at <= self.available_at:
            raise ValueError("candle must close before it is available")
        if not self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high:
            raise ValueError("invalid OHLC bounds")
        if not self.reference.strip():
            raise ValueError("candle requires an evidence reference")
        for value in (
            self.open,
            self.high,
            self.low,
            self.close,
            self.base_volume,
            self.quote_volume,
        ):
            if value is not None and (
                len(value.as_tuple().digits) > 256 or (value and abs(value.adjusted()) > 4096)
            ):
                raise ValueError("candle outside v1 calculation precision or magnitude limits")
        return self


@dataclass(frozen=True, slots=True)
class IndicatorDefinition:
    formula: str
    defaults: Mapping[str, Parameter]
    outputs: Mapping[str, str]
    version: str = "1"

    def __post_init__(self) -> None:
        object.__setattr__(self, "defaults", MappingProxyType(dict(self.defaults)))
        object.__setattr__(self, "outputs", MappingProxyType(dict(self.outputs)))
