"""Institutional and stablecoin flows: qualified sources or nothing (F8.3).

ETF flows, stablecoin issuance and redemption, institutional holdings and exchange
reserves are *quantities*, not news. Each needs a source with stated units and methodology.
None is qualified here, so none is computed. In particular a change in a stablecoin's supply
is not a flow to exchanges, and a change in an exchange's reserve balance is not a trade:
mixing them would invent a flow. Each entry says what would be needed.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class FlowDataset:
    name: str
    measures: str
    unit: str
    needed: tuple[str, ...]
    not_to_confuse_with: str
    status: str = "not_qualified"
    reason: str = "no source with verified units, methodology, licence and coverage qualified"


FLOWS: tuple[FlowDataset, ...] = (
    FlowDataset(
        "etf-net-flows",
        "daily creations minus redemptions of spot ETFs",
        "USD and units, per issuer, per day",
        ("issuer-published flow or AUM and share counts", "publication time", "licence"),
        "price-based estimates of flow",
    ),
    FlowDataset(
        "stablecoin-supply",
        "circulating supply of a stablecoin on each chain",
        "units of the stablecoin, per chain",
        ("issuer attestations or chain supply with the contract list", "chain coverage"),
        "flow to exchanges (a mint is not a deposit)",
    ),
    FlowDataset(
        "institutional-holdings",
        "holdings declared by an institution in a filing",
        "units and USD at the filing date",
        ("filing with its filing and period dates", "entity identity"),
        "current holdings (filings lag the period)",
    ),
    FlowDataset(
        "exchange-reserves",
        "balance of addresses attributed to an exchange",
        "units per asset",
        ("entity-attributed address list with evidence", "UTXO or account balances"),
        "net flow or selling pressure (a balance is not a flow)",
    ),
)
BY_NAME = {f.name: f for f in FLOWS}
