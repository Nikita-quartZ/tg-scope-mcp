"""Время отправки Telegram Web в часовом поясе браузера."""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_MONTHS = {
    word: number
    for number, names in enumerate(
        (
            "jan january янв января",
            "feb february фев февр февраля",
            "mar march мар марта",
            "apr april апр апреля",
            "may май мая",
            "jun june июн июня",
            "jul july июл июля",
            "aug august авг августа",
            "sep sept september сен сент сентября",
            "oct october окт октября",
            "nov november ноя нояб ноября",
            "dec december дек декабря",
        ),
        start=1,
    )
    for word in names.split()
}
_CLOCK = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:.]([0-5]\d)(?::([0-5]\d))?\s*(am|pm)?(?!\d)", re.I)
_CALENDAR = re.compile(
    r"(\d{1,2})[.\s-]+([а-яёa-z]+|\d{1,2})[.,\s-]+(\d{4})|([а-яёa-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})",
    re.I,
)


def sent_at(title: str, day: str, clock: str, zone: str, *, now: datetime | None = None) -> str:
    # Первая строка относится к сообщению, следующие могут быть об изменении или пересылке
    stamp = title.split("\n", 1)[0].strip()
    try:
        tz = ZoneInfo(zone)
        if re.match(r"^\d{4}-\d\d-\d\dT", stamp):
            value = datetime.fromisoformat(stamp)
            return (value if value.tzinfo else value.replace(tzinfo=tz)).isoformat()
        calendar = _CALENDAR.search(stamp)
        if calendar:
            d, m, y, m2, d2, y2 = calendar.groups()
            label = (m or m2).casefold()
            month = int(label) if label.isdecimal() else _MONTHS[label]
            base = datetime(int(y or y2), month, int(d or d2), tzinfo=tz)
            time = _CLOCK.search(stamp[calendar.end() :])
        else:
            # Не выдаём дату изменения за дату отправки
            if re.search("edited|измен|редакт", clock, re.I):
                return ""
            relative = {"today": 0, "сегодня": 0, "yesterday": 1, "вчера": 1}
            offset = relative[day.strip().casefold()]
            base = (now or datetime.now(tz)).astimezone(tz) - timedelta(days=offset)
            time = _CLOCK.search(clock)
        if time is None:
            return ""
        hour, minute, second, period = time.groups()
        h = int(hour)
        if period:
            if not 1 <= h <= 12:
                return ""
            h = h % 12 + (12 if period.lower() == "pm" else 0)
        return base.replace(
            hour=h, minute=int(minute), second=int(second or 0), microsecond=0
        ).isoformat()
    except (ValueError, KeyError, ZoneInfoNotFoundError):
        return ""
