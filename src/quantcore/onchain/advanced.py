"""Advanced on-chain metrics: qualified or refused, never invented (F8.2).

Flows of miners and exchanges, reserves, MVRV, SOPR, NUPL, Realized Price and HODL Waves
all need more than block headers: the UTXO set with creation heights, the price at each
creation, and, for the flow and reserve metrics, a labelled map of addresses to entities.
No free provider with a verified licence and verified labels has been qualified, and a
home-made version would need a full node (UTXO set and spent outputs) and entity evidence
that this project does not hold. So each stays ``not_qualified`` with what it would need;
no value is computed, no address is labelled. Paid candidates are recorded for the record
and **not** contracted; their prices and terms were not verified here.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Candidate:
    provider: str
    covers: str
    cost_licence: str


@dataclass(frozen=True, slots=True)
class AdvancedMetric:
    name: str
    methodology: str
    data_needed: tuple[str, ...]
    entity_labels_needed: bool
    status: str
    reason: str
    candidates: tuple[Candidate, ...]


_PAID = (
    Candidate(
        "Glassnode",
        "on-chain indicators incl. MVRV, SOPR, NUPL, realized price, supply by age",
        "paid tiers; price and redistribution terms not verified here; not contracted",
    ),
    Candidate(
        "CryptoQuant",
        "exchange and miner flows, reserves, on-chain indicators",
        "paid tiers; price and redistribution terms not verified here; not contracted",
    ),
)
_UTXO = ("full UTXO set with creation height", "spent-output history", "price at creation time")
_NOT = "not_qualified"
_WHY = "no qualified free source and no own data sufficient for the method; value never invented"

ADVANCED: tuple[AdvancedMetric, ...] = (
    AdvancedMetric(
        "miner-flows",
        "coins moved from miner-attributed addresses",
        (*_UTXO, "miner entity labels"),
        True,
        _NOT,
        _WHY,
        _PAID,
    ),
    AdvancedMetric(
        "exchange-flows",
        "coins moved to or from exchange-attributed addresses",
        (*_UTXO, "exchange entity labels"),
        True,
        _NOT,
        _WHY,
        _PAID,
    ),
    AdvancedMetric(
        "exchange-reserves",
        "balances of exchange-attributed addresses",
        ("address balances", "exchange entity labels"),
        True,
        _NOT,
        _WHY,
        _PAID,
    ),
    AdvancedMetric("mvrv", "market value over realized value", _UTXO, False, _NOT, _WHY, _PAID),
    AdvancedMetric(
        "sopr",
        "spent output value at spend price over value at creation price",
        _UTXO,
        False,
        _NOT,
        _WHY,
        _PAID,
    ),
    AdvancedMetric(
        "nupl",
        "net unrealized profit/loss from market and realized value",
        _UTXO,
        False,
        _NOT,
        _WHY,
        _PAID,
    ),
    AdvancedMetric(
        "realized-price",
        "realized value divided by circulating supply",
        _UTXO,
        False,
        _NOT,
        _WHY,
        _PAID,
    ),
    AdvancedMetric(
        "hodl-waves", "supply grouped by age of last movement", _UTXO[:2], False, _NOT, _WHY, _PAID
    ),
)
BY_NAME = {metric.name: metric for metric in ADVANCED}
