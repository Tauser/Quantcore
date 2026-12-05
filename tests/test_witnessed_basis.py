"""Synthetic checks for research-only mark/index basis and replay."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from test_futures_multi_witness import _capture, _clock, _price
from test_futures_witness import _OBSERVED, _START

from quantcore.domain.futures import FuturesObservation, IndexPrice, MarkPrice
from quantcore.market_data.futures_multi_witness import FuturesMultiSeriesWitness
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.witnessed_basis import WitnessedPriceBasis

pytestmark = pytest.mark.synthetic
_MARK, _INDEX = _price(MarkPrice(price="11")), _price(IndexPrice(price="10"))


def _delivery(row: FuturesObservation, *, offset: int) -> FuturesObservation:
    stamp = _START + timedelta(seconds=offset)
    return FuturesObservation.model_validate(
        row.model_dump()
        | dict.fromkeys(
            ("event_at", "published_at", "collected_at", "processed_at", "available_at"), stamp
        )
    )


def test_replay_is_bound_to_the_exact_receipt_and_common_cutoff(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "source.db")
    rows = (_delivery(_MARK, offset=2), _delivery(_INDEX, offset=2), _MARK, _INDEX)
    store.write_futures(rows, release=lambda: _START + timedelta(seconds=3))
    witness = _capture(store, _clock())
    result = WitnessedPriceBasis.calculate(witness)
    assert result.eligibility == "research_only"
    assert [point.event_at for point in result.points] == [_START, _START + timedelta(seconds=2)]
    for point in result.points:
        assert point.as_of == point.available_at == _OBSERVED
        assert (point.absolute, point.percent, point.bps) == (
            Decimal(1),
            Decimal(10),
            Decimal(1000),
        )
        assert (point.numerator.dataset, point.denominator.dataset) == ("mark_price", "index_price")
        assert point.numerator.unit == point.denominator.unit == "USDT/BTC"
        assert point.references[0] != point.references[1]
    restored = FuturesMultiSeriesWitness.model_validate_json(witness.model_dump_json())
    assert WitnessedPriceBasis.model_validate_json(result.model_dump_json()) == result
    assert (
        WitnessedPriceBasis.reproduce(restored, witness_sha256=witness.sha256, points=result.points)
        == result
    )
    with pytest.raises(ValueError, match="identity does not match"):
        other = _capture(store, _clock(shift=timedelta(microseconds=1)))
        WitnessedPriceBasis.reproduce(other, witness_sha256=witness.sha256, points=result.points)
    with pytest.raises(ValueError, match="does not reproduce"):
        forged = result.points[0].model_copy(update={"bps": Decimal(1)})
        WitnessedPriceBasis.reproduce(
            restored, witness_sha256=witness.sha256, points=(forged, result.points[1])
        )
    with pytest.raises(ValueError, match="decimal"):
        forged = result.points[0].model_copy(update={"bps": 1000.0})
        WitnessedPriceBasis.reproduce(
            restored, witness_sha256=witness.sha256, points=(forged, result.points[1])
        )


@pytest.mark.parametrize(
    ("rows", "error"),
    [
        ((_MARK,), "exact event pairing"),
        ((_MARK, _delivery(_INDEX, offset=1)), "exact event pairing"),
        (
            (_MARK, _INDEX, _price(MarkPrice(price="12"))),
            "conflicting mark/index variants",
        ),
        (
            (_MARK, _INDEX.model_copy(update={"resource": "ethusdt@markPrice@1s"})),
            "unexpected mark/index source",
        ),
        (
            (
                _MARK,
                _delivery(_INDEX, offset=1).model_copy(
                    update={"event_at": _START, "published_at": _START}
                ),
            ),
            "different receive timestamps",
        ),
        (
            (_MARK, _delivery(_INDEX, offset=1).model_copy(update={"event_at": _START})),
            "temporally ineligible",
        ),
    ],
)
def test_rejects_unmatched_or_conflicting_observations(
    tmp_path: Path, rows: tuple[FuturesObservation, ...], error: str
) -> None:
    store = SQLiteFuturesStore(tmp_path / "source.db")
    store.write_futures(rows, release=lambda: _START + timedelta(seconds=2))
    witness = _capture(store, _clock())
    with pytest.raises(ValueError, match=error):
        WitnessedPriceBasis.calculate(witness)


def test_rejects_other_populations_unqualified_clock_and_bad_version(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "source.db")
    store.write_futures((_MARK, _INDEX), release=lambda: _START)
    with pytest.raises(ValueError, match="exactly the mark and index populations"):
        WitnessedPriceBasis.calculate(_capture(store, _clock(), ("index_price", "liquidation")))
    with pytest.raises(ValueError, match="witness clock is not qualified"):
        WitnessedPriceBasis.calculate(_capture(store, _clock(healthy=False)))
    witness = _capture(store, _clock())
    with pytest.raises(ValueError, match="selected feature does not match"):
        WitnessedPriceBasis.calculate(witness, selected=("derivatives.funding", "1"))
    with pytest.raises(ValueError, match="unknown feature version"):
        WitnessedPriceBasis.calculate(witness, selected=("derivatives.price_basis", "2"))
