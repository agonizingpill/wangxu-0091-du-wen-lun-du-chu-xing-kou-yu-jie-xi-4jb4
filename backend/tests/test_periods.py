"""Parser regression tests for synonymous clock forms (no database needed)."""

from datetime import date

import pytest

from domain.periods import parse_service_window

DAY = date(2026, 12, 3)


@pytest.mark.parametrize("text", [
    "明天八点十分",
    "明天8:10",
    "明天8点10分",
    "明天八点10分",
    "明天8点十分",
    "明天八点一十分",
    "明天八点十分整",
])
def test_synonymous_eight_ten(text):
    assert parse_service_window(text, DAY) == (date(2026, 12, 4), 490, 491)


@pytest.mark.parametrize("text,minute", [
    ("明天八点五分", 485),
    ("明天八点零八分", 488),
    ("明天八点十五分", 495),
    ("明天八点二十五分", 505),
    ("明天八点半", 510),
    ("明天七点五十分", 470),
    ("明天晚上八点十分", 1210),
    ("明天二十点十五分", 1215),
])
def test_chinese_minute_forms(text, minute):
    day, start, end = parse_service_window(text, DAY)
    assert (day, start, end) == (date(2026, 12, 4), minute, minute + 1)


def test_qualifiers_around_chinese_minute():
    assert parse_service_window("明天八点十分前", DAY) == (date(2026, 12, 4), 0, 490)
    assert parse_service_window("明天八点十分后", DAY) == (date(2026, 12, 4), 490, 1440)


def test_unreadable_minute_raises_instead_of_silent_hour():
    with pytest.raises(ValueError, match="分钟数无法辨认"):
        parse_service_window("明天八点六十五分", DAY)


def test_hour_only_still_works():
    assert parse_service_window("明天八点", DAY) == (date(2026, 12, 4), 480, 481)


def test_conflicting_clocks_still_rejected():
    with pytest.raises(ValueError):
        parse_service_window("明天八点十分或者九点半", DAY)
