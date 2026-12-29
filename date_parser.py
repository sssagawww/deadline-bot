from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

# Словари неизменяемых частей названий (чтобы можно было подставлять окончания)
MONTHS_RU = {
    "январ": 1,
    "феврал": 2,
    "март": 3,
    "апрел": 4,
    "ма": 5,
    "июн": 6,
    "июл": 7,
    "август": 8,
    "сентябр": 9,
    "октябр": 10,
    "ноябр": 11,
    "декабр": 12,
}

WEEKDAYS_RU = {
    "пн": 0, "понедельник": 0,
    "вт": 1, "вторник": 1,
    "ср": 2, "сред": 2,
    "чт": 3, "четверг": 3,
    "пт": 4, "пятниц": 4,
    "сб": 5, "суббот": 5,
    "вс": 6, "воскресень": 6,
}

TIME_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:.]([0-5]\d)(?!\d)")
PERIOD_HOUR_RE = re.compile(
    r"\b([1-9]|1[0-2])\s*(час\w*\s+)?(утра|дня|дн[её]м|вечера|вечером|ночи)\b",
    re.I,
)
IN_DAYS_RE = re.compile(r"\bчерез\s+(\d+)\s*(дн\w*|день|дня|сут\w*)\b", re.I)
IN_HOURS_RE = re.compile(r"\bчерез\s+(\d+)\s*(час\w*)\b", re.I)
DMY_RE = re.compile(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b")
ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
RU_DATE_RE = re.compile(
    r"\b(\d{1,2})\s+(январ\w*|феврал\w*|март\w*|апрел\w*|ма[яеюй]\w*|июн\w*|июл\w*|август\w*|сентябр\w*|октябр\w*|ноябр\w*|декабр\w*)(?:\s+(\d{4}))?\b",
    re.I,
)


def _extract_time(text: str, default_hour: int = 18) -> tuple[int, int, bool]:
    m = TIME_RE.search(text)
    if m:
        return int(m.group(1)), int(m.group(2)), True

    m_period = PERIOD_HOUR_RE.search(text)
    if m_period:
        hour = int(m_period.group(1))
        period = m_period.group(3).lower()
        if period.startswith("вечер"):
            hour = 12 if hour == 12 else (hour + 12 if hour < 12 else hour)
        elif period == "ночи":
            hour = 0 if hour == 12 else hour
        elif period in ("дня", "днём", "днем"):
            if hour < 12:
                hour += 12
        return hour, 0, True

    low = text.lower()
    if "полноч" in low:
        return 23, 59, True
    if "обед" in low or "днём" in low or "днем" in low:
        return 13, 0, True
    if "утром" in low:
        return 9, 0, True
    if "вечер" in low:
        return 19, 0, True
    return default_hour, 0, False


def _pick_future_year(now: datetime, month: int, day: int, year: Optional[int]) -> int:
    if year is not None:
        return 2000 + year if year < 100 else year
    candidate = datetime(now.year, month, day, tzinfo=now.tzinfo)
    if candidate.date() < now.date():
        return now.year + 1
    return now.year


def parse_freeform_date(
    text: str,
    timezone_name: str,
    default_hour: int = 18,
) -> Optional[datetime]:
    if not text or not text.strip():
        return None

    tz = ZoneInfo(timezone_name)
    now = datetime.now(tz)
    raw = text.strip()
    low = raw.lower()

    hour, minute, has_time = _extract_time(raw, default_hour=default_hour)

    # 1. Через N часов
    m_hours = IN_HOURS_RE.search(low)
    if m_hours:
        return (now + timedelta(hours=int(m_hours.group(1)))).replace(second=0, microsecond=0)

    # 2. Через N дней
    m_days = IN_DAYS_RE.search(low)
    if m_days:
        dt = now + timedelta(days=int(m_days.group(1)))
        return dt.replace(hour=hour, minute=minute, second=0, microsecond=0)

    # 3. Относительные слова
    if "послезавтра" in low:
        return (now + timedelta(days=2)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if "завтра" in low:
        return (now + timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if "сегодня" in low:
        return now.replace(hour=hour, minute=minute, second=0, microsecond=0)

    # 4. ISO YYYY-MM-DD
    m_iso = ISO_RE.search(raw)
    if m_iso:
        y, m, d = map(int, m_iso.groups())
        return datetime(y, m, d, hour, minute, tzinfo=tz)

    # 5. DD.MM[.YYYY] или DD/MM[/YYYY]
    m_dmy = DMY_RE.search(raw)
    if m_dmy:
        d, m = int(m_dmy.group(1)), int(m_dmy.group(2))
        y_raw = int(m_dmy.group(3)) if m_dmy.group(3) else None
        y = _pick_future_year(now, m, d, y_raw)
        try:
            return datetime(y, m, d, hour, minute, tzinfo=tz)
        except ValueError:
            return None

    # 6. "15 мая" / "3 декабря 2027"
    m_ru = RU_DATE_RE.search(low)
    if m_ru:
        d = int(m_ru.group(1))
        month_name = m_ru.group(2).lower()
        month_stem = next((k for k in MONTHS_RU if month_name.startswith(k)), None)
        if month_stem:
            m = MONTHS_RU[month_stem]
            y_raw = int(m_ru.group(3)) if m_ru.group(3) else None
            y = _pick_future_year(now, m, d, y_raw)
            try:
                return datetime(y, m, d, hour, minute, tzinfo=tz)
            except ValueError:
                return None

    # 7. Дни недели ("в пятницу", "к след чт")
    for stem, wd in WEEKDAYS_RU.items():
        if re.search(rf"(?<!\w){re.escape(stem)}\w*", low):
            days_ahead = (wd - now.weekday()) % 7
            if days_ahead == 0 and not has_time:
                days_ahead = 7
            if re.search(r"\b(след\w*|следующ\w*)\b", low):
                days_ahead += 7
            dt = now + timedelta(days=days_ahead)
            return dt.replace(hour=hour, minute=minute, second=0, microsecond=0)

    return None