"""Qualification of a dataset against the source before anything consumes it (F8.1).

A dataset is read, not trusted: its title and frequency must match what the catalog
declared, it must return observations, and its vintage history is counted. The unit is
recorded from the source and *not* machine-checked (a declared unit is a statement, not a
proof). A proxy that qualifies is ``qualified_proxy`` and keeps naming what it stands for.
A series the source does not serve stays ``unavailable``: nothing is filled in.
"""

from datetime import date, datetime

from quantcore.macro.contracts import (
    ASSUMED_AVAILABILITY,
    OPEN_END,
    DatasetSpec,
    Observation,
    Qualification,
)
from quantcore.macro.fred import FredClient, FredError
from quantcore.macro.store import MacroStore, MacroStoreError

_FREQUENCY = {"D": "daily", "W": "weekly", "M": "monthly", "Q": "quarterly"}


def read_series(client: FredClient, spec: DatasetSpec, since: date) -> list[Observation]:
    """Vintaged rows, or for a non-revising series the current values with an assumed date.

    The assumed availability is the period date itself (stored as the vintage), so a
    point-in-time read sees a value from the day after its period: a declared premise.
    """

    if spec.revises:
        return list(client.observations(spec.series_id, since=since))
    return [
        Observation(
            series_id=row.series_id,
            period=row.period,
            value=row.value,
            realtime_start=row.period,
            realtime_end=OPEN_END,
        )
        for row in client.observations(spec.series_id, since=since, vintages=False)
    ]


def qualify(
    client: FredClient,
    spec: DatasetSpec,
    now: datetime,
    since: date,
    store: MacroStore | None = None,
) -> Qualification:
    def verdict(status: str, reasons: list[str], **fields: object) -> Qualification:
        return Qualification.model_validate(
            {
                "dataset_id": spec.dataset_id,
                "status": status,
                "checked_at": now,
                "reasons": tuple(reasons),
                **fields,
            }
        )

    try:
        info = client.series_info(spec.series_id)
    except FredError as exc:
        return verdict("unavailable", [f"series_info_failed:{exc.status}"])
    reasons: list[str] = []
    title = str(info.get("title", ""))
    frequency = _FREQUENCY.get(str(info.get("frequency_short", "")).strip()[:1].upper())
    if spec.expected_title_part.lower() not in title.lower():
        reasons.append(f"title_mismatch:{title}")
    if frequency != spec.frequency:
        reasons.append(f"frequency_mismatch:{info.get('frequency_short')}")
    try:
        rows = read_series(client, spec, since)
    except FredError as exc:
        return verdict("unavailable", [*reasons, f"observations_failed:{exc.status}"])
    if not spec.revises:
        reasons.append(ASSUMED_AVAILABILITY)
    present = [r for r in rows if r.value is not None]
    if not present:
        return verdict("unavailable", [*reasons, "no_observations"], title=title)
    if store is not None:
        try:
            store.add(rows, now)
        except MacroStoreError:
            # The source rewrote a vintage it had given before: keep what is stored, refuse
            # to qualify, say why. Never overwrite and never abort the other datasets.
            return verdict(
                "unqualified", [*reasons, "source_rewrote_a_stored_vintage"], title=title
            )
    periods = {r.period for r in present}
    vintages = {r.realtime_start for r in rows}
    reasons.append("unit_taken_from_source_not_machine_checked")
    if spec.role == "proxy":
        reasons.append(f"proxy_for:{spec.proxy_for}")
    if len(vintages) <= 1:
        reasons.append("single_vintage_series_no_revision_history")
    mismatch = any(r.startswith(("title_mismatch", "frequency_mismatch")) for r in reasons)
    status = (
        "unqualified" if mismatch else ("qualified_proxy" if spec.role == "proxy" else "qualified")
    )
    return verdict(
        status,
        reasons,
        observations=len(periods),
        vintages=len(vintages),
        first_period=min(periods),
        last_period=max(periods),
        title=title,
        units=str(info.get("units", "")) or None,
        frequency=str(info.get("frequency", "")) or None,
    )
