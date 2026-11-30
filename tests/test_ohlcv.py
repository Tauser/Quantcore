"""Synthetic fixtures exercise the versioned market data contract."""

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from quantcore.domain.ohlcv import CandleKey, OHLCVCandle

pytestmark = pytest.mark.synthetic


def candle_data() -> dict:
    return {
        "schema_version": "1",
        "key": {
            "venue": " Synthetic_Venue ",
            "market": " SPOT ",
            "symbol": " test/usd ",
            "timeframe": "1m",
            "open_time": "2026-01-01T00:00:00Z",
        },
        "end_time": "2026-01-01T00:01:00Z",
        "open": "9007199254740993.12345678901234567890",
        "high": "9007199254740994.00000000000000000001",
        "low": "9007199254740992.12345678901234567890",
        "close": "9007199254740994.00000000000000000000",
        "volume": "0.123456789012345678901234567890",
        "is_final": True,
        "provenance": {
            "source_symbol": "testusd",
            "resource": "/synthetic/candles",
            "transport": "rest",
            "collected_at": "2026-01-01T00:01:02Z",
        },
    }


def test_json_roundtrip_preserves_exact_decimal_values() -> None:
    payload = candle_data()
    candle = OHLCVCandle.model_validate_json(json.dumps(payload))
    assert candle.open == Decimal(payload["open"])
    assert candle.high > candle.close
    assert candle.key.symbol == "TEST/USD"
    assert candle.key.venue == "synthetic_venue"
    assert candle.key.market == "spot"
    decoded = json.loads(candle.model_dump_json())
    for field in ("open", "high", "low", "close", "volume"):
        assert decoded[field] == payload[field]
    assert decoded["schema_version"] == "1"
    assert OHLCVCandle.model_validate_json(candle.model_dump_json()) == candle


@given(st.integers(min_value=0, max_value=10**60))
def test_decimal_volume_roundtrip_for_scaled_integers(units: int) -> None:
    whole, fraction = divmod(units, 10**20)
    payload = candle_data()
    volume = f"{whole}.{fraction:020d}"
    payload["volume"] = Decimal(volume)
    candle = OHLCVCandle.model_validate(payload)
    serialized = json.loads(candle.model_dump_json())["volume"]
    assert isinstance(serialized, str)
    assert Decimal(serialized).as_tuple() == Decimal(volume).as_tuple()


def test_candle_deliveries_share_key_across_offsets_finality_and_provenance() -> None:
    payload = candle_data()
    final = OHLCVCandle.model_validate(payload)
    payload["key"].update(symbol="TEST/USD", open_time="2025-12-31T21:00:00-03:00")
    payload["end_time"] = "2025-12-31T21:01:00-03:00"
    payload["provenance"].update(
        source_symbol="TESTUSD",
        resource="synthetic@kline_1m",
        transport="websocket",
        collected_at="2026-01-01T01:01:03+01:00",
    )
    payload["is_final"] = False
    partial = OHLCVCandle.model_validate(payload)

    assert partial.is_final is False
    assert final.is_final is True
    assert partial.provenance.collected_at == datetime(2026, 1, 1, 0, 1, 3, tzinfo=UTC)
    assert partial.provenance.collected_at.tzinfo is UTC
    assert partial.key.open_time.tzinfo is UTC
    assert partial.end_time.tzinfo is UTC
    assert final.key == partial.key
    assert len({final.key, partial.key}) == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("venue", "different_venue"),
        ("market", "futures"),
        ("symbol", "OTHER/USD"),
        ("timeframe", "5m"),
        ("open_time", "2026-01-01T00:01:00Z"),
    ],
)
def test_identity_includes_every_key_field(field: str, value: str) -> None:
    data = candle_data()["key"]
    key = CandleKey.model_validate(data)
    assert key != CandleKey.model_validate({**data, field: value})


@pytest.mark.parametrize(
    ("alias", "canonical"), [("60s", "1m"), ("60m", "1h"), ("24h", "1d"), ("7d", "1w")]
)
def test_equivalent_timeframes_share_identity(alias: str, canonical: str) -> None:
    data = candle_data()["key"]
    canonical_key = CandleKey.model_validate({**data, "timeframe": canonical})
    alias_key = CandleKey.model_validate({**data, "timeframe": alias})
    assert alias_key.timeframe == canonical
    assert len({alias_key, canonical_key}) == 1


@pytest.mark.parametrize(
    "value",
    [
        True,
        1,
        1.25,
        float("inf"),
        Decimal("sNaN"),
        Decimal("-Infinity"),
        "NaN",
        "Infinity",
        "1__0",
        " 1.0 ",
        "١٢",
        "text",
    ],
)
@pytest.mark.parametrize("field", ["close", "volume"])
def test_invalid_financial_input_is_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        OHLCVCandle.model_validate({**candle_data(), field: value})


@pytest.mark.parametrize("value", ["9007199254740993", "0.12345678901234567890", "false"])
def test_json_number_and_boolean_are_rejected_in_financial_fields(value: str) -> None:
    encoded = json.dumps({**candle_data(), "close": "unquoted_value"})
    with pytest.raises(ValidationError):
        OHLCVCandle.model_validate_json(encoded.replace('"unquoted_value"', value))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("low", "0"),
        ("open", "-1"),
        ("high", "9007199254740993.12345678901234567889"),
        ("low", "9007199254740993.12345678901234567891"),
        ("volume", "-0.000000000000000000000000000001"),
        ("end_time", "2026-01-01T00:00:00Z"),
        ("end_time", "2026-01-01T00:00:59.999999Z"),
        ("end_time", "2026-01-01T00:01:00.000001Z"),
        ("schema_version", "2"),
        ("is_final", "true"),
        ("is_final", 1),
        ("unexpected", "field"),
    ],
)
def test_invariants_and_schema_boundaries(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        OHLCVCandle.model_validate({**candle_data(), field: value})


def test_zero_volume_and_identical_prices_are_allowed() -> None:
    payload = candle_data()
    candle = OHLCVCandle.model_validate(
        {**payload, "volume": "0", "low": "1", "high": "1", "open": "1", "close": "1"}
    )
    assert candle.open == candle.high == candle.low == candle.close == Decimal("1")
    assert candle.volume == Decimal("0")


def test_finite_decimal_values_outside_the_float_range_are_lossless() -> None:
    payload = candle_data()
    payload.update(low="1E-1000", high=Decimal("1E+1000"), volume="1E+309")
    candle = OHLCVCandle.model_validate(payload)
    assert candle.low == Decimal("1E-1000") > Decimal("0")
    assert candle.high == Decimal("1E+1000")
    assert candle.volume == Decimal("1E+309")
    assert OHLCVCandle.model_validate_json(candle.model_dump_json()) == candle


def test_json_schema_uses_strings_for_financial_fields_in_both_modes() -> None:
    for mode in ("validation", "serialization"):
        properties = OHLCVCandle.model_json_schema(mode=mode)["properties"]
        for name in ("open", "high", "low", "close", "volume"):
            assert properties[name]["type"] == "string"


@pytest.mark.parametrize(
    ("is_final", "collected_at", "valid"),
    [
        (False, "2025-12-31T23:59:59.999999Z", False),
        (False, "2026-01-01T00:00:00Z", True),
        (False, "2026-01-01T00:01:02Z", True),
        (True, "2026-01-01T00:00:59.999999Z", False),
        (True, "2026-01-01T00:01:00Z", True),
    ],
)
def test_collection_time_respects_window_and_explicit_finality(
    is_final: bool, collected_at: str, valid: bool
) -> None:
    payload = candle_data()
    payload["is_final"] = is_final
    payload["provenance"]["collected_at"] = collected_at
    if valid:
        assert OHLCVCandle.model_validate(payload).is_final is is_final
    else:
        with pytest.raises(ValidationError, match="must be collected at or after"):
            OHLCVCandle.model_validate(payload)


@pytest.mark.parametrize(
    "value",
    [
        datetime(2026, 1, 1),
        "2026-01-01T00:00:00",
        "2026-01-01",
        "2026-01-01T00:00:00.0000001Z",
        "2026-01-01T00:00:00+01:60",
        "0001-01-01T00:00:00+01:00",
        "1767225600",
        1767225600,
        True,
    ],
)
def test_timestamp_requires_lossless_explicit_timezone(value: object) -> None:
    payload = candle_data()
    payload["key"]["open_time"] = value
    with pytest.raises(ValidationError):
        OHLCVCandle.model_validate(payload)


@pytest.mark.parametrize("value", ["0m", "01m", "1M", "2months", "999999999w", "9" * 5_000 + "m"])
def test_invalid_or_unrepresentable_timeframes_are_rejected(value: str) -> None:
    data = candle_data()["key"]
    with pytest.raises(ValidationError):
        CandleKey.model_validate({**data, "timeframe": value})


def test_finality_is_required_and_models_are_frozen() -> None:
    payload = candle_data()
    candle = OHLCVCandle.model_validate(payload)
    del payload["is_final"]
    with pytest.raises(ValidationError):
        OHLCVCandle.model_validate(payload)
    with pytest.raises(ValidationError, match="frozen"):
        candle.is_final = False
    with pytest.raises(ValidationError, match="frozen"):
        candle.key.symbol = "OTHER/USD"
    with pytest.raises(ValidationError, match="frozen"):
        candle.provenance.resource = "/another/resource"
