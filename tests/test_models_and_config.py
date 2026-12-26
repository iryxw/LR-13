"""Строгая валидация контрактов, окружения и вывода логов."""

import json
from dataclasses import replace

import pytest

from orchestrator import Config
from orchestrator.logging_config import close_logger, create_logger
from orchestrator.models import InvalidPayload, decode_response, validate_payload


PAYLOAD = {"delivery_id": "D", "sku": "S", "expected_quantity": 10, "actual_quantity": 0}


@pytest.mark.parametrize("field,value", [
    ("expected_quantity", 0), ("actual_quantity", -1),
    ("expected_quantity", True), ("actual_quantity", False),
    ("expected_quantity", 10.0), ("actual_quantity", "0"),
    ("actual_quantity", None), ("actual_quantity", 2**63),
    ("delivery_id", " "), ("sku", ""), ("sku", 123),
])
def test_payload_rejects_invalid_values(field, value):
    with pytest.raises(InvalidPayload) as exc:
        validate_payload({**PAYLOAD, field: value})
    assert any(detail["field"] == field for detail in exc.value.details)


@pytest.mark.parametrize("field", list(PAYLOAD))
def test_all_payload_fields_required(field):
    payload = dict(PAYLOAD)
    del payload[field]
    with pytest.raises(InvalidPayload):
        validate_payload(payload)


@pytest.mark.parametrize("payload", [None, [], "text", {**PAYLOAD, "extra": 1}])
def test_payload_requires_exact_object(payload):
    with pytest.raises(InvalidPayload):
        validate_payload(payload)


def test_payload_normalizes_without_mutation_and_supports_int64():
    payload = {**PAYLOAD, "delivery_id": "  Del-1 ", "sku": " Sku-1\t", "expected_quantity": 2**63 - 1}
    result = validate_payload(payload)
    assert result["delivery_id"] == "Del-1"
    assert result["sku"] == "Sku-1"
    assert result["expected_quantity"] == 2**63 - 1
    assert payload["delivery_id"] == "  Del-1 "


@pytest.mark.parametrize("change", [
    {"task_timeout": 0}, {"task_timeout": float("nan")},
    {"connect_timeout": -1}, {"shutdown_timeout": float("inf")},
    {"max_retries": 4}, {"max_retries": -1}, {"max_retries": True},
    {"orchestrator_id": "../other"}, {"log_dir": " "}, {"nats_url": ""},
])
def test_invalid_config(change):
    with pytest.raises(ValueError):
        replace(Config(), **change)


def test_settings_from_environment(monkeypatch):
    settings = {
        "NATS_URL": "nats://host:4222", "TASK_TIMEOUT": "1.5", "MAX_RETRIES": "2",
        "NATS_CONNECT_TIMEOUT": "2.5", "SHUTDOWN_TIMEOUT": "10", "LOG_DIR": "custom-logs", "ORCHESTRATOR_ID": "orchestrator-2",
    }
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    cfg = Config.from_env()
    assert cfg == Config("nats://host:4222", 1.5, 2, 2.5, 10, "custom-logs", "orchestrator-2")


def test_logger_console_file_append_and_close(tmp_path, capsys):
    cfg = Config(log_dir=str(tmp_path))
    for _ in range(2):
        logger = create_logger(cfg)
        logger.info("Задача завершена task_id=task-1 processed_tasks=1")
        logger.error("Ошибка task_id=task-2 processed_tasks=2")
        close_logger(logger)
        assert not logger.handlers
    console = capsys.readouterr().out
    text = (tmp_path / "orchestrator-1.log").read_text(encoding="utf-8")
    assert text == console
    assert text.count("INFO") == 2
    assert text.count("ERROR") == 2
    assert "task_id=task-1" in text
    assert "processed_tasks=2" in text


def test_documented_responses_are_accepted():
    # Читаем реальные опубликованные в документации JSON-ответы Go-агента.
    import re
    from pathlib import Path

    document = (Path(__file__).parents[1] / "docs" / "contracts.md").read_text(encoding="utf-8")
    checked = 0
    for block in re.findall(r"```json\s*\n(.*?)\n```", document, re.S):
        value = json.loads(block)
        if value.get("agent_id") and "status" in value:
            assert decode_response(block.encode("utf-8")) == value
            checked += 1
    assert checked == 4
