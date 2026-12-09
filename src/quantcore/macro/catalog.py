"""Declared datasets of the F8.1 macro layer; each is qualified against the source.

Series ids are those of FRED. Index and commodity series on FRED are third-party data
with licences that limit redistribution: they are kept for personal research and are
never republished. A *proxy* says what it stands for; a proxy is never the primary series.
"""

from quantcore.macro.contracts import DatasetSpec

# ``revises=False``: a daily market or policy series the source does not revise in a way that
# ALFRED serves as a usable vintage history (the full real-time request is refused). Its
# availability is then a declared premise (period + 1 day), never a measured vintage.
_PERSONAL = "FRED terms; personal non-commercial research, no redistribution"
_INDEX = "third-party index data on FRED (licensor restrictions); personal research only"


def _spec(**data: object) -> DatasetSpec:
    return DatasetSpec.model_validate(data)


DATASETS: tuple[DatasetSpec, ...] = (
    _spec(
        dataset_id="policy-rate-effective",
        series_id="DFF",
        revises=False,
        topic="rates",
        role="primary",
        unit="percent",
        frequency="daily",
        release_id=None,
        license_note=_PERSONAL,
        expected_title_part="Federal Funds",
    ),
    _spec(
        dataset_id="cpi-all-items",
        series_id="CPIAUCSL",
        topic="inflation",
        role="primary",
        unit="index 1982-84=100",
        frequency="monthly",
        release_id=10,
        license_note=_PERSONAL,
        expected_title_part="Consumer Price Index",
    ),
    _spec(
        dataset_id="payroll-total-nonfarm",
        series_id="PAYEMS",
        topic="employment",
        role="primary",
        unit="thousands of persons",
        frequency="monthly",
        release_id=50,
        license_note=_PERSONAL,
        expected_title_part="All Employees",
    ),
    _spec(
        dataset_id="unemployment-rate",
        series_id="UNRATE",
        topic="employment",
        role="primary",
        unit="percent",
        frequency="monthly",
        release_id=50,
        license_note=_PERSONAL,
        expected_title_part="Unemployment Rate",
    ),
    _spec(
        dataset_id="treasury-10y",
        series_id="DGS10",
        revises=False,
        topic="yields",
        role="primary",
        unit="percent",
        frequency="daily",
        license_note=_PERSONAL,
        expected_title_part="10-Year",
    ),
    _spec(
        dataset_id="treasury-2y",
        series_id="DGS2",
        revises=False,
        topic="yields",
        role="primary",
        unit="percent",
        frequency="daily",
        license_note=_PERSONAL,
        expected_title_part="2-Year",
    ),
    _spec(
        dataset_id="fed-balance-sheet",
        series_id="WALCL",
        topic="liquidity",
        role="proxy",
        proxy_for="global liquidity (one central bank only)",
        unit="millions of USD",
        frequency="weekly",
        license_note=_PERSONAL,
        expected_title_part="Total Assets",
    ),
    _spec(
        dataset_id="us-m2",
        series_id="M2SL",
        topic="liquidity",
        role="proxy",
        proxy_for="global liquidity (US money stock only)",
        unit="billions of USD",
        frequency="monthly",
        license_note=_PERSONAL,
        expected_title_part="M2",
    ),
    _spec(
        dataset_id="usd-broad-index",
        series_id="DTWEXBGS",
        topic="dollar",
        role="proxy",
        proxy_for="DXY (different basket and weights)",
        unit="index Jan 2006=100",
        frequency="daily",
        license_note=_PERSONAL,
        expected_title_part="Dollar Index",
    ),
    _spec(
        dataset_id="vix-close",
        series_id="VIXCLS",
        revises=False,
        topic="volatility",
        role="primary",
        unit="index",
        frequency="daily",
        license_note=_INDEX,
        expected_title_part="VIX",
    ),
    _spec(
        dataset_id="sp500-close",
        series_id="SP500",
        revises=False,
        topic="equity",
        role="primary",
        unit="index",
        frequency="daily",
        license_note=_INDEX,
        expected_title_part="S&P 500",
    ),
    _spec(
        dataset_id="nasdaq-composite-close",
        series_id="NASDAQCOM",
        revises=False,
        topic="equity",
        role="proxy",
        proxy_for="Nasdaq (Composite, not the Nasdaq-100)",
        unit="index",
        frequency="daily",
        license_note=_INDEX,
        expected_title_part="NASDAQ",
    ),
    _spec(
        dataset_id="wti-crude",
        series_id="DCOILWTICO",
        topic="oil",
        role="primary",
        unit="USD per barrel",
        frequency="daily",
        license_note=_PERSONAL,
        expected_title_part="West Texas",
    ),
    _spec(
        dataset_id="gold-london-pm",
        series_id="GOLDPMGBD228NLBM",
        topic="gold",
        role="primary",
        unit="USD per troy ounce",
        frequency="daily",
        license_note=_INDEX,
        expected_title_part="Gold",
    ),
)

BY_ID = {spec.dataset_id: spec for spec in DATASETS}
