"""Тест тула текущей даты — без сети и без внешних зависимостей."""
import re

from servicedesk_mcp.datetime_tool import get_current_date


def test_get_current_date_matches_expected_format():
    answer = get_current_date()

    assert re.match(
        r"^\d{2}\.\d{2}\.\d{4}, "
        r"(понедельник|вторник|среда|четверг|пятница|суббота|воскресенье), "
        r"время \d{2}:\d{2} \(Europe/Moscow\)\.$",
        answer,
    )
