"""Every registry entry names a callable and preserves its immutable definition."""

import importlib

import pytest

from quantcore.quantitative.derivatives_registry import REGISTRY

pytestmark = pytest.mark.synthetic


def test_registered_derivatives_functions_exist():
    for key, spec in REGISTRY.items():
        module, function = spec.implementation.split(".")
        implementation = importlib.import_module(f"quantcore.quantitative.{module}")
        assert callable(getattr(implementation, function)), key
        assert spec.version and spec.formula and spec.units and spec.coverage
    with pytest.raises(TypeError):
        REGISTRY["unknown"] = REGISTRY["funding"]
