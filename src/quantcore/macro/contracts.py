"""Contracts of the macro data layer: what a dataset is and what one observation says.

Three instants are never merged: the *period* an observation describes, the *vintage*
(the date the source says that value became current, ``realtime_start``) and the
*collection* (when this system read it). A value is visible to a consumer only after its
vintage date has fully passed in UTC: the sources give dates, not times, and a release at
08:30 New York is usable here from 00:00 UTC of the next day. That is conservative by
design and declared, not measured.
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
OPEN_END = date(9999, 12, 31)

type Frequency = Literal["daily", "weekly", "monthly", "quarterly"]
type Role = Literal["primary", "proxy"]
type Status = Literal["qualified", "qualified_proxy", "unavailable", "unqualified"]
type Knowledge = Literal["point_in_time", "retrospective"]


class DatasetSpec(BaseModel):
    """A dataset as declared before any data is read: source, role, unit and licence."""

    model_config = _Frozen

    dataset_id: Annotated[str, Field(min_length=1)]
    series_id: Annotated[str, Field(min_length=1)]
    source: Literal["fred"] = "fred"
    topic: Annotated[str, Field(min_length=1)]
    role: Role
    proxy_for: str | None = None
    unit: Annotated[str, Field(min_length=1)]
    frequency: Frequency
    release_id: int | None = None
    revises: bool = True
    license_note: Annotated[str, Field(min_length=1)]
    expected_title_part: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def validate_spec(self) -> Self:
        if (self.role == "proxy") != (self.proxy_for is not None):
            raise ValueError("a proxy names what it stands for, and only a proxy does")
        return self


ASSUMED_AVAILABILITY = "availability_assumed_period_plus_1d_not_a_vintage"


class Observation(BaseModel):
    """One value of one period as one vintage of the source reported it."""

    model_config = _Frozen

    series_id: str
    period: date
    value: ExactDecimal | None
    realtime_start: date
    realtime_end: date

    @model_validator(mode="after")
    def validate_observation(self) -> Self:
        if self.realtime_end < self.realtime_start:
            raise ValueError("a vintage cannot end before it starts")
        if self.value is not None and not self.value.is_finite():
            raise ValueError("values are finite or explicitly missing")
        return self

    @property
    def known_at(self) -> datetime:
        """First instant a consumer may use it: the start of the day after its vintage."""

        return datetime.combine(self.realtime_start + timedelta(days=1), datetime.min.time(), UTC)


class Qualification(BaseModel):
    """The verdict on one dataset, with every check that led to it."""

    model_config = _Frozen

    dataset_id: str
    status: Status
    checked_at: UTCTimestamp
    reasons: tuple[str, ...]
    observations: int = 0
    vintages: int = 0
    first_period: date | None = None
    last_period: date | None = None
    title: str | None = None
    units: str | None = None
    frequency: str | None = None


class FredKey:
    """The API key, kept out of every repr, log line and exception message."""

    __slots__ = ("_secret",)

    def __init__(self, value: str) -> None:
        secret = SecretStr(value.strip())
        if not secret.get_secret_value():
            raise ValueError("an empty FRED key is no key")
        self._secret = secret

    def reveal(self) -> str:
        return self._secret.get_secret_value()

    def __repr__(self) -> str:
        return "FredKey(***)"

    __str__ = __repr__


def decimal_or_none(raw: str) -> Decimal | None:
    """FRED writes a missing value as ``.``; anything else must be an exact decimal."""

    text = raw.strip()
    if text == ".":
        return None
    return Decimal(text)
