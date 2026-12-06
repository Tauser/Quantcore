"""Descriptive derivatives evidence: funding, premium, positioning and open interest.

Every method consumes ``MetricWindow`` grids that share one cutoff and step and is
``research_only`` (ADR 0008). Nothing here infers the private distribution of
leverage or who opened or closed positions: open interest is the net number of open
contracts, long/short ratios count accounts or positions of a published population,
and the leverage proxy is a declared ratio with its unit and limits.
"""

from collections.abc import Callable
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.intelligence.derivatives_window import Metric, MetricWindow, align
from quantcore.intelligence.engine import Finding, Method, nearest_margin
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.flow_window import classify_windows, median
from quantcore.intelligence.regime_volatility import midrank
from quantcore.quantitative.indicator_types import WarmUp

FAMILY = "derivatives"
FUNDING = Method(
    FAMILY,
    "funding-imbalance",
    "1",
    frozenset(
        {"longs_pay_extreme", "longs_pay_elevated", "baseline", "shorts_pay", "shorts_pay_extreme"}
    ),
)
PREMIUM = Method(FAMILY, "mark-index-premium", "1", frozenset({"premium", "discount", "at_par"}))
POSITIONING = Method(
    FAMILY,
    "positioning-ratios",
    "1",
    frozenset({"crowded_long", "crowded_short", "balanced", "populations_diverge"}),
)
DIVERGENCE = Method(
    FAMILY,
    "price-oi-divergence",
    "1",
    frozenset(
        {
            "price_up_oi_up",
            "price_up_oi_down",
            "price_down_oi_up",
            "price_down_oi_down",
            "oi_change_only",
            "price_change_only",
            "quiet",
        }
    ),
)
EXTREME = Method(
    FAMILY,
    "relative-extreme",
    "1",
    frozenset({"extreme_high", "high", "typical", "low", "extreme_low"}),
)
LEVERAGE = Method(
    FAMILY, "leverage-proxy-oi-turnover", "1", frozenset({"elevated", "typical", "depressed"})
)
SHIFT = Method(
    FAMILY,
    "simultaneous-shift",
    "1",
    frozenset({"simultaneous_shift", "isolated_shift", "no_shift"}),
)

_OI_NOTE = "open interest is net open contracts: it does not identify which side opened or closed"
_RATIO_NOTE = "ratios describe a published population (accounts or positions), not leverage"


class _Config(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


def _require(window: MetricWindow, *metrics: Metric) -> None:
    if window.metric not in metrics:
        raise ValueError(f"expected a {'/'.join(metrics)} window, got {window.metric}")


def _change(values: tuple[Decimal, ...], lag: int, *, relative: bool) -> Decimal:
    if len(values) <= lag:
        raise WarmUp(f"{len(values)} points, change over {lag} needs {lag + 1}")
    old, new = values[-1 - lag], values[-1]
    if not relative:
        return new - old
    if old <= 0:
        raise ValueError("relative change needs a positive base")
    return 100 * (new - old) / old


class FundingConfig(_Config):
    """Thresholds on the rate per funding interval of the window step.

    Binance's default interest component is 0.01 % per 8 h interval, so
    ``baseline`` covers small positive rates. The rank uses the window's own
    prior values only and is published, never used for the state.
    """

    extreme_high: ExactDecimal = Decimal("0.001")
    elevated_high: ExactDecimal = Decimal("0.0003")
    shorts_pay_below: ExactDecimal = Decimal(0)
    extreme_low: ExactDecimal = Decimal("-0.0005")
    required: Annotated[int, Field(gt=0)] = 3

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if not (
            self.extreme_low < min(self.shorts_pay_below, Decimal(0))
            and self.shorts_pay_below < self.elevated_high < self.extreme_high
            and self.extreme_high > 0
        ):
            raise ValueError(
                "funding thresholds must be ordered low < shorts < elevated < high, "
                "with a negative low and a positive high"
            )
        return self

    def band(self, rate: Decimal) -> str:
        if rate >= self.extreme_high:
            return "longs_pay_extreme"
        if rate >= self.elevated_high:
            return "longs_pay_elevated"
        if rate <= self.extreme_low:
            return "shorts_pay_extreme"
        if rate < self.shorts_pay_below:
            return "shorts_pay"
        return "baseline"


def _funding_rule(config: FundingConfig) -> Callable[[tuple[MetricWindow, ...]], Finding]:
    def rule(windows: tuple[MetricWindow, ...]) -> Finding:
        values = windows[0].values
        rate = values[-1]
        sign = (rate > 0) - (rate < 0)
        persistence = 0
        for value in reversed(values):
            if (value > 0) - (value < 0) != sign:
                break
            persistence += 1
        measurements = {
            "rate": (rate, "rate per funding interval"),
            "window_mean": (sum(values, Decimal(0)) / len(values), "rate per funding interval"),
            "consecutive_sign": (Decimal(persistence), "count"),
            "points": (Decimal(len(values)), "count"),
        }
        if len(values) > 1:
            measurements["rank_in_window"] = (midrank(rate, values[:-1]), "1")
        state = config.band(rate)
        window = windows[0]
        kind = (
            "applied (settled)"
            if window.metric == "funding_applied"
            else "announced (estimated next settlement)"
        )
        return Finding(
            state=state,
            explanation=(
                f"{kind} funding rate {rate} per interval ({state}); same sign for "
                f"{persistence} of {len(values)} {window.mode}-mode grid points; funding "
                "shows which side pays, not why positions are held"
            ),
            measurements=measurements,
            strength=min(
                Decimal(100),
                100 * abs(rate) / (config.extreme_high if rate >= 0 else -config.extreme_low),
            ),
            margin=nearest_margin(
                rate,
                (
                    config.extreme_low,
                    config.shorts_pay_below,
                    config.elevated_high,
                    config.extreme_high,
                ),
                config.extreme_high,
            ),
        )

    return rule


def classify_funding(window: MetricWindow, config: FundingConfig | None = None) -> MarketEvidence:
    """Which side pays funding, on applied or announced rates (observed)."""

    config = config or FundingConfig()
    _require(window, "funding_applied", "funding_announced")
    if window.quality == "valid" and len(window.points) < config.required:
        raise ValueError("window requirement is below the funding configuration")
    nature: Literal["observed", "estimated"] = (
        "observed" if window.metric == "funding_applied" else "estimated"
    )
    return classify_windows((window,), FUNDING, config, _funding_rule(config), nature=nature)


class PremiumConfig(_Config):
    at_par_bps: Annotated[ExactDecimal, Field(gt=0)] = Decimal(5)


def _premium_rule(config: PremiumConfig) -> Callable[[tuple[MetricWindow, ...]], Finding]:
    def rule(windows: tuple[MetricWindow, ...]) -> Finding:
        mark, index = windows
        prices = {point.at: point.value for point in index.points}
        if mark.points[-1].at != index.points[-1].at:
            raise ValueError("mark and index grids are not aligned")
        pairs = []
        for point in reversed(mark.points):
            if point.at not in prices:
                break
            pairs.append((point.value, prices[point.at]))
        bps = tuple(10000 * (m - i) / i for m, i in reversed(pairs))
        current = bps[-1]
        if current >= config.at_par_bps:
            state = "premium"
        elif current <= -config.at_par_bps:
            state = "discount"
        else:
            state = "at_par"
        return Finding(
            state=state,
            explanation=(
                f"mark minus index {current:.3f} bps ({state}, band ±{config.at_par_bps}); "
                f"median {median(bps):.3f} bps over {len(bps)} points"
            ),
            measurements={
                "premium_bps": (current, "bps"),
                "median_bps": (median(bps), "bps"),
                "max_abs_bps": (max(abs(value) for value in bps), "bps"),
                "points": (Decimal(len(bps)), "count"),
            },
            strength=min(Decimal(100), 100 * abs(current) / (4 * config.at_par_bps)),
            margin=nearest_margin(current, (-config.at_par_bps, config.at_par_bps), Decimal(1)),
        )

    return rule


def classify_premium(
    mark: MetricWindow, index: MetricWindow, config: PremiumConfig | None = None
) -> MarketEvidence:
    """Mark-over-index premium on one stream grid (observed prices, derived spread)."""

    _require(mark, "mark_price")
    _require(index, "index_price")
    config = config or PremiumConfig()
    return classify_windows(
        align((mark, index)), PREMIUM, config, _premium_rule(config), nature="observed"
    )


class PositioningConfig(_Config):
    """Long fractions of top-trader positions and of all accounts."""

    crowded: Annotated[ExactDecimal, Field(gt=Decimal("0.5"), lt=1)] = Decimal("0.65")
    divergence: Annotated[ExactDecimal, Field(gt=0, lt=1)] = Decimal("0.10")


def _positioning_rule(
    config: PositioningConfig,
) -> Callable[[tuple[MetricWindow, ...]], Finding]:
    def rule(windows: tuple[MetricWindow, ...]) -> Finding:
        top, accounts = windows
        if top.points[-1].at != accounts.points[-1].at:
            raise ValueError("ratio populations are not aligned")
        top_long, account_long = top.values[-1], accounts.values[-1]
        gap = top_long - account_long
        if abs(gap) >= config.divergence:
            state = "populations_diverge"
        elif min(top_long, account_long) >= config.crowded:
            state = "crowded_long"
        elif max(top_long, account_long) <= 1 - config.crowded:
            state = "crowded_short"
        else:
            state = "balanced"
        return Finding(
            state=state,
            explanation=(
                f"top-trader positions {top_long:.4f} long, all accounts "
                f"{account_long:.4f} long (difference {gap:+.4f}); {_RATIO_NOTE}"
            ),
            measurements={
                "top_positions_long": (top_long, "1"),
                "global_accounts_long": (account_long, "1"),
                "population_gap": (gap, "1"),
            },
            strength=min(
                Decimal(100),
                200 * min(abs(top_long - Decimal("0.5")), abs(account_long - Decimal("0.5"))),
            ),
            margin=min(
                nearest_margin(abs(gap), (config.divergence,), Decimal(1)),
                nearest_margin(top_long, (config.crowded, 1 - config.crowded), Decimal(1)),
                nearest_margin(account_long, (config.crowded, 1 - config.crowded), Decimal(1)),
            ),
            contradictions=(_RATIO_NOTE,),
        )

    return rule


def classify_positioning(
    top_positions: MetricWindow,
    global_accounts: MetricWindow,
    config: PositioningConfig | None = None,
) -> MarketEvidence:
    """Crowding and population disagreement from published long/short ratios."""

    _require(top_positions, "long_top_positions")
    _require(global_accounts, "long_global_accounts")
    config = config or PositioningConfig()
    return classify_windows(
        align((top_positions, global_accounts)),
        POSITIONING,
        config,
        _positioning_rule(config),
        nature="observed",
    )


class DivergenceConfig(_Config):
    """Percent changes over ``lookback`` steps of the final close and open interest."""

    lookback: Annotated[int, Field(gt=0)] = 12
    price_pct: Annotated[ExactDecimal, Field(gt=0)] = Decimal("0.3")
    oi_pct: Annotated[ExactDecimal, Field(gt=0)] = Decimal("0.5")


_DIVERGENCE_READING = {
    "price_up_oi_up": "compatible with new positions supporting the advance",
    "price_up_oi_down": "compatible with short covering",
    "price_down_oi_up": "compatible with new positions pressing the decline",
    "price_down_oi_down": "compatible with long liquidation or deleveraging",
    "oi_change_only": "positioning changed without a comparable price move",
    "price_change_only": "price moved without a comparable change in open contracts",
    "quiet": "neither series moved beyond its threshold",
}
_DIVERGENCE_ALTERNATIVES = (
    _OI_NOTE,
    "alternatives: hedges against spot, basis trades, market-maker inventory",
)


def _divergence_rule(config: DivergenceConfig) -> Callable[[tuple[MetricWindow, ...]], Finding]:
    def rule(windows: tuple[MetricWindow, ...]) -> Finding:
        price, oi = windows
        if price.points[-1].at != oi.points[-1].at:
            raise ValueError("price and open interest grids are not aligned")
        price_change = _change(price.values, config.lookback, relative=True)
        oi_change = _change(oi.values, config.lookback, relative=True)
        price_moved = abs(price_change) >= config.price_pct
        oi_moved = abs(oi_change) >= config.oi_pct
        if price_moved and oi_moved:
            price_way = "up" if price_change > 0 else "down"
            state = f"price_{price_way}_oi_{'up' if oi_change > 0 else 'down'}"
        elif oi_moved:
            state = "oi_change_only"
        elif price_moved:
            state = "price_change_only"
        else:
            state = "quiet"
        scaled = (abs(price_change) / config.price_pct, abs(oi_change) / config.oi_pct)
        return Finding(
            state=state,
            explanation=(
                f"over {config.lookback} steps close changed {price_change:+.3f}% and open "
                f"interest {oi_change:+.3f}% ({state}): {_DIVERGENCE_READING[state]}"
            ),
            measurements={
                "price_change_pct": (price_change, "%"),
                "oi_change_pct": (oi_change, "%"),
                "lookback": (Decimal(config.lookback), "steps"),
            },
            strength=min(Decimal(100), 50 * min(scaled)),
            margin=min(abs(value - 1) for value in scaled),
            contradictions=_DIVERGENCE_ALTERNATIVES,
        )

    return rule


def classify_price_oi(
    close: MetricWindow, open_interest: MetricWindow, config: DivergenceConfig | None = None
) -> MarketEvidence:
    """Joint direction of price and open interest (inferred, never causal)."""

    _require(close, "close")
    _require(open_interest, "open_interest")
    config = config or DivergenceConfig()
    return classify_windows(
        align((close, open_interest)),
        DIVERGENCE,
        config,
        _divergence_rule(config),
        nature="inferred",
    )


class ExtremeConfig(_Config):
    """Rank of the latest level (or ``lag``-step change) among prior values only."""

    transform: Literal["level", "change"] = "level"
    lag: Annotated[int, Field(gt=0)] = 1
    history: Annotated[int, Field(gt=1)] = 288
    min_history: Annotated[int, Field(gt=1)] = 48
    extreme_rank: Annotated[ExactDecimal, Field(gt=0, lt=Decimal("0.5"))] = Decimal("0.05")
    high_rank: Annotated[ExactDecimal, Field(gt=0, lt=Decimal("0.5"))] = Decimal("0.20")

    @model_validator(mode="after")
    def validate_ranks(self) -> Self:
        if self.min_history > self.history or not self.extreme_rank < self.high_rank:
            raise ValueError("min history <= history and extreme rank < high rank required")
        return self

    def band(self, rank: Decimal) -> str:
        if rank >= 1 - self.extreme_rank:
            return "extreme_high"
        if rank >= 1 - self.high_rank:
            return "high"
        if rank <= self.extreme_rank:
            return "extreme_low"
        if rank <= self.high_rank:
            return "low"
        return "typical"


def ranked_series(window: MetricWindow, config: ExtremeConfig) -> tuple[Decimal, ...]:
    values = window.values
    if config.transform == "level":
        return values
    return tuple(values[i] - values[i - config.lag] for i in range(config.lag, len(values)))


def latest_rank(series: tuple[Decimal, ...], config: ExtremeConfig) -> tuple[Decimal, int]:
    history = series[max(0, len(series) - 1 - config.history) : -1]
    if len(history) < config.min_history:
        raise WarmUp(f"{len(history)} prior values, {config.min_history} required")
    return midrank(series[-1], history), len(history)


def _extreme_rule(config: ExtremeConfig) -> Callable[[tuple[MetricWindow, ...]], Finding]:
    def rule(windows: tuple[MetricWindow, ...]) -> Finding:
        window = windows[0]
        series = ranked_series(window, config)
        rank, count = latest_rank(series, config)
        state = config.band(rank)
        label = window.metric if config.transform == "level" else f"{config.lag}-step change"
        return Finding(
            state=state,
            explanation=(
                f"{window.metric} {label} {series[-1]} ranks {rank:.3f} among {count} prior "
                f"values of the same series ({state}); relative to this sample only"
            ),
            measurements={
                "value": (series[-1], window.series.unit),
                "rank": (rank, "1"),
                "history_count": (Decimal(count), "count"),
            },
            strength=100 * abs(2 * rank - 1),
            margin=nearest_margin(
                rank,
                (
                    config.extreme_rank,
                    config.high_rank,
                    1 - config.high_rank,
                    1 - config.extreme_rank,
                ),
                Decimal(1),
            ),
        )

    return rule


def classify_extreme(window: MetricWindow, config: ExtremeConfig | None = None) -> MarketEvidence:
    """Relative extreme of any derivative metric in its own causal history."""

    config = config or ExtremeConfig()
    return classify_windows((window,), EXTREME, config, _extreme_rule(config), nature="inferred")


class LeverageConfig(_Config):
    """Proxy = OI x close / traded quote volume of the last ``turnover_steps`` candles.

    Unit: steps of turnover covered by the open notional (dimensionless ratio). It
    is not account leverage: margin, collateral and position sizes are unobserved.
    """

    turnover_steps: Annotated[int, Field(gt=0)] = 12
    history: Annotated[int, Field(gt=1)] = 200
    min_history: Annotated[int, Field(gt=1)] = 36
    elevated_rank: Annotated[ExactDecimal, Field(gt=Decimal("0.5"), lt=1)] = Decimal("0.80")

    @model_validator(mode="after")
    def validate_history(self) -> Self:
        if self.min_history > self.history:
            raise ValueError("minimum history exceeds the rank history")
        return self

    @property
    def rank(self) -> ExtremeConfig:
        return ExtremeConfig(history=self.history, min_history=self.min_history)

    @property
    def required(self) -> int:
        return self.turnover_steps + self.min_history


_LEVERAGE_LIMIT = (
    "estimated proxy (OI notional over trailing traded volume): not account leverage; "
    "margin, collateral and the leverage distribution are unobserved"
)


def leverage_proxy_series(
    open_interest: MetricWindow, close: MetricWindow, volume: MetricWindow, steps: int
) -> tuple[Decimal, ...]:
    count = min(len(open_interest.points), len(close.points), len(volume.points))
    oi, px, vol = (w.points[-count:] for w in (open_interest, close, volume))
    if any(not (a.at == b.at == c.at) for a, b, c in zip(oi, px, vol, strict=True)):
        raise ValueError("open interest, close and volume grids are not aligned")
    if count < steps:
        raise WarmUp(f"{count} aligned points, turnover needs {steps}")
    result = []
    for end in range(steps, count + 1):
        traded = sum((point.value for point in vol[end - steps : end]), Decimal(0))
        if not traded:
            raise ValueError("no traded volume in the turnover window")
        result.append(oi[end - 1].value * px[end - 1].value / traded)
    return tuple(result)


def _leverage_rule(config: LeverageConfig) -> Callable[[tuple[MetricWindow, ...]], Finding]:
    def rule(windows: tuple[MetricWindow, ...]) -> Finding:
        open_interest, close, volume = windows
        series = leverage_proxy_series(open_interest, close, volume, config.turnover_steps)
        rank, count = latest_rank(series, config.rank)
        if rank >= config.elevated_rank:
            state = "elevated"
        elif rank <= 1 - config.elevated_rank:
            state = "depressed"
        else:
            state = "typical"
        return Finding(
            state=state,
            explanation=(
                f"OI notional / {config.turnover_steps}-step traded quote volume "
                f"{series[-1]:.4f} ranks {rank:.3f} among {count} prior values ({state}); "
                f"{_LEVERAGE_LIMIT}"
            ),
            measurements={
                "proxy": (series[-1], "OI notional per trailing traded quote"),
                "rank": (rank, "1"),
                "history_count": (Decimal(count), "count"),
            },
            strength=100 * abs(2 * rank - 1),
            margin=nearest_margin(
                rank, (1 - config.elevated_rank, config.elevated_rank), Decimal(1)
            ),
            contradictions=(_LEVERAGE_LIMIT,),
        )

    return rule


def classify_leverage_proxy(
    open_interest: MetricWindow,
    close: MetricWindow,
    quote_volume: MetricWindow,
    config: LeverageConfig | None = None,
) -> MarketEvidence:
    """Declared leverage proxy relative to its own history (estimated)."""

    _require(open_interest, "open_interest")
    _require(close, "close")
    _require(quote_volume, "quote_volume")
    config = config or LeverageConfig()
    return classify_windows(
        align((open_interest, close, quote_volume)),
        LEVERAGE,
        config,
        _leverage_rule(config),
        nature="estimated",
    )


class ShiftConfig(_Config):
    """A metric shifts when its ``lag``-step change ranks in either outer tail."""

    lag: Annotated[int, Field(gt=0)] = 3
    tail: Annotated[ExactDecimal, Field(gt=0, lt=Decimal("0.5"))] = Decimal("0.05")
    history: Annotated[int, Field(gt=1)] = 288
    min_history: Annotated[int, Field(gt=1)] = 48
    min_simultaneous: Annotated[int, Field(gt=1)] = 2


def _shift_rule(config: ShiftConfig) -> Callable[[tuple[MetricWindow, ...]], Finding]:
    ranking = ExtremeConfig(
        transform="change",
        lag=config.lag,
        history=config.history,
        min_history=config.min_history,
        extreme_rank=config.tail,
        high_rank=(config.tail + Decimal("0.5")) / 2,
    )

    def rule(windows: tuple[MetricWindow, ...]) -> Finding:
        if len({window.points[-1].at for window in windows}) != 1:
            raise ValueError("shift windows are not aligned")
        shifted: list[str] = []
        measurements: dict[str, tuple[Decimal, str]] = {}
        for window in windows:
            rank, _ = latest_rank(ranked_series(window, ranking), ranking)
            measurements[f"{window.metric}_change_rank"] = (rank, "1")
            if rank <= config.tail or rank >= 1 - config.tail:
                shifted.append(window.metric)
        if len(shifted) >= config.min_simultaneous:
            state = "simultaneous_shift"
        elif shifted:
            state = "isolated_shift"
        else:
            state = "no_shift"
        measurements["shifted"] = (Decimal(len(shifted)), "count")
        return Finding(
            state=state,
            explanation=(
                f"{len(shifted)} of {len(windows)} metrics with a {config.lag}-step change in "
                f"the outer {config.tail} tails ({', '.join(shifted) or 'none'}); "
                "co-occurrence, not a common cause"
            ),
            measurements=measurements,
            strength=Decimal(100 * len(shifted)) / len(windows),
        )

    return rule


def classify_shift(
    windows: tuple[MetricWindow, ...], config: ShiftConfig | None = None
) -> MarketEvidence:
    """Simultaneous unusual changes across distinct derivative metrics."""

    config = config or ShiftConfig()
    if len(windows) < 2 or len({window.metric for window in windows}) != len(windows):
        raise ValueError("simultaneous shift needs at least two distinct metrics")
    return classify_windows(align(windows), SHIFT, config, _shift_rule(config), nature="inferred")
