"""Synthetic witnessed calculations and corruption checks."""

from decimal import Decimal

import pytest
from test_feature_derivatives import _INSTRUMENT, _at, _row
from test_futures_witness import _START, _clock, _observe, _oi

from quantcore.domain.futures import FundingRate
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.futures_witness import observe_futures_series
from quantcore.market_data.witness_clock_bounds import WitnessClockBounds
from quantcore.market_data.witnessed_derivatives import ClockBoundedDerivative, WitnessedDerivative

pytestmark = pytest.mark.synthetic


def test_witnessed_result_reproduces_and_rejects_tampering(tmp_path):
    source = SQLiteFuturesStore(tmp_path / "source.sqlite")
    source.write_futures((_oi("2"),), release=lambda: _START)
    witness = _observe(source, _clock())
    result = WitnessedDerivative.calculate(witness, percentile=Decimal(50))
    assert (
        WitnessedDerivative.calculate(
            witness, percentile=Decimal(50), selected=("derivatives.open_interest", "1")
        )
        == result
    )
    with pytest.raises(ValueError, match="unknown feature version"):
        WitnessedDerivative.calculate(
            witness, percentile=Decimal(50), selected=("derivatives.open_interest", "2")
        )
    with pytest.raises(ValueError, match="does not match"):
        WitnessedDerivative.calculate(
            witness, percentile=Decimal(50), selected=("derivatives.funding", "1")
        )
    assert result.eligibility == "research_only"
    assert result.feature.result.base_quantity == 2
    assert result.feature.available_at == witness.observed_at
    assert WitnessedDerivative.model_validate_json(result.model_dump_json()) == result
    bounds = WitnessClockBounds.from_declaration(
        witness, offset_ms=Decimal("1"), uncertainty_ms=Decimal("2"), drift_bound_ms=Decimal("1")
    )
    bounded = ClockBoundedDerivative(calculation=result, bounds=bounds)
    assert bounded.eligibility == "research_only"
    assert ClockBoundedDerivative.model_validate_json(bounded.model_dump_json()) == bounded
    forged_bounds = bounds.model_copy(update={"witness_sha256": "f" * 64})
    with pytest.raises(ValueError, match="do not match"):
        ClockBoundedDerivative(calculation=result, bounds=forged_bounds)
    altered = result.feature.result.model_copy(update={"base_quantity": Decimal("9")})
    bad_feature = result.feature.model_copy(update={"result": altered})
    with pytest.raises(ValueError, match="does not reproduce"):
        WitnessedDerivative(witness=witness, feature=bad_feature)
    forged = result.feature.model_copy(update={"percentile": Decimal(90)})
    # A single observation has the same percentile at 50 and 90. The original
    # observations do not attest which parameter the caller intended.
    assert WitnessedDerivative(witness=witness, feature=forged).feature.percentile == 90
    with pytest.raises(ValueError):
        WitnessedDerivative.calculate(
            _observe(source, _clock(healthy=False)), percentile=Decimal(50)
        )


def test_witnessed_funding_keeps_future_announcement(tmp_path):
    source = SQLiteFuturesStore(tmp_path / "funding.sqlite")
    row = _row(FundingRate(state="announced", effective_at=_at(100), rate="0.04"), 3)
    source.write_futures((row,), release=lambda: _at(5))
    witness = observe_futures_series(
        source, instrument=_INSTRUMENT, series="funding:announced:unspecified", clock=_clock()
    )
    result = WitnessedDerivative.calculate(witness, percentile=Decimal(50))
    assert result.feature.result.effective_at > witness.observed_at
    assert result.feature.result.cumulative_applied is None


def test_bundle_receipt_survives_storage_and_replays_only_matching_content(tmp_path):
    from quantcore.market_data.futures_witness_store import SQLiteFuturesWitnessStore
    from quantcore.quantitative.feature_bundle import FeatureBundle
    from quantcore.quantitative.feature_bundle_store import SQLiteFeatureBundleStore

    source = SQLiteFuturesStore(tmp_path / "source.sqlite")
    source.write_futures((_oi("2"),), release=lambda: _START)
    witness = _observe(source, _clock())
    result = WitnessedDerivative.calculate(witness, percentile=Decimal(50))
    entry = result.bundle_entry()
    bundle = FeatureBundle.build(as_of=witness.observed_at, entries=[entry])
    bare = entry.model_copy(update={"receipt": None})
    assert (
        FeatureBundle.build(as_of=witness.observed_at, entries=[bare]).identity != bundle.identity
    )
    bundles = SQLiteFeatureBundleStore(tmp_path / "bundle.sqlite")
    assert bundles.save(bundle)
    stored = bundles.get(bundle.identity)
    assert stored is not None
    receipts = SQLiteFuturesWitnessStore(tmp_path / "receipts.sqlite")
    with pytest.raises(ValueError, match="not found"):
        WitnessedDerivative.reproduce_entry(stored.entries[0], receipts)
    assert receipts.save(witness)
    assert WitnessedDerivative.reproduce_entry(stored.entries[0], receipts) == result
    with pytest.raises(ValueError, match="requires a referenced"):
        WitnessedDerivative.reproduce_entry(bare, receipts)
    source = SQLiteFuturesStore(tmp_path / "other.sqlite")
    source.write_futures((_oi("3"),), release=lambda: _START)
    other = WitnessedDerivative.calculate(_observe(source, _clock()), percentile=Decimal(50))
    mismatch = entry.model_copy(update={"result": other.feature})
    with pytest.raises(ValueError, match="does not reproduce"):
        WitnessedDerivative.reproduce_entry(mismatch, receipts)
