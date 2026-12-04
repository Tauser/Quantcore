"""Inspect the feature catalog and calculate, store, reproduce or compose selected snapshots."""

import argparse
import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.quantitative.contracts import MetricParameters, Sample, SeriesId
from quantcore.quantitative.feature_bundle import FeatureBundle, FeatureBundleEntry
from quantcore.quantitative.feature_bundle_store import SQLiteFeatureBundleStore
from quantcore.quantitative.feature_engine import FeatureEngine, FeatureSnapshot
from quantcore.quantitative.feature_normalization import NORMALIZATIONS
from quantcore.quantitative.feature_registry import (
    FEATURE_REGISTRY,
    FeatureDefinition,
    source_catalog,
)
from quantcore.quantitative.feature_store import MAX_PAGE_SIZE, SQLiteFeatureStore
from quantcore.quantitative.metrics import REGISTRY

_DEFINITION = TypeAdapter(FeatureDefinition)


class SnapshotRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    series: SeriesId
    samples: tuple[Sample, ...]
    as_of: UTCTimestamp
    window_end: UTCTimestamp
    parameters: MetricParameters
    metrics: tuple[str, ...]
    complete_revision_set: bool


class BundleRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    as_of: UTCTimestamp
    entries: tuple[FeatureBundleEntry, ...]


def _calculate_snapshot(path: Path) -> FeatureSnapshot:
    request = SnapshotRequest.model_validate_json(path.read_bytes())
    try:
        return FeatureEngine().snapshot(
            series=request.series,
            samples=request.samples,
            as_of=request.as_of,
            window_end=request.window_end,
            parameters=request.parameters,
            metrics=request.metrics,
            complete_revision_set=request.complete_revision_set,
        )
    except KeyError as exc:
        raise ValueError("request selects an unknown feature") from exc


def _existing_store(path: Path) -> SQLiteFeatureStore:
    if not path.is_file():
        raise ValueError("snapshot database file does not exist")
    return SQLiteFeatureStore(path)


def _stored_snapshot(path: Path, identity: str) -> FeatureSnapshot:
    snapshot = _existing_store(path).get(identity)
    if snapshot is None:
        raise ValueError("snapshot identity was not found")
    return snapshot


def _existing_bundle_store(path: Path) -> SQLiteFeatureBundleStore:
    if not path.is_file():
        raise ValueError("bundle database file does not exist")
    return SQLiteFeatureBundleStore(path)


def _diagnostic(snapshot: FeatureSnapshot) -> dict[str, object]:
    summary = snapshot.model_dump(mode="json", exclude={"features"})
    summary["features"] = [
        feature.model_dump(
            mode="json",
            include={
                "metric_id",
                "metric_version",
                "window_start",
                "available_at",
                "quality",
                "valid_count",
                "expected_count",
                "references",
            },
        )
        for feature in snapshot.features
    ]
    return summary


def _run(args: argparse.Namespace) -> object:
    if args.command == "catalog":
        return source_catalog()
    if args.command == "definition":
        if args.version is not None:
            definition = FEATURE_REGISTRY.definitions.get((args.metric, args.version))
            if definition is None:
                raise ValueError("unknown feature version for the supplied ID")
            return _DEFINITION.dump_python(definition, mode="json")
        if "." in args.metric:
            raise ValueError("qualified feature IDs require --version")
        spec = REGISTRY.get(args.metric) or NORMALIZATIONS.get(args.metric)
        if spec is None:
            raise ValueError(
                "definition is available only for registered statistics or normalizations"
            )
        return asdict(spec)
    if args.command == "snapshot":
        calculated = _calculate_snapshot(args.request)
        if args.store is not None:
            SQLiteFeatureStore(args.store).save(calculated)
        return calculated.model_dump(mode="json")
    if args.command == "bundle":
        payload = args.request.read_bytes()
        if args.validate:
            bundle = FeatureBundle.model_validate_json(payload)
        else:
            request = BundleRequest.model_validate_json(payload)
            bundle = FeatureBundle.build(as_of=request.as_of, entries=request.entries)
        if args.store is not None:
            SQLiteFeatureBundleStore(args.store).save(bundle)
        return bundle.model_dump(mode="json")
    if args.command == "bundle-get":
        stored_bundle = _existing_bundle_store(args.database).get(args.identity)
        if stored_bundle is None:
            raise ValueError("bundle identity was not found")
        return stored_bundle.model_dump(mode="json")
    if args.command == "bundle-page":
        bundle_page = _existing_bundle_store(args.database).page(
            venue=args.venue,
            market=args.market,
            instrument=args.instrument,
            limit=args.limit,
            after=args.after,
        )
        return {
            "bundles": [bundle.model_dump(mode="json") for bundle in bundle_page.bundles],
            "next_cursor": bundle_page.next_cursor,
        }
    if args.command == "page":
        series = SeriesId.model_validate_json(args.series.read_bytes())
        page = _existing_store(args.database).page(series, limit=args.limit, after=args.after)
        return {
            "snapshots": [snapshot.model_dump(mode="json") for snapshot in page.snapshots],
            "next_cursor": page.next_cursor,
        }

    stored = _stored_snapshot(args.database, args.identity)
    if args.command == "diagnostic":
        return _diagnostic(stored)
    if args.command == "reproduce" and _calculate_snapshot(args.request) != stored:
        raise ValueError("recomputed snapshot differs from stored snapshot")
    return stored.model_dump(mode="json")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("catalog", help="list feature IDs by source")
    define = commands.add_parser("definition", help="describe a registered feature")
    define.add_argument(
        "metric", help="qualified feature ID or legacy statistic or normalization ID"
    )
    define.add_argument("--version", help="exact version required for a qualified feature ID")
    calculate = commands.add_parser(
        "snapshot", help="calculate a snapshot from explicit JSON input"
    )
    calculate.add_argument("request", type=Path, help="snapshot request JSON file")
    calculate.add_argument("--store", type=Path, help="persist the result in this SQLite database")

    bundle = commands.add_parser("bundle", help="compose or validate existing feature results")
    bundle.add_argument(
        "request", type=Path, help="JSON file with as_of and entries of timeframe and result"
    )
    bundle.add_argument(
        "--validate", action="store_true", help="verify a previously exported bundle"
    )
    bundle.add_argument("--store", type=Path, help="persist the bundle in this SQLite database")

    bundle_get = commands.add_parser("bundle-get", help="read a stored bundle by identity")
    bundle_get.add_argument("database", type=Path, help="SQLite bundle database")
    bundle_get.add_argument("identity", help="stored bundle identity")

    bundle_page = commands.add_parser(
        "bundle-page", help="list stored bundles for one instrument in insertion order"
    )
    bundle_page.add_argument("database", type=Path, help="SQLite bundle database")
    bundle_page.add_argument("--venue", required=True, help="instrument venue")
    bundle_page.add_argument("--market", required=True, help="instrument market")
    bundle_page.add_argument("--instrument", required=True, help="instrument symbol")
    bundle_page.add_argument(
        "--limit", type=int, default=100, help=f"page size from 1 to {MAX_PAGE_SIZE}"
    )
    bundle_page.add_argument("--after", help="bundle identity from the last page's next_cursor")

    get = commands.add_parser("get", help="read a stored snapshot by identity")
    diagnose = commands.add_parser(
        "diagnostic", help="report stored quality, coverage and evidence"
    )
    reproduce = commands.add_parser("reproduce", help="verify a stored snapshot by recalculation")
    for command in (get, diagnose, reproduce):
        command.add_argument("database", type=Path, help="SQLite snapshot database")
        command.add_argument("identity", help="stored snapshot identity")
    reproduce.add_argument("request", type=Path, help="original snapshot request JSON file")

    page = commands.add_parser(
        "page", help="list stored snapshots for one series in insertion order"
    )
    page.add_argument("database", type=Path, help="SQLite snapshot database")
    page.add_argument("series", type=Path, help="series identity JSON file")
    page.add_argument("--limit", type=int, default=100, help=f"page size from 1 to {MAX_PAGE_SIZE}")
    page.add_argument("--after", help="snapshot identity from the last page's next_cursor")

    args = parser.parse_args()
    try:
        result = _run(args)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_context=False, include_url=False)
        details = "\n".join(
            f"{'.'.join(map(str, error['loc'])) or 'document'}: {error['msg']}" for error in errors
        )
        parser.error(details)
    except (OSError, ValueError, OverflowError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
