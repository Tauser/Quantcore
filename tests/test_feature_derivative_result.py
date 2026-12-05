"""Synthetic validation of the native F2.4 result envelope."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

import pytest

from quantcore.domain.futures import (
    FundingRate,
    FuturesObservation,
    OpenInterest,
    PerpetualInstrument,
)
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.derivatives_funding import FundingMetrics, funding_metrics
from quantcore.quantitative.derivatives_oi import OpenInterestMetrics, open_interest_metrics
from quantcore.quantitative.feature_derivative_result import (
    DerivativeFeatureResult,
    DerivativeMetrics,
)

pytestmark = pytest.mark.synthetic
_EVENT = datetime(2026, 1, 1, tzinfo=UTC)
_COMMIT = _EVENT + timedelta(seconds=1)
_CUTOFF = _EVENT + timedelta(seconds=2)
_INSTRUMENT = PerpetualInstrument(
    symbol="BTCUSDT", base_asset="BTC", quote_asset="USDT", margin_asset="USDT"
)
_SERIES = SeriesId(
    venue=_INSTRUMENT.venue,
    market=_INSTRUMENT.market,
    instrument=_INSTRUMENT.symbol,
    source="futures_series_v1",
    dataset="open_interest:5m",
    version="observed-v1",
    unit="BTC",
)
_PERCENTILE = Decimal("87.5")


def _observation(data: OpenInterest | FundingRate) -> FuturesObservation:
    published = _EVENT if isinstance(data, FundingRate) and data.state == "announced" else None
    return FuturesObservation(
        instrument=_INSTRUMENT,
        transport="websocket" if published is not None else "rest",
        resource="synthetic",
        event_at=_EVENT,
        published_at=published,
        collected_at=_EVENT,
        processed_at=_EVENT,
        temporal_status="qualified",
        available_at=_EVENT,
        committed_at=_COMMIT,
        data=data,
    )


def _oi() -> OpenInterestMetrics:
    row = _observation(OpenInterest(period="5m", base_quantity="12.345", quote_notional="99.1234"))
    return open_interest_metrics((row,), as_of=_CUTOFF, percentile=_PERCENTILE)


def _funding(state: Literal["announced", "applied"]) -> FundingMetrics:
    data = FundingRate(
        state=state,
        rate="0.00001",
        rate_type="Regular" if state == "applied" else None,
        effective_at=_EVENT if state == "applied" else _CUTOFF + timedelta(hours=2),
    )
    return funding_metrics((_observation(data),), as_of=_CUTOFF, percentile=_PERCENTILE)


def _wrap(native: DerivativeMetrics, series: SeriesId = _SERIES) -> DerivativeFeatureResult:
    return DerivativeFeatureResult.build(
        series=series, instrument=_INSTRUMENT, result=native, percentile=_PERCENTILE
    )


def test_open_interest_preserves_native_result_and_records_absent_metadata() -> None:
    native = _oi()
    envelope = _wrap(native)
    assert envelope.series == _SERIES and envelope.instrument == _INSTRUMENT
    assert envelope.metric_id == "open_interest" and envelope.metric_version == "1"
    assert envelope.as_of == _CUTOFF and envelope.available_at == _COMMIT
    assert envelope.result == native and envelope.references == native.references
    assert envelope.percentile == _PERCENTILE and native.percentile != envelope.percentile
    wire = envelope.model_dump(mode="json")
    assert wire["result"]["published_quote_notional"] == "99.1234"
    assert wire["percentile"] == "87.5"
    for missing in ("window_start", "window_end", "frequency", "coverage"):
        assert wire[missing] is None
    assert DerivativeFeatureResult.model_validate_json(envelope.model_dump_json()) == envelope


def test_funding_preserves_future_effective_time_and_separates_populations() -> None:
    native = _funding("announced")
    announced = _SERIES.model_copy(update={"dataset": "funding:announced:unspecified", "unit": "1"})
    applied = announced.model_copy(update={"dataset": "funding:applied:Regular"})
    envelope = _wrap(native, announced)
    assert native.effective_at > envelope.as_of
    assert envelope.result == native and envelope.window_end is None
    assert DerivativeFeatureResult.model_validate_json(envelope.model_dump_json()) == envelope
    assert _wrap(_funding("applied"), applied).metric_id == "funding"
    with pytest.raises(ValueError, match="population or input unit"):
        _wrap(native, applied)
    with pytest.raises(ValueError, match="cannot include settlement metadata"):
        _wrap(native.model_copy(update={"rate_type": "Special"}), announced)
    with pytest.raises(ValueError, match="available before settlement"):
        _wrap(_funding("applied").model_copy(update={"effective_at": _CUTOFF}), applied)


@pytest.mark.parametrize(
    ("key", "value"), [("venue", "other"), ("market", "spot"), ("instrument", "ETHUSDT")]
)
def test_series_scope_must_match_full_instrument(key: str, value: str) -> None:
    with pytest.raises(ValueError, match="declared instrument"):
        _wrap(_oi(), _SERIES.model_copy(update={key: value}))


def test_rejects_wrong_population_unit_and_result_symbol() -> None:
    native = _oi()
    for updates in ({"dataset": "open_interest:snapshot"}, {"unit": "USDT"}):
        with pytest.raises(ValueError, match="population or input unit"):
            _wrap(native, _SERIES.model_copy(update=updates))
    with pytest.raises(ValueError, match="declared instrument"):
        _wrap(native.model_copy(update={"instrument": "ETHUSDT"}))


def test_rejects_future_availability_and_events() -> None:
    native = _oi()
    with pytest.raises(ValueError, match="availability exceeds"):
        _wrap(native.model_copy(update={"available_at": _CUTOFF + timedelta(seconds=1)}))
    with pytest.raises(ValueError, match="available before its event"):
        _wrap(native.model_copy(update={"observed_at": _CUTOFF}))


def test_rejects_invented_metadata_bad_versions_and_missing_percentile_parameter() -> None:
    valid = _wrap(_oi()).model_dump()
    for updates, message in (
        ({"metric_version": "2"}, "declared method version"),
        ({"metric_id": "funding"}, "declared method version"),
        ({"percentile": Decimal("100.01")}, "less than or equal to 100"),
        ({"percentile": 1.0}, "finite decimal string or Decimal"),
        ({"window_end": _CUTOFF}, "Input should be None"),
        ({"frequency": "5m"}, "Input should be None"),
        ({"coverage": 1}, "Input should be None"),
    ):
        with pytest.raises(ValueError, match=message):
            DerivativeFeatureResult.model_validate(valid | updates)
    without_percentile = valid.copy()
    without_percentile.pop("percentile")
    with pytest.raises(ValueError, match="Field required"):
        DerivativeFeatureResult.model_validate(without_percentile)


def test_rejects_missing_and_duplicate_native_evidence() -> None:
    native = _oi()
    with pytest.raises(ValueError, match="one evidence reference"):
        _wrap(native.model_copy(update={"references": ()}))
    with pytest.raises(ValueError, match="evidence references must be unique"):
        _wrap(native.model_copy(update={"references": native.references * 2, "observations": 2}))
