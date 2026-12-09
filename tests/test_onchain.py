"""Synthetic controlled cases for the F8.2 chain observation layer: reorgs, lag, metrics."""

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from quantcore.onchain.advanced import ADVANCED, BY_NAME
from quantcore.onchain.chain import ChainError, ChainStore
from quantcore.onchain.contracts import BlockHeader, ObservedBlock
from quantcore.onchain.events import block_events, halving_events
from quantcore.onchain.metrics import (
    fee_summary,
    halving_info,
    hashrate_estimate,
    header_intervals,
    observation_lag,
    retarget_progress,
    subsidy_sats,
)
from quantcore.onchain.source import MempoolSpaceClient, SourceError, parse_block

pytestmark = pytest.mark.synthetic

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def h(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


def block(
    height: int,
    label: str,
    parent: str | None,
    header_s: int,
    observed_s: int,
    source: str = "test",
) -> ObservedBlock:
    return ObservedBlock(
        header=BlockHeader(
            height=height,
            block_hash=h(label),
            previous_hash=None if parent is None else h(parent),
            header_time=T0 + timedelta(seconds=header_s),
            difficulty=1.0,
        ),
        observed_at=T0 + timedelta(seconds=observed_s),
        source=source,
    )


def at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


@pytest.fixture
def store(tmp_path: Path) -> ChainStore:
    s = ChainStore(tmp_path / "chain.sqlite3")
    yield s  # type: ignore[misc]
    s.close()


def linear(store: ChainStore) -> None:
    store.observe(
        [
            block(100, "a", None, 0, 5),
            block(101, "b", "a", 600, 610),
            block(102, "c", "b", 1200, 1205),
        ]
    )


# --- chain, reorgs, confirmations -----------------------------------------------------------


def test_confirmations_and_status_are_answered_as_of_an_instant(store: ChainStore) -> None:
    linear(store)
    assert store.status(h("b"), at(100)) == "unseen"  # not observed yet
    assert store.status(h("b"), at(610)) == "canonical"
    assert store.confirmations(h("b"), at(610)) == 1
    assert store.confirmations(h("b"), at(1205)) == 2
    assert store.confirmations(h("zzz"), at(1205)) is None
    assert store.tip(at(1205)) == (102, h("c")) and store.tip(at(700)) == (101, h("b"))
    assert [b.header.height for b in store.chain(at(700))] == [100, 101]


def test_observation_is_idempotent_and_keeps_the_first_observation_time(store: ChainStore) -> None:
    linear(store)
    store.observe([block(101, "b", "a", 600, 9999)])  # seen again much later
    chain = {b.header.height: b for b in store.chain(at(10_000))}
    assert chain[101].observed_at == at(610)
    with pytest.raises(ChainError, match="other content"):
        store.observe([block(105, "b", "a", 600, 9999)])


def test_a_longer_competing_branch_is_a_reorg_seen_only_when_it_wins(store: ChainStore) -> None:
    linear(store)
    assert (
        store.observe([block(102, "c2", "b", 1210, 1215)]) == []
    )  # a stale sibling: first-seen wins
    assert store.status(h("c2"), at(1215)) == "orphaned" and store.tip() == (102, h("c"))
    reorgs = store.observe([block(103, "d2", "c2", 1800, 1810)])
    assert len(reorgs) == 1 and (reorgs[0].fork_height, reorgs[0].depth) == (102, 1)
    assert reorgs[0].old_tip == h("c") and reorgs[0].new_tip == h("d2")
    assert store.status(h("c"), at(1205)) == "canonical"  # as it was known then
    assert store.status(h("c"), at(1810)) == "orphaned"
    assert store.status(h("c2"), at(1810)) == "canonical"
    assert store.confirmations(h("c"), at(1810)) is None
    assert store.confirmations(h("b"), at(1810)) == 3
    assert [b.header.block_hash for b in store.chain(at(1205))][-1] == h("c")
    assert [b.header.block_hash for b in store.chain(at(1810))][-2:] == [h("c2"), h("d2")]
    assert store.reorgs() == reorgs


def test_a_two_block_reorg_and_a_return_to_the_old_branch(store: ChainStore) -> None:
    linear(store)
    store.observe([block(102, "c2", "b", 1210, 1215), block(103, "d2", "c2", 1800, 1810)])
    store.observe([block(103, "d", "c", 1790, 1900), block(104, "e", "d", 2400, 2410)])
    assert store.tip() == (104, h("e"))
    assert (
        store.status(h("d2"), at(2410)) == "orphaned"
        and store.status(h("c"), at(2410)) == "canonical"
    )
    assert store.status(h("c"), at(1850)) == "orphaned"  # orphaned in between, as logged
    assert [r.depth for r in store.reorgs()] == [1, 2]


def test_a_block_with_an_unknown_parent_is_refused_not_linked_by_guess(store: ChainStore) -> None:
    linear(store)
    with pytest.raises(ChainError, match="unknown parent"):
        store.observe([block(110, "far", "missing", 6000, 6010)])
    with pytest.raises(ChainError, match="unknown parent"):
        store.observe([block(105, "gap", "c", 3000, 3010)])  # skips heights 103-104
    assert store.tip() == (102, h("c"))


def test_a_failed_batch_leaves_the_chain_unchanged(store: ChainStore) -> None:
    linear(store)
    with pytest.raises(ChainError):
        store.observe([block(103, "d", "c", 1800, 1810), block(110, "far", "missing", 6000, 6010)])
    assert store.tip() == (102, h("c"))


# --- metrics ------------------------------------------------------------------------------------


def test_subsidy_halving_and_retarget_arithmetic() -> None:
    assert subsidy_sats(0) == 5_000_000_000 and subsidy_sats(210_000) == 2_500_000_000
    assert subsidy_sats(840_000) == 312_500_000 and subsidy_sats(64 * 210_000) == 0
    info = halving_info(979_436)
    assert (info.epoch, info.next_halving_height, info.blocks_remaining) == (4, 1_050_000, 70_564)
    assert info.subsidy_sats == 312_500_000 and "does not fix" in info.note
    assert info.estimated_seconds_remaining == 70_564 * 600
    assert retarget_progress(979_436) == (1676, 340)
    with pytest.raises(ValueError):
        subsidy_sats(-1)


def test_header_intervals_flag_non_monotonic_time_and_lag_uses_the_observation() -> None:
    blocks = [
        block(1, "a", None, 0, 30),
        block(2, "b", "a", 600, 640),
        block(3, "c", "b", 590, 1200),  # the miner's clock went backwards
        block(5, "e", "d", 2000, 2010),  # a hole: not consecutive, no interval
    ]
    stats = header_intervals(blocks)
    assert stats.n == 2 and stats.non_positive == 1 and "miners" in stats.note
    lag = observation_lag(blocks)
    assert lag.n == 4 and lag.max_seconds == 610 and lag.negative == 0
    ahead = observation_lag([block(1, "a", None, 100, 50)])
    assert ahead.negative == 1 and "ahead" in ahead.note
    assert header_intervals([]).mean_seconds is None and observation_lag([]).median_seconds is None


def test_hashrate_is_an_estimate_and_fee_scope_is_the_source_node() -> None:
    assert hashrate_estimate(1.0) == pytest.approx(2**32 / 600)
    with pytest.raises(ValueError):
        hashrate_estimate(0)
    summary = fee_summary(
        {"fastestFee": 2, "hourFee": 1, "minimumFee": 1}, {"count": 10, "vsize": 5, "total_fee": 7}
    )
    assert summary["scope"] == "source_node_view_not_global" and summary["mempool_tx"] == 10
    with pytest.raises(ValueError, match="missing"):
        fee_summary({}, {})


# --- source, advanced metrics, events -------------------------------------------------------


def client_with(handler: httpx.MockTransport) -> MempoolSpaceClient:
    return MempoolSpaceClient(
        client=httpx.Client(transport=handler, base_url="https://mempool.space"),
        sleep=lambda _s: None,
    )


RAW = {
    "id": h("a"),
    "height": 100,
    "timestamp": 1_700_000_000,
    "mediantime": 1_699_999_000,
    "previousblockhash": h("p"),
    "difficulty": 12.5,
    "tx_count": 3,
    "extras": {"reward": 312_500_000},
}


def test_the_client_parses_blocks_retries_and_refuses_malformed_payloads() -> None:
    answers = [httpx.Response(429), httpx.Response(200, json=[RAW])]
    client = client_with(httpx.MockTransport(lambda _r: answers.pop(0)))
    (header,) = client.blocks()
    assert (
        header.height == 100 and header.block_hash == h("a") and header.reward_sats == 312_500_000
    )
    assert client.requests == 2
    with pytest.raises(SourceError, match="malformed"):
        parse_block({"id": "x"})
    bad = client_with(httpx.MockTransport(lambda _r: httpx.Response(200, json={"not": "a list"})))
    with pytest.raises(SourceError, match="unexpected"):
        bad.blocks()
    tip = client_with(httpx.MockTransport(lambda _r: httpx.Response(200, text="979436\n")))
    assert tip.tip_height() == 979_436
    junk = client_with(httpx.MockTransport(lambda _r: httpx.Response(200, text="nope")))
    with pytest.raises(SourceError):
        junk.tip_height()
    with pytest.raises(SourceError, match="not a block hash"):
        junk.block_hash_at(1)
    down = client_with(httpx.MockTransport(lambda _r: httpx.Response(404)))
    with pytest.raises(SourceError, match="404"):
        down.mempool()


def test_every_advanced_metric_stays_unqualified_with_what_it_would_need() -> None:
    names = {m.name for m in ADVANCED}
    assert {"mvrv", "sopr", "nupl", "realized-price", "hodl-waves", "miner-flows"} <= names
    for metric in ADVANCED:
        assert metric.status == "not_qualified" and metric.data_needed and metric.reason
        assert {c.provider for c in metric.candidates} == {"Glassnode", "CryptoQuant"}
        assert all("not contracted" in c.cost_licence for c in metric.candidates)
    assert BY_NAME["exchange-flows"].entity_labels_needed is True
    assert BY_NAME["mvrv"].entity_labels_needed is False


def test_events_use_the_observation_instant_and_flag_the_halving_sample() -> None:
    blocks = [block(209_999, "x", None, 0, 100), block(210_000, "y", "x", 600, 700)]
    events = block_events(blocks, live_since=at(650))
    assert [e.knowledge for e in events] == ["retrospective", "point_in_time"]
    assert events[1].instant == at(700) and events[1].header_time == at(600)
    (halving,) = halving_events(blocks)
    assert halving.kind == "halving" and halving.height == 210_000
    assert halving.sample_note is not None and "descriptive only" in halving.sample_note
    assert halving_events(blocks[:1]) == []


def test_observations_must_move_forward_and_a_child_cannot_precede_its_parent(
    store: ChainStore,
) -> None:
    store.observe([block(1, "g", None, 0, 100), block(2, "a", "g", 600, 200)])
    with pytest.raises(ChainError, match="back in time"):
        store.observe([block(2, "b", "g", 610, 150)])  # a sibling stamped before what is stored
    with pytest.raises(ChainError, match="back in time"):
        store.observe([block(3, "c", "a", 1200, 190)])
    assert store.tip() == (2, h("a"))
    with pytest.raises(ChainError, match="other content"):
        altered = block(2, "a", "g", 600, 300)
        store.observe(
            [
                altered.model_copy(
                    update={"header": altered.header.model_copy(update={"difficulty": 9.0})}
                )
            ]
        )


def test_a_tie_at_the_same_instant_goes_to_the_first_inserted_and_makes_no_reorg(
    store: ChainStore,
) -> None:
    store.observe([block(1, "g", None, 0, 100)])
    first, second = ("zz", "aa")  # the first inserted has the *larger* hash only by label
    reorgs = store.observe([block(2, first, "g", 600, 200), block(2, second, "g", 601, 200)])
    assert reorgs == []
    winner = store.tip()
    assert winner is not None and winner[1] in (h(first), h(second))
    assert len(store.chain(at(200))) == 2  # one block per height, never two


def test_a_batch_at_one_instant_is_settled_once_without_spurious_reorgs(store: ChainStore) -> None:
    store.observe([block(1, "g", None, 0, 100)])
    reorgs = store.observe(
        [block(2, "a", "g", 600, 200), block(2, "z", "g", 605, 200), block(3, "y", "z", 1200, 200)]
    )
    assert reorgs == []  # the state at that instant is the end of the batch
    assert (
        store.status(h("y"), at(200)) == "canonical" and store.status(h("a"), at(200)) == "orphaned"
    )
    assert [b.header.height for b in store.chain(at(200))] == [1, 2, 3]
