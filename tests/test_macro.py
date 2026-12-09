"""Synthetic controlled cases for the F8.1 macro layer: vintages, as-of reads, releases."""

import json
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path

import httpx
import pytest

from quantcore.macro.catalog import BY_ID, DATASETS
from quantcore.macro.contracts import OPEN_END, FredKey, Observation, decimal_or_none
from quantcore.macro.fred import FredClient, FredError
from quantcore.macro.pit import (
    Consensus,
    as_of,
    association,
    changes,
    forward_return,
    initial_releases,
    release_events,
    revision_history,
    surprise,
)
from quantcore.macro.qualify import qualify
from quantcore.macro.store import MacroStore, MacroStoreError

pytestmark = pytest.mark.synthetic

SECRET = "0123456789abcdef0123456789abcdef"
NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


def obs(period: str, value: str | None, start: str, end: str = "9999-12-31") -> Observation:
    return Observation(
        series_id="X",
        period=date.fromisoformat(period),
        value=None if value is None else D(value),
        realtime_start=date.fromisoformat(start),
        realtime_end=date.fromisoformat(end),
    )


def at(day: str, hour: int = 0) -> datetime:
    return datetime.fromisoformat(day).replace(hour=hour, tzinfo=UTC)


# Payroll-like: March first 100, revised to 110 on 05-08; April first 120 on 05-08.
ROWS = [
    obs("2026-03-01", "100", "2026-04-03", "2026-05-07"),
    obs("2026-03-01", "110", "2026-05-08"),
    obs("2026-04-01", "120", "2026-05-08"),
    obs("2026-05-01", None, "2026-06-05"),
]


# --- client ------------------------------------------------------------------------------


def client_with(handler: httpx.MockTransport, **kwargs: object) -> FredClient:
    return FredClient(
        FredKey(SECRET),
        client=httpx.Client(transport=handler),
        sleep=lambda _s: None,
        **kwargs,  # type: ignore[arg-type]
    )


def page(rows: list[dict[str, str]], count: int) -> httpx.Response:
    return httpx.Response(200, json={"count": count, "observations": rows})


def test_the_key_never_appears_in_a_repr_a_message_or_an_exception() -> None:
    key = FredKey(SECRET)
    assert SECRET not in repr(key) and SECRET not in str(key)
    with pytest.raises(ValueError):
        FredKey("  ")
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(403, json={"error_message": f"bad key {SECRET}"})

    client = client_with(httpx.MockTransport(handler))
    with pytest.raises(FredError) as raised:
        client.series_info("UNRATE")
    assert SECRET not in str(raised.value) and raised.value.status == 403
    assert "api_key" in seen[0]  # sent as a parameter, and only there


def test_observations_paginate_parse_missing_values_and_keep_every_vintage() -> None:
    row = {"date": "2026-03-01", "realtime_start": "2026-04-03", "realtime_end": "2026-05-07"}
    pages = [
        page([{**row, "value": "100.5"}, {**row, "value": ".", "date": "2026-04-01"}], 3),
        page(
            [{**row, "value": "110", "realtime_start": "2026-05-08", "realtime_end": "9999-12-31"}],
            3,
        ),
    ]
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(int(request.url.params["offset"]))
        assert request.url.params["realtime_end"] == "9999-12-31"
        return pages[len(calls) - 1]

    rows = list(client_with(httpx.MockTransport(handler)).observations("X", since=date(2026, 1, 1)))
    assert calls == [0, 2] and [r.value for r in rows] == [D("100.5"), None, D(110)]
    assert rows[2].realtime_end == OPEN_END


def test_transient_failures_are_retried_and_malformed_payloads_are_refused() -> None:
    answers = [
        httpx.Response(429),
        httpx.Response(503),
        httpx.Response(200, json={"seriess": [{"id": "X"}]}),
    ]
    client = client_with(httpx.MockTransport(lambda _r: answers.pop(0)))
    assert client.series_info("X") == {"id": "X"} and client.requests == 3
    broken = client_with(
        httpx.MockTransport(lambda _r: httpx.Response(200, json={"observations": 1}))
    )
    with pytest.raises(FredError, match="unexpected"):
        list(broken.observations("X"))
    bad_row = client_with(
        httpx.MockTransport(
            lambda _r: page(
                [{"date": "x", "value": "1", "realtime_start": "a", "realtime_end": "b"}], 1
            )
        )
    )
    with pytest.raises(FredError, match="malformed"):
        list(bad_row.observations("X"))
    down = client_with(httpx.MockTransport(lambda _r: httpx.Response(500)), retries=1)
    with pytest.raises(FredError):
        down.series_info("X")
    assert decimal_or_none(".") is None and decimal_or_none("1.50") == D("1.50")


def test_release_dates_are_sorted_and_deduplicated() -> None:
    body = {
        "release_dates": [{"date": "2026-06-05"}, {"date": "2026-05-08"}, {"date": "2026-05-08"}]
    }
    client = client_with(httpx.MockTransport(lambda _r: httpx.Response(200, json=body)))
    assert client.release_dates(50, since=date(2026, 1, 1)) == [date(2026, 5, 8), date(2026, 6, 5)]


# --- store -----------------------------------------------------------------------------------


def test_the_store_is_idempotent_and_refuses_a_rewritten_vintage(tmp_path: Path) -> None:
    store = MacroStore(tmp_path / "macro.sqlite3")
    assert store.add(ROWS, NOW) == (4, 0)
    assert store.add(ROWS, NOW + timedelta(days=1)) == (0, 4)
    assert store.collected_at("X") == NOW
    with pytest.raises(MacroStoreError, match="another value"):
        store.add([obs("2026-03-01", "111", "2026-05-08")], NOW)
    assert store.vintages("X") == sorted(ROWS, key=lambda r: (r.period, r.realtime_start))
    assert store.add([obs("2026-03-01", "100", "2026-04-03", "2026-06-01")], NOW) == (0, 1)
    assert store.vintages("X")[0].realtime_end == date(2026, 6, 1)  # the end only moves forward
    assert store.add_release_dates(50, [date(2026, 5, 8)], NOW) == 1
    assert store.add_release_dates(50, [date(2026, 5, 8)], NOW) == 0
    store.close()


def test_a_failed_batch_leaves_nothing_behind(tmp_path: Path) -> None:
    store = MacroStore(tmp_path / "macro.sqlite3")
    store.add(ROWS[:1], NOW)
    with pytest.raises(MacroStoreError):
        store.add([obs("2026-04-01", "1", "2026-05-08"), obs("2026-03-01", "9", "2026-04-03")], NOW)
    assert len(store.vintages("X")) == 1
    store.close()


# --- point in time -----------------------------------------------------------------------------


def test_a_revision_is_invisible_until_the_day_after_its_vintage() -> None:
    before = as_of(ROWS, at("2026-05-08", 23))  # vintage day itself: not yet usable
    after = as_of(ROWS, at("2026-05-09"))
    assert {r.period: r.value for r in before} == {date(2026, 3, 1): D(100)}
    assert [(r.period, r.value, r.kind) for r in after] == [
        (date(2026, 3, 1), D(110), "revised"),
        (date(2026, 4, 1), D(120), "initial"),
    ]
    assert as_of(ROWS, at("2026-04-03", 23)) == []  # nothing was known before the first vintage
    assert as_of(ROWS, at("2026-04-04"))[0].kind == "initial"


def test_missing_values_are_reported_missing_never_filled() -> None:
    latest = as_of(ROWS, at("2026-07-01"))
    assert latest[-1].period == date(2026, 5, 1) and latest[-1].value is None
    assert [r.value for r in initial_releases(ROWS)] == [D(100), D(120), None]
    assert [r.realtime_start for r in revision_history(ROWS, date(2026, 3, 1))] == [
        date(2026, 4, 3),
        date(2026, 5, 8),
    ]


def test_changes_use_values_as_known_and_missing_values_break_the_chain() -> None:
    known = as_of(ROWS, at("2026-07-01"))
    (diff,) = changes(known, "diff")
    assert (diff.period, diff.change, diff.previous) == (date(2026, 4, 1), D(10), D(110))
    assert abs(changes(known, "pct")[0].change - (D(120) / D(110) - 1)) < D("1e-25")
    monthly = [
        obs(f"{2025 + (m > 12)}-{(m - 1) % 12 + 1:02d}-01", str(100 + m), "2026-01-01")
        for m in range(1, 14)
    ]
    yoy = changes(as_of(monthly, at("2026-02-01")), "yoy_pct")
    assert len(yoy) == 1 and yoy[0].period == date(2026, 1, 1)
    assert abs(yoy[0].change - (D(113) / D(101) - 1)) < D("1e-25")
    assert changes(as_of(ROWS[:1], at("2026-07-01"))) == []


def test_a_surprise_needs_a_consensus_known_before_the_release() -> None:
    release = initial_releases(ROWS)[1]  # April initial, usable from 2026-05-09
    good = Consensus(
        series_id="X",
        period=date(2026, 4, 1),
        value=D(115),
        known_at=at("2026-05-01"),
        source="declared",
    )
    assert surprise(release, good).value == D(5)
    same_day = good.model_copy(update={"known_at": at("2026-05-08", 20)})  # after the release hour
    assert (
        surprise(release, same_day).unavailable_reason == "consensus_not_known_before_the_release"
    )
    assert surprise(release, None).unavailable_reason == "no_consensus_known"
    late = good.model_copy(update={"known_at": release.known_at})
    assert surprise(release, late).unavailable_reason == "consensus_not_known_before_the_release"
    future = good.model_copy(update={"known_at": release.known_at + timedelta(days=3)})
    assert surprise(release, future).value is None
    other = good.model_copy(update={"period": date(2026, 3, 1)})
    assert surprise(release, other).unavailable_reason == "consensus_for_another_period"
    revised = as_of(ROWS, at("2026-07-01"))[0]
    assert surprise(
        revised, good.model_copy(update={"period": date(2026, 3, 1)})
    ).unavailable_reason == ("a_revised_value_is_not_the_release")
    assert surprise(as_of(ROWS, at("2026-07-01"))[-1], None).value is None


def test_release_dates_are_scheduled_occurred_and_flagged_retrospective(tmp_path: Path) -> None:
    store = MacroStore(tmp_path / "macro.sqlite3")
    store.add_release_dates(50, [date(2026, 5, 8)], at("2026-04-01"))  # listed in advance
    store.add_release_dates(50, [date(2026, 6, 5)], at("2026-06-20"))  # learned after the fact
    store.add_release_dates(50, [date(2026, 7, 2)], at("2026-06-20"))
    early = release_events(store, 50, at("2026-05-01"))
    assert [(e.day, e.state, e.knowledge) for e in early] == [
        (date(2026, 5, 8), "scheduled", "point_in_time")
    ]
    mid = release_events(store, 50, at("2026-05-09"))
    assert mid[0].state == "occurred"
    everything = release_events(store, 50, at("2026-06-25"), retrospective=True)
    kinds = {e.day: (e.state, e.knowledge) for e in everything}
    assert kinds[date(2026, 6, 5)] == ("occurred", "retrospective")
    assert (
        kinds[date(2026, 7, 2)] == ("scheduled", "point_in_time")
        or kinds[date(2026, 7, 2)][0] == "scheduled"
    )
    assert len(release_events(store, 50, at("2026-06-25"))) == 3
    store.close()


def test_forward_returns_stretch_over_closed_markets_and_association_is_labelled() -> None:
    closes = [
        (at("2026-05-08") + timedelta(days=i), D(100 + i))
        for i in range(400)
        if i % 7 not in (5, 6)
    ]
    ret = forward_return(closes, at("2026-05-09"), timedelta(days=1))
    assert ret is not None and ret > 0
    assert forward_return(closes, at("2026-05-01"), timedelta(days=1)) is None  # no close before
    assert forward_return(closes, at("2028-01-01"), timedelta(days=1)) is None  # none after
    monthly = [obs(f"2026-{m:02d}-01", str(100 + m * m), f"2026-{m:02d}-02") for m in range(1, 13)]
    small = association(changes(as_of(monthly, at("2027-01-01"))), closes, timedelta(days=2))
    assert small.n >= 3 and small.reliable is False and "not causation" in small.note
    assert association([], closes, timedelta(days=1)).undefined_reason == "fewer_than_3_pairs"
    flat = [obs(f"2026-{m:02d}-01", "100", f"2026-{m:02d}-02") for m in range(1, 10)]
    zero = association(changes(as_of(flat, at("2027-01-01"))), closes, timedelta(days=2))
    assert zero.pearson is None and zero.undefined_reason == "zero_variance"


# --- qualification and catalog ----------------------------------------------------------------


def qualifying_client(title: str, frequency: str, rows: list[dict[str, str]]) -> FredClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series"):
            return httpx.Response(
                200,
                json={
                    "seriess": [
                        {
                            "title": title,
                            "frequency_short": frequency,
                            "units": "Percent",
                            "frequency": "Monthly",
                        }
                    ]
                },
            )
        return page(rows, len(rows))

    return client_with(httpx.MockTransport(handler))


def test_qualification_checks_title_frequency_data_and_names_proxies(tmp_path: Path) -> None:
    row = {
        "date": "2026-03-01",
        "value": "4.1",
        "realtime_start": "2026-04-03",
        "realtime_end": "9999-12-31",
    }
    store = MacroStore(tmp_path / "macro.sqlite3")
    ok = qualify(
        qualifying_client("Unemployment Rate", "M", [row]),
        BY_ID["unemployment-rate"],
        NOW,
        date(2020, 1, 1),
        store,
    )
    assert ok.status == "qualified" and ok.observations == 1 and len(store.vintages("UNRATE")) == 1
    assert "single_vintage_series_no_revision_history" in ok.reasons
    proxy = qualify(qualifying_client("M2", "M", [row]), BY_ID["us-m2"], NOW, date(2020, 1, 1))
    assert proxy.status == "qualified_proxy" and any(
        r.startswith("proxy_for:") for r in proxy.reasons
    )
    wrong = qualify(
        qualifying_client("Something Else", "M", [row]),
        BY_ID["unemployment-rate"],
        NOW,
        date(2020, 1, 1),
    )
    assert wrong.status == "unqualified" and wrong.reasons[0].startswith("title_mismatch")
    daily = qualify(
        qualifying_client("Unemployment Rate", "D", [row]),
        BY_ID["unemployment-rate"],
        NOW,
        date(2020, 1, 1),
    )
    assert daily.status == "unqualified"
    empty = qualify(
        qualifying_client("Unemployment Rate", "M", []),
        BY_ID["unemployment-rate"],
        NOW,
        date(2020, 1, 1),
    )
    assert empty.status == "unavailable" and "no_observations" in empty.reasons
    gone = client_with(httpx.MockTransport(lambda _r: httpx.Response(400)))
    assert qualify(gone, BY_ID["gold-london-pm"], NOW, date(2020, 1, 1)).status == "unavailable"
    store.close()


def test_the_catalog_declares_roles_licences_and_no_secret() -> None:
    assert (
        len({s.dataset_id for s in DATASETS})
        == len({s.series_id for s in DATASETS})
        == len(DATASETS)
    )
    for spec in DATASETS:
        assert spec.license_note and (spec.role == "proxy") == (spec.proxy_for is not None)
    assert BY_ID["usd-broad-index"].role == "proxy" and "DXY" in str(
        BY_ID["usd-broad-index"].proxy_for
    )
    assert json.dumps([s.model_dump() for s in DATASETS]).count(SECRET) == 0


def test_a_non_revising_series_gets_a_declared_availability_not_a_fake_vintage() -> None:
    rows = [
        {
            "date": "2026-03-02",
            "value": "5000",
            "realtime_start": "2026-12-09",
            "realtime_end": "2026-12-09",
        },
        {
            "date": "2026-03-03",
            "value": ".",
            "realtime_start": "2026-12-09",
            "realtime_end": "2026-12-09",
        },
    ]
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series"):
            return httpx.Response(
                200, json={"seriess": [{"title": "S&P 500", "frequency_short": "D"}]}
            )
        seen.append(dict(request.url.params))
        return page(rows, len(rows))

    result = qualify(
        client_with(httpx.MockTransport(handler)), BY_ID["sp500-close"], NOW, date(2026, 1, 1)
    )
    assert result.status == "qualified" and result.observations == 1
    assert "availability_assumed_period_plus_1d_not_a_vintage" in result.reasons
    assert seen[0]["realtime_start"] == seen[0]["realtime_end"]  # one vintage was asked for


def test_macro_events_carry_the_first_usable_instant_and_say_they_are_retrospective() -> None:
    from quantcore.macro.pit import macro_events

    events = macro_events(ROWS, NOW, series_id="X")
    assert [e.initial_value for e in events] == [D(100), D(120), None]
    assert events[0].instant == at("2026-04-04") and events[0].knowledge == "retrospective"
    assert (
        events[1].change_vs_previous_initial == D(20)
        and events[2].change_vs_previous_initial is None
    )
    early = macro_events(ROWS, at("2026-04-01"), series_id="X")
    assert early[0].knowledge == "point_in_time"
    assert all(e.surprise_unavailable_reason == "no_consensus_known" for e in events)


def test_yoy_is_exact_and_release_events_use_utc_whatever_the_cutoff_zone(tmp_path: Path) -> None:
    daily = [obs(f"2026-03-{d:02d}", str(100 + d), "2026-03-01") for d in range(1, 31)]
    daily.append(obs("2025-03-01", "90", "2025-03-02"))
    assert [c.period for c in changes(as_of(daily, at("2026-06-01")), "yoy_pct")] == [
        date(2026, 3, 1)
    ]
    store = MacroStore(tmp_path / "macro.sqlite3")
    store.add_release_dates(50, [date(2026, 5, 8)], at("2026-04-01"))
    plus3 = datetime(2026, 5, 9, 2, tzinfo=UTC).astimezone(timezone(timedelta(hours=3)))
    assert release_events(store, 50, at("2026-05-08", 23))[0].state == "scheduled"
    assert release_events(store, 50, plus3)[0].state == "occurred"
    store.close()


def test_a_source_that_rewrites_a_stored_vintage_is_reported_not_fatal(tmp_path: Path) -> None:
    store = MacroStore(tmp_path / "macro.sqlite3")
    row_in = obs("2026-03-02", "1", "2026-03-02").model_copy(update={"series_id": "SP500"})
    store.add([row_in], NOW)
    row = {
        "date": "2026-03-02",
        "value": "2",
        "realtime_start": "2026-12-09",
        "realtime_end": "2026-12-09",
    }
    result = qualify(
        qualifying_client("S&P 500", "D", [row]), BY_ID["sp500-close"], NOW, date(2026, 1, 1), store
    )
    assert result.status == "unqualified" and "source_rewrote_a_stored_vintage" in result.reasons
    store.close()
