from datetime import UTC, datetime

import pytest

from tg_scope.adapters.web_dates import sent_at


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Dec 23, 2026, 18:57:06\nEdited: Dec 24, 2026, 00:00:01", "2026-12-23T18:57:06+03:00"),
        ("Dec 24, 2026, 02:41:54\nOriginal: Dec 23, 2026, 18:56:42", "2026-12-24T02:41:54+03:00"),
        ("24 дек. 2026 г., 03:02:15", "2026-12-24T03:02:15+03:00"),
        ("24 декабря 2026, 03:02:15", "2026-12-24T03:02:15+03:00"),
        ("01.01.2026 в 12:00:00", "2026-01-01T12:00:00+03:00"),
        ("Mar 1, 2026, 12:36:00 AM", "2026-03-01T00:36:00+03:00"),
        ("Sep 9, 2026, 2:36:00 PM", "2026-09-09T14:36:00+03:00"),
        ("2026-10-20T17:07:33Z", "2026-10-20T17:07:33+00:00"),
        ("Apr 31, 2026, 11:10:04", ""),
        ("", ""),
    ],
)
def test_creation_date(title, expected):
    assert sent_at(title, "", "edited 05:00", "Europe/Moscow") == expected


def test_relative_midnight_and_ambiguous_time():
    now = datetime(2025, 12, 31, 22, 1, tzinfo=UTC)
    assert sent_at("", "Today", "00:42", "Europe/Moscow", now=now) == "2026-01-01T00:42:00+03:00"
    assert sent_at("", "Вчера", "23:08", "Europe/Moscow", now=now) == "2025-12-31T23:08:00+03:00"
    assert not sent_at("", "Today", "edited 03:20", "UTC")
    assert not sent_at("", "", "12:25", "UTC")
    assert not sent_at("", "Today", "04:21", "Unknown")
