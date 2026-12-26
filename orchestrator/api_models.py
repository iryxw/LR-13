"""Модели HTTP-контрактов; решения о результате приёмки принимает Go-агент."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .models import MAX_QUANTITY, TASK_ID

Quantity = Annotated[int, Field(ge=0, le=MAX_QUANTITY)]
ExpectedQuantity = Annotated[int, Field(ge=1, le=MAX_QUANTITY)]
TaskID = Annotated[str, Field(pattern="^" + TASK_ID.pattern + "$")]
Attempt = Annotated[int, Field(ge=1, le=4)]
NonEmptyString = Annotated[str, Field(min_length=1)]


class ContractModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class ReceivingRequest(ContractModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)

    delivery_id: NonEmptyString = Field(description="Обязательный идентификатор поставки", examples=["DEL-001"])
    sku: NonEmptyString = Field(description="Обязательный идентификатор товара", examples=["SKU-001"])
    expected_quantity: ExpectedQuantity = Field(description="Ожидаемое количество в штуках: положительное целое число", examples=[10])
    actual_quantity: Quantity = Field(description="Фактическое количество в штуках: неотрицательное целое число", examples=[10])


class ReceivingResult(ContractModel):
    delivery_id: NonEmptyString = Field(description="Идентификатор поставки")
    sku: NonEmptyString = Field(description="Идентификатор товара")
    expected_quantity: ExpectedQuantity = Field(description="Ожидаемое количество")
    actual_quantity: Quantity = Field(description="Фактическое количество")
    receiving_status: Literal["accepted", "shortage", "surplus"] = Field(description="Результат приёмки, определённый Go-агентом")
    quantity_delta: Annotated[int, Field(ge=-MAX_QUANTITY, le=MAX_QUANTITY)] = Field(description="Знаковая разница количества, полученная от Go-агента")
    discrepancy_quantity: Quantity = Field(description="Абсолютная величина расхождения, полученная от Go-агента")


class ErrorDetail(ContractModel):
    field: str = Field(description="Поле с ошибкой либо body для ошибки всего тела")
    message: str = Field(description="Описание ошибки на русском языке")


class TaskError(ContractModel):
    code: NonEmptyString = Field(description="Машинный код ошибки")
    message: NonEmptyString = Field(description="Описание ошибки на русском языке")
    retryable: bool = Field(description="Допускает ли природа ошибки повтор; лимит попыток задаёт оркестратор")
    details: list[ErrorDetail] = Field(description="Ошибки отдельных полей; пустой массив для технических сбоев")


class ReceivingResponse(ContractModel):
    task_id: TaskID | None = Field(description="UUID v4 задачи; null, если задача ещё не создана")
    type: Literal["receiving"] = Field(description="Тип задачи")
    attempt: Attempt | None = Field(description="Номер последней попытки; null при отклонении HTTP-входа")
    agent_id: NonEmptyString | None = Field(description="Идентификатор выполнившего задачу Go-экземпляра; null при отсутствии ответа агента")
    status: Literal["completed", "validation_error", "technical_error"] = Field(description="Статус обработки задачи")
    result: ReceivingResult | None = Field(description="Бизнес-результат; null при ошибке")
    error: TaskError | None = Field(description="Описание ошибки; null при штатном результате")

    @model_validator(mode="after")
    def validate_envelope(self):
        # Проверяем только согласованность оболочки, не пересчитывая приёмку.
        if self.status == "completed":
            if self.result is None or self.error is not None or any(value is None for value in (self.task_id, self.attempt, self.agent_id)):
                raise ValueError("Штатный ответ должен содержать идентификаторы и результат без ошибки")
        elif self.result is not None or self.error is None:
            raise ValueError("Ответ с ошибкой должен содержать error и result: null")
        return self


class HealthResponse(ContractModel):
    status: Literal["ok", "degraded"] = Field(description="Готовность приложения обслуживать задачи")
    nats_connected: bool = Field(description="Есть ли готовое соединение оркестратора с NATS")


class MetricsResponse(ContractModel):
    processed_tasks: Annotated[int, Field(ge=0)] = Field(description="Завершённые логические задачи, включая окончательные ошибки")
    pending_tasks: Annotated[int, Field(ge=0)] = Field(description="Текущее число ожиданий ответа от агентов")
