"""Synthetic multi-timeframe composition and metadata invariants."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from quantcore.domain.futures import (
    FundingRate,
    FuturesObservation,
    OpenInterest,
    PerpetualInstrument,
)
from quantcore.quantitative.contracts import MetricParameters, Sample, SeriesId
from quantcore.quantitative.derivatives_funding import FundingMetrics, funding_metrics
from quantcore.quantitative.derivatives_oi import open_interest_metrics
from quantcore.quantitative.feature_bundle import FeatureBundle, FeatureBundleEntry
from quantcore.quantitative.feature_derivative_result import DerivativeFeatureResult
from quantcore.quantitative.feature_engine import FeatureEngine, FeatureSnapshot
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.quantitative.indicators import IndicatorResult, IndicatorWindow

pytestmark = pytest.mark.synthetic
_END = datetime(2026, 1, 2, tzinfo=UTC)
_CUTOFF = _END + timedelta(minutes=2)
_MINUTE = timedelta(minutes=1)
_SERIES = SeriesId(
    venue="fixture",
    market="spot",
    instrument="AAA/BBB",
    source="test",
    dataset="close",
    version="1",
    unit="BBB",
)
_INDICATOR_SERIES = _SERIES.model_copy(update={"dataset": "ohlcv"})
_PERPETUAL = PerpetualInstrument(
    symbol="BTCUSDT", base_asset="BTC", quote_asset="USDT", margin_asset="USDT"
)
_USD_M_SERIES = SeriesId(
    venue=_PERPETUAL.venue,
    market=_PERPETUAL.market,
    instrument=_PERPETUAL.symbol,
    source="test",
    dataset="close",
    version="1",
    unit=_PERPETUAL.quote_asset,
)
_ANNOUNCEMENT = FundingRate(
    state="announced", effective_at=_END + timedelta(hours=8), rate="0.0001"
)
_OPEN_INTEREST = OpenInterest(period="5m", base_quantity="10")


def _snapshot(
    series: SeriesId = _SERIES,
    *,
    as_of: datetime = _CUTOFF,
    metrics: tuple[str, ...] = ("mean", "sum"),
    minimum: int = 2,
    shift: timedelta = timedelta(0),
) -> FeatureSnapshot:
    return FeatureEngine().snapshot(
        series=series,
        samples=tuple(
            Sample(
                end_at=_END + offset * _MINUTE + shift,
                available_at=_END + offset * _MINUTE + shift,
                value=Decimal(value),
                reference=reference,
            )
            for offset, value, reference in ((0, 2, "shared"), (1, 4, "metric-only"))
        ),
        as_of=as_of,
        window_end=_END + _MINUTE + shift,
        parameters=MetricParameters(window_size=2, min_samples=minimum, step=_MINUTE),
        metrics=metrics,
        complete_revision_set=True,
    )


def _indicator(series: SeriesId = _INDICATOR_SERIES) -> IndicatorResult:
    bar = IndicatorBar(
        open_at=_END - 5 * _MINUTE,
        end_at=_END,
        available_at=_END + _MINUTE,
        open=Decimal(4),
        high=Decimal(4),
        low=Decimal(4),
        close=Decimal(4),
        base_volume=Decimal(1),
        reference="shared",
    )
    return IndicatorWindow("sma", series, 5 * _MINUTE, parameters={"period": 1}).advance(
        bar, as_of=_CUTOFF
    )


def test_bundle_preserves_typed_outputs_and_scopes_evidence() -> None:
    metric = FeatureBundleEntry(timeframe="1m", result=_snapshot())
    indicator = FeatureBundleEntry(timeframe="5m", result=_indicator())
    bundle = FeatureBundle.build(as_of=_CUTOFF, entries=(metric, indicator))
    other_zone = _CUTOFF.astimezone(timezone(timedelta(hours=-3)))

    assert FeatureBundle.build(as_of=other_zone, entries=(indicator, metric)) == bundle
    assert FeatureBundle.model_validate_json(bundle.model_dump_json()) == bundle
    assert {type(entry.result) for entry in bundle.entries} == {FeatureSnapshot, IndicatorResult}
    assert {entry.result.window_end for entry in bundle.entries} == {_END, _END + _MINUTE}
    assert {(row.series.dataset, row.timeframe, row.reference) for row in bundle.references} == {
        ("close", "1m", "shared"),
        ("close", "1m", "metric-only"),
        ("ohlcv", "5m", "shared"),
    }


@pytest.mark.parametrize(
    ("field", "other"), (("venue", "second"), ("market", "future"), ("instrument", "CCC/BBB"))
)
def test_bundle_rejects_a_different_instrument_scope(field: str, other: str) -> None:
    entries = (
        FeatureBundleEntry(timeframe="1m", result=_snapshot()),
        FeatureBundleEntry(
            timeframe="5m", result=_indicator(_INDICATOR_SERIES.model_copy(update={field: other}))
        ),
    )
    with pytest.raises(ValueError, match="venue, market and instrument"):
        FeatureBundle.build(as_of=_CUTOFF, entries=entries)


def test_bundle_rejects_a_later_cut_and_future_result_metadata() -> None:
    snapshot = _snapshot(as_of=_CUTOFF + _MINUTE)
    with pytest.raises(ValueError, match="same cutoff"):
        FeatureBundle.build(
            as_of=_CUTOFF, entries=(FeatureBundleEntry(timeframe="1m", result=snapshot),)
        )
    indicator = _indicator()
    valid_entry = FeatureBundleEntry(timeframe="5m", result=indicator)
    future_availability = valid_entry.model_copy(
        update={"result": indicator.model_copy(update={"available_at": _CUTOFF + _MINUTE})}
    )
    with pytest.raises(ValueError, match="requires timely values and evidence"):
        FeatureBundle.build(as_of=_CUTOFF, entries=(future_availability,))
    future_window = valid_entry.model_copy(
        update={"result": indicator.model_copy(update={"window_end": _CUTOFF + _MINUTE})}
    )
    with pytest.raises(ValueError, match="end by the cutoff"):
        FeatureBundle.build(as_of=_CUTOFF, entries=(future_window,))


def test_bundle_rejects_duplicate_snapshot_and_logical_feature() -> None:
    entry = FeatureBundleEntry(timeframe="1m", result=_snapshot())
    with pytest.raises(ValueError, match="duplicate feature snapshot"):
        FeatureBundle.build(as_of=_CUTOFF, entries=(entry, entry))
    overlapping = FeatureBundleEntry(timeframe="1m", result=_snapshot(metrics=("mean",)))
    assert overlapping.result != entry.result
    with pytest.raises(ValueError, match="duplicate bundle feature"):
        FeatureBundle.build(as_of=_CUTOFF, entries=(entry, overlapping))
    indicator = FeatureBundleEntry(timeframe="5m", result=_indicator())
    with pytest.raises(ValueError, match="duplicate bundle feature"):
        FeatureBundle.build(as_of=_CUTOFF, entries=(indicator, indicator))


def test_identity_covers_parameters_versions_result_content_and_references() -> None:
    initial = _snapshot(metrics=("mean",))

    def identity(snapshot: FeatureSnapshot) -> str:
        return FeatureBundle.build(
            as_of=_CUTOFF, entries=(FeatureBundleEntry(timeframe="1m", result=snapshot),)
        ).identity

    base = identity(initial)
    for changes in (
        {"metric_version": "2"},
        {"value": Decimal(999)},
        {"quality": "conflict", "value": None, "available_at": None},
        {"references": ("different-evidence",)},
        {"parameters": initial.features[0].parameters.model_copy(update={"min_samples": 1})},
    ):
        updated = initial.model_copy(
            update={"features": (initial.features[0].model_copy(update=changes),)}
        )
        assert updated.identity == initial.identity
        assert identity(updated) != base

    original_bundle = FeatureBundle.build(
        as_of=_CUTOFF, entries=(FeatureBundleEntry(timeframe="1m", result=initial),)
    )
    with pytest.raises(ValueError, match="identity does not match"):
        FeatureBundle.model_validate(original_bundle.model_dump() | {"identity": "tampered"})


def test_bundle_allows_distinct_parameters_and_rejects_mismatched_fixed_cadence() -> None:
    first = FeatureBundleEntry(timeframe="1m", result=_snapshot())
    second = FeatureBundleEntry(timeframe="1m", result=_snapshot(minimum=1))
    assert len(FeatureBundle.build(as_of=_CUTOFF, entries=(first, second)).entries) == 2
    with pytest.raises(ValueError, match="cadence does not match"):
        FeatureBundle.build(
            as_of=_CUTOFF, entries=(FeatureBundleEntry(timeframe="5m", result=first.result),)
        )


def test_validation_canonicalizes_stored_entry_order() -> None:
    original = FeatureBundle.build(
        as_of=_CUTOFF,
        entries=(
            FeatureBundleEntry(timeframe="1m", result=_snapshot()),
            FeatureBundleEntry(timeframe="5m", result=_indicator()),
        ),
    )
    reversed_data = original.model_dump()
    reversed_data["entries"] = tuple(reversed(reversed_data["entries"]))
    restored = FeatureBundle.model_validate(reversed_data)
    assert restored == original
    assert restored.model_dump_json() == original.model_dump_json()


def test_bundle_revalidates_nested_availability_and_metric_coverage() -> None:
    indicator = _indicator()
    entry = FeatureBundleEntry(timeframe="5m", result=indicator)
    for timestamp in (None, indicator.window_end - timedelta(microseconds=1)):
        inconsistent = entry.model_copy(
            update={"result": indicator.model_copy(update={"available_at": timestamp})}
        )
        with pytest.raises(ValueError, match="requires timely values and evidence"):
            FeatureBundle.build(as_of=_CUTOFF, entries=(inconsistent,))

    snapshot = _snapshot(metrics=("mean",))
    metric = snapshot.features[0]
    inconsistent_metric = metric.model_copy(update={"valid_count": metric.expected_count + 1})
    inconsistent = FeatureBundleEntry(timeframe="1m", result=snapshot).model_copy(
        update={"result": snapshot.model_copy(update={"features": (inconsistent_metric,)})}
    )
    with pytest.raises(ValueError, match="valid count exceeds expected coverage"):
        FeatureBundle.build(as_of=_CUTOFF, entries=(inconsistent,))


def test_bundle_checks_calendar_alignment_even_when_metric_step_matches() -> None:
    misaligned = _snapshot(shift=timedelta(seconds=30))
    with pytest.raises(ValueError, match="UTC calendar"):
        FeatureBundle.build(
            as_of=_CUTOFF,
            entries=(FeatureBundleEntry(timeframe="1m", result=misaligned),),
        )


def test_bundle_rejects_relabeling_the_same_indicator_result() -> None:
    indicator = _indicator()
    for other_label in ("1m", "1M"):
        with pytest.raises(ValueError, match="conflicting timeframe labels"):
            FeatureBundle.build(
                as_of=_CUTOFF,
                entries=(
                    FeatureBundleEntry(timeframe="5m", result=indicator),
                    FeatureBundleEntry(timeframe=other_label, result=indicator),
                ),
            )


def _derivative(
    data: FundingRate | OpenInterest,
    *,
    percentile: Decimal = Decimal(50),
    instrument: PerpetualInstrument = _PERPETUAL,
) -> DerivativeFeatureResult:
    observation = FuturesObservation(
        instrument=instrument,
        transport="websocket" if isinstance(data, FundingRate) else "rest",
        resource="synthetic",
        event_at=_END,
        published_at=_END if isinstance(data, FundingRate) else None,
        collected_at=_END,
        processed_at=_END,
        temporal_status="qualified",
        available_at=_END,
        committed_at=_END + _MINUTE,
        data=data,
    )
    if isinstance(data, FundingRate):
        native = funding_metrics((observation,), as_of=_CUTOFF, percentile=percentile)
        dataset, unit = "funding:announced:unspecified", "1"
    else:
        native = open_interest_metrics((observation,), as_of=_CUTOFF, percentile=percentile)
        dataset, unit = "open_interest:5m", instrument.base_asset
    return DerivativeFeatureResult.build(
        series=_USD_M_SERIES.model_copy(update={"dataset": dataset, "unit": unit}),
        instrument=instrument,
        percentile=percentile,
        result=native,
    )


def test_bundle_preserves_windowless_derivatives_and_future_announcement() -> None:
    snapshot = FeatureBundleEntry(timeframe="1m", result=_snapshot(_USD_M_SERIES))
    indicator = FeatureBundleEntry(timeframe="5m", result=_indicator(_USD_M_SERIES))
    funding = FeatureBundleEntry(timeframe=None, result=_derivative(_ANNOUNCEMENT))
    oi = FeatureBundleEntry(timeframe=None, result=_derivative(_OPEN_INTEREST))
    entries = (snapshot, indicator, funding, oi)
    composed = FeatureBundle.build(as_of=_CUTOFF, entries=entries)
    assert FeatureBundle.build(as_of=_CUTOFF, entries=reversed(entries)) == composed
    restored = FeatureBundle.model_validate_json(composed.model_dump_json())
    assert restored == composed
    derivative_entries = [entry for entry in restored.entries if entry.timeframe is None]
    assert len(derivative_entries) == 2
    for entry in derivative_entries:
        envelope = entry.result
        assert isinstance(envelope, DerivativeFeatureResult)
        assert envelope.window_start is None and envelope.window_end is None
        assert envelope.frequency is None and envelope.coverage is None
        assert any(
            row.timeframe is None and row.series == envelope.series for row in restored.references
        )
        if isinstance(envelope.result, FundingMetrics):
            assert envelope.result.effective_at > restored.as_of


def test_legacy_bundle_preserves_v1_identity_and_optional_receipt() -> None:
    entries = (
        FeatureBundleEntry(timeframe=None, result=_derivative(_OPEN_INTEREST)),
        FeatureBundleEntry(timeframe="1m", result=_snapshot(_USD_M_SERIES)),
    )
    bundle = FeatureBundle.build(as_of=_CUTOFF, entries=entries)
    assert bundle.version == "1"
    assert bundle.identity == "5b22f8131f0720d211ec0b7184caa5f61d2b3d4ae9e374e102b919953b84ff13"
    assert all("receipt" not in entry.model_dump() for entry in bundle.entries)
    assert FeatureBundle.model_validate_json(bundle.model_dump_json()) == bundle


def test_bundle_requires_explicit_null_timeframe_only_for_derivatives() -> None:
    derivative = _derivative(_OPEN_INTEREST)
    with pytest.raises(ValueError, match="require an absent timeframe"):
        FeatureBundleEntry(timeframe="5m", result=derivative)
    with pytest.raises(ValueError, match="Field required"):
        FeatureBundleEntry.model_validate({"result": derivative})
    for result in (_snapshot(), _indicator()):
        with pytest.raises(ValueError, match="windowed bundle entries require a timeframe"):
            FeatureBundleEntry(timeframe=None, result=result)
    mislabeled = FeatureBundleEntry(timeframe=None, result=derivative).model_copy(
        update={"timeframe": "5m"}
    )
    with pytest.raises(ValueError, match="require an absent timeframe"):
        FeatureBundle.build(as_of=_CUTOFF, entries=(mislabeled,))


def test_bundle_derivative_cutoff_and_nested_availability_are_revalidated() -> None:
    derivative = _derivative(_ANNOUNCEMENT)
    entry = FeatureBundleEntry(timeframe=None, result=derivative)
    with pytest.raises(ValueError, match="same cutoff"):
        FeatureBundle.build(as_of=_CUTOFF - _MINUTE, entries=(entry,))
    future = derivative.result.model_copy(update={"available_at": _CUTOFF + _MINUTE})
    corrupted = entry.model_copy(
        update={"result": derivative.model_copy(update={"result": future})}
    )
    with pytest.raises(ValueError, match="availability exceeds its cutoff"):
        FeatureBundle.build(as_of=_CUTOFF, entries=(corrupted,))
    with pytest.raises(ValueError, match="venue, market and instrument"):
        FeatureBundle.build(
            as_of=_CUTOFF, entries=(entry, FeatureBundleEntry(timeframe="1m", result=_snapshot()))
        )


def test_bundle_detects_derivative_duplicates_and_includes_percentile_in_identity() -> None:
    result = _derivative(_ANNOUNCEMENT)
    first = FeatureBundleEntry(timeframe=None, result=result)
    altered = _derivative(_ANNOUNCEMENT.model_copy(update={"rate": Decimal("0.0002")}))
    second = FeatureBundleEntry(timeframe=None, result=altered)
    with pytest.raises(ValueError, match="duplicate bundle feature"):
        FeatureBundle.build(as_of=_CUTOFF, entries=(first, second))
    changed_parameter = FeatureBundleEntry(
        timeframe=None, result=_derivative(_ANNOUNCEMENT, percentile=Decimal(99))
    )
    assert len(FeatureBundle.build(as_of=_CUTOFF, entries=(first, changed_parameter)).entries) == 2
    identities = {
        FeatureBundle.build(as_of=_CUTOFF, entries=(entry,)).identity
        for entry in (first, second, changed_parameter)
    }
    assert len(identities) == 3


def test_bundle_rejects_disagreeing_derivative_instrument_metadata_at_the_same_symbol() -> None:
    other_margin = _PERPETUAL.model_copy(update={"margin_asset": "USDC"})
    with pytest.raises(ValueError, match="matching instrument metadata"):
        FeatureBundle.build(
            as_of=_CUTOFF,
            entries=(
                FeatureBundleEntry(timeframe=None, result=_derivative(_OPEN_INTEREST)),
                FeatureBundleEntry(
                    timeframe=None, result=_derivative(_ANNOUNCEMENT, instrument=other_margin)
                ),
            ),
        )
