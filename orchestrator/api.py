"""REST API приёмки товара поверх существующего NATS-оркестратора."""

from contextlib import asynccontextmanager
from copy import deepcopy
from typing import Annotated

from fastapi import Body, FastAPI, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .api_models import HealthResponse, MetricsResponse, ReceivingRequest, ReceivingResponse
from .core import Orchestrator
from .models import error_response

REQUEST_EXAMPLES = {
    "accepted": {"summary": "Совпадение количества", "value": {"delivery_id": "DEL-001", "sku": "SKU-001", "expected_quantity": 10, "actual_quantity": 10}},
    "shortage": {"summary": "Недостача трёх единиц", "value": {"delivery_id": "DEL-002", "sku": "SKU-002", "expected_quantity": 10, "actual_quantity": 7}},
    "surplus": {"summary": "Излишек двух единиц", "value": {"delivery_id": "DEL-003", "sku": "SKU-003", "expected_quantity": 10, "actual_quantity": 12}},
}

SUCCESS_EXAMPLE = {
    "task_id": "7f85ea4b-5daa-4a56-9fd8-4ed782f4e62c", "type": "receiving", "attempt": 1,
    "agent_id": "receiving-1", "status": "completed",
    "result": {"delivery_id": "DEL-001", "sku": "SKU-001", "expected_quantity": 10, "actual_quantity": 10, "receiving_status": "accepted", "quantity_delta": 0, "discrepancy_quantity": 0},
    "error": None,
}

VALIDATION_EXAMPLE = error_response(
    None, None, "INVALID_PAYLOAD", "Некорректные данные приёмки",
    status="validation_error", retryable=False,
    details=[{"field": "sku", "message": "Обязательна непустая строка"}],
)
UNAVAILABLE_EXAMPLE = error_response(
    SUCCESS_EXAMPLE["task_id"], 1, "NATS_UNAVAILABLE", "Соединение с NATS недоступно",
)
TIMEOUT_EXAMPLE = error_response(
    SUCCESS_EXAMPLE["task_id"], 4, "TASK_TIMEOUT", "Результат не получен после 4 попыток",
)
HEALTH_OK_EXAMPLE = {"status": "ok", "nats_connected": True}
HEALTH_UNAVAILABLE_EXAMPLE = {"status": "degraded", "nats_connected": False}

VALIDATION_MESSAGES = {
    "missing": "Обязательное поле отсутствует",
    "extra_forbidden": "Неизвестное поле",
    "string_type": "Ожидается строка",
    "string_too_short": "Обязательна непустая строка",
    "int_type": "Ожидается целое число без преобразования из строки, дроби или логического значения",
    "greater_than_equal": "Значение меньше допустимого минимума",
    "less_than_equal": "Значение превышает допустимый максимум",
    "json_invalid": "Некорректный JSON",
    "model_attributes_type": "Ожидается JSON-объект",
    "model_type": "Ожидается JSON-объект",
}


def create_app(*, orchestrator_factory=Orchestrator):
    @asynccontextmanager
    async def lifespan(app):
        orchestrator = orchestrator_factory()
        app.state.orchestrator = orchestrator
        try:
            await orchestrator.connect()
            yield
        finally:
            await orchestrator.close()

    app = FastAPI(
        title="Управление складом — приёмка товара",
        description="Лабораторная работа №13, вариант 3. Асинхронный REST API передаёт задачи Python-оркестратору и Go-агентам через NATS.",
        version="0.1.0", lifespan=lifespan,
        openapi_tags=[{"name": "Приёмка", "description": "Запуск проверки товарной позиции поставки"}, {"name": "Мониторинг", "description": "Состояние и статистика оркестратора"}],
    )

    def invalid_http_response(request, details):
        request.app.state.orchestrator.logger.error("Ошибка HTTP-входа task_id= details=%s", details)
        result = error_response(None, None, "INVALID_PAYLOAD", "Некорректные данные приёмки", status="validation_error", retryable=False, details=details)
        return JSONResponse(status_code=422, content=ReceivingResponse.model_validate(result).model_dump())

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        details = []
        for error in exc.errors():
            location = error.get("loc", ())
            field = ".".join(str(part) for part in location if part != "body") or "body"
            if error["type"] == "json_invalid":
                field = "body"
            details.append({"field": field, "message": VALIDATION_MESSAGES.get(error["type"], "Некорректное значение поля")})
        return invalid_http_response(request, details)

    @app.exception_handler(StarletteHTTPException)
    async def malformed_encoding(request: Request, exc: StarletteHTTPException):
        # FastAPI оборачивает ошибку декодирования тела в HTTP 400, тогда как
        # контракт приёмки требует общую оболочку 422 для неразбираемого JSON.
        if request.url.path == "/api/receiving" and exc.status_code == 400 and isinstance(exc.__cause__, UnicodeError):
            return invalid_http_response(request, [{"field": "body", "message": "Некорректная кодировка UTF-8"}])
        return await http_exception_handler(request, exc)

    @app.post(
        "/api/receiving", tags=["Приёмка"], summary="Проверить приёмку товара",
        description="Передаёт одну товарную позицию оркестратору и ожидает результат Go-агента. Совпадение, недостача и излишек возвращаются с HTTP 200. Повторы и таймауты контролирует существующий оркестратор.",
        response_model=ReceivingResponse,
        responses={
            200: {"description": "Проверка выполнена: совпадение, недостача или излишек", "content": {"application/json": {"example": SUCCESS_EXAMPLE}}},
            422: {"model": ReceivingResponse, "description": "Ошибка валидации запроса или задачи", "content": {"application/json": {"example": VALIDATION_EXAMPLE}}},
            503: {"model": ReceivingResponse, "description": "NATS недоступен либо получена окончательная техническая ошибка агента", "content": {"application/json": {"example": UNAVAILABLE_EXAMPLE}}},
            504: {"model": ReceivingResponse, "description": "Истекло время ожидания результата после разрешённых попыток", "content": {"application/json": {"example": TIMEOUT_EXAMPLE}}},
        },
    )
    async def receiving(
        payload: Annotated[ReceivingRequest, Body(openapi_examples=REQUEST_EXAMPLES)],
        request: Request, response: Response,
    ):
        result = ReceivingResponse.model_validate(await request.app.state.orchestrator.submit(payload.model_dump()))
        if result.status == "validation_error":
            response.status_code = 422
        elif result.status == "technical_error":
            response.status_code = 504 if result.error.code == "TASK_TIMEOUT" else 503
        return result

    @app.get(
        "/health", tags=["Мониторинг"], summary="Проверить готовность приложения",
        description="HTTP 200 при готовом подключении к NATS; HTTP 503 при потере связи или завершении оркестратора. Не проверяет наличие агентов или доставку отдельной задачи.",
        response_model=HealthResponse,
        responses={
            200: {"description": "Приложение готово", "content": {"application/json": {"example": HEALTH_OK_EXAMPLE}}},
            503: {"model": HealthResponse, "description": "Оркестратор не готов к обмену через NATS", "content": {"application/json": {"example": HEALTH_UNAVAILABLE_EXAMPLE}}},
        },
    )
    async def health(request: Request, response: Response):
        connected = request.app.state.orchestrator.is_connected
        if not connected:
            response.status_code = 503
        return HealthResponse(status="ok" if connected else "degraded", nats_connected=connected)

    @app.get(
        "/metrics", tags=["Мониторинг"], summary="Получить статистику задач",
        description="Возвращает JSON-снимок счётчика завершённых логических задач и текущих ожиданий. Счётчик хранится в памяти процесса оркестратора и сбрасывается при перезапуске; endpoint доступен также при потере связи с NATS.",
        response_model=MetricsResponse,
    )
    async def metrics(request: Request):
        orchestrator = request.app.state.orchestrator
        return MetricsResponse(processed_tasks=orchestrator.processed_tasks, pending_tasks=orchestrator.pending_count)

    generate_openapi = app.openapi

    def openapi_with_complete_examples():
        schema = generate_openapi()
        # При построении OpenAPI FastAPI удаляет значения None из примеров.
        # В контракте эти поля обязательны, поэтому восстанавливаем явные null
        # в готовой схеме, не меняя моделей или реальных HTTP-ответов.
        examples = {200: SUCCESS_EXAMPLE, 422: VALIDATION_EXAMPLE, 503: UNAVAILABLE_EXAMPLE, 504: TIMEOUT_EXAMPLE}
        for code, example in examples.items():
            schema["paths"]["/api/receiving"]["post"]["responses"][str(code)]["content"]["application/json"]["example"] = deepcopy(example)
        return schema

    app.openapi = openapi_with_complete_examples
    return app


app = create_app()
