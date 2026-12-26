"""Проверки оркестратора без сервера NATS и контейнеров."""

import asyncio
import json
import logging
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from nats.aio.client import Client
from nats.errors import ConnectionClosedError

from orchestrator import Config, Orchestrator
from orchestrator.models import RESULT_SUBJECT, TASK_SUBJECT


PAYLOAD = {"delivery_id": "DEL-001", "sku": "SKU-001", "expected_quantity": 10, "actual_quantity": 10}


def response_for(task, status="completed", *, retryable=True):
    response = {
        "task_id": task["task_id"], "type": "receiving", "attempt": task["attempt"],
        "agent_id": "receiving-1", "status": status, "result": None, "error": None,
    }
    if status == "completed":
        payload = task["payload"]
        delta = payload["actual_quantity"] - payload["expected_quantity"]
        response["result"] = {
            **payload, "receiving_status": "accepted" if delta == 0 else "shortage" if delta < 0 else "surplus",
            "quantity_delta": delta, "discrepancy_quantity": abs(delta),
        }
    else:
        response["error"] = {
            "code": "INVALID_PAYLOAD" if status == "validation_error" else "AGENT_INTERNAL_ERROR",
            "message": "Ошибка обработки", "retryable": retryable if status == "technical_error" else False,
            "details": [{"field": "sku", "message": "Некорректный SKU"}] if status == "validation_error" else [],
        }
    return response


async def emit(client, response):
    await client.result_cb(SimpleNamespace(data=json.dumps(response, ensure_ascii=False).encode("utf-8")))


def sent_tasks(client):
    return [json.loads(call.args[1]) for call in client.publish.await_args_list]


def make_client():
    client = MagicMock(spec=Client)
    client.is_connected = True
    client.connect = AsyncMock()
    client.flush = AsyncMock()
    client.publish = AsyncMock()
    client.drain = AsyncMock()

    async def close():
        client.is_connected = False

    async def subscribe(subject, *, cb):
        assert subject == RESULT_SUBJECT
        client.result_cb = cb
        return MagicMock()

    client.close = AsyncMock(side_effect=close)
    client.subscribe = AsyncMock(side_effect=subscribe)
    return client


@pytest_asyncio.fixture
async def env():
    client = make_client()
    logger = logging.Logger("test-orchestrator")
    logger.addHandler(logging.NullHandler())
    orchestrator = Orchestrator(Config(task_timeout=0.02, connect_timeout=0.2, shutdown_timeout=0.1), client=client, logger=logger)
    await orchestrator.connect()
    yield orchestrator, client
    await orchestrator.close()


@pytest.mark.parametrize("actual,status", [(10, "accepted"), (7, "shortage"), (12, "surplus"), (0, "shortage")])
async def test_success_and_business_results_without_retry(env, actual, status):
    orchestrator, client = env

    async def publish(subject, data):
        assert subject == TASK_SUBJECT
        await emit(client, response_for(json.loads(data)))

    client.publish.side_effect = publish
    response = await orchestrator.submit({**PAYLOAD, "actual_quantity": actual})
    assert response["status"] == "completed"
    assert response["result"]["receiving_status"] == status
    assert response["error"] is None
    assert UUID(response["task_id"]).version == 4
    assert response["agent_id"] == "receiving-1"
    assert response["attempt"] == 1
    assert client.publish.await_count == 1
    assert orchestrator.processed_tasks == 1
    assert orchestrator.pending_count == 0
    methods = [call[0] for call in client.mock_calls]
    assert methods.index("subscribe") < methods.index("flush") < methods.index("publish")


async def test_parallel_requests_receive_out_of_order(env):
    orchestrator, client = env
    requests = []

    async def publish(_, data):
        requests.append(json.loads(data))
        if len(requests) == 20:
            for task in reversed(requests):
                await emit(client, response_for(task))

    client.publish.side_effect = publish
    results = await asyncio.gather(*(orchestrator.submit({**PAYLOAD, "delivery_id": f"DEL-{i}"}) for i in range(20)))
    assert len({result["task_id"] for result in results}) == 20
    assert [result["result"]["delivery_id"] for result in results] == [f"DEL-{i}" for i in range(20)]
    assert all(result["attempt"] == 1 for result in results)
    assert orchestrator.processed_tasks == 20
    assert orchestrator.pending_count == 0


async def test_timeout_without_retries(env):
    orchestrator, client = env
    orchestrator.config = replace(orchestrator.config, max_retries=0)
    result = await orchestrator.submit(PAYLOAD)
    assert result["error"]["code"] == "TASK_TIMEOUT"
    assert result["attempt"] == 1
    assert result["agent_id"] is None
    assert client.publish.await_count == 1
    assert orchestrator.processed_tasks == 1
    assert orchestrator.pending_count == 0


async def test_timeout_exhausts_three_retries(env):
    orchestrator, client = env
    result = await orchestrator.submit(PAYLOAD)
    tasks = sent_tasks(client)
    assert result["error"]["code"] == "TASK_TIMEOUT"
    assert result["attempt"] == 4
    assert [task["attempt"] for task in tasks] == [1, 2, 3, 4]
    assert len({task["task_id"] for task in tasks}) == 1
    assert all(task["payload"] == PAYLOAD for task in tasks)
    assert orchestrator.processed_tasks == 1
    assert orchestrator.pending_count == 0


async def test_retry_after_agent_technical_failure(env):
    orchestrator, client = env

    async def publish(_, data):
        task = json.loads(data)
        await emit(client, response_for(task, "technical_error" if task["attempt"] == 1 else "completed"))

    client.publish.side_effect = publish
    result = await orchestrator.submit(PAYLOAD)
    tasks = sent_tasks(client)
    assert result["status"] == "completed"
    assert result["attempt"] == 2
    assert len(tasks) == 2
    assert tasks[0]["task_id"] == tasks[1]["task_id"] == result["task_id"]
    assert orchestrator.pending_count == 0


async def test_retry_after_timeout(env):
    orchestrator, client = env

    async def publish(_, data):
        task = json.loads(data)
        if task["attempt"] == 2:
            await emit(client, response_for(task))

    client.publish.side_effect = publish
    result = await orchestrator.submit(PAYLOAD)
    assert result["status"] == "completed"
    assert result["attempt"] == 2
    assert client.publish.await_count == 2
    assert orchestrator.pending_count == 0


async def test_agent_failures_exhaust_retries(env):
    orchestrator, client = env

    async def publish(_, data):
        await emit(client, response_for(json.loads(data), "technical_error"))

    client.publish.side_effect = publish
    result = await orchestrator.submit(PAYLOAD)
    assert result["status"] == "technical_error"
    assert result["error"]["code"] == "AGENT_INTERNAL_ERROR"
    assert result["agent_id"] == "receiving-1"
    assert result["attempt"] == 4
    assert client.publish.await_count == 4
    assert orchestrator.pending_count == 0


@pytest.mark.parametrize("status", ["validation_error", "technical_error"])
async def test_non_retryable_agent_error(env, status):
    orchestrator, client = env

    async def publish(_, data):
        await emit(client, response_for(json.loads(data), status, retryable=False))

    client.publish.side_effect = publish
    result = await orchestrator.submit(PAYLOAD)
    assert result["status"] == status
    assert result["error"]["retryable"] is False
    assert client.publish.await_count == 1
    assert orchestrator.pending_count == 0


@pytest.mark.parametrize("payload", [{}, {**PAYLOAD, "sku": " "}, {**PAYLOAD, "actual_quantity": -1}, {**PAYLOAD, "expected_quantity": True}])
async def test_local_validation_without_publish(env, payload):
    orchestrator, client = env
    result = await orchestrator.submit(payload)
    assert result["status"] == "validation_error"
    assert result["task_id"] is None
    assert result["attempt"] is None
    assert result["error"]["retryable"] is False
    client.publish.assert_not_awaited()
    assert orchestrator.processed_tasks == 0
    assert orchestrator.pending_count == 0


async def test_late_unknown_and_duplicate_results(env):
    orchestrator, client = env
    first_task = None

    async def publish(_, data):
        nonlocal first_task
        task = json.loads(data)
        if task["attempt"] == 1:
            first_task = task
            return
        await emit(client, response_for(first_task))
        unknown = response_for(task)
        unknown["task_id"] = str(uuid4())
        await emit(client, unknown)
        assert not orchestrator._pending[(task["task_id"], 2)].future.done()
        result = response_for(task)
        await emit(client, result)
        await emit(client, result)

    client.publish.side_effect = publish
    result = await orchestrator.submit(PAYLOAD)
    assert result["attempt"] == 2
    assert client.publish.await_count == 2
    await emit(client, result)
    assert orchestrator.pending_count == 0
    assert orchestrator.processed_tasks == 1


async def test_malformed_and_mismatched_results_do_not_finish_wait(env):
    orchestrator, client = env

    async def publish(_, data):
        task = json.loads(data)
        for raw in (b"{", b"null", b"\xff", b"{}"):
            await client.result_cb(SimpleNamespace(data=raw))
        wrong = response_for(task)
        wrong["result"]["sku"] = "OTHER"
        await emit(client, wrong)
        wrong = response_for(task)
        wrong["result"]["quantity_delta"] = 1
        await emit(client, wrong)
        assert not orchestrator._pending[(task["task_id"], task["attempt"])].future.done()
        await emit(client, response_for(task))

    client.publish.side_effect = publish
    result = await orchestrator.submit(PAYLOAD)
    assert result["status"] == "completed"
    assert result["attempt"] == 1
    assert orchestrator.pending_count == 0


@pytest.mark.parametrize("failure", [OSError("сбой отправки"), ConnectionClosedError()])
async def test_publication_failures_exhaust_retries(env, failure):
    orchestrator, client = env
    client.publish.side_effect = failure
    result = await orchestrator.submit(PAYLOAD)
    assert result["error"]["code"] == "NATS_UNAVAILABLE"
    assert result["attempt"] == 4
    assert client.publish.await_count == 4
    assert orchestrator.pending_count == 0


async def test_success_after_publication_error(env):
    orchestrator, client = env

    async def publish(_, data):
        task = json.loads(data)
        if task["attempt"] == 1:
            raise OSError("временный сбой")
        await emit(client, response_for(task))

    client.publish.side_effect = publish
    result = await orchestrator.submit(PAYLOAD)
    assert result["status"] == "completed"
    assert result["attempt"] == 2
    assert orchestrator.pending_count == 0


async def test_disconnected_before_publication(env):
    orchestrator, client = env
    client.is_connected = False
    result = await orchestrator.submit(PAYLOAD)
    assert result["error"]["code"] == "NATS_UNAVAILABLE"
    assert result["attempt"] == 1
    client.publish.assert_not_awaited()
    assert orchestrator.pending_count == 0


async def test_cancellation_cleans_pending(env):
    orchestrator, client = env
    published = asyncio.Event()

    async def publish(*_):
        published.set()

    client.publish.side_effect = publish
    request = asyncio.create_task(orchestrator.submit(PAYLOAD))
    await asyncio.wait_for(published.wait(), timeout=1)
    assert orchestrator.pending_count == 1
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert orchestrator.pending_count == 0
    assert orchestrator.processed_tasks == 0
    await emit(client, response_for(sent_tasks(client)[0]))
    assert orchestrator.pending_count == 0


async def test_graceful_close_waits_for_active_task(env):
    orchestrator, client = env
    published = asyncio.Event()

    async def publish(*_):
        published.set()

    client.publish.side_effect = publish
    request = asyncio.create_task(orchestrator.submit(PAYLOAD))
    await asyncio.wait_for(published.wait(), timeout=1)
    closing = asyncio.create_task(orchestrator.close())
    await asyncio.sleep(0)
    assert not closing.done()
    with pytest.raises(RuntimeError):
        await orchestrator.submit(PAYLOAD)
    await emit(client, response_for(sent_tasks(client)[0]))
    result = await request
    await closing
    assert result["status"] == "completed"
    assert orchestrator.pending_count == 0
    client.drain.assert_awaited_once()
    client.close.assert_awaited_once()
    await orchestrator.close()
    client.close.assert_awaited_once()


async def test_close_cancels_tasks_after_deadline(env):
    orchestrator, client = env
    orchestrator.config = replace(orchestrator.config, task_timeout=1, shutdown_timeout=0.01)
    published = asyncio.Event()

    async def publish(*_):
        published.set()

    client.publish.side_effect = publish
    request = asyncio.create_task(orchestrator.submit(PAYLOAD))
    await asyncio.wait_for(published.wait(), timeout=1)
    await orchestrator.close()
    assert request.cancelled()
    assert orchestrator.pending_count == 0
    assert orchestrator.processed_tasks == 0


async def test_connect_failure_closes_partial_connection():
    client = make_client()
    client.flush.side_effect = ConnectionClosedError()
    logger = logging.Logger("connection-test")
    logger.addHandler(logging.NullHandler())
    orchestrator = Orchestrator(Config(), client=client, logger=logger)
    with pytest.raises(ConnectionClosedError):
        await orchestrator.connect()
    client.close.assert_awaited_once()
    with pytest.raises(RuntimeError):
        await orchestrator.submit(PAYLOAD)
    await orchestrator.close()


async def test_close_after_drain_failure(env):
    orchestrator, client = env
    client.drain.side_effect = ConnectionClosedError()
    await orchestrator.close()
    client.close.assert_awaited_once()
    assert orchestrator.pending_count == 0


async def test_connect_is_idempotent(env):
    orchestrator, client = env
    await orchestrator.connect()
    client.connect.assert_awaited_once()
    client.subscribe.assert_awaited_once()


async def test_close_waits_for_submit_not_unrelated_caller_work(env):
    orchestrator, client = env
    published = asyncio.Event()
    submitted = asyncio.Event()
    release_caller = asyncio.Event()

    async def publish(*_):
        published.set()

    async def caller():
        result = await orchestrator.submit(PAYLOAD)
        submitted.set()
        await release_caller.wait()
        return result

    client.publish.side_effect = publish
    request = asyncio.create_task(caller())
    try:
        await asyncio.wait_for(published.wait(), timeout=1)
        closing = asyncio.create_task(orchestrator.close())
        await asyncio.sleep(0)
        await emit(client, response_for(sent_tasks(client)[0]))
        await asyncio.wait_for(submitted.wait(), timeout=1)
        await asyncio.wait_for(closing, timeout=1)
        assert not request.done()
        release_caller.set()
        assert (await request)["status"] == "completed"
    finally:
        if not request.done():
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)


async def test_publication_deadline_is_technical_failure(env):
    orchestrator, client = env
    orchestrator.config = replace(orchestrator.config, max_retries=0)

    async def publish(*_):
        await asyncio.sleep(1)

    client.publish.side_effect = publish
    result = await orchestrator.submit(PAYLOAD)
    assert result["error"]["code"] == "NATS_UNAVAILABLE"
    assert result["attempt"] == 1
    assert orchestrator.pending_count == 0


async def test_invalid_result_keeps_waiting_until_timeout(env):
    orchestrator, client = env
    orchestrator.config = replace(orchestrator.config, max_retries=0)

    async def publish(_, data):
        response = response_for(json.loads(data))
        response["attempt"] = True
        await emit(client, response)

    client.publish.side_effect = publish
    result = await orchestrator.submit(PAYLOAD)
    assert result["error"]["code"] == "TASK_TIMEOUT"
    assert orchestrator.pending_count == 0


async def test_connection_readiness_tracks_lifecycle(env):
    orchestrator, client = env
    assert orchestrator.is_connected is True
    client.is_connected = False
    assert orchestrator.is_connected is False
    client.is_connected = True
    assert orchestrator.is_connected is True
    await orchestrator.close()
    assert orchestrator.is_connected is False


async def test_reconnect_does_not_expire_but_task_retry_limit_stays_three(env):
    orchestrator, client = env
    assert client.connect.await_args.kwargs["max_reconnect_attempts"] == -1
    assert orchestrator.config.max_retries == 3
