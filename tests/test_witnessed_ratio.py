"""Synthetic replay, source validation and population isolation for witnessed ratios."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_futures_witness import _INSTRUMENT, _OBSERVED, _START, _clock, _oi

from quantcore.domain.futures import FuturesObservation, LongShortRatio, MetricPeriod
from quantcore.market_data.binance_futures import RATIOS
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.futures_witness import observe_futures_series
from quantcore.market_data.futures_witness_store import SQLiteFuturesWitnessStore
from quantcore.market_data.witnessed_ratio import WitnessedRatio

pytestmark = pytest.mark.synthetic
_PERCENTILE = Decimal(50)
_GLOBAL = "/futures/data/globalLongShortAccountRatio"


def _ratio(
    value: str, second: int, resource: str = _GLOBAL, period: MetricPeriod = "5m"
) -> FuturesObservation:
    stamp = _START + timedelta(seconds=second)
    return FuturesObservation(
        instrument=_INSTRUMENT,
        transport="rest",
        resource=resource,
        event_at=stamp,
        published_at=None,
        collected_at=stamp,
        processed_at=stamp,
        available_at=stamp,
        temporal_status="qualified",
        data=LongShortRatio(
            population=RATIOS[resource],
            period=period,
            ratio=value,
            long_fraction="0.6",
            short_fraction="0.4",
        ),
    )


def test_result_replays_all_populations_independently(tmp_path):
    source = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    resources = tuple(RATIOS)
    observations = tuple(_ratio(str(i), i, resource) for i, resource in enumerate(resources, 1))
    release = _START + timedelta(seconds=5)
    assert (
        source.write_futures((*observations, _ratio("9", 4, period="15m")), release=lambda: release)
        == 4
    )
    receipts = SQLiteFuturesWitnessStore(tmp_path / "receipts.sqlite")
    for value, resource in enumerate(resources, 1):
        witness = observe_futures_series(
            source,
            instrument=_INSTRUMENT,
            series=f"long_short:{RATIOS[resource]}:5m",
            clock=_clock(),
        )
        calculation = WitnessedRatio.calculate(witness, percentile=_PERCENTILE)
        result = calculation.result
        assert calculation.eligibility == "research_only"
        assert result.available_at == result.as_of == witness.observed_at
        assert witness.variants[0].committed_at == release
        assert (result.ratio, result.count, result.population, result.period) == (
            value,
            1,
            RATIOS[resource],
            "5m",
        )
        assert WitnessedRatio.model_validate_json(calculation.model_dump_json()) == calculation
        receipt = calculation.receipt()
        with pytest.raises(ValueError, match="referenced witness was not found"):
            WitnessedRatio.reproduce(receipt, receipts, percentile=_PERCENTILE, result=result)
        assert receipts.save(witness)
        assert (
            WitnessedRatio.reproduce(receipt, receipts, percentile=_PERCENTILE, result=result)
            == calculation
        )
        forged = result.model_copy(update={"ratio": Decimal(99)})
        with pytest.raises(ValueError, match="does not reproduce"):
            WitnessedRatio.reproduce(receipt, receipts, percentile=_PERCENTILE, result=forged)


def test_conflicts_and_mismatched_sources_fail_closed(tmp_path):
    source = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    row = _ratio("1", 1)
    series = "long_short:global_accounts:5m"
    release = _START + timedelta(seconds=5)
    wrong_source = row.model_copy(update={"resource": tuple(RATIOS)[1]})
    assert source.write_futures((row, wrong_source), release=lambda: release) == 2
    witness = observe_futures_series(source, instrument=_INSTRUMENT, series=series, clock=_clock())
    with pytest.raises(ValueError, match="unexpected long/short population or source"):
        WitnessedRatio.calculate(witness, percentile=_PERCENTILE)
    other = SQLiteFuturesStore(tmp_path / "conflicts.sqlite")
    assert other.write_futures((row, _ratio("2", 1)), release=lambda: release) == 2
    witness = observe_futures_series(other, instrument=_INSTRUMENT, series=series, clock=_clock())
    with pytest.raises(ValueError, match="conflicting ratio values"):
        WitnessedRatio.calculate(witness, percentile=_PERCENTILE)


def test_selected_feature_and_witness_qualification(tmp_path):
    source = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    row = _ratio("1", 0)
    assert source.write_futures((row, _oi("1")), release=lambda: _START) == 2
    series = "long_short:global_accounts:5m"
    witness = observe_futures_series(source, instrument=_INSTRUMENT, series=series, clock=_clock())
    with pytest.raises(ValueError, match="does not match"):
        WitnessedRatio.calculate(
            witness, percentile=_PERCENTILE, selected=("derivatives.funding", "1")
        )
    with pytest.raises(ValueError, match="unknown feature version"):
        WitnessedRatio.calculate(
            witness, percentile=_PERCENTILE, selected=("derivatives.long_short", "2")
        )
    wrong_kind = observe_futures_series(
        source, instrument=_INSTRUMENT, series="open_interest:snapshot", clock=_clock()
    )
    with pytest.raises(ValueError, match="unsupported witnessed long/short population or period"):
        WitnessedRatio.calculate(wrong_kind, percentile=_PERCENTILE)
    unqualified = observe_futures_series(
        source, instrument=_INSTRUMENT, series=series, clock=_clock(healthy=False)
    )
    with pytest.raises(ValueError, match="witness clock is not qualified"):
        WitnessedRatio.calculate(unqualified, percentile=_PERCENTILE)


def test_witness_cutoff_allows_exact_boundary_and_rejects_later_evidence(tmp_path):
    source = SQLiteFuturesStore(tmp_path / "futures.sqlite")
    row = FuturesObservation.model_validate(
        _ratio("1", 1).model_dump() | {"available_at": _OBSERVED}
    )
    assert source.write_futures((row,), release=lambda: _OBSERVED) == 1
    series = "long_short:global_accounts:5m"
    witness = observe_futures_series(source, instrument=_INSTRUMENT, series=series, clock=_clock())
    assert (
        WitnessedRatio.calculate(witness, percentile=_PERCENTILE).result.available_at == _OBSERVED
    )
    earlier = _OBSERVED - timedelta(microseconds=1)
    with pytest.raises(ValueError, match="outside its population or observation"):
        observe_futures_series(
            source, instrument=_INSTRUMENT, series=series, clock=_clock(observed=earlier)
        )
