"""Отправка задач через NATS с ограниченными повторами и корреляцией ответов."""

import asyncio
import json
from dataclasses import dataclass
from uuid import uuid4

from nats.aio.client import Client
from nats.errors import Error as NATSError

from .config import Config
from .logging_config import close_logger, create_logger
from .models import RESULT_SUBJECT, TASK_SUBJECT, InvalidPayload, decode_response, error_response, validate_payload


@dataclass
class Pending:
    future: asyncio.Future
    payload: dict


class Orchestrator:
    """Один экземпляр используется в одном asyncio event loop, запросы параллельны."""

    def __init__(self, config=None, *, client=None, logger=None):
        self.config = config if config is not None else Config.from_env()
        self._nc = client if client is not None else Client()
        self._owns_logger = logger is None
        self.logger = logger if logger is not None else create_logger(self.config)
        self._pending = {}
        self._active = {}
        self._lifecycle_lock = asyncio.Lock()
        self._ready = False
        self._closing = False
        self._closed = False
        self.processed_tasks = 0

    @property
    def pending_count(self):
        return len(self._pending)

    @property
    def is_connected(self):
        """Готовность оркестратора обслуживать запросы через NATS."""
        return self._ready and not self._closing and not self._closed and self._nc.is_connected

    async def connect(self):
        async with self._lifecycle_lock:
            if self._closing or self._closed:
                raise RuntimeError("Оркестратор завершает работу")
            if self._ready:
                return
            try:
                async with asyncio.timeout(self.config.connect_timeout):
                    await self._nc.connect(
                        servers=[part.strip() for part in self.config.nats_url.split(",")],
                        name=self.config.orchestrator_id,
                        connect_timeout=self.config.connect_timeout,
                        # Восстановление соединения не ограничивает число
                        # попыток задачи: max_retries по-прежнему не более 3.
                        max_reconnect_attempts=-1, reconnect_time_wait=1,
                        error_cb=self._on_error, disconnected_cb=self._on_disconnected,
                        reconnected_cb=self._on_reconnected,
                        drain_timeout=self.config.shutdown_timeout,
                    )
                    await self._nc.subscribe(RESULT_SUBJECT, cb=self._on_result)
                    await self._nc.flush(timeout=self.config.connect_timeout)
                self._ready = True
                self.logger.info("Подписка на результаты готова task_id= subject=%s", RESULT_SUBJECT)
            except BaseException:
                await self._nc.close()
                self.logger.error("Не удалось подключиться к NATS или подтвердить подписку task_id=")
                raise

    async def __aenter__(self):
        try:
            await self.connect()
        except BaseException:
            await self.close()
            raise
        return self

    async def __aexit__(self, *_):
        await self.close()

    async def submit(self, payload):
        if not self._ready or self._closing or self._closed:
            raise RuntimeError("Оркестратор не подключён или завершает работу")
        try:
            payload = validate_payload(payload)
        except InvalidPayload as exc:
            self.logger.error("Ошибка входных данных task_id= details=%s", exc.details)
            return error_response(None, None, "INVALID_PAYLOAD", str(exc), status="validation_error", retryable=False, details=exc.details)

        task_id = str(uuid4())
        owner = asyncio.current_task()
        finished = asyncio.get_running_loop().create_future()
        self._active[finished] = owner
        try:
            if not self._nc.is_connected:
                return self._finish(error_response(task_id, 1, "NATS_UNAVAILABLE", "Соединение с NATS недоступно"))
            for attempt in range(1, self.config.max_retries + 2):
                future = asyncio.get_running_loop().create_future()
                key = (task_id, attempt)
                self._pending[key] = Pending(future, payload)
                task = {"task_id": task_id, "type": "receiving", "attempt": attempt, "payload": payload}
                publishing = True
                try:
                    async with asyncio.timeout(self.config.task_timeout):
                        await self._nc.publish(TASK_SUBJECT, json.dumps(task, ensure_ascii=False, allow_nan=False).encode("utf-8"))
                        await self._nc.flush(timeout=self.config.task_timeout)
                        publishing = False
                        self.logger.info("Задача отправлена task_id=%s attempt=%s", task_id, attempt)
                        response = await future
                except TimeoutError:
                    code = "NATS_UNAVAILABLE" if publishing else "TASK_TIMEOUT"
                    response = error_response(task_id, attempt, code, "Истекло время отправки задачи" if publishing else f"Результат не получен после {attempt} попыток")
                except (NATSError, OSError):
                    response = error_response(task_id, attempt, "NATS_UNAVAILABLE", "Не удалось отправить задачу через NATS")
                finally:
                    self._pending.pop(key, None)
                    if not future.done():
                        future.cancel()
                if response["status"] != "technical_error" or not response["error"]["retryable"]:
                    return self._finish(response)
                self.logger.error("Техническая ошибка task_id=%s attempt=%s code=%s", task_id, attempt, response["error"]["code"])
                if attempt == self.config.max_retries + 1:
                    return self._finish(response)
        finally:
            self._active.pop(finished, None)
            finished.set_result(None)

    def _finish(self, response):
        # Все изменения счётчика выполняются без await в одном event loop.
        self.processed_tasks += 1
        log = self.logger.info if response["status"] == "completed" else self.logger.error
        log("Задача завершена task_id=%s attempt=%s agent_id=%s status=%s processed_tasks=%s", response["task_id"], response["attempt"], response["agent_id"], response["status"], self.processed_tasks)
        return response

    async def _on_result(self, msg):
        try:
            response = decode_response(msg.data)
        except (ValueError, UnicodeError, TypeError) as exc:
            self.logger.error("Некорректный ответ проигнорирован task_id= error=%s", exc)
            return
        key = (response["task_id"], response["attempt"])
        pending = self._pending.get(key)
        if pending is None or pending.future.done():
            self.logger.info("Устаревший, неизвестный или дублирующий ответ проигнорирован task_id=%s attempt=%s", *key)
            return
        if response["status"] == "completed" and any(response["result"][field] != value for field, value in pending.payload.items()):
            self.logger.error("Результат не соответствует исходным данным task_id=%s attempt=%s", *key)
            return
        pending.future.set_result(response)

    async def _on_error(self, error):
        self.logger.error("Ошибка NATS task_id= error=%s", error)

    async def _on_disconnected(self):
        self.logger.error("Соединение с NATS прервано task_id=")

    async def _on_reconnected(self):
        self.logger.info("Соединение с NATS восстановлено task_id=")

    async def close(self):
        async with self._lifecycle_lock:
            if self._closed:
                return
            self._closing = True
            try:
                if self._active:
                    _, pending = await asyncio.wait(tuple(self._active), timeout=self.config.shutdown_timeout)
                    owners = [self._active[finished] for finished in pending if finished in self._active]
                    for task in owners:
                        task.cancel()
                    if owners:
                        await asyncio.gather(*owners, return_exceptions=True)
                if self._ready and self._nc.is_connected:
                    try:
                        await asyncio.wait_for(self._nc.drain(), timeout=self.config.shutdown_timeout)
                    except (TimeoutError, NATSError, OSError) as exc:
                        self.logger.error("Ошибка завершения NATS task_id= error=%s", exc)
            finally:
                try:
                    await self._nc.close()
                finally:
                    self._ready = False
                    self._closed = True
                    for pending in self._pending.values():
                        pending.future.cancel()
                    self._pending.clear()
                    self.logger.info("Оркестратор завершил работу task_id= processed_tasks=%s", self.processed_tasks)
                    if self._owns_logger:
                        close_logger(self.logger)
