"""Conditional UTC cuts for a single capture under an uninterrupted writer barrier."""

from datetime import datetime, timedelta
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.market_data.futures_witness import _digest

type _Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
type _Role = Literal["after_read", "before_unlock"]
_STAMP = TypeAdapter[datetime](UTCTimestamp)


def utc_marker_imprint(
    *,
    role: _Role,
    capture_id: str,
    content_sha256: str,
    previous_response_sha256: str | None = None,
) -> str:
    """Hash the versioned request for this role, capture, content and predecessor."""
    return _digest(
        {
            "protocol": "quantcore.utc_barrier.v1",
            "role": role,
            "capture_id": capture_id,
            "content_sha256": content_sha256,
            "previous_response_sha256": previous_response_sha256,
        }
    )


class DeclaredUTCMarker(BaseModel):
    """Supplied timestamp metadata, in integral microseconds of absolute UTC error."""

    model_config = ConfigDict(
        strict=True, frozen=True, extra="forbid", revalidate_instances="always"
    )
    capture_id: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
    role: _Role
    content_sha256: _Sha256
    previous_response_sha256: _Sha256 | None = None
    imprint_sha256: _Sha256
    response_sha256: _Sha256
    generated_at: UTCTimestamp
    accuracy_us: Annotated[int, Field(ge=0)]

    @property
    def bounds(self) -> tuple[datetime, datetime]:
        try:
            radius = timedelta(microseconds=self.accuracy_us)
            return self.generated_at - radius, self.generated_at + radius
        except OverflowError as exc:
            raise ValueError("UTC marker bounds exceed the supported timestamp range") from exc

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if (self.role == "before_unlock") != (self.previous_response_sha256 is not None):
            raise ValueError("only the before_unlock marker must identify a preceding response")
        if self.imprint_sha256 != utc_marker_imprint(
            role=self.role,
            capture_id=self.capture_id,
            content_sha256=self.content_sha256,
            previous_response_sha256=self.previous_response_sha256,
        ):
            raise ValueError("timestamp imprint differs from the declared marker request")
        _ = self.bounds
        return self


class ConditionalUTCWindow(BaseModel):
    """Cut conditional on trusted marker bounds and causal placement in one capture.

    The capture identifier must be fresh. The first request must follow the
    completed read, and the second response must arrive before the same
    uninterrupted writer barrier is released. The caller supplies these facts
    and any independent authentication of the two responses.
    """

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    version: Literal[1] = 1
    eligibility: Literal["research_only"] = "research_only"
    content_sha256: _Sha256
    after_read: DeclaredUTCMarker
    before_unlock: DeclaredUTCMarker

    @model_validator(mode="after")
    def consistent(self) -> Self:
        a, b = self.after_read, self.before_unlock
        if (a.role, b.role) != ("after_read", "before_unlock"):
            raise ValueError("window requires ordered after_read and before_unlock roles")
        if a.capture_id != b.capture_id:
            raise ValueError("markers refer to different captures")
        if a.content_sha256 != self.content_sha256 or b.content_sha256 != self.content_sha256:
            raise ValueError("markers must identify the requested content")
        if (
            a.response_sha256 == b.response_sha256
            or b.previous_response_sha256 != a.response_sha256
        ):
            raise ValueError("window requires two distinct, chained timestamp responses")
        if self.start >= self.end:
            raise ValueError("marker bounds yield an empty conditional UTC window")
        return self

    @property
    def start(self) -> datetime:
        """Inclusive latest possible generation time of the first response."""
        return self.after_read.bounds[1]

    @property
    def end(self) -> datetime:
        """Exclusive earliest possible generation time of the second response."""
        return self.before_unlock.bounds[0]

    def contains(self, cutoff: datetime) -> bool:
        return self.start <= _STAMP.validate_python(cutoff) < self.end
