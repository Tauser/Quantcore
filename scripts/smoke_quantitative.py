"""Evaluate a frozen, qualified USD-M OHLCV snapshot from the 1.6 audit."""

import argparse
import json
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
from itertools import pairwise
from pathlib import Path

from quantcore.domain.futures import FuturesCandle, FuturesObservation
from quantcore.quantitative.contracts import MetricParameters, Sample, SeriesId
from quantcore.quantitative.rolling import RollingWindow

_STEP = timedelta(minutes=1)
_WINDOW = 5
AUDITED_CUTOFF = datetime.fromisoformat("2026-11-30T15:40:07.843205Z")
_QUALIFIED = {
    "e9bb5acfee4ae3b07ac9b9b0aaa091ed81450ab51a30fed26cee11b02cb243b1": "BTCUSDT",
    "001591327897e3dd47a75d9e3d91fb3e70974778b7bb3b6df05862c75c09765b": "ETHUSDT",
}


def read_audited_snapshot(path: Path) -> tuple[list[FuturesObservation], str]:
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    symbol = _QUALIFIED.get(digest)
    if symbol is None:
        raise ValueError("snapshot hash is absent from the 1.6 audit")
    rows = [FuturesObservation.model_validate_json(line) for line in raw.splitlines()]
    if len(rows) < _WINDOW:
        raise ValueError("not enough qualified candles")
    instrument = rows[0].instrument
    if instrument.symbol != symbol:
        raise ValueError("snapshot instrument differs from the 1.6 audit")
    return rows, digest


def smoke(path: Path) -> dict[str, object]:
    rows, digest = read_audited_snapshot(path)
    instrument = rows[0].instrument
    series = SeriesId(
        venue="binance",
        market="usd-m-futures",
        instrument=instrument.symbol,
        source=rows[0].resource,
        dataset="ohlcv:1m:final:close",
        version=str(rows[0].data.schema_version),
        unit=instrument.quote_asset,
    )
    samples = []
    for row in rows:
        candle = row.data
        if (
            not isinstance(candle, FuturesCandle)
            or not candle.final
            or candle.interval != "1m"
            or row.instrument != instrument
            or row.transport != "rest"
            or row.resource != series.source
            or str(candle.schema_version) != series.version
            or row.committed_at is None
            or row.committed_at > AUDITED_CUTOFF
        ):
            raise ValueError("snapshot mixes series or lacks eligible final candles")
        samples.append(
            Sample(
                end_at=candle.end_at,
                available_at=row.committed_at,
                value=candle.close,
                reference=f"{digest}:{candle.open_at.isoformat()}",
            )
        )
    if any(right.end_at - left.end_at != _STEP for left, right in pairwise(samples)):
        raise ValueError("snapshot lacks contiguous minute coverage")
    parameters = MetricParameters(window_size=_WINDOW, min_samples=_WINDOW, step=_STEP)
    rolling = RollingWindow("mean", (series,), parameters)
    results = [rolling.advance(sample, as_of=AUDITED_CUTOFF) for sample in samples]
    if any(result.quality != "warm_up" for result in results[: _WINDOW - 1]):
        raise ValueError("unexpected warm-up outcome")
    for end, result in enumerate(results[_WINDOW - 1 :], start=_WINDOW):
        with localcontext() as context:
            context.prec = 60
            closes = [sample.value for sample in samples[end - _WINDOW : end]]
            expected = sum((value for value in closes if value is not None), Decimal(0)) / _WINDOW
        if result.quality != "valid" or result.value != expected:
            raise ValueError("rolling mean disagrees with the independent window calculation")
    return {
        "instrument": instrument.symbol,
        "mode": "historical_rest_snapshot",
        "cutoff": AUDITED_CUTOFF.isoformat(),
        "sha256": digest,
        "candles": len(rows),
        "verified_means": len(rows) - _WINDOW + 1,
        "window": _WINDOW,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(smoke(args.snapshot), sort_keys=True))


if __name__ == "__main__":
    main()
