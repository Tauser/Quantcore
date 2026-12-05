"""Check a composed metric and technical indicator on frozen real USD-M candles."""

import json
from decimal import Decimal

from smoke_feature_engine import _CUTOFF, _SNAPSHOT, _SOURCE_STEP, _aggregate, _read_snapshot

from quantcore.quantitative.contracts import MetricParameters
from quantcore.quantitative.feature_bundle import FeatureBundle, FeatureBundleEntry
from quantcore.quantitative.feature_engine import FeatureEngine
from quantcore.quantitative.feature_indicators import evaluate_indicator_as_of


def main() -> None:
    bars, series, _ = _read_snapshot(_SNAPSHOT)
    samples = _aggregate(bars, "1m", 1)
    metric = FeatureEngine().snapshot(
        series=series,
        samples=samples,
        as_of=_CUTOFF,
        window_end=bars[-1].end_at,
        parameters=MetricParameters(window_size=5, min_samples=5, step=_SOURCE_STEP),
        metrics=("mean",),
        complete_revision_set=True,
    )
    indicator = evaluate_indicator_as_of(
        "sma",
        series,
        _SOURCE_STEP,
        bars,
        window_start=bars[0].open_at,
        window_end=bars[-1].end_at,
        as_of=_CUTOFF,
        complete_revision_set=True,
        parameters={"period": 5},
    )
    expected = sum((bar.close for bar in bars[-5:]), Decimal(0)) / 5
    if metric.features[0].value != expected or indicator.values[0].value != expected:
        raise ValueError("composed results disagree with manual mean")
    bundle = FeatureBundle.build(
        as_of=_CUTOFF,
        entries=(
            FeatureBundleEntry(timeframe="1m", result=metric),
            FeatureBundleEntry(timeframe="1m", result=indicator),
        ),
    )
    print(
        json.dumps(
            {
                "instrument": series.instrument,
                "as_of": bundle.as_of.isoformat(),
                "features": len(bundle.entries),
                "source_candles": len(bars),
                "identity": bundle.identity,
                "manual_sma": str(expected),
            }
        )
    )


if __name__ == "__main__":
    main()
