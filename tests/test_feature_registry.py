"""Catalog provenance and synthetic dependency graph invariants."""

import pytest

from quantcore.quantitative import derivatives_registry, indicators, metrics, orderflow
from quantcore.quantitative.feature_normalization import NORMALIZATIONS
from quantcore.quantitative.feature_registry import (
    FEATURE_REGISTRY,
    FeatureDefinition,
    FeatureRegistry,
    source_catalog,
)

pytestmark = pytest.mark.synthetic


def test_catalog_preserves_all_source_ids_and_versions() -> None:
    sources = {
        "statistics": metrics.REGISTRY,
        "indicators": indicators.REGISTRY,
        "orderflow": orderflow.REGISTRY,
        "derivatives": derivatives_registry.REGISTRY,
        "normalizations": NORMALIZATIONS,
    }
    assert source_catalog() == {group: tuple(sorted(source)) for group, source in sources.items()}
    assert set(FEATURE_REGISTRY.definitions) == {
        (f"{group}.{name}", spec.version)
        for group, source in sources.items()
        for name, spec in source.items()
    }


def test_statistics_and_normalizations_preserve_formula_metadata() -> None:
    for group, source in (("statistics", metrics.REGISTRY), ("normalizations", NORMALIZATIONS)):
        for name, spec in source.items():
            definition = FEATURE_REGISTRY.definitions[(f"{group}.{name}", spec.version)]
            assert definition.source == group
            assert definition.family == spec.family
            assert definition.formula == spec.formula
            assert definition.parameters == spec.parameters
            assert definition.unit_rule == spec.unit_rule
            assert definition.min_samples == spec.min_samples
            assert definition.inputs == spec.inputs
            assert definition.quality == spec.quality
            assert definition.method == spec.method
            assert definition.unit is None


def test_source_specific_metadata_is_preserved_without_filling_gaps() -> None:
    for name, indicator in indicators.REGISTRY.items():
        definition = FEATURE_REGISTRY.definitions[(f"indicators.{name}", indicator.version)]
        assert definition.formula == indicator.formula
        assert definition.defaults == tuple(indicator.defaults.items())
        assert definition.outputs == tuple(indicator.outputs.items())
        assert definition.output_type is None
    for name, flow in orderflow.REGISTRY.items():
        definition = FEATURE_REGISTRY.definitions[(f"orderflow.{name}", flow.version)]
        assert definition.inputs == (flow.source,)
        assert definition.measures == flow.measures
        assert definition.formula is None
        assert definition.parameters is None
        assert definition.outputs is None
    for name, derivative in derivatives_registry.REGISTRY.items():
        definition = FEATURE_REGISTRY.definitions[(f"derivatives.{name}", derivative.version)]
        assert definition.formula == derivative.formula
        assert definition.unit == derivative.units
        assert definition.coverage == derivative.coverage
        assert definition.implementation == derivative.implementation

    for definition in FEATURE_REGISTRY.definitions.values():
        if definition.source in ("statistics", "indicators"):
            assert definition.dependencies == ()
        elif definition.source == "normalizations":
            parent = "statistics.zscore" if definition.id.endswith("_zscore") else "statistics.mean"
            assert definition.dependencies == ((parent, "1"),)
        elif definition.id == "orderflow.compare_book":
            assert definition.dependencies == (("orderflow.analyze_book", "1"),)
        elif definition.id == "orderflow.compare_observed_flow":
            assert definition.dependencies == (
                ("orderflow.compare_book", "1"),
                ("orderflow.trade_flow", "1"),
            )
        elif definition.source == "orderflow" or definition.id in (
            "derivatives.open_interest",
            "derivatives.funding",
            "derivatives.long_short",
            "derivatives.liquidations",
            "derivatives.price_basis",
        ):
            assert definition.dependencies == ()
        else:
            assert definition.dependencies is None
        assert definition.timeframes is None
        assert definition.frequency is None
        assert definition.causal_policy is None


def test_undeclared_dependency_prevents_partial_evaluation() -> None:
    unknown = FeatureDefinition("unknown", "1", "test")
    explicit = FeatureDefinition("explicit", "1", "test", dependencies=())
    registry = FeatureRegistry((unknown, explicit))
    calls: list[str] = []

    def compute(definition: FeatureDefinition, deps: tuple[int, ...]) -> int:
        calls.append(definition.id)
        return len(deps)

    with pytest.raises(ValueError, match="undeclared dependencies"):
        registry.evaluate((("explicit", "1"), ("unknown", "1")), compute)
    assert calls == []


def test_dependencies_bind_to_exact_version_and_evaluate_once() -> None:
    old = FeatureDefinition("test.base", "1", "test", dependencies=())
    new = FeatureDefinition("test.base", "2", "test", dependencies=())
    left = FeatureDefinition("test.left", "1", "test", dependencies=((new.id, "2"),))
    right = FeatureDefinition("test.right", "1", "test", dependencies=((new.id, "2"),))
    registry = FeatureRegistry((old, new, left, right))
    calls: list[tuple[str, str]] = []

    def compute(definition: FeatureDefinition, deps: tuple[int, ...]) -> int:
        calls.append((definition.id, definition.version))
        return sum(deps) + int(definition.version)

    assert registry.evaluate(((right.id, "1"), (left.id, "1")), compute) == (3, 3)
    assert calls == [(new.id, "2"), (right.id, "1"), (left.id, "1")]
    with pytest.raises(ValueError, match="unknown feature version"):
        FeatureRegistry((old, left))
    with pytest.raises(ValueError, match="duplicate feature"):
        FeatureRegistry((old, old))


@pytest.mark.parametrize(("identifier", "version"), [("", "1"), ("test", " "), ("test ", "2")])
def test_invalid_feature_keys_are_rejected(identifier: str, version: str) -> None:
    with pytest.raises(ValueError, match="ID and version"):
        FeatureDefinition(identifier, version, "test")


def test_namespacing_and_dependency_keys_are_validated() -> None:
    with pytest.raises(ValueError, match="qualified by its source"):
        FeatureDefinition("statistics.", "1", "location", source="statistics")
    with pytest.raises(ValueError, match="ID and version"):
        FeatureDefinition("child", "1", "test", dependencies=(("parent", " "),))
    with pytest.raises(ValueError, match="dependencies must be unique"):
        FeatureDefinition("child", "1", "test", dependencies=(("parent", "1"), ("parent", "1")))
