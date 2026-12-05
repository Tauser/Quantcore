"""Synthetic SQLite scenarios for the open interest and funding readers."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from quantcore.domain.futures import (
    FundingRate,
    FuturesObservation,
    MetricPeriod,
    OpenInterest,
    PerpetualInstrument,
)
from quantcore.market_data.binance_futures import FUNDING, OPEN_INTEREST, OPEN_INTEREST_HISTORY
from quantcore.market_data.feature_derivatives import (
    FundingState,
    read_funding_series,
    read_open_interest_series,
)
from quantcore.market_data.futures_sqlite import FuturesUTCVisibilityError, SQLiteFuturesStore
from quantcore.quantitative.derivatives_funding import funding_metrics
from quantcore.quantitative.derivatives_oi import open_interest_metrics

pytestmark = pytest.mark.synthetic
_START = datetime(2026, 1, 1, tzinfo=UTC)
_INSTRUMENT = PerpetualInstrument(
    symbol="BTCUSDT", base_asset="BTC", quote_asset="USDT", margin_asset="USDT"
)


def _at(seconds: int) -> datetime:
    return _START + timedelta(seconds=seconds)


def _row(
    data: FundingRate | OpenInterest,
    at: int,
    *,
    instrument: PerpetualInstrument = _INSTRUMENT,
    resource: str | None = None,
) -> FuturesObservation:
    event = _at(at)
    announced = isinstance(data, FundingRate) and data.state == "announced"
    if resource is None:
        if isinstance(data, OpenInterest):
            resource = OPEN_INTEREST if data.period is None else OPEN_INTEREST_HISTORY
        else:
            resource = f"{instrument.symbol.lower()}@markPrice@1s" if announced else FUNDING
    return FuturesObservation(
        instrument=instrument,
        transport="websocket" if announced else "rest",
        resource=resource,
        event_at=event,
        published_at=event if announced else None,
        collected_at=event,
        processed_at=event,
        temporal_status="qualified",
        available_at=event,
        data=data,
    )


def test_derivative_adapters_require_research_purpose(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    row = _row(OpenInterest(base_quantity="2"), 1)
    funding = _row(FundingRate(state="applied", effective_at=_at(1), rate="0.01"), 1)
    assert store.write_futures((row, funding), release=lambda: _at(2)) == 2
    with pytest.raises(FuturesUTCVisibilityError):
        read_open_interest_series(store, instrument=_INSTRUMENT, as_of=_at(2))
    with pytest.raises(FuturesUTCVisibilityError):
        read_funding_series(
            store, instrument=_INSTRUMENT, as_of=_at(2), state="applied", purpose="confirmatory"
        )
    oi = read_open_interest_series(store, instrument=_INSTRUMENT, as_of=_at(2), purpose="research")
    rate = read_funding_series(
        store, instrument=_INSTRUMENT, as_of=_at(2), state="applied", purpose="research"
    )
    assert oi.eligibility == rate.eligibility == "research_only"
    assert tuple(variant.data for variant in oi.observations) == (row.data,)
    assert tuple(variant.data for variant in rate.observations) == (funding.data,)


def test_open_interest_uses_durable_commit_and_separates_snapshot_and_period(
    tmp_path: Path,
) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    first = _row(OpenInterest(period="5m", base_quantity="2", quote_notional="10"), 1)
    snapshot = _row(OpenInterest(base_quantity="999"), 2)
    other_period = _row(OpenInterest(period="15m", base_quantity="888"), 3)
    other_symbol = _row(
        OpenInterest(period="5m", base_quantity="777"),
        1,
        instrument=_INSTRUMENT.model_copy(update={"symbol": "ETHUSDT", "base_asset": "ETH"}),
    )
    assert (
        store.write_futures((first, snapshot, other_period, other_symbol), release=lambda: _at(4))
        == 4
    )
    second = _row(OpenInterest(period="5m", base_quantity="4", quote_notional="20"), 121)
    assert store.write_futures((second,), release=lambda: _at(200)) == 1

    assert (
        read_open_interest_series(
            store, instrument=_INSTRUMENT, period="5m", purpose="research", as_of=_at(3)
        ).variants
        == ()
    )
    assert (
        len(
            read_open_interest_series(
                store, instrument=_INSTRUMENT, period="5m", purpose="research", as_of=_at(199)
            ).observations
        )
        == 1
    )
    loaded = read_open_interest_series(
        store, instrument=_INSTRUMENT, period="5m", purpose="research", as_of=_at(200)
    )
    result = open_interest_metrics(loaded.observations, as_of=loaded.as_of, percentile=Decimal(50))
    assert loaded.series == "open_interest:5m"
    assert [item.event_at for item in loaded.variants] == [_at(1), _at(121)]
    assert result.observations == 2 and result.available_at == _at(200)
    assert result.mean_base == 3 and result.published_quote_notional == 20
    single = read_open_interest_series(
        store, instrument=_INSTRUMENT, purpose="research", as_of=_at(4)
    )
    assert single.series == "open_interest:snapshot"
    assert tuple(item.data for item in single.observations) == (snapshot.data,)


def test_funding_keeps_announcements_by_event_and_settlement_types_separate(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    regular = _row(
        FundingRate(state="applied", rate_type="Regular", effective_at=_at(1), rate="0.01"), 1
    )
    special = _row(
        FundingRate(state="applied", rate_type="Special", effective_at=_at(1), rate="0.02"), 1
    )
    unspecified = _row(FundingRate(state="applied", effective_at=_at(2), rate="0.03"), 2)
    announced = _row(FundingRate(state="announced", effective_at=_at(100), rate="0.04"), 3)
    update = _row(FundingRate(state="announced", effective_at=_at(100), rate="0.05"), 4)
    assert (
        store.write_futures((regular, special, unspecified, announced), release=lambda: _at(5)) == 4
    )
    assert store.write_futures((update,), release=lambda: _at(6)) == 1

    announcements = read_funding_series(
        store, instrument=_INSTRUMENT, state="announced", purpose="research", as_of=_at(6)
    )
    stats = funding_metrics(
        announcements.observations, as_of=announcements.as_of, percentile=Decimal(50)
    )
    assert announcements.series == "funding:announced:unspecified"
    assert stats.effective_at == _at(100) and stats.available_at == _at(6)
    assert stats.cumulative_applied is None and stats.count == 2
    assert stats.rate == Decimal("0.05")
    for kind, row in (("Regular", regular), ("Special", special), (None, unspecified)):
        result = read_funding_series(
            store,
            instrument=_INSTRUMENT,
            state="applied",
            rate_type=kind,
            purpose="research",
            as_of=_at(6),
        )
        assert result.series == f"funding:applied:{kind or 'unspecified'}"
        assert tuple(item.data for item in result.observations) == (row.data,)


def test_conflicting_variants_are_auditable_and_block_calculation(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    first = _row(OpenInterest(base_quantity="4.0"), 1)
    duplicate = _row(OpenInterest(base_quantity="4.00"), 1)
    other = _row(OpenInterest(base_quantity="9"), 1)
    assert store.write_futures((first, duplicate), release=lambda: _at(2)) == 1
    assert store.write_futures((other,), release=lambda: _at(3)) == 1
    before = read_open_interest_series(
        store, instrument=_INSTRUMENT, purpose="research", as_of=_at(2)
    )
    assert len(before.variants) == 1 and before.conflict_events == ()
    assert (
        open_interest_metrics(
            before.observations, as_of=before.as_of, percentile=Decimal(50)
        ).observations
        == 1
    )
    at_conflict = read_open_interest_series(
        store, instrument=_INSTRUMENT, purpose="research", as_of=_at(3)
    )
    assert len(at_conflict.variants) == 2 and at_conflict.conflict_events == (_at(1),)
    with pytest.raises(ValueError, match="conflicting derivatives"):
        _ = at_conflict.observations


def test_same_symbol_with_different_instrument_metadata_fails_closed(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    wrong_margin = _INSTRUMENT.model_copy(update={"margin_asset": "USDC"})
    row = _row(OpenInterest(base_quantity="4"), 1, instrument=wrong_margin)
    store.write_futures((row,), release=lambda: _at(2))
    with pytest.raises(ValueError, match="mismatched instrument"):
        read_open_interest_series(store, instrument=_INSTRUMENT, purpose="research", as_of=_at(2))


@pytest.mark.parametrize("period", (None, "5m"))
def test_oi_rejects_other_oi_resource_with_same_market_and_type(
    tmp_path: Path, period: MetricPeriod | None
) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    first = _row(OpenInterest(period=period, base_quantity="4"), 1)
    other_resource = OPEN_INTEREST_HISTORY if period is None else OPEN_INTEREST
    impostor = _row(OpenInterest(period=period, base_quantity="7"), 1, resource=other_resource)
    assert store.write_futures((first,), release=lambda: _at(2)) == 1
    assert store.write_futures((impostor,), release=lambda: _at(3)) == 1
    before = read_open_interest_series(
        store, instrument=_INSTRUMENT, purpose="research", as_of=_at(2), period=period
    )
    assert before.observations[0].data == first.data
    with pytest.raises(ValueError, match="mismatched source resource"):
        read_open_interest_series(
            store, instrument=_INSTRUMENT, purpose="research", as_of=_at(3), period=period
        )


@pytest.mark.parametrize(
    ("state", "resource"),
    (
        ("applied", OPEN_INTEREST),
        ("announced", "ethusdt@markPrice@1s"),
        ("announced", "btcusdt@markPrice"),
    ),
)
def test_funding_rejects_wrong_route_or_stream_alias_at_its_release(
    tmp_path: Path, state: FundingState, resource: str
) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    settle_at = _at(1 if state == "applied" else 100)
    real = _row(FundingRate(state=state, effective_at=settle_at, rate="0.01"), 1)
    wrong = _row(
        FundingRate(state=state, effective_at=settle_at, rate="0.02"), 1, resource=resource
    )
    assert store.write_futures((real,), release=lambda: _at(2)) == 1
    assert store.write_futures((wrong,), release=lambda: _at(3)) == 1
    before = read_funding_series(
        store, instrument=_INSTRUMENT, state=state, purpose="research", as_of=_at(2)
    )
    assert before.observations[0].data == real.data
    with pytest.raises(ValueError, match="mismatched source resource"):
        read_funding_series(
            store, instrument=_INSTRUMENT, state=state, purpose="research", as_of=_at(3)
        )


@pytest.mark.parametrize(
    "updates",
    [
        {"schema_version": 2},
        {"temporal_status": "clock_unqualified"},
        {"available_at": None},
        {"committed_at": None},
        {"committed_at": _at(4)},
        {"committed_at": _at(0)},
        {"collected_at": _at(0)},
        {"event_at": None},
        {"data": OpenInterest(period="5m", base_quantity="4")},
    ],
)
def test_an_ineligible_or_wrong_population_audit_row_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, updates: dict[str, Any]
) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    row = _row(OpenInterest(base_quantity="4"), 1).model_copy(
        update={"committed_at": _at(2), **updates}
    )
    monkeypatch.setattr(store, "audit_series_as_of", lambda *_: (row,))
    with pytest.raises(ValueError, match="ineligible or mismatched"):
        read_open_interest_series(store, instrument=_INSTRUMENT, purpose="research", as_of=_at(3))
