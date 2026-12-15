import pytest

from conftest import jwt, turn_token
from servicedesk_mcp.tickets.token import is_turn_token

TOKEN = turn_token()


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
def test_malformed_tokens_are_never_repaired(label, mangled):
    assert not is_turn_token(mangled)


def test_valid_turn_token_passes():
    assert is_turn_token(TOKEN)


@pytest.mark.parametrize("value", [
    "", None, "{{token}}", "very_strong_token", jwt(), jwt("other"), "sdt_", TOKEN[:-1],
    TOKEN + "x", TOKEN + "\n", "abc_" + TOKEN[4:], "sdt_" + "я" * 32, "sdt_" + "-" * 32,
])
def test_rejected_tokens(value):
    assert not is_turn_token(value)
