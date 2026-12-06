"""Registry of strategy versions with deterministic evaluation order."""

import hashlib
import json
from collections.abc import Iterable

from quantcore.strategy.catalog import CATALOG
from quantcore.strategy.complementary import COMPLEMENTARY
from quantcore.strategy.contracts import StrategyDecision
from quantcore.strategy.engine import Strategy, StrategyContext, StrategyDefinition


class StrategyRegistry:
    """Unique (name, version) entries; order is priority, then name, then version."""

    def __init__(self, strategies: Iterable[Strategy] = ()) -> None:
        self._entries: dict[tuple[str, str], Strategy] = {}
        for strategy in strategies:
            self.register(strategy)

    def register(self, strategy: Strategy) -> None:
        definition = strategy.definition
        key = (definition.name, definition.version)
        if key in self._entries:
            raise ValueError(f"strategy already registered: {key[0]} v{key[1]}")
        self._entries[key] = strategy

    def get(self, name: str, version: str) -> Strategy:
        try:
            return self._entries[(name, version)]
        except KeyError:
            raise KeyError(f"unknown strategy: {name} v{version}") from None

    def strategies(self) -> tuple[Strategy, ...]:
        return tuple(
            sorted(
                self._entries.values(),
                key=lambda item: (
                    item.definition.priority,
                    item.definition.name,
                    item.definition.version,
                ),
            )
        )

    def definitions(self) -> tuple[StrategyDefinition, ...]:
        return tuple(item.definition for item in self.strategies())

    def fingerprint(self) -> str:
        """Hash of every registered identity, priority and parameter set."""

        payload = [
            [
                item.definition.name,
                item.definition.version,
                item.definition.priority,
                item.parameters_fingerprint(),
            ]
            for item in self.strategies()
        ]
        return hashlib.sha256(json.dumps(payload).encode()).hexdigest()

    def evaluate(self, context: StrategyContext) -> tuple[StrategyDecision, ...]:
        return tuple(item.evaluate(context) for item in self.strategies())


def default_registry() -> StrategyRegistry:
    """The four v1 reference strategies with their development defaults."""

    return StrategyRegistry(strategy() for strategy in CATALOG)


def catalog_registry(*, include_hypotheses: bool = False) -> StrategyRegistry:
    """F4.1 and F4.2 strategies with development defaults.

    Hypothesis strategies (consuming ``hypothesis`` evidence) join only on request.
    """

    strategies = [strategy() for strategy in (*CATALOG, *COMPLEMENTARY)]
    return StrategyRegistry(
        item for item in strategies if include_hypotheses or item.definition.maturity == "reference"
    )
