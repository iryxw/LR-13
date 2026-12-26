"""Настройки оркестратора из переменных окружения."""

import math
import os
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    nats_url: str = "nats://127.0.0.1:4222"
    task_timeout: float = 5.0
    max_retries: int = 3
    connect_timeout: float = 5.0
    shutdown_timeout: float = 25.0
    log_dir: str = "logs"
    orchestrator_id: str = "orchestrator-1"

    def __post_init__(self):
        if not self.nats_url.strip() or any(not part.strip() for part in self.nats_url.split(",")):
            raise ValueError("NATS_URL должен содержать адреса сервера через запятую")
        for name in ("task_timeout", "connect_timeout", "shutdown_timeout"):
            value = getattr(self, name)
            if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} должен быть положительным конечным числом")
        if type(self.max_retries) is not int or not 0 <= self.max_retries <= 3:
            raise ValueError("MAX_RETRIES должен быть целым числом от 0 до 3")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", self.orchestrator_id):
            raise ValueError("ORCHESTRATOR_ID должен содержать 1–64 безопасных символа имени")
        if not self.log_dir.strip():
            raise ValueError("LOG_DIR не должен быть пустым")

    @classmethod
    def from_env(cls):
        return cls(
            nats_url=os.getenv("NATS_URL", "nats://127.0.0.1:4222"),
            task_timeout=float(os.getenv("TASK_TIMEOUT", "5")),
            max_retries=int(os.getenv("MAX_RETRIES", "3")),
            connect_timeout=float(os.getenv("NATS_CONNECT_TIMEOUT", "5")),
            shutdown_timeout=float(os.getenv("SHUTDOWN_TIMEOUT", "25")),
            log_dir=os.getenv("LOG_DIR", "logs"),
            orchestrator_id=os.getenv("ORCHESTRATOR_ID", "orchestrator-1"),
        )
