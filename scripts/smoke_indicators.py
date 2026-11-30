"""Verify moving averages on audited 1m candles and their complete 5m aggregates."""

import argparse
import json
from datetime import timedelta
from decimal import Decimal, localcontext
from itertools import batched
from pathlib import Path

from smoke_quantitative import AUDITED_CUTOFF, read_audited_snapshot

from quantcore.domain.futures import FuturesCandle
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.quantitative.indicators import IndicatorWindow


def _ema(closes: list[Decimal], period: int) -> Decimal:
    alpha = Decimal(2) / (period + 1)
    decay = 1 - alpha
    seed = sum(closes[:period]) / period
    tail = closes[period:]
    return seed * decay ** len(tail) + sum(
        value * alpha * decay**exponent for exponent, value in enumerate(reversed(tail))
    )


def run(path: Path) -> dict[str, object]:
    rows, digest = read_audited_snapshot(path)
    instrument = rows[0].instrument
    results = {}
    for minutes in (1, 5):
        label = f"{minutes}m"
        series = SeriesId(
            venue="binance",
            market="usd-m",
            instrument=instrument.symbol,
            source=rows[0].resource,
            dataset=f"qualified-ohlcv-{label}",
            version="1",
            unit=instrument.quote_asset,
        )
        steps = timedelta(minutes=minutes)
        sma = IndicatorWindow("sma", series, steps, parameters={"period": 3})
        ema = IndicatorWindow("ema", series, steps, parameters={"period": 3})
        closes: list[Decimal] = []
        for chunk in batched(rows, minutes, strict=False):
            if len(chunk) < minutes:
                break
            candles = [row.data for row in chunk if isinstance(row.data, FuturesCandle)]
            releases = [row.committed_at for row in chunk if row.committed_at is not None]
            if (
                len(candles) != minutes
                or len(releases) != minutes
                or candles[0].open_at.minute % minutes
                or candles[-1].end_at - candles[0].open_at != steps
            ):
                raise ValueError("missing complete UTC-aligned candle interval")
            with localcontext() as context:
                context.prec = 80
                bar = IndicatorBar(
                    open_at=candles[0].open_at,
                    end_at=candles[-1].end_at,
                    available_at=max(releases),
                    open=candles[0].open,
                    high=max(candle.high for candle in candles),
                    low=min(candle.low for candle in candles),
                    close=candles[-1].close,
                    base_volume=sum((candle.base_volume for candle in candles), Decimal(0)),
                    quote_volume=sum((candle.quote_volume for candle in candles), Decimal(0)),
                    reference=f"{digest}:{label}:{candles[0].open_at.isoformat()}",
                )
                closes.append(bar.close)
                pair = [window.advance(bar, as_of=AUDITED_CUTOFF) for window in (sma, ema)]
                if len(closes) < 3:
                    if any(result.quality != "warm_up" for result in pair):
                        raise ValueError("unexpected indicator warm-up")
                    continue
                expected = (sum(closes[-3:]) / 3, _ema(closes, 3))
                for result, value in zip(pair, expected, strict=True):
                    if result.quality != "valid" or abs(result.values[0].value - value) > Decimal(
                        "1e-40"
                    ):
                        raise ValueError("indicator disagrees with independent weighted sum")
        results[label] = {"bars": len(closes), "verified_values": 2 * max(0, len(closes) - 2)}
    return {
        "instrument": instrument.symbol,
        "source_sha256": digest,
        "cutoff": AUDITED_CUTOFF.isoformat(),
        "intervals": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().snapshot), sort_keys=True))


if __name__ == "__main__":
    main()
