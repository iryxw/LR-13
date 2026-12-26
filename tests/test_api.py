"""REST API проверяется через ASGI с моками оркестратора, без сервера NATS."""

import asyncio
import logging
from copy import deepcopy
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from orchestrator.api import create_app
from orchestrator.core import Orchestrator


PAYLOAD = {"delivery_id": "DEL-001", "sku": "SKU-001", "expected_quantity": 10, "actual_quantity": 10}
TASK_ID = "7f85ea4b-5daa-4a56-9fd8-4ed782f4e62c"
ACCEPTED = {
    "task_id": TASK_ID, "type": "receiving", "attempt": 1,
    "agent_id": "receiving-2", "status": "completed",
    "result": {**PAYLOAD, "receiving_status": "accepted", "quantity_delta": 0, "discrepancy_quantity": 0},
    "error": None,
}


def make_orchestrator():
    orchestrator = MagicMock(spec=Orchestrator)
    orchestrator.connect = AsyncMock()
    orchestrator.close = AsyncMock()
    orchestrator.submit = AsyncMock(return_value=deepcopy(ACCEPTED))
    orchestrator.is_connected = True
    orchestrator.processed_tasks = 0
    orchestrator.pending_count = 0
    orchestrator.logger = MagicMock(spec=logging.Logger)
    return orchestrator


@pytest_asyncio.fixture
async def api():
    orchestrator = make_orchestrator()
    app = create_app(orchestrator_factory=lambda: orchestrator)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", trust_env=False) as client:
            yield client, orchestrator


@pytest.mark.parametrize("actual,status,delta,discrepancy", [
    (10, "accepted", 0, 0), (7, "shortage", -3, 3),
    (12, "surplus", 2, 2), (0, "shortage", -10, 10),
])
async def test_receiving_business_results_are_http_200(api, actual, status, delta, discrepancy):
    client, orchestrator = api
    payload = {**PAYLOAD, "actual_quantity": actual}
    expected = deepcopy(ACCEPTED)
    expected["result"] = {**payload, "receiving_status": status, "quantity_delta": delta, "discrepancy_quantity": discrepancy}
    expected["attempt"] = 3
    orchestrator.submit.return_value = expected
    response = await client.post("/api/receiving", json=payload)
    assert response.status_code == 200
    assert response.json() == expected
    assert response.json()["task_id"] == TASK_ID
    assert response.json()["agent_id"] == "receiving-2"
    orchestrator.submit.assert_awaited_once_with(payload)


async def test_request_identifiers_normalized_before_submit(api):
    client, orchestrator = api
    response = await client.post("/api/receiving", json={**PAYLOAD, "delivery_id": "  DEL-001\t", "sku": "\nSKU-001 "})
    assert response.status_code == 200
    orchestrator.submit.assert_awaited_once_with(PAYLOAD)


@pytest.mark.parametrize("field,value", [
    ("expected_quantity", 0), ("expected_quantity", -1),
    ("actual_quantity", -1), ("actual_quantity", 2**63),
    ("expected_quantity", 2**63),
    ("expected_quantity", True), ("actual_quantity", False),
    ("expected_quantity", 10.0), ("actual_quantity", 0.5),
    ("expected_quantity", "10"), ("actual_quantity", "10"),
    ("delivery_id", ""), ("delivery_id", " \t\n"),
    ("sku", ""), ("sku", " \t\n"), ("sku", 123),
    ("actual_quantity", None), ("expected_quantity", None),
    ("delivery_id", None), ("sku", None),
    ("extra", 1), ("task_id", TASK_ID),
])
async def test_invalid_payloads_use_contract_error_without_submit(api, field, value):
    client, orchestrator = api
    response = await client.post("/api/receiving", json={**PAYLOAD, field: value})
    assert_validation_error(response, field)
    orchestrator.submit.assert_not_awaited()
    assert orchestrator.processed_tasks == 0


@pytest.mark.parametrize("field", list(PAYLOAD))
async def test_required_fields(api, field):
    client, orchestrator = api
    payload = dict(PAYLOAD)
    del payload[field]
    response = await client.post("/api/receiving", json=payload)
    assert_validation_error(response, field)
    orchestrator.submit.assert_not_awaited()


@pytest.mark.parametrize("body", [b"{", b"{} {}", b"[]", b"null", b'"text"', b"", b"\xff"])
async def test_malformed_json_or_non_object(api, body):
    client, orchestrator = api
    response = await client.post("/api/receiving", content=body, headers={"Content-Type": "application/json"})
    assert_validation_error(response, "body")
    orchestrator.submit.assert_not_awaited()


def assert_validation_error(response, field):
    assert response.status_code == 422, response.text
    result = response.json()
    assert set(result) == {"task_id", "type", "attempt", "agent_id", "status", "result", "error"}
    assert result["task_id"] is None
    assert result["attempt"] is None
    assert result["agent_id"] is None
    assert result["status"] == "validation_error"
    assert result["result"] is None
    assert result["error"]["code"] == "INVALID_PAYLOAD"
    assert result["error"]["retryable"] is False
    assert any(detail["field"] == field and detail["message"] for detail in result["error"]["details"])


@pytest.mark.parametrize("status,code,http_status,agent_id", [
    ("validation_error", "INVALID_PAYLOAD", 422, "receiving-1"),
    ("validation_error", "INVALID_MESSAGE", 422, "receiving-2"),
    ("technical_error", "TASK_TIMEOUT", 504, None),
    ("technical_error", "NATS_UNAVAILABLE", 503, None),
    ("technical_error", "AGENT_INTERNAL_ERROR", 503, "receiving-1"),
])
async def test_orchestrator_errors_keep_envelope_and_http_status(api, status, code, http_status, agent_id):
    client, orchestrator = api
    expected = {
        "task_id": TASK_ID, "type": "receiving", "attempt": 4, "agent_id": agent_id,
        "status": status, "result": None,
        "error": {"code": code, "message": "Описание ошибки", "retryable": status == "technical_error", "details": []},
    }
    orchestrator.submit.return_value = expected
    response = await client.post("/api/receiving", json=PAYLOAD)
    assert response.status_code == http_status
    assert response.json() == expected
    # Повторные попытки выполняет оркестратор; API вызывает его ровно один раз.
    orchestrator.submit.assert_awaited_once_with(PAYLOAD)


@pytest.mark.parametrize("connected,http_status,status", [(True, 200, "ok"), (False, 503, "degraded")])
async def test_health(api, connected, http_status, status):
    client, orchestrator = api
    orchestrator.is_connected = connected
    response = await client.get("/health")
    assert response.status_code == http_status
    assert response.json() == {"status": status, "nats_connected": connected}
    orchestrator.submit.assert_not_awaited()


@pytest.mark.parametrize("connected", [True, False])
async def test_metrics_read_existing_orchestrator_statistics(api, connected):
    client, orchestrator = api
    orchestrator.is_connected = connected
    orchestrator.processed_tasks = 17
    orchestrator.pending_count = 3
    response = await client.get("/metrics")
    assert response.status_code == 200
    assert response.json() == {"processed_tasks": 17, "pending_tasks": 3}
    orchestrator.submit.assert_not_awaited()


async def test_api_does_not_create_an_extra_counter(api):
    client, orchestrator = api
    await client.post("/api/receiving", json=PAYLOAD)
    await client.post("/api/receiving", json={})
    assert (await client.get("/metrics")).json() == {"processed_tasks": 0, "pending_tasks": 0}
    assert orchestrator.submit.await_count == 1


async def test_swagger_and_openapi(api):
    client, orchestrator = api
    docs = await client.get("/docs")
    assert docs.status_code == 200
    assert "swagger-ui" in docs.text
    assert "/openapi.json" in docs.text
    response = await client.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert set(schema["paths"]) == {"/api/receiving", "/health", "/metrics"}
    receiving = schema["paths"]["/api/receiving"]["post"]
    assert "приёмку" in receiving["summary"]
    assert {"200", "422", "503", "504"} <= receiving["responses"].keys()
    examples = receiving["requestBody"]["content"]["application/json"]["examples"]
    assert examples["shortage"]["value"]["actual_quantity"] == 7
    assert examples["surplus"]["value"]["actual_quantity"] == 12
    model = schema["components"]["schemas"]["ReceivingRequest"]
    assert set(model["required"]) == set(PAYLOAD)
    assert model["additionalProperties"] is False
    orchestrator.submit.assert_not_awaited()


async def test_parallel_http_requests_share_one_orchestrator(api):
    client, orchestrator = api

    async def submit(payload):
        await asyncio.sleep(0)
        result = deepcopy(ACCEPTED)
        result["task_id"] = str(uuid4())
        result["result"].update(payload)
        return result

    orchestrator.submit.side_effect = submit
    responses = await asyncio.gather(*(client.post("/api/receiving", json={**PAYLOAD, "delivery_id": f"D-{i}"}) for i in range(10)))
    assert all(response.status_code == 200 for response in responses)
    assert len({response.json()["task_id"] for response in responses}) == 10
    assert [response.json()["result"]["delivery_id"] for response in responses] == [f"D-{i}" for i in range(10)]
    orchestrator.connect.assert_awaited_once()
    assert orchestrator.submit.await_count == 10


async def test_lifespan_creates_connects_and_closes_orchestrator():
    orchestrator = make_orchestrator()
    factory = MagicMock(return_value=orchestrator)
    app = create_app(orchestrator_factory=factory)
    factory.assert_not_called()
    async with app.router.lifespan_context(app):
        factory.assert_called_once_with()
        orchestrator.connect.assert_awaited_once()
        orchestrator.close.assert_not_awaited()
        assert app.state.orchestrator is orchestrator
    orchestrator.close.assert_awaited_once()


async def test_startup_failure_still_closes_orchestrator():
    orchestrator = make_orchestrator()
    orchestrator.connect.side_effect = ConnectionError("NATS недоступен")
    app = create_app(orchestrator_factory=lambda: orchestrator)
    with pytest.raises(ConnectionError):
        async with app.router.lifespan_context(app):
            pytest.fail("Запуск не должен завершиться успешно")
    orchestrator.close.assert_awaited_once()


async def test_old_receiving_path_not_exposed(api):
    client, orchestrator = api
    response = await client.post("/tasks/receiving", json=PAYLOAD)
    assert response.status_code == 404
    orchestrator.submit.assert_not_awaited()


@pytest.mark.parametrize("code", [422, 503, 504])
async def test_swagger_error_examples_match_actual_responses(api, code):
    client, orchestrator = api
    schema = (await client.get("/openapi.json")).json()
    example = schema["paths"]["/api/receiving"]["post"]["responses"][str(code)]["content"]["application/json"]["example"]
    if code == 422:
        response = await client.post("/api/receiving", json={**PAYLOAD, "sku": ""})
        orchestrator.submit.assert_not_awaited()
    else:
        orchestrator.submit.return_value = deepcopy(example)
        response = await client.post("/api/receiving", json=PAYLOAD)
    assert response.status_code == code
    assert response.json() == example
    assert example["result"] is None
    assert isinstance(example["error"]["retryable"], bool)


@pytest.mark.parametrize("connected,code", [(True, 200), (False, 503)])
async def test_swagger_health_examples_match_actual_responses(api, connected, code):
    client, orchestrator = api
    orchestrator.is_connected = connected
    schema = (await client.get("/openapi.json")).json()
    example = schema["paths"]["/health"]["get"]["responses"][str(code)]["content"]["application/json"]["example"]
    response = await client.get("/health")
    assert response.status_code == code
    assert response.json() == example
