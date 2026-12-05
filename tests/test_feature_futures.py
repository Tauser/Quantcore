"""Synthetic checks of the USD-M audit adapter's causal input contract."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from quantcore.domain.futures import FuturesCandle, FuturesObservation, PerpetualInstrument
from quantcore.domain.ohlcv import KlineStatistics
from quantcore.market_data.feature_futures import read_futures_close_series
from quantcore.market_data.futures_sqlite import FuturesUTCVisibilityError, SQLiteFuturesStore
from quantcore.quantitative.contracts import MetricParameters
from quantcore.quantitative.feature_engine import FeatureEngine

pytestmark = pytest.mark.synthetic
_T = datetime(2026, 1, 1, tzinfo=UTC)
_STEP = timedelta(minutes=1)
_BTC = PerpetualInstrument(
    symbol="BTCUSDT", base_asset="BTC", quote_asset="USDT", margin_asset="USDT"
)
_ETH = PerpetualInstrument(
    symbol="ETHUSDT", base_asset="ETH", quote_asset="USDT", margin_asset="USDT"
)


def _row(
    *,
    instrument: PerpetualInstrument = _BTC,
    open_at: datetime = _T,
    high: Decimal = Decimal("12"),
    close: Decimal = Decimal("11"),
    statistics: KlineStatistics | None = None,
    resource: str = "/fapi/v1/klines",
) -> FuturesObservation:
    end = open_at + _STEP
    return FuturesObservation(
        instrument=instrument,
        transport="rest",
        resource=resource,
        event_at=end,
        published_at=None,
        collected_at=end + timedelta(seconds=1),
        processed_at=end + timedelta(seconds=2),
        available_at=end + timedelta(seconds=3),
        temporal_status="qualified",
        data=FuturesCandle(
            schema_version=1 if statistics is None else 2,
            interval="1m",
            open_at=open_at,
            end_at=end,
            open=Decimal("10"),
            high=high,
            low=Decimal("9"),
            close=close,
            base_volume=Decimal("2"),
            quote_volume=Decimal("20"),
            final=True,
            statistics=statistics,
        ),
    )


def _commit(store: SQLiteFuturesStore, row: FuturesObservation, seconds: int) -> datetime:
    stamp = _T + _STEP + timedelta(seconds=seconds)
    assert store.write_futures((row,), release=lambda: stamp) == 1
    return stamp


def test_candle_adapter_requires_research_purpose(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    stamp = _commit(store, _row(), 5)
    with pytest.raises(FuturesUTCVisibilityError):
        read_futures_close_series(store, instrument=_BTC, interval="1m", as_of=stamp)
    with pytest.raises(FuturesUTCVisibilityError):
        read_futures_close_series(
            store, instrument=_BTC, interval="1m", as_of=stamp, purpose="confirmatory"
        )
    result = read_futures_close_series(
        store, instrument=_BTC, interval="1m", as_of=stamp, purpose="research"
    )
    assert result.eligibility == "research_only"
    assert len(result.samples) == 1


@pytest.mark.parametrize("same_close", [True, False])
def test_late_revision_conflicts_on_full_candle(tmp_path: Path, same_close: bool) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    initial = _row()
    revision = _row(high=Decimal("13"), close=Decimal("11" if same_close else "12"))
    first_commit = _commit(store, initial, 5)
    revision_commit = _commit(store, revision, 10)

    before = read_futures_close_series(
        store,
        instrument=_BTC,
        interval="1m",
        purpose="research",
        as_of=revision_commit - timedelta(microseconds=1),
    )
    assert before.samples[0].value == Decimal("11")
    assert before.samples[0].available_at == first_commit
    assert len(before.variants) == 1
    assert before.samples[0].reference == before.variants[0].reference

    after = read_futures_close_series(
        store, instrument=_BTC, interval="1m", purpose="research", as_of=revision_commit
    )
    assert after.series == before.series
    assert after.samples[0].quality == "conflict"
    assert after.samples[0].value is None and after.samples[0].available_at == revision_commit
    assert {item.observation.data for item in after.variants} == {initial.data, revision.data}
    assert len({item.reference for item in after.variants}) == 2
    assert after == read_futures_close_series(
        store, instrument=_BTC, interval="1m", purpose="research", as_of=revision_commit
    )

    engine = FeatureEngine()
    for point, expected_quality in ((before, "valid"), (after, "conflict")):
        snapshot = engine.snapshot(
            series=point.series,
            samples=point.samples,
            as_of=point.as_of,
            window_end=_T + _STEP,
            parameters=MetricParameters(step=_STEP, window_size=1, min_samples=1),
            metrics=("mean",),
            complete_revision_set=True,
        )
        assert snapshot.features[0].quality == expected_quality


def test_eligible_only_after_commit_and_isolates_instruments(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    btc = _row()
    eth = _row(instrument=_ETH, close=Decimal("10"))
    btc_commit = _commit(store, btc, 5)
    eth_commit = _commit(store, eth, 6)
    assert btc.available_at is not None
    pending = read_futures_close_series(
        store, instrument=_BTC, interval="1m", purpose="research", as_of=btc.available_at
    )
    assert pending.samples == pending.variants == ()
    before_eth = read_futures_close_series(
        store, instrument=_ETH, interval="1m", purpose="research", as_of=btc_commit
    )
    assert before_eth.samples == ()
    same_cut = eth_commit.astimezone(timezone(timedelta(hours=-3)))
    visible_eth = read_futures_close_series(
        store, instrument=_ETH, interval="1m", purpose="research", as_of=same_cut
    )
    assert visible_eth.series.instrument == "ETHUSDT"
    assert visible_eth.as_of.isoformat() == eth_commit.isoformat()
    assert visible_eth.samples[0].value == Decimal("10")
    assert visible_eth.samples[0].available_at == eth_commit
    assert visible_eth.variants[0].observation.instrument == _ETH
    with pytest.raises(ValueError, match="mismatched instrument"):
        read_futures_close_series(
            store,
            instrument=_BTC.model_copy(update={"quote_asset": "USDC"}),
            interval="1m",
            purpose="research",
            as_of=eth_commit,
        )


def test_shifted_final_candle_is_rejected_only_after_its_commit(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    _commit(store, _row(), 5)
    shifted = _row(open_at=_T + timedelta(seconds=30))
    shifted_commit = _commit(store, shifted, 35)
    earlier = read_futures_close_series(
        store,
        instrument=_BTC,
        interval="1m",
        purpose="research",
        as_of=shifted_commit - timedelta(microseconds=1),
    )
    assert len(earlier.samples) == 1
    assert earlier.samples[0].value == Decimal("11")
    with pytest.raises(ValueError, match="outside its UTC cadence"):
        read_futures_close_series(
            store, instrument=_BTC, interval="1m", purpose="research", as_of=shifted_commit
        )


def test_statistics_enrichment_remains_valid_until_statistics_diverge(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    stats = KlineStatistics(
        quote_volume=Decimal("20"),
        trade_count=3,
        taker_buy_base_volume=Decimal("1"),
        taker_buy_quote_volume=Decimal("10"),
    )
    first_commit = _commit(store, _row(), 5)
    second_commit = _commit(store, _row(statistics=stats), 6)
    third_commit = _commit(store, _row(statistics=stats.model_copy(update={"trade_count": 4})), 7)
    enriched = read_futures_close_series(
        store, instrument=_BTC, interval="1m", purpose="research", as_of=second_commit
    )
    assert len(enriched.variants) == 2
    assert (
        enriched.samples[0].quality == "valid" and enriched.samples[0].available_at == first_commit
    )
    conflicting = read_futures_close_series(
        store, instrument=_BTC, interval="1m", purpose="research", as_of=third_commit
    )
    assert len(conflicting.variants) == 3
    assert conflicting.samples[0].quality == "conflict"
