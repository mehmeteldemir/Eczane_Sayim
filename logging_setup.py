"""Uygulama genelinde dönen (rotating) dosya loglamasını yapılandırır."""
import logging
import os
from logging.handlers import RotatingFileHandler

LOG_FILE_NAME = "sayim.log"
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 5
LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"

_configured = False


def configure_logging(log_dir: str, level: int = logging.INFO) -> None:
    """Kök logger'a dosya ve konsol çıktısı ekler; birden çok çağrıda tek kez uygular."""
    global _configured
    if _configured:
        return
    os.makedirs(log_dir, exist_ok=True)
    formatter = logging.Formatter(LOG_FORMAT)
    file_handler = RotatingFileHandler(
        os.path.join(log_dir, LOG_FILE_NAME),
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)
    _configured = True
