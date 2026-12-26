"""Одновременная запись INFO/ERROR в консоль и файл."""

import logging
import sys
from pathlib import Path


def create_logger(config):
    # Отдельный экземпляр Logger не добавляет повторные обработчики в глобальный реестр.
    logger = logging.Logger(config.orchestrator_id, level=logging.INFO)
    logger.propagate = False
    Path(config.log_dir).mkdir(parents=True, exist_ok=True)
    file_handler = logging.FileHandler(Path(config.log_dir) / f"{config.orchestrator_id}.log", encoding="utf-8")
    console_handler = logging.StreamHandler(sys.stdout)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    for handler in (console_handler, file_handler):
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return logger


def close_logger(logger):
    for handler in list(logger.handlers):
        handler.flush()
        handler.close()
        logger.removeHandler(handler)
