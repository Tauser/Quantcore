"""Versioned feature definitions and dependency validation."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from itertools import chain
from types import MappingProxyType
from typing import Literal

from quantcore.quantitative import derivatives_registry, indicators, metrics, orderflow
from quantcore.quantitative.feature_normalization import NORMALIZATIONS
from quantcore.quantitative.indicator_types import Parameter

type FeatureKey = tuple[str, str]
type CatalogSource = Literal[
    "statistics", "indicators", "orderflow", "derivatives", "normalizations"
]


@dataclass(frozen=True, slots=True)
class FeatureDefinition:
    """Metadata from a source or an explicitly declared graph definition.

    None means the metadata was not declared. An empty tuple means the source
    explicitly declares no entries for the field.
    """

    id: str
    version: str
    family: str
    formula: str | None = None
    parameters: tuple[str, ...] | None = None
    dependencies: tuple[FeatureKey, ...] | None = None
    output_type: str | None = None
    unit: str | None = None
    timeframes: tuple[str, ...] | None = None
    warm_up: str | None = None
    frequency: str | None = None
    quality: str | None = None
    nature: str | None = None
    causal_policy: str | None = None
    source: CatalogSource | None = None
    unit_rule: str | None = None
    min_samples: int | None = None
    inputs: tuple[str, ...] | None = None
    defaults: tuple[tuple[str, Parameter], ...] | None = None
    outputs: tuple[tuple[str, str], ...] | None = None
    measures: tuple[str, ...] | None = None
    coverage: str | None = None
    implementation: str | None = None
    method: str | None = None

    def __post_init__(self) -> None:
        if not _valid_key((self.id, self.version)):
            raise ValueError(
                "feature requires a nonblank ID and version without surrounding spaces"
            )
        if self.source is not None:
            namespace, _, source_id = self.id.partition(".")
            if namespace != self.source or not _valid_key((source_id, self.version)):
                raise ValueError("catalog feature ID must be qualified by its source")
        texts = (
            self.family,
            self.formula,
            self.output_type,
            self.unit,
            self.warm_up,
            self.frequency,
            self.quality,
            self.nature,
            self.causal_policy,
            self.unit_rule,
            self.coverage,
            self.implementation,
            self.method,
        )
        if any(not text.strip() for text in texts if text is not None):
            raise ValueError("feature metadata must be nonblank")
        dependencies = self.dependencies or ()
        if any(not _valid_key(dep) for dep in dependencies):
            raise ValueError("dependencies require an ID and version")
        if len(set(dependencies)) != len(dependencies):
            raise ValueError("feature dependencies must be unique")


def _valid_key(key: FeatureKey) -> bool:
    return len(key) == 2 and all(
        isinstance(value, str) and value and value == value.strip() for value in key
    )


class FeatureRegistry:
    def __init__(self, definitions: Iterable[FeatureDefinition]) -> None:
        entries: dict[FeatureKey, FeatureDefinition] = {}
        for definition in definitions:
            key = (definition.id, definition.version)
            if key in entries:
                raise ValueError(f"duplicate feature: {key}")
            entries[key] = definition
        self._entries: Mapping[FeatureKey, FeatureDefinition] = MappingProxyType(entries)
        self.order(tuple(entries))

    @property
    def definitions(self) -> Mapping[FeatureKey, FeatureDefinition]:
        return self._entries

    def order(self, selected: Iterable[FeatureKey]) -> tuple[FeatureDefinition, ...]:
        """Return a topological order of the declared dependencies."""
        result: list[FeatureDefinition] = []
        temporary: set[FeatureKey] = set()
        permanent: set[FeatureKey] = set()

        def visit(key: FeatureKey) -> None:
            if key in permanent:
                return
            if key in temporary:
                raise ValueError(f"cyclic feature dependency: {key}")
            if key not in self._entries:
                raise ValueError(f"unknown feature version: {key}")
            temporary.add(key)
            definition = self._entries[key]
            for dependency in definition.dependencies or ():
                visit(dependency)
            temporary.remove(key)
            permanent.add(key)
            result.append(definition)

        for key in selected:
            visit(key)
        return tuple(result)

    def evaluate[T](
        self,
        selected: tuple[FeatureKey, ...],
        compute: Callable[[FeatureDefinition, tuple[T, ...]], T],
    ) -> tuple[T, ...]:
        """Evaluate a dependency closure once per node, returning selected results in order."""
        if not selected or len(set(selected)) != len(selected):
            raise ValueError("select unique features")
        ordered = self.order(selected)
        if any(definition.dependencies is None for definition in ordered):
            raise ValueError("cannot evaluate features with undeclared dependencies")
        results: dict[FeatureKey, T] = {}
        for definition in ordered:
            key = (definition.id, definition.version)
            results[key] = compute(
                definition, tuple(results[dep] for dep in definition.dependencies or ())
            )
        return tuple(results[key] for key in selected)


def _metric_definition(
    source: CatalogSource, name: str, spec: metrics.MetricSpec
) -> FeatureDefinition:
    if name != spec.id:
        raise ValueError("metric registry key differs from its definition ID")
    return FeatureDefinition(
        id=f"{source}.{name}",
        version=spec.version,
        family=spec.family,
        formula=spec.formula,
        parameters=spec.parameters,
        dependencies=(
            (("statistics.zscore" if name == "normalization_zscore" else "statistics.mean", "1"),)
            if source == "normalizations"
            else ()
        ),
        output_type="decimal",
        quality=spec.quality,
        source=source,
        unit_rule=spec.unit_rule,
        min_samples=spec.min_samples,
        inputs=spec.inputs,
        method=spec.method,
    )


_ORDERFLOW_DEPENDENCIES: dict[FeatureKey, tuple[FeatureKey, ...]] = {
    ("orderflow.trade_flow", "1"): (),
    ("orderflow.cumulative_volume_delta", "1"): (),
    ("orderflow.volume_profile", "1"): (),
    ("orderflow.analyze_book", "1"): (),
    ("orderflow.estimate_execution", "1"): (),
    ("orderflow.compare_book", "1"): (("orderflow.analyze_book", "1"),),
    ("orderflow.compare_observed_flow", "1"): (
        ("orderflow.compare_book", "1"),
        ("orderflow.trade_flow", "1"),
    ),
}


FEATURE_REGISTRY = FeatureRegistry(
    chain(
        (_metric_definition("statistics", name, spec) for name, spec in metrics.REGISTRY.items()),
        (
            FeatureDefinition(
                id=f"indicators.{name}",
                version=spec.version,
                family="indicators",
                formula=spec.formula,
                parameters=tuple(spec.defaults),
                source="indicators",
                dependencies=(),
                defaults=tuple(spec.defaults.items()),
                outputs=tuple(spec.outputs.items()),
            )
            for name, spec in indicators.REGISTRY.items()
        ),
        (
            FeatureDefinition(
                id=f"orderflow.{name}",
                version=spec.version,
                family="orderflow",
                source="orderflow",
                dependencies=_ORDERFLOW_DEPENDENCIES.get((f"orderflow.{name}", spec.version)),
                inputs=(spec.source,),
                measures=spec.measures,
            )
            for name, spec in orderflow.REGISTRY.items()
        ),
        (
            FeatureDefinition(
                id=f"derivatives.{name}",
                version=spec.version,
                family="derivatives",
                formula=spec.formula,
                unit=spec.units,
                source="derivatives",
                dependencies=()
                if name in ("open_interest", "funding", "long_short", "liquidations", "price_basis")
                else None,
                coverage=spec.coverage,
                implementation=spec.implementation,
            )
            for name, spec in derivatives_registry.REGISTRY.items()
        ),
        (_metric_definition("normalizations", name, spec) for name, spec in NORMALIZATIONS.items()),
    )
)


def source_catalog() -> dict[str, tuple[str, ...]]:
    """Return unqualified IDs grouped by source for the CLI catalog."""
    grouped: dict[str, set[str]] = {}
    for definition in FEATURE_REGISTRY.definitions.values():
        source = definition.source
        assert source is not None
        grouped.setdefault(source, set()).add(definition.id.removeprefix(f"{source}."))
    return {source: tuple(sorted(names)) for source, names in grouped.items()}
