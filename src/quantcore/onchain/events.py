"""Events for the future studies EH-01 (blocks) and EH-02 (halvings); no causal claim (F8.2).

Each event's ``instant`` is the first local observation, the earliest moment a consumer
could have known it, never the header time. Halvings are four in history: the sample is
declared small and any study of them is descriptive only. Nothing here infers a price move
from a block.
"""

from collections.abc import Sequence
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.onchain.contracts import ObservedBlock
from quantcore.onchain.metrics import HALVING_INTERVAL

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
KNOWN_HALVING_HEIGHTS = (210_000, 420_000, 630_000, 840_000)


class ChainEvent(BaseModel):
    model_config = _Frozen

    event_id: str
    kind: str
    height: int
    block_hash: str
    header_time: UTCTimestamp
    instant: UTCTimestamp
    knowledge: str
    sample_note: str | None = None


def block_events(
    blocks: Sequence[ObservedBlock], *, live_since: datetime | None = None
) -> list[ChainEvent]:
    """Blocks as events at their first observation; a block seen before ``live_since``
    was backfilled and is ``retrospective``, one seen after it was watched live."""

    return [
        ChainEvent(
            event_id=f"block:{b.header.height}:{b.header.block_hash}",
            kind="block",
            height=b.header.height,
            block_hash=b.header.block_hash,
            header_time=b.header.header_time,
            instant=b.observed_at,
            knowledge="point_in_time"
            if live_since is not None and b.observed_at >= live_since
            else "retrospective",
        )
        for b in blocks
    ]


def halving_events(
    blocks: Sequence[ObservedBlock], *, live_since: datetime | None = None
) -> list[ChainEvent]:
    """The blocks at halving heights among ``blocks``, flagged as a very small sample."""

    wanted = {h for h in range(0, 64 * HALVING_INTERVAL, HALVING_INTERVAL) if h > 0}
    found = [b for b in blocks if b.header.height in wanted]
    note = f"{len(found)} halvings observed: descriptive only, no statistical inference"
    return [
        e.model_copy(update={"kind": "halving", "sample_note": note})
        for e in block_events(found, live_since=live_since)
    ]
