"""Мелочи, нужные обеим половинам сервера (инструкции и тикеты)."""
import hashlib
import logging
import re

LOGGER_NAME = "servicedesk-mcp"

logger = logging.getLogger(LOGGER_NAME)


def _short_hash(value: str) -> str:
    # blake2b, а не md5: не зависит от FIPS-политики сборки hashlib и от наличия
    # аргумента usedforsecurity. Хэш здесь чисто для имён файлов кэша.
    return hashlib.blake2b(value.encode("utf-8"), digest_size=4).hexdigest()


def _safe_name(name: str) -> str:
    return re.sub(r"[^\w\-.]", "_", name, flags=re.ASCII) or "file"
