"""Даты и номера групп на страницах Вики ФКН. Ни время, ни дата здесь не выдумываются."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from app import clock

MONTHS: dict[str, int] = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
    "янв": 1,
    "фев": 2,
    "мар": 3,
    "апр": 4,
    "мая": 5,
    "май": 5,
    "мае": 5,
    "июн": 6,
    "июл": 7,
    "авг": 8,
    "сен": 9,
    "окт": 10,
    "ноя": 11,
    "дек": 12,
}
_EN = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"
_RU = (
    r"(?:январ\w*|феврал\w*|март\w*|апрел\w*|ма[йяе]|июн\w*|июл\w*|"
    r"август\w*|сентябр\w*|октябр\w*|ноябр\w*|декабр\w*)"
)
_YEAR = r"(?:[,\s]+(?P<y>20\d{2})(?!\d))?"
RE_DOTTED = re.compile(
    r"(?<![\d.,/])(?P<d>\d{1,2})\.(?P<m>\d{1,2})(?:\.(?P<y>20\d{2}|\d{2}))?(?!\d|\.\d)"
)
RE_MONTH_DAY = re.compile(rf"\b(?P<m>{_EN})\.?\s+(?P<d>\d{{1,2}})(?![\d:]){_YEAR}", re.I)
RE_DAY_MONTH = re.compile(rf"(?<!\d)(?P<d>\d{{1,2}})(?:-?го)?\s+(?P<m>{_EN}|{_RU})\.?{_YEAR}", re.I)
# «25 декабря (в пятницу) с 13:00», «28 декабря (с 10:00)», «1 октября, 11 ч 10 мин», «23.59».
RE_TIME_AFTER = re.compile(
    r"\s*(?:г\.|года)?\s*(?:\([^)\d]{0,30}\)\s*)?[,;(]?\s*(?:начало\s+)?"
    r"(?:в|с|до|к|at|by|from)?\s*(?P<h>\d{1,2})"
    r"(?:(?:(?::|\s*ч\.?\s*)(?P<mi>\d{2})|\.(?P<dot>\d{2}))(?!\d|\.\d)"
    r"(?:\s*(?P<half>[ap])\.?m\b\.?)?|\s*(?P<whole>[ap])\.?m\b\.?)",
    re.I,
)
RE_TIME_BEFORE = re.compile(
    r"(?<!\d)(?P<h>\d{1,2}):(?P<mi>\d{2})(?:\s*(?P<half>[ap])\.?m\b\.?)?"
    r"\s*(?:,|\(|на|on)?\s*$",
    re.I,
)
RE_PLACEHOLDER = re.compile(r"xx\.xx|\?\?\.|\blab\s*666\b|\btba\b|\btbd\b", re.I)
RE_ONLY_DASH = re.compile(r"^\s*[–—-]\s*$")

# Группа: две цифры года набора и номер от 1 до 19 («261», «2610»). «2026» группой не считается.
RE_GROUP = re.compile(
    r"(?:(?<![^\W\d_])(?P<prefix>[^\W\d_]{1,6})[\s-]?)?(?<!\d)(?P<group>2[1-9](?:1\d|[1-9]))(?!\d)"
)
PROGRAM_PREFIXES: dict[str, frozenset[str]] = {
    "pad": frozenset({"бпад", "пад", "dsba", "bpad"}),
    "ami": frozenset({"бпми", "пми", "ami"}),
    "se": frozenset({"бпи", "пи", "se"}),
    "compds": frozenset({"бкнад", "кнад", "compds"}),
    "eda": frozenset({"бэад", "эад", "э", "eda"}),
    "drip": frozenset({"бдрип", "дрип"}),
    "ricp": frozenset({"брицп", "рицп"}),
    "dirs": frozenset({"бпирс", "пирс"}),
}
_ALL_PREFIXES = frozenset().union(*PROGRAM_PREFIXES.values())


@dataclass(frozen=True)
class FoundDate:
    """Дата из текста: `at` — с временем, `on` — без него; заполнено ровно одно поле."""

    at: datetime | None
    on: date | None
    raw: str
    start: int
    end: int
    year_given: bool

    @property
    def day(self) -> date:
        return self.at.date() if self.at else self.on


def clean_space(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\u00a0", " ")).strip()


def parse_academic_years(academic_year: str) -> tuple[int, int]:
    m = re.search(r"(20\d{2})\s*/\s*(?:20)?(\d{2})", academic_year or "")
    if m:
        start = int(m.group(1))
        end = (start // 100) * 100 + int(m.group(2))
        return start, end + 100 if end < start else end
    now = clock.now(UTC)
    start = now.year if now.month >= 8 else now.year - 1
    return start, start + 1


def _valid_time(match: re.Match | None) -> tuple[int, int] | None:
    if match is None:
        return None
    groups = match.groupdict()
    dotted = groups.get("dot")
    hour, minute = int(groups["h"]), int(groups.get("mi") or dotted or 0)
    # «10.12 11.12» — это две даты, а «10.12 23.59» — дата и время.
    half = (groups.get("half") or groups.get("whole") or "").lower()
    if hour > 23 or minute > 59 or (dotted and minute <= 12 and not half):
        return None
    if half and hour <= 12:
        # «11:59 pm» — вечер, «12:30 am» — ночь. «23:59 pm» остаётся как написано.
        hour = hour % 12 + (12 if half == "p" else 0)
    return hour, minute


def find_dates(
    text: str, academic_year: str, zone: ZoneInfo, *, loose: bool = False
) -> list[FoundDate]:
    """Все даты строки по порядку. loose разрешает «14.01» без года: только там, где по смыслу
    стоит дата (ячейка срока, слова после «дедлайн»), иначе «3.5 балла» станет третьим мая."""
    start_year, end_year = parse_academic_years(academic_year)
    matches: list[re.Match] = []
    for pattern in (RE_DOTTED, RE_MONTH_DAY, RE_DAY_MONTH):
        for m in pattern.finditer(text):
            if all(m.end() <= other.start() or m.start() >= other.end() for other in matches):
                matches.append(m)
    found: list[FoundDate] = []
    consumed = 0
    for m in sorted(matches, key=lambda item: item.start()):
        month_raw, year_raw = m.group("m"), m.group("y")
        month = int(month_raw) if month_raw.isdigit() else MONTHS.get(month_raw[:3].lower(), 0)
        after = RE_TIME_AFTER.match(text, m.end())
        time_at, begin, end = _valid_time(after), m.start(), m.end()
        if time_at:
            end = after.end()
        elif before := RE_TIME_BEFORE.search(text, consumed, m.start()):
            time_at = _valid_time(before)
            begin = before.start() if time_at else begin
        if month_raw.isdigit() and not year_raw and not loose and not time_at:
            continue
        if year_raw:
            year = int(year_raw) + (2000 if len(year_raw) == 2 else 0)
        else:
            # Учебный год начинается в августе: осень относится к первому году, весна — ко второму.
            year = start_year if month >= 8 else end_year
        # Отбрасываем архивные даты прошлых лет.
        if not start_year <= year <= end_year + 1:
            continue
        try:
            day = date(year, month, int(m.group("d")))
        except ValueError:
            continue
        consumed = end
        at = datetime(day.year, day.month, day.day, *time_at, tzinfo=zone) if time_at else None
        found.append(
            FoundDate(
                at=at,
                on=None if at else day,
                raw=text[begin:end].strip(" ,;("),
                start=begin,
                end=end,
                year_given=bool(year_raw),
            )
        )
    return found


def pick_deadline(dates: list[FoundDate], text: str) -> FoundDate | None:
    """Для промежутка «10.12 – 17.12» сроком считается его конец, иначе — первая дата."""
    if len(dates) >= 2 and RE_ONLY_DASH.match(text[dates[0].end : dates[1].start]):
        return dates[1]
    return dates[0] if dates else None


def parse_wiki_deadline(
    raw: str, academic_year: str, zone: ZoneInfo, *, loose: bool = False
) -> tuple[datetime | None, date | None, str | None]:
    """Разбирает срок из ячейки или фразы. Время не выдумывает."""
    text = clean_space(raw)
    if not text or RE_PLACEHOLDER.search(text):
        return None, None, None
    found = pick_deadline(find_dates(text, academic_year, zone, loose=loose), text)
    return (found.at, found.on, found.raw) if found else (None, None, None)


def group_tokens(text: str, program: str = "") -> list[str]:
    """Номера групп в тексте. Группы чужих программ («БЭАД261» для ПМИ) не возвращает."""
    own = PROGRAM_PREFIXES.get(program)
    result: list[str] = []
    prefix, previous_end = "", None
    for m in RE_GROUP.finditer(text):
        found = (m.group("prefix") or "").lower()
        between = text[previous_end : m.start()] if previous_end is not None else None
        if found in _ALL_PREFIXES:
            prefix = found
        elif found or between is None or not re.fullmatch(r"[\s,;/и–—-]*", between):
            prefix = ""
        previous_end = m.end()
        if own is None or not prefix or prefix in own:
            result.append(m.group("group"))
    return result


def cell_matches_group(cell_text: str, group: str, program: str = "") -> bool:
    if not group:
        return False
    if group in group_tokens(cell_text, program):
        return True
    return cell_text.strip().lower() in {
        group.lower(),
        f"group {group}".lower(),
        f"группа {group}".lower(),
    }
