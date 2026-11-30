"""In-process checks for liveness, OpenAPI, and sanitized error responses."""

import json
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient

from quantcore.api import create_app
from quantcore.settings import Settings

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def test_liveness_and_openapi_are_the_only_public_routes() -> None:
    transport = ASGITransport(app=create_app(Settings()))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        health = await client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        openapi = await client.get("/api/v1/openapi.json")
        assert openapi.status_code == 200
        assert openapi.headers["content-type"] == "application/json"
        assert set(openapi.json()["paths"]) == {"/api/v1/health"}

        for path in (
            "/docs",
            "/redoc",
            "/openapi.json",
            "/api/v1/docs",
            "/api/v1/redoc",
            "/api/v1/health/",
        ):
            response = await client.get(path)
            assert response.status_code == 404
            assert response.json() == {
                "error": {"code": "not_found", "message": "Resource not found"}
            }

        invalid_method = await client.post("/api/v1/health")
        assert invalid_method.status_code == 405
        assert "GET" in invalid_method.headers["allow"]
        assert invalid_method.json()["error"]["code"] == "method_not_allowed"


@pytest.mark.synthetic
async def test_error_responses_and_logs_do_not_reflect_input(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app(Settings())

    @app.get("/synthetic/invalid")
    def validate_value(value: int) -> int:
        return value

    @app.get("/synthetic/failure")
    def raise_exception(value: str) -> None:
        raise RuntimeError(value)

    sentinel = "synthetic-private-value"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        invalid = await client.get("/synthetic/invalid", params={"value": sentinel})
        assert invalid.status_code == 422
        assert invalid.json()["error"]["code"] == "invalid_request"
        assert sentinel not in invalid.text

        failure = await client.get("/synthetic/failure", params={"value": sentinel})
        assert failure.status_code == 500
        assert failure.json() == {
            "error": {"code": "internal_error", "message": "Internal server error"}
        }
        assert sentinel not in failure.text

    logs = capsys.readouterr().err
    assert sentinel not in logs
    events = [json.loads(line) for line in logs.splitlines()]
    assert [event["event"] for event in events] == ["api_initialized", "http_internal_error"]
    assert [event["level"] for event in events] == ["INFO", "ERROR"]
    assert all(datetime.fromisoformat(event["timestamp"]).tzinfo is UTC for event in events)
