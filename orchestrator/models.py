"""Проверка контрактов без HTTP и сторонних библиотек валидации."""

import json
import re

TASK_SUBJECT = "warehouse.receiving.tasks"
RESULT_SUBJECT = "warehouse.receiving.results"
MAX_QUANTITY = 2**63 - 1
TASK_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
PAYLOAD_FIELDS = {"delivery_id", "sku", "expected_quantity", "actual_quantity"}


class InvalidPayload(ValueError):
    def __init__(self, details):
        super().__init__("Некорректные данные приёмки")
        self.details = details


def validate_payload(payload):
    if not isinstance(payload, dict):
        raise InvalidPayload([{"field": "body", "message": "Ожидается JSON-объект"}])
    details = []
    for field in sorted(PAYLOAD_FIELDS - payload.keys()):
        details.append({"field": field, "message": "Обязательное поле отсутствует"})
    for field in sorted(payload.keys() - PAYLOAD_FIELDS, key=str):
        details.append({"field": str(field), "message": "Неизвестное поле"})
    for field in ("delivery_id", "sku"):
        if field in payload and (not isinstance(payload[field], str) or not payload[field].strip()):
            details.append({"field": field, "message": "Обязательна непустая строка"})
    for field, minimum in (("expected_quantity", 1), ("actual_quantity", 0)):
        if field in payload and (type(payload[field]) is not int or not minimum <= payload[field] <= MAX_QUANTITY):
            details.append({"field": field, "message": f"Ожидается целое число от {minimum} до {MAX_QUANTITY}"})
    if details:
        raise InvalidPayload(details)
    return {**payload, "delivery_id": payload["delivery_id"].strip(), "sku": payload["sku"].strip()}


def error_response(task_id, attempt, code, message, *, status="technical_error", retryable=True, details=None):
    return {
        "task_id": task_id, "type": "receiving", "attempt": attempt,
        "agent_id": None, "status": status, "result": None,
        "error": {"code": code, "message": message, "retryable": retryable, "details": details if details is not None else []},
    }


def _fields(value, expected):
    if not isinstance(value, dict) or set(value) != expected:
        raise ValueError("Неверный набор полей объекта результата")


def _reject_constant(value):
    raise ValueError(f"Недопустимая JSON-константа: {value}")


def decode_response(data):
    response = json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
    _fields(response, {"task_id", "type", "attempt", "agent_id", "status", "result", "error"})
    if not isinstance(response["task_id"], str) or not TASK_ID.fullmatch(response["task_id"]):
        raise ValueError("Некорректный task_id")
    if type(response["attempt"]) is not int or not 1 <= response["attempt"] <= 4:
        raise ValueError("Некорректный attempt")
    if response["type"] != "receiving" or not isinstance(response["agent_id"], str) or not response["agent_id"].strip():
        raise ValueError("Некорректный тип задачи или agent_id")
    status = response["status"]
    if status == "completed":
        result = response["result"]
        _fields(result, PAYLOAD_FIELDS | {"receiving_status", "quantity_delta", "discrepancy_quantity"})
        validate_payload({key: result[key] for key in PAYLOAD_FIELDS})
        delta = result["actual_quantity"] - result["expected_quantity"]
        expected_status = "accepted" if delta == 0 else "shortage" if delta < 0 else "surplus"
        if response["error"] is not None or result["receiving_status"] != expected_status:
            raise ValueError("Несогласованный бизнес-статус")
        for field, value in (("quantity_delta", delta), ("discrepancy_quantity", abs(delta))):
            if type(result[field]) is not int or result[field] != value:
                raise ValueError("Некорректное расхождение количества")
    elif status in ("validation_error", "technical_error"):
        error = response["error"]
        _fields(error, {"code", "message", "retryable", "details"})
        if response["result"] is not None or type(error["retryable"]) is not bool:
            raise ValueError("Несогласованные поля ошибки")
        if any(not isinstance(error[field], str) or not error[field].strip() for field in ("code", "message")):
            raise ValueError("Отсутствует описание ошибки")
        if not isinstance(error["details"], list):
            raise ValueError("details должен быть массивом")
        for detail in error["details"]:
            _fields(detail, {"field", "message"})
            if any(not isinstance(value, str) for value in detail.values()):
                raise ValueError("Некорректное описание поля")
        if status == "validation_error" and (error["retryable"] or error["code"] not in ("INVALID_PAYLOAD", "INVALID_MESSAGE")):
            raise ValueError("Некорректная ошибка валидации")
    else:
        raise ValueError("Неизвестный статус результата")
    return response
