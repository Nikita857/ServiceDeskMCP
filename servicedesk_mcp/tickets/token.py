"""Единый формат токена хода ServiceDesk."""
import re

from ..config import TURN_TOKEN_BODY_LENGTH, TURN_TOKEN_PREFIX

_TURN_TOKEN_RE = re.compile(
    rf"{re.escape(TURN_TOKEN_PREFIX)}[A-Za-z0-9]{{{TURN_TOKEN_BODY_LENGTH}}}"
)


def is_turn_token(value: str) -> bool:
    return isinstance(value, str) and _TURN_TOKEN_RE.fullmatch(value) is not None
