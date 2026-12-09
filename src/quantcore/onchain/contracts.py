"""Contracts of the Bitcoin observation layer.

A block has three times that are never merged: the **header time** the miner wrote (not
reliable to the second, and not monotonic), the **median time past** and the **first local
observation**, the instant *this system* first saw the block. Only the observation tells
when a consumer could have known it. Hash and height identify the block; confirmations and
canonical status are always relative to a tip observed at a stated time.
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from quantcore.domain.ohlcv import UTCTimestamp

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
type Status = Literal["canonical", "orphaned"]


class BlockHeader(BaseModel):
    """What a source reports about one block (no price meaning, no flow meaning)."""

    model_config = _Frozen

    height: Annotated[int, Field(ge=0)]
    block_hash: Hash
    previous_hash: Hash | None
    header_time: UTCTimestamp
    median_time: UTCTimestamp | None = None
    difficulty: Annotated[float, Field(gt=0)]
    tx_count: Annotated[int, Field(ge=0)] | None = None
    reward_sats: Annotated[int, Field(ge=0)] | None = None


class ObservedBlock(BaseModel):
    """A block with the source and the instant it was first seen here."""

    model_config = _Frozen

    header: BlockHeader
    observed_at: UTCTimestamp
    source: str


class Reorg(BaseModel):
    """The canonical chain changed: ``depth`` blocks were replaced at ``observed_at``."""

    model_config = _Frozen

    observed_at: UTCTimestamp
    fork_height: int
    depth: int
    old_tip: Hash
    new_tip: Hash


def utc(seconds: int) -> datetime:
    from datetime import UTC

    return datetime.fromtimestamp(seconds, UTC)
