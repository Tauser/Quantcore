"""Exercise the public feature CLI against synthetic requests and temporary SQLite files."""

import json
import sqlite3
import subprocess
import sys
from collections.abc import Mapping
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.feature_store import MAX_PAGE_SIZE
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.quantitative.indicators import IndicatorWindow

pytestmark = pytest.mark.synthetic
_SERIES = {
    "venue": "fixture",
    "market": "spot",
    "instrument": "fixture-境",
    "source": "test",
    "dataset": "close",
    "version": "1",
    "unit": "BBB",
}


def _cli(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "quantcore.quantitative.feature_cli", *map(str, args)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )


def _output(*args: str | Path) -> dict[str, Any]:
    result = _cli(*args)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    return json.loads(result.stdout)


def _error(*args: str | Path, message: str) -> str:
    result = _cli(*args)
    assert result.returncode == 2
    assert result.stdout == ""
    assert message in result.stderr
    assert "Traceback" not in result.stderr
    return result.stderr


def _request(
    path: Path, *, value: str | float = "4.000", series: Mapping[str, str] = _SERIES
) -> Path:
    path.write_text(
        json.dumps(
            {
                "series": dict(series),
                "samples": [
                    {
                        "end_at": f"2026-01-01T00:00:0{second}Z",
                        "available_at": f"2026-01-01T00:00:0{second}Z",
                        "value": observed,
                        "reference": f"sample-{second}",
                    }
                    for second, observed in ((1, "2.0"), (2, value))
                ],
                "as_of": "2026-01-01T00:00:03Z",
                "window_end": "2026-01-01T00:00:02Z",
                "parameters": {"window_size": 2, "min_samples": 2, "step": "PT1S"},
                "metrics": ["mean", "normalization_min_max"],
                "complete_revision_set": True,
            }
        ),
        encoding="utf-8",
    )
    return path


def test_cli_catalog_and_definition() -> None:
    catalog = _output("catalog")
    assert "mean" in catalog["statistics"]
    assert "normalization_min_max" in catalog["normalizations"]
    mean = _output("definition", "mean")
    assert mean["id"] == "mean"
    assert mean["formula"] == "sum(x)/n"
    definition = _output("definition", "normalization_min_max")
    assert definition["id"] == "normalization_min_max"
    assert definition["version"] == "1"
    assert definition["unit_rule"] == "dimensionless"
    _error("definition", "unregistered", message="registered statistics or normalizations")


@pytest.mark.parametrize(
    ("identifier", "field", "expected"),
    [
        ("statistics.mean", "formula", "sum(x)/n"),
        ("normalizations.normalization_min_max", "unit_rule", "dimensionless"),
        ("indicators.parabolic_sar", "defaults", [["step", "0.02"], ["maximum", "0.2"]]),
        ("orderflow.trade_flow", "inputs", ["trades"]),
        ("derivatives.open_interest", "unit", "base and published quote"),
    ],
)
def test_cli_definition_by_qualified_id_and_version(
    identifier: str, field: str, expected: object
) -> None:
    definition = _output("definition", identifier, "--version", "1")
    assert definition["id"] == identifier
    assert definition["version"] == "1"
    assert definition["source"] == identifier.split(".")[0]
    assert definition[field] == expected


def test_cli_definition_rejects_missing_or_unknown_exact_version() -> None:
    _error("definition", "statistics.mean", message="qualified feature IDs require --version")
    for identifier, version in (
        ("statistics.mean", "01"),
        ("statistics.missing", "1"),
        ("mean", "1"),
    ):
        _error("definition", identifier, "--version", version, message="unknown feature version")


def test_cli_calculate_store_retry_get_page_diagnostic_and_reproduce(tmp_path: Path) -> None:
    first_request = _request(tmp_path / "first.json")
    second_request = _request(tmp_path / "second.json", value="8")
    unsaved_request = _request(tmp_path / "unsaved.json", value="10")
    series = tmp_path / "series.json"
    series.write_text(json.dumps(_SERIES), encoding="utf-8")
    db = tmp_path / "features.db"

    unsaved = _output("snapshot", unsaved_request)
    _error("get", db, unsaved["identity"], message="database file does not exist")
    assert not db.exists()

    first = _output("snapshot", first_request, "--store", db)
    assert first["features"][0]["value"] == "3"
    assert first["features"][1]["value"] == "1"
    assert _output("snapshot", first_request, "--store", db) == first
    second = _output("snapshot", second_request, "--store", db)
    assert _output("get", db, first["identity"]) == first
    _error("get", db, unsaved["identity"], message="identity was not found")

    assert _output("page", db, series, "--limit", "1") == {
        "snapshots": [first],
        "next_cursor": first["identity"],
    }
    assert _output("page", db, series, "--after", first["identity"]) == {
        "snapshots": [second],
        "next_cursor": None,
    }
    summary = _output("diagnostic", db, first["identity"])
    assert summary["identity"] == first["identity"]
    assert summary["features"][0]["quality"] == "valid"
    assert summary["features"][0]["valid_count"] == summary["features"][0]["expected_count"] == 2
    assert summary["features"][0]["references"] == ["sample-1", "sample-2"]

    assert _output("reproduce", db, first["identity"], first_request) == first
    _error("reproduce", db, first["identity"], second_request, message="differs")
    _error("page", db, series, "--after", "invalid-id", message="cursor does not identify")
    _error(
        "page", db, series, "--limit", str(MAX_PAGE_SIZE + 1), message="limit must be an integer"
    )
    _error("page", db, series, "--limit", "1.5", message="invalid int value")


def test_cli_reproduction_compares_contents_even_when_identity_matches(tmp_path: Path) -> None:
    path = _request(tmp_path / "request.json")
    db = tmp_path / "features.db"
    snapshot = _output("snapshot", path, "--store", db)
    snapshot["features"][0]["references"] = ["divergent"]
    with closing(sqlite3.connect(db, autocommit=False)) as conn, conn:
        conn.execute(
            "UPDATE feature_snapshots_v1 SET payload = ? WHERE identity = ?",
            (json.dumps(snapshot), snapshot["identity"]),
        )
    _error("reproduce", db, snapshot["identity"], path, message="differs")


def test_cli_invalid_request_rejects_external_values_without_echo(tmp_path: Path) -> None:
    path = _request(tmp_path / "invalid.json", value=4.25)
    db = tmp_path / "features.db"
    stderr = _error("snapshot", path, "--store", db, message="samples.1.value")
    assert "4.25" not in stderr
    assert not db.exists()
    _error("snapshot", tmp_path / "missing.json", message="missing.json")


def test_cli_bundle_composes_existing_results_and_validates_export(tmp_path: Path) -> None:
    snapshot = _output("snapshot", _request(tmp_path / "request.json"))
    end = datetime(2026, 1, 1, tzinfo=UTC)
    step = timedelta(seconds=5)
    cutoff = end + timedelta(seconds=3)
    series = SeriesId.model_validate(_SERIES | {"dataset": "ohlcv"})
    indicator = IndicatorWindow("sma", series, step, parameters={"period": 1}).advance(
        IndicatorBar(
            open_at=end - step,
            end_at=end,
            available_at=end,
            open=Decimal(3),
            high=Decimal(3),
            low=Decimal(3),
            close=Decimal(3),
            base_volume=Decimal(1),
            reference="ohlcv-example",
        ),
        as_of=cutoff,
    )
    entries = [
        {"timeframe": "1s", "result": snapshot},
        {"timeframe": "5s", "result": indicator.model_dump(mode="json")},
    ]
    input_path = tmp_path / "bundle-input.json"
    input_path.write_text(
        json.dumps({"as_of": snapshot["as_of"], "entries": entries}), encoding="utf-8"
    )
    bundle = _output("bundle", input_path)
    assert bundle["as_of"] == snapshot["as_of"]
    assert bundle["version"] == "1"
    assert len(bundle["identity"]) == 64
    assert sorted(bundle["entries"], key=lambda entry: entry["timeframe"]) == entries

    exported = tmp_path / "bundle.json"
    exported.write_text(json.dumps(bundle), encoding="utf-8")
    assert _output("bundle", exported, "--validate") == bundle
    db = tmp_path / "bundle.db"
    assert _output("bundle", exported, "--validate", "--store", db) == bundle
    assert _output("bundle-get", db, bundle["identity"]) == bundle
    exported.write_text(json.dumps(bundle | {"identity": "invalid"}), encoding="utf-8")
    should_stay_absent = tmp_path / "invalid.db"
    _error(
        "bundle",
        exported,
        "--validate",
        "--store",
        should_stay_absent,
        message="identity does not match",
    )
    assert not should_stay_absent.exists()

    input_path.write_text(
        json.dumps({"as_of": end.isoformat(), "entries": entries}), encoding="utf-8"
    )
    _error("bundle", input_path, message="same cutoff")


def test_cli_bundle_storage_is_selective_and_paginates_instrument_scope(tmp_path: Path) -> None:
    def request(name: str, *, value: str, instrument: str = _SERIES["instrument"]) -> Path:
        snapshot = _output(
            "snapshot",
            _request(
                tmp_path / f"snapshot-{name}.json",
                value=value,
                series=_SERIES | {"instrument": instrument},
            ),
        )
        path = tmp_path / f"bundle-{name}.json"
        path.write_text(
            json.dumps(
                {
                    "as_of": snapshot["as_of"],
                    "entries": [{"timeframe": "1s", "result": snapshot}],
                }
            ),
            encoding="utf-8",
        )
        return path

    db = tmp_path / "bundles.db"
    first_request = request("first", value="4")
    unsaved = _output("bundle", first_request)
    _error("bundle-get", db, unsaved["identity"], message="bundle database file does not exist")
    assert not db.exists()

    first = _output("bundle", first_request, "--store", db)
    other = _output("bundle", request("other", value="6", instrument="other"), "--store", db)
    second = _output("bundle", request("second", value="8"), "--store", db)
    assert _output("bundle", first_request, "--store", db) == first == unsaved
    assert _output("bundle-get", db, second["identity"]) == second
    _error("bundle-get", db, "unknown", message="bundle identity was not found")

    scope = (
        "--venue",
        _SERIES["venue"],
        "--market",
        _SERIES["market"],
        "--instrument",
        _SERIES["instrument"],
    )
    assert _output("bundle-page", db, *scope, "--limit", "1") == {
        "bundles": [first],
        "next_cursor": first["identity"],
    }
    assert _output("bundle-page", db, *scope, "--after", first["identity"]) == {
        "bundles": [second],
        "next_cursor": None,
    }
    assert _output("bundle-page", db, *scope[:-1], "other") == {
        "bundles": [other],
        "next_cursor": None,
    }
    _error(
        "bundle-page", db, *scope, "--after", other["identity"], message="cursor does not identify"
    )
    _error(
        "bundle-page",
        db,
        *scope,
        "--limit",
        str(MAX_PAGE_SIZE + 1),
        message="limit must be an integer",
    )
