"""Frozen, verifiable datasets for causal replay (05.1).

A dataset is a manifest plus the ordered records a replay applies. Each record has
the instant it became knowable in the replay clock and how that instant is known:

- ``observed``: the durable commit time of a clock-qualified revision. Nothing else is
  observed; a backfill committed today is observed today, never on its candle date.
- ``reconstructed``: history rebuilt with a declared assumption (the latest final
  revision, assumed knowable ``delay`` after its close). It is never confirmatory.

One dataset has one knowledge mode, so a reconstructed history cannot pass as
observed. The manifest freezes universe, sources, versions, period, calendar,
coverage, gaps, exclusions and hashes; ``verify_dataset`` recomputes them from the
records and refuses any mismatch. Consumption policies of the earlier gates (Spot
blocked for confirmatory use in gate 1.6, USD-M ``research_only`` by ADR 0008, OKX
``research_only`` by ADR 0009) are applied as refusals for confirmatory datasets.
"""

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import CandleKey, ExactDecimal, UTCTimestamp
from quantcore.market_data.sqlite import SQLiteCandleStore, StoredConflict, StoredRevision
from quantcore.quantitative.indicator_types import IndicatorBar

type Knowledge = Literal["observed", "reconstructed"]
type Purpose = Literal["research", "confirmatory"]
type RecordKind = Literal["bar", "quarantine"]
_KIND_RANK = {"bar": 0, "quarantine": 1}
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)

# Versioned consumption policy (05.1/v1). A market not listed here is unqualified.
CONSUMPTION_POLICY: Mapping[tuple[str, str], str] = {
    ("binance", "spot"): "gate-1.6:spot_confirmatory_blocked",
    ("binance", "usdm"): "adr-0008:usdm_research_only",
    ("binance", "usd-m"): "adr-0008:usdm_research_only",
    ("okx", "spot"): "adr-0009:okx_research_only",
}
CONFIRMATORY_QUALIFIED: frozenset[tuple[str, str]] = frozenset()


def _step(timeframe: str) -> timedelta:
    units = {"s": 1, "m": 60, "h": 3_600, "d": 86_400, "w": 604_800}
    return timedelta(seconds=int(timeframe[:-1]) * units[timeframe[-1]])


class DatasetRefused(ValueError):
    """The dataset is unverifiable or ineligible for the requested use."""


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("text fields must be nonblank")
    return value


_Text = Annotated[str, AfterValidator(_nonblank)]


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class SeriesRef(BaseModel):
    """One candle series of the universe, normalized like ``CandleKey``."""

    model_config = _Frozen

    venue: str
    market: str
    symbol: str
    timeframe: str

    @model_validator(mode="after")
    def normalize(self) -> Self:
        normalized = (
            CandleKey.normalize_identifier(self.venue),
            CandleKey.normalize_identifier(self.market),
            CandleKey.normalize_symbol(self.symbol),
            CandleKey.normalize_timeframe(self.timeframe),
        )
        if normalized != self.key:
            raise ValueError("series identity must be given in normalized form")
        return self

    @property
    def key(self) -> tuple[str, str, str, str]:
        return self.venue, self.market, self.symbol, self.timeframe

    @property
    def step(self) -> timedelta:
        return _step(self.timeframe)

    @property
    def label(self) -> str:
        return ":".join(self.key)


class ReconstructionAssumption(BaseModel):
    """Declared knowledge delay for history that was not observed when it happened."""

    model_config = _Frozen

    delay: Annotated[timedelta, Field(ge=timedelta(0))]
    rationale: _Text


class DatasetSpec(BaseModel):
    """What the dataset must contain and how it may be used."""

    model_config = _Frozen

    name: _Text
    version: _Text
    source: _Text
    universe: Annotated[tuple[SeriesRef, ...], Field(min_length=1)]
    start: UTCTimestamp
    end: UTCTimestamp
    purpose: Purpose
    mode: Knowledge
    assumption: ReconstructionAssumption | None = None
    min_coverage: ExactDecimal = Decimal("0.95")
    calendar: Literal["crypto-utc-continuous/v1"] = "crypto-utc-continuous/v1"

    @model_validator(mode="after")
    def validate_spec(self) -> Self:
        if not self.start < self.end:
            raise ValueError("dataset period must be nonempty")
        if len({item.key for item in self.universe}) != len(self.universe):
            raise ValueError("universe series must be unique")
        if (self.mode == "reconstructed") != (self.assumption is not None):
            raise ValueError("reconstructed datasets need an assumption, observed ones none")
        if not 0 < self.min_coverage <= 1:
            raise ValueError("minimum coverage is a fraction in (0, 1]")
        for item in self.universe:
            if (self.end - self.start) % item.step:
                raise ValueError("dataset period must be a whole number of series steps")
        return self


class ReplayRecord(BaseModel):
    """One replay event: a bar revision or the quarantine of a conflicting candle."""

    model_config = _Frozen

    series: SeriesRef
    kind: RecordKind
    open_time: UTCTimestamp
    end_time: UTCTimestamp
    available_at: UTCTimestamp
    knowledge: Knowledge
    revision: Annotated[int, Field(ge=0)]
    bar: IndicatorBar | None = None
    reason: _Text | None = None

    @model_validator(mode="after")
    def validate_record(self) -> Self:
        if self.end_time - self.open_time != self.series.step:
            raise ValueError("record window must match the series step")
        if self.kind == "bar":
            bar = self.bar
            if bar is None or self.reason is not None:
                raise ValueError("a bar record carries a bar and no reason")
            if (bar.open_at, bar.end_at, bar.available_at) != (
                self.open_time,
                self.end_time,
                self.available_at,
            ):
                raise ValueError("bar times must match the record")
        elif self.bar is not None or self.reason is None:
            raise ValueError("a quarantine record carries a reason and no bar")
        return self

    def sort_key(self) -> tuple[datetime, tuple[str, ...], datetime, int, int]:
        """Availability first, then a stable tie-break independent of input order."""

        return (
            self.available_at,
            self.series.key,
            self.open_time,
            _KIND_RANK[self.kind],
            self.revision,
        )


class Exclusion(BaseModel):
    model_config = _Frozen

    reason: _Text
    count: Annotated[int, Field(gt=0)]


class Gap(BaseModel):
    """Missing candle windows ``[start, end)`` on the series grid."""

    model_config = _Frozen

    start: UTCTimestamp
    end: UTCTimestamp


class SeriesManifest(BaseModel):
    model_config = _Frozen

    series: SeriesRef
    sources: tuple[str, ...]
    expected: Annotated[int, Field(gt=0)]
    present: Annotated[int, Field(ge=0)]
    usable: Annotated[int, Field(ge=0)]
    gaps: tuple[Gap, ...]
    records: Annotated[int, Field(ge=0)]
    revisions: Annotated[int, Field(ge=0)]
    quarantined: Annotated[int, Field(ge=0)]
    exclusions: tuple[Exclusion, ...]
    first_available: UTCTimestamp | None
    last_available: UTCTimestamp | None
    max_knowledge_lag: timedelta | None
    records_hash: str


class DatasetManifest(BaseModel):
    """Frozen description of a dataset; its hash identifies the dataset."""

    model_config = _Frozen

    manifest_version: Literal["1"] = "1"
    spec: DatasetSpec
    policy: Literal["05.1/v1"] = "05.1/v1"
    series: tuple[SeriesManifest, ...]
    records_hash: str
    refusals: tuple[str, ...]

    @property
    def eligible(self) -> bool:
        return not self.refusals

    def manifest_hash(self) -> str:
        return _sha(self.model_dump_json())


@dataclass(frozen=True, slots=True)
class Dataset:
    manifest: DatasetManifest
    records: tuple[ReplayRecord, ...]

    @property
    def manifest_hash(self) -> str:
        return self.manifest.manifest_hash()


def _grid(spec: DatasetSpec, series: SeriesRef) -> list[datetime]:
    count = (spec.end - spec.start) // series.step
    return [spec.start + series.step * index for index in range(count)]


def _gaps(grid: Sequence[datetime], present: set[datetime], step: timedelta) -> tuple[Gap, ...]:
    gaps: list[Gap] = []
    start: datetime | None = None
    for opened in grid:
        if opened not in present and start is None:
            start = opened
        elif opened in present and start is not None:
            gaps.append(Gap(start=start, end=opened))
            start = None
    if start is not None:
        gaps.append(Gap(start=start, end=grid[-1] + step))
    return tuple(gaps)


def _records_hash(records: Iterable[ReplayRecord]) -> str:
    digest = hashlib.sha256()
    for record in records:
        digest.update(record.model_dump_json().encode())
        digest.update(b"\n")
    return digest.hexdigest()


def _summary(
    spec: DatasetSpec,
    series: SeriesRef,
    records: Sequence[ReplayRecord],
    exclusions: Counter[str],
    sources: Iterable[str],
) -> SeriesManifest:
    bars = [record for record in records if record.kind == "bar"]
    present = {record.open_time for record in bars}
    grid = _grid(spec, series)
    lags = [record.available_at - record.end_time for record in bars]
    quarantined = {r.open_time for r in records if r.kind == "quarantine"}
    return SeriesManifest(
        series=series,
        sources=tuple(sorted(set(sources))),
        expected=len(grid),
        present=len(present),
        usable=len(present - quarantined),
        gaps=_gaps(grid, present, series.step),
        records=len(records),
        revisions=len(bars) - len(present),
        quarantined=len(quarantined),
        exclusions=tuple(
            Exclusion(reason=reason, count=count)
            for reason, count in sorted(exclusions.items())
            if count > 0
        ),
        first_available=min((r.available_at for r in records), default=None),
        last_available=max((r.available_at for r in records), default=None),
        max_knowledge_lag=max(lags, default=None),
        records_hash=_records_hash(records),
    )


def _refusals(spec: DatasetSpec, summaries: Sequence[SeriesManifest]) -> tuple[str, ...]:
    refusals: list[str] = []
    for summary in summaries:
        label = summary.series.label
        if summary.present == 0:
            refusals.append(f"series_empty:{label}")
        elif summary.usable < spec.min_coverage * summary.expected:
            refusals.append(f"coverage_below_minimum:{label}")
    if spec.purpose == "confirmatory":
        if spec.mode == "reconstructed":
            refusals.append("reconstructed_history_not_confirmatory")
        for item in spec.universe:
            market = (item.venue, item.market)
            if market not in CONFIRMATORY_QUALIFIED:
                policy = CONSUMPTION_POLICY.get(market, "market_unqualified")
                refusals.append(f"consumption_blocked:{item.label}:{policy}")
    return tuple(refusals)


def _bar(series: SeriesRef, revision: StoredRevision, available_at: datetime) -> IndicatorBar:
    row = revision.observation
    statistics = row.statistics
    return IndicatorBar(
        open_at=row.key.open_time,
        end_at=row.end_time,
        available_at=available_at,
        open=row.open,
        high=row.high,
        low=row.low,
        close=row.close,
        base_volume=row.volume,
        quote_volume=statistics.quote_volume if statistics is not None else None,
        reference=f"{series.label}:{row.key.open_time.isoformat()}",
    )


def _source(revision: StoredRevision) -> str:
    row = revision.observation
    return f"{row.provenance.transport}:{row.provenance.resource}:schema-{row.schema_version}"


def series_records(
    spec: DatasetSpec,
    series: SeriesRef,
    revisions: Iterable[StoredRevision],
    conflicts: Iterable[StoredConflict],
) -> tuple[tuple[ReplayRecord, ...], Counter[str], set[str]]:
    """Records of one series under the dataset's knowledge mode, with exclusions."""

    excluded: Counter[str] = Counter()
    sources: set[str] = set()
    grid = set(_grid(spec, series))
    by_key: dict[datetime, list[StoredRevision]] = defaultdict(list)
    for revision in revisions:
        row = revision.observation
        if (row.key.venue, row.key.market, row.key.symbol, row.key.timeframe) != series.key:
            raise DatasetRefused("revision belongs to another series")
        opened = row.key.open_time
        if not spec.start <= opened < spec.end:
            excluded["outside_period"] += 1
        elif opened not in grid:
            excluded["off_grid"] += 1
        else:
            by_key[opened].append(revision)
    conflicted: dict[datetime, list[StoredConflict]] = defaultdict(list)
    for conflict in conflicts:
        if conflict.open_time in grid:
            conflicted[conflict.open_time].append(conflict)
    records: list[ReplayRecord] = []
    for opened in sorted(by_key):
        stored = sorted(by_key[opened], key=lambda item: item.order)
        finals = [item for item in stored if item.observation.is_final]
        excluded["provisional"] += len(stored) - len(finals)
        if spec.mode == "observed":
            found = conflicted.get(opened, [])
            if any(conflict.recorded_at is None for conflict in found):
                # Without a write time the conflict cannot be placed on the replay clock;
                # dating it by the delivery could quarantine the past, so drop the candle.
                excluded["conflict_untimed"] += len(finals)
                continue
            emitted = 0
            last: datetime | None = None
            for revision in finals:
                if revision.status != "qualified" or revision.committed_at is None:
                    excluded[revision.status] += 1
                    continue
                if last is not None and revision.committed_at <= last:
                    # A later revision committed earlier would leave the older value
                    # current in the replay; the stored order cannot be trusted.
                    excluded["revision_out_of_order"] += 1
                    continue
                last = revision.committed_at
                sources.add(_source(revision))
                records.append(
                    ReplayRecord(
                        series=series,
                        kind="bar",
                        open_time=opened,
                        end_time=revision.observation.end_time,
                        available_at=revision.committed_at,
                        knowledge="observed",
                        revision=emitted,
                        bar=_bar(series, revision, revision.committed_at),
                    )
                )
                emitted += 1
            for index, conflict in enumerate(
                sorted(found, key=lambda c: (c.recorded_at or c.detected_at, c.digest))
            ):
                if conflict.recorded_at is None:  # pragma: no cover - excluded above
                    continue
                records.append(
                    ReplayRecord(
                        series=series,
                        kind="quarantine",
                        open_time=opened,
                        end_time=opened + series.step,
                        available_at=conflict.recorded_at,
                        knowledge="observed",
                        revision=index,
                        reason=f"conflict:{conflict.disposition}:{conflict.digest[:16]}",
                    )
                )
            continue
        if not finals:
            continue
        if opened in conflicted:
            # A reconstruction cannot time a conflict, so the candle is left out.
            excluded["conflict_untimed"] += len(finals)
            continue
        assumption = spec.assumption
        if assumption is None:  # pragma: no cover - guarded by the spec validator
            raise DatasetRefused("reconstructed dataset without assumption")
        latest = finals[-1]
        excluded["revision_collapsed"] += len(finals) - 1
        sources.add(_source(latest))
        available = latest.observation.end_time + assumption.delay
        records.append(
            ReplayRecord(
                series=series,
                kind="bar",
                open_time=opened,
                end_time=latest.observation.end_time,
                available_at=available,
                knowledge="reconstructed",
                revision=0,
                bar=_bar(series, latest, available),
            )
        )
    records.sort(key=ReplayRecord.sort_key)
    return tuple(records), excluded, sources


def build_dataset(
    spec: DatasetSpec,
    histories: Mapping[SeriesRef, tuple[Iterable[StoredRevision], Iterable[StoredConflict]]],
) -> Dataset:
    """Freeze the records and the manifest from stored revisions and conflicts."""

    if set(histories) != set(spec.universe):
        raise DatasetRefused("histories must cover exactly the declared universe")
    summaries: list[SeriesManifest] = []
    everything: list[ReplayRecord] = []
    for series in spec.universe:
        revisions, conflicts = histories[series]
        records, excluded, sources = series_records(spec, series, revisions, conflicts)
        summaries.append(_summary(spec, series, records, excluded, sources))
        everything.extend(records)
    everything.sort(key=ReplayRecord.sort_key)
    manifest = DatasetManifest(
        spec=spec,
        series=tuple(summaries),
        records_hash=_records_hash(everything),
        refusals=_refusals(spec, summaries),
    )
    return Dataset(manifest, tuple(everything))


def load_from_store(store: SQLiteCandleStore, spec: DatasetSpec) -> Dataset:
    """Read every revision and conflict of the universe once and freeze the dataset."""

    histories = {
        series: store.revision_history(series.key, start=spec.start, end=spec.end)
        for series in spec.universe
    }
    return build_dataset(spec, histories)


def _check_mode(spec: DatasetSpec, grouped: Mapping[tuple[str, ...], list[ReplayRecord]]) -> None:
    """Invariants each knowledge mode implies, independent of the stored hashes."""

    for records in grouped.values():
        counters: dict[tuple[datetime, str], int] = defaultdict(int)
        for record in records:
            key = (record.open_time, record.kind)
            if record.revision != counters[key]:
                raise DatasetRefused("record revisions must be numbered in replay order")
            counters[key] += 1
            if spec.mode == "reconstructed":
                assumption = spec.assumption
                if (
                    record.kind != "bar"
                    or assumption is None
                    or record.available_at != record.end_time + assumption.delay
                ):
                    raise DatasetRefused("reconstructed record departs from its assumption")
            elif record.kind == "bar" and record.available_at < record.end_time:
                raise DatasetRefused("observed bar known before its close")


def verify_dataset(dataset: Dataset, *, manifest_hash: str | None = None) -> None:
    """Recompute everything the records determine and refuse any mismatch."""

    manifest, records = dataset.manifest, dataset.records
    spec = manifest.spec
    if manifest_hash is not None and manifest.manifest_hash() != manifest_hash:
        raise DatasetRefused("manifest hash mismatch")
    keys = [record.sort_key() for record in records]
    if any(left >= right for left, right in zip(keys, keys[1:], strict=False)):
        raise DatasetRefused("records are not in strict replay order")
    universe = {item.key: item for item in spec.universe}
    grouped: dict[tuple[str, ...], list[ReplayRecord]] = defaultdict(list)
    for record in records:
        if record.series.key not in universe:
            raise DatasetRefused("record outside the declared universe")
        if record.knowledge != spec.mode:
            raise DatasetRefused("record knowledge differs from the dataset mode")
        if not spec.start <= record.open_time < spec.end:
            raise DatasetRefused("record outside the declared period")
        if (record.open_time - spec.start) % record.series.step:
            raise DatasetRefused("record off the series grid")
        grouped[record.series.key].append(record)
    _check_mode(spec, grouped)
    if len(manifest.series) != len(spec.universe) or any(
        summary.series != item for summary, item in zip(manifest.series, spec.universe, strict=True)
    ):
        raise DatasetRefused("manifest series differ from the universe")
    for summary in manifest.series:
        exclusions = Counter({e.reason: e.count for e in summary.exclusions})
        recomputed = _summary(
            spec, summary.series, grouped.get(summary.series.key, []), exclusions, summary.sources
        )
        if recomputed != summary:
            raise DatasetRefused(f"manifest does not match records of {summary.series.label}")
    if _records_hash(records) != manifest.records_hash:
        raise DatasetRefused("dataset records hash mismatch")
    if _refusals(spec, manifest.series) != manifest.refusals:
        raise DatasetRefused("manifest refusals do not follow the policy")


def save_dataset(dataset: Dataset, directory: Path) -> str:
    """Write ``manifest.json`` and ``records.jsonl``; returns the manifest hash."""

    verify_dataset(dataset)
    directory.mkdir(parents=True, exist_ok=True)
    digest = dataset.manifest_hash
    payload = {"manifest_hash": digest, "manifest": dataset.manifest.model_dump(mode="json")}
    (directory / "manifest.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    with (directory / "records.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for record in dataset.records:
            handle.write(record.model_dump_json() + "\n")
    return digest


def read_dataset(directory: Path, *, expected_hash: str) -> Dataset:
    """Load a frozen dataset and verify it against a hash recorded elsewhere.

    The hash inside ``manifest.json`` only detects accidental damage: anyone who edits
    the files can recompute it. ``expected_hash`` must come from outside the artifact
    (the audit or execution state that froze it).
    """

    payload = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    manifest = DatasetManifest.model_validate_json(json.dumps(payload["manifest"]))
    with (directory / "records.jsonl").open(encoding="utf-8") as handle:
        records = tuple(ReplayRecord.model_validate_json(line) for line in handle if line.strip())
    dataset = Dataset(manifest, records)
    if str(payload["manifest_hash"]) != expected_hash:
        raise DatasetRefused("manifest hash differs from the expected dataset")
    verify_dataset(dataset, manifest_hash=expected_hash)
    return dataset
