"""Synthetic marker declarations for conditional, microsecond-resolution UTC cuts."""

from datetime import UTC, datetime, timedelta, timezone
from hashlib import sha256

import pytest

from quantcore.market_data.utc_window import (
    ConditionalUTCWindow,
    DeclaredUTCMarker,
    utc_marker_imprint,
)

pytestmark = pytest.mark.synthetic
_T = datetime(2026, 1, 1, tzinfo=UTC)
_US = timedelta(microseconds=1)
_CONTENT = sha256(b"synthetic content").hexdigest()
_CAPTURE = "a" * 32
_RESPONSE_A = sha256(b"synthetic response A").hexdigest()
_RESPONSE_B = sha256(b"synthetic response B").hexdigest()


def _marker(role, **changes):
    request = dict(
        role=role,
        capture_id=_CAPTURE,
        content_sha256=_CONTENT,
        previous_response_sha256=None if role == "after_read" else _RESPONSE_A,
    )
    for key in request.keys() & changes.keys():
        request[key] = changes.pop(key)
    return DeclaredUTCMarker.model_validate(
        request
        | {
            "imprint_sha256": utc_marker_imprint(**request),
            "response_sha256": _RESPONSE_A if role == "after_read" else _RESPONSE_B,
            "generated_at": _T if role == "after_read" else _T + 10 * _US,
            "accuracy_us": 2,
        }
        | changes
    )


def _window(a=None, b=None, **changes):
    return ConditionalUTCWindow.model_validate(
        {
            "after_read": _marker("after_read") if a is None else a,
            "before_unlock": _marker("before_unlock") if b is None else b,
            "content_sha256": _CONTENT,
        }
        | changes
    )


def test_closed_open_window_normalized_to_utc_and_round_trips():
    zone = timezone(timedelta(hours=-3))
    a = _marker("after_read", generated_at=_T.astimezone(zone))
    window = _window(a)
    assert window.after_read.generated_at.tzinfo is UTC
    assert window.start == _T + 2 * _US
    assert window.end == _T + 8 * _US
    assert not window.contains(window.start - _US)
    assert window.contains(window.start.astimezone(zone))
    assert window.contains(window.end - _US)
    assert not window.contains(window.end)
    assert window.eligibility == "research_only"
    assert ConditionalUTCWindow.model_validate_json(window.model_dump_json()) == window
    with pytest.raises(ValueError):
        window.contains(_T.replace(tzinfo=None))


def test_single_microsecond_window_with_zero_accuracy():
    window = _window(
        _marker("after_read", accuracy_us=0),
        _marker("before_unlock", generated_at=_T + _US, accuracy_us=0),
    )
    assert (window.start, window.end) == (_T, _T + _US)


def test_window_agrees_with_every_admissible_pair_of_marker_instants():
    a = _marker("after_read", accuracy_us=1)
    b = _marker("before_unlock", accuracy_us=3)
    window = _window(a, b)
    for offset in range(-2, 15):
        expected = all(left <= offset < right for left in range(-1, 2) for right in range(7, 14))
        assert window.contains(_T + offset * _US) == expected


@pytest.mark.parametrize("distance_us", [-12, 0, 1, 4])
def test_reversed_overlapping_or_touching_bounds_have_no_cut(distance_us):
    with pytest.raises(ValueError, match="empty"):
        _window(b=_marker("before_unlock", generated_at=_T + distance_us * _US))


@pytest.mark.parametrize(
    "changes",
    [
        {"accuracy_us": -1},
        {"accuracy_us": True},
        {"accuracy_us": 0.5},
        {"accuracy_us": "1"},
        {"accuracy_us": 10**30},
        {"generated_at": datetime.min.replace(tzinfo=UTC)},
        {"generated_at": datetime.max.replace(tzinfo=UTC)},
        {"generated_at": _T.replace(tzinfo=None)},
        {"generated_at": "2026-01-01T00:00:00.0000001Z"},
        {"imprint_sha256": "f" * 64},
        {"response_sha256": "0" * 63},
        {"content_sha256": "G" * 64},
        {"previous_response_sha256": _RESPONSE_A},
    ],
)
def test_rejects_invalid_or_unrepresentable_marker(changes):
    with pytest.raises(ValueError):
        _marker("after_read", **changes)


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"capture_id": "b" * 32}, "captures"),
        ({"content_sha256": "f" * 64}, "content"),
        ({"response_sha256": _RESPONSE_A}, "distinct"),
        ({"previous_response_sha256": "f" * 64}, "chained"),
        ({"previous_response_sha256": None}, "preceding"),
    ],
)
def test_rejects_mixed_or_reused_responses(changes, reason):
    with pytest.raises(ValueError, match=reason):
        _window(b=_marker("before_unlock", **changes))


def test_requested_digest_roles_and_research_status_are_enforced():
    with pytest.raises(ValueError, match="roles"):
        _window(a=_marker("before_unlock"), b=_marker("after_read"))
    with pytest.raises(ValueError, match="content"):
        _window(content_sha256="c" * 64)
    with pytest.raises(ValueError):
        _window(eligibility="confirmatory")
    changed = _marker("after_read").model_copy(update={"capture_id": "c" * 32})
    with pytest.raises(ValueError, match="imprint"):
        _window(a=changed)


def test_versioned_imprint_has_stable_interoperable_encoding():
    marker = _marker("before_unlock")
    canonical = (
        f'{{"capture_id":"{_CAPTURE}","content_sha256":"{_CONTENT}",'
        f'"previous_response_sha256":"{_RESPONSE_A}",'
        '"protocol":"quantcore.utc_barrier.v1","role":"before_unlock"}'
    )
    assert marker.imprint_sha256 == sha256(canonical.encode("ascii")).hexdigest()
