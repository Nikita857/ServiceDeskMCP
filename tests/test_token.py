"""Нормализация и проверка JWT — единственное, что стоит между моделью и бэкендом."""
import pytest

from conftest import jwt
from servicedesk_mcp.tickets.token import _normalize_token, _token_problem, _token_subject

TOKEN = jwt()


@pytest.mark.parametrize("label, mangled", [
    ("префикс Bearer", "Bearer " + TOKEN),
    ("кавычки", '"' + TOKEN + '"'),
    ("обратные апострофы", "`" + TOKEN + "`"),
    ("угловые скобки", "<" + TOKEN + ">"),
    ("Bearer в кавычках", '"Bearer ' + TOKEN + '"'),
    ("перенос строки внутри", TOKEN[:20] + "\n" + TOKEN[20:]),
    ("пробелы вокруг", "   " + TOKEN + "  "),
    # Поймано на бою 05.08.2026: сегменты [23, 1421, 43], начало 'gwteyJhbGciO'.
    ("мусорный префикс gwt", "gwt" + TOKEN),
])
def test_normalize_restores_token(label, mangled):
    assert _normalize_token(mangled) == TOKEN


def test_long_prefix_is_not_repaired():
    """Длинный префикс — это не опечатка при копировании, а другое значение."""
    mangled = "this_is_not_a_token_at_all" + TOKEN
    assert _normalize_token(mangled) != TOKEN
    assert _token_problem(_normalize_token(mangled)) is not None


def test_valid_token_passes():
    assert _token_problem(TOKEN) is None


@pytest.mark.parametrize("value, marker", [
    ("", "токен пользователя не передан"),
    # Плейсхолдер из YandexAiAgentLlmGateway: повторять нечего, оператор.
    ("very_strong_token", "токен пользователя не передан"),
    ("{{token}}", "передан некорректно"),
    ("eyJhbGciOiJIUzI1NiJ9", "передан некорректно"),
    ("Bearer.eyJzdWIiOiJ4In0.sig", "передан некорректно"),
    ("eyJhbG!iOiJ9.eyJzdWIiOiJ4In0.sig", "передан некорректно"),
    ("notbase64.eyJzdWIiOiJ4In0.sig", "передан некорректно"),
])
def test_rejected_tokens(value, marker):
    problem = _token_problem(_normalize_token(value))
    assert problem is not None
    assert marker in problem


def test_only_corrupted_token_invites_retry():
    """
    Модель слушается результата тула, а не промпта: призыв повторить должен стоять ровно
    там, где повтор осмыслен, и отсутствовать там, где токена просто нет.
    """
    assert "вызови инструмент" in _token_problem("{{token}}")
    assert "вызови инструмент" not in _token_problem("")
    assert "вызови инструмент" not in _token_problem("very_strong_token")


def test_subject_is_read_from_payload():
    assert _token_subject(jwt("petrov@bormash.ru")) == "petrov@bormash.ru"


def test_subject_falls_back_to_hash():
    """Без sub дедуп всё равно должен получить стабильный ключ."""
    assert _token_subject("eyJhbGciOiJIUzI1NiJ9.bm90LWpzb24.sig")
