"""Проверка работающей системы через HTTP без дополнительных зависимостей."""

import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import UUID, uuid4


def request(base_url, path, payload=None):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(base_url.rstrip("/") + path, data=data, headers={"Content-Type": "application/json"} if data is not None else {})
    try:
        response = build_opener(ProxyHandler({})).open(req, timeout=30)
    except HTTPError as exc:
        response = exc
    with response:
        content = response.read().decode("utf-8")
        try:
            value = json.loads(content)
        except ValueError:
            value = content
        return response.status, value


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--requests", type=int, default=30)
    parser.add_argument("--log-dir", type=Path, default=Path("logs"))
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    check(args.requests >= 2, "Для проверки двух агентов требуется минимум два запроса")
    status, health = request(args.base_url, "/health")
    check(status == 200 and health == {"status": "ok", "nats_connected": True}, f"Не готово /health: {health}")
    status, before = request(args.base_url, "/metrics")
    check(status == 200 and before["pending_tasks"] == 0, f"Ошибка /metrics: {before}")
    status, docs = request(args.base_url, "/docs")
    check(status == 200 and "swagger-ui" in docs, "Swagger UI недоступен")
    batch = uuid4().hex[:12]
    scenarios = []
    for name, actual, business_status, delta, discrepancy in [
        ("accepted", 10, "accepted", 0, 0),
        ("shortage", 7, "shortage", -3, 3),
        ("surplus", 12, "surplus", 2, 2),
        ("full_shortage", 0, "shortage", -10, 10),
    ]:
        payload = {"delivery_id": f"DEMO-{batch}-{name}", "sku": "SKU-001", "expected_quantity": 10, "actual_quantity": actual}
        status, response = request(args.base_url, "/api/receiving", payload)
        check(status == 200 and response["status"] == "completed" and response["error"] is None, f"Ошибка сценария {name}: {response}")
        check(response["result"] == {**payload, "receiving_status": business_status, "quantity_delta": delta, "discrepancy_quantity": discrepancy}, f"Неверный бизнес-результат {name}")
        check(UUID(response["task_id"]).version == 4 and response["attempt"] == 1, f"Неожиданные идентификатор или повтор в {name}")
        check(response["agent_id"] in ("receiving-1", "receiving-2"), "Неизвестный агент")
        scenarios.append({"name": name, "http_status": status, "response": response})
    invalid_cases = []
    base = {"delivery_id": "INVALID", "sku": "SKU-001", "expected_quantity": 10, "actual_quantity": 10}
    for field, value in [("expected_quantity", 0), ("actual_quantity", -1), ("sku", " "), ("actual_quantity", 10.0)]:
        status, response = request(args.base_url, "/api/receiving", {**base, field: value})
        check(status == 422 and response["status"] == "validation_error" and response["task_id"] is None, f"Некорректный вход не отклонён: {field}={value}")
        invalid_cases.append({"field": field, "value": value, "http_status": status})

    def send(index):
        payload = {"delivery_id": f"LOAD-{batch}-{index:02}", "sku": "SKU-001", "expected_quantity": 10, "actual_quantity": 10}
        status, response = request(args.base_url, "/api/receiving", payload)
        check(status == 200 and response["status"] == "completed" and response["result"]["receiving_status"] == "accepted", f"Сбой нагрузочного запроса {index}: {response}")
        check(response["attempt"] == 1 and UUID(response["task_id"]).version == 4, "Нагрузочный запрос потребовал повтор или потерял идентификатор")
        check(all(response["result"][key] == value for key, value in payload.items()), "Результат не соответствует запросу")
        return {"task_id": response["task_id"], "agent_id": response["agent_id"], "attempt": response["attempt"], "delivery_id": payload["delivery_id"]}

    with ThreadPoolExecutor(max_workers=6) as pool:
        tasks = list(pool.map(send, range(1, args.requests + 1)))
    check(len({task["task_id"] for task in tasks}) == args.requests, "Идентификаторы задач повторяются")
    distribution = dict(sorted(Counter(task["agent_id"] for task in tasks).items()))
    check(set(distribution) == {"receiving-1", "receiving-2"}, f"Запросы не распределились между двумя агентами: {distribution}")
    status, after = request(args.base_url, "/metrics")
    check(status == 200 and after["pending_tasks"] == 0, "Остались незавершённые ожидания")
    check(after["processed_tasks"] - before["processed_tasks"] == args.requests + 4, "Счётчик задач не соответствует числу корректных запросов")
    logs = {}
    for name in ("nats.log", "orchestrator-1.log", "receiving-1.log", "receiving-2.log"):
        path = args.log_dir / name
        check(path.is_file() and path.stat().st_size > 0, f"Не найден непустой лог: {path}")
        logs[name] = path.stat().st_size
    orchestrator_log = (args.log_dir / "orchestrator-1.log").read_text(encoding="utf-8")
    agent_logs = {agent: (args.log_dir / f"{agent}.log").read_text(encoding="utf-8") for agent in distribution}
    for task in tasks:
        check(task["task_id"] in orchestrator_log and task["task_id"] in agent_logs[task["agent_id"]], "Нет записи задачи в логах оркестратора и её исполнителя")
        check(all(task["task_id"] not in text for agent, text in agent_logs.items() if agent != task["agent_id"]), "Одна нагрузочная задача обнаружена у обоих агентов")
    report = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(), "base_url": args.base_url,
        "batch_id": batch, "health": health, "docs_status": 200,
        "scenarios": scenarios, "invalid_cases": invalid_cases,
        "load_requests": args.requests, "distribution": distribution,
        "metrics_before": before, "metrics_after": after, "log_bytes": logs, "tasks": tasks,
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key not in ("scenarios", "tasks")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
