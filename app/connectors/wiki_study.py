"""Каталог программ, курсов, групп, материалов и дедлайнов напрямую с Вики ФКН (wiki.cs.hse.ru).

Работает через публичный MediaWiki API без сторонних агрегаторов (dsba.online не используется).
Читает отрендеренный HTML (prop=text), поэтому закомментированные старые таблицы прошлого года
автоматически не попадают в выдачу. Для таблиц с колонками по группам извлекает данные строго
для выбранной студентом группы.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import clock
from app.config import Settings
from app.connectors.base import DocumentRecord

PROGRAM_META: dict[str, tuple[str, str, str, int]] = {
    # span_id -> (program_id, short_name, full_title, sort_order)
    "DSBA": ("pad", "ПАД", "ПАД — Прикладной анализ данных", 1),
    "AMI": ("ami", "ПМИ", "ПМИ — Прикладная математика и информатика", 2),
    "SE": ("se", "ПИ", "ПИ — Программная инженерия", 3),
    "compds": ("compds", "КНАД", "КНАД — Компьютерные науки и анализ данных", 4),
    "EDA": ("eda", "ЭАД", "ЭАД — Экономика и анализ данных", 5),
    "DRIP": ("drip", "ДРИП", "ДРИП — Дизайн и разработка информационных продуктов", 6),
    "RICP": ("ricp", "РИЦП", "РИЦП — Разработка и интеграция цифровых продуктов", 7),
    "DIRS": ("dirs", "ПИРС", "ПИРС — Программная инженерия и разработка систем", 8),
}

# Базовые номера групп ФКН по курсу для учебного года 2026/27 (уточняются с реальных страниц вики).
DEFAULT_GROUPS_BY_PROGRAM_YEAR: dict[tuple[str, int], list[str]] = {
    ("pad", 1): ["261", "262", "263", "264", "265", "266", "267"],
    ("pad", 2): ["251", "252", "253", "254", "255", "256"],
    ("pad", 3): ["241", "242", "243", "244", "245", "246"],
    ("pad", 4): ["231", "232", "233", "234", "235"],
    ("ami", 1): ["261", "262", "263", "264", "265", "266", "267", "268", "269"],
    ("ami", 2): ["251", "252", "253", "254", "255", "256", "257", "258", "259"],
    ("se", 1): ["261", "262", "263", "264", "265", "266", "267", "268", "269"],
    ("se", 2): ["251", "252", "253", "254", "255", "256", "257", "258"],
}

MONTHS_EN: dict[str, int] = {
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
}

MONTHS_RU: dict[str, int] = {
    "янв": 1,
    "фев": 2,
    "мар": 3,
    "апр": 4,
    "ма": 5,
    "июн": 6,
    "июл": 7,
    "авг": 8,
    "сен": 9,
    "окт": 10,
    "ноя": 11,
    "дек": 12,
}

RE_DOT_DATETIME = re.compile(
    r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{2,4})(?:\s*[,в]?\s*(\d{1,2}):(\d{2}))?"
)
RE_EN_MONTH_DAY = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})(?:[,\s]+(\d{4}))?"
    r"(?:\s+(\d{1,2}):(\d{2}))?",
    re.IGNORECASE,
)
RE_DAY_EN_MONTH = re.compile(
    r"(?<!\d)(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
    r"(?:\s+(\d{4}))?(?:\s+(\d{1,2}):(\d{2}))?",
    re.IGNORECASE,
)
RE_RU_DAY_MONTH = re.compile(
    r"(?<!\d)(\d{1,2})\s+(январ\w*|феврал\w*|март\w*|апрел\w*|ма[йяе]|июн\w*|июл\w*|"
    r"август\w*|сентябр\w*|октябр\w*|ноябр\w*|декабр\w*)(?:\s+(\d{4}))?(?:\s*(?:в|,)\s*(\d{1,2}):(\d{2}))?",
    re.IGNORECASE,
)
RE_PLACEHOLDER = re.compile(r"xx\.xx|\?\?\.|\blab\s*666\b|\btba\b|\btbd\b", re.IGNORECASE)
RE_GROUP_TOKEN = re.compile(r"\b(2[0-9]{2})\b")

STAFF_KEYWORDS = (
    "lecturer",
    "teacher",
    "assistant",
    "преподавател",
    "лектор",
    "ассистент",
    "seminarian",
)
DEADLINE_HEADERS = ("deadline", "дедлайн", "срок", "due", "дата сдачи")
MATERIAL_SECTION_HINTS = (
    "material",
    "lecture",
    "seminar",
    "syllabus",
    "result",
    "grade",
    "table",
    "useful link",
    "link",
    "reading",
    "bibliography",
    "материал",
    "лекци",
    "семинар",
    "таблиц",
    "оценк",
    "результат",
    "конспект",
    "ссылк",
    "литератур",
    "homework",
    "домашн",
)
MATERIAL_HOST_HINTS = (
    "drive.google.com",
    "docs.google.com",
    "dropbox.com",
    "github.com",
    "gitlab.",
    "disk.yandex.",
    "yadi.sk",
    "classroom.google.com",
    "contest.yandex.",
    "hse.ru",
    "youtube.com",
    "youtu.be",
    "notion.",
    "overleaf.com",
)


class WikiStudyError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class WikiSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    program: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9-]+$")
    year: int = Field(ge=1, le=6)
    group: str = Field(default="", max_length=64)
    sub: str = Field(default="", max_length=8)
    subjects: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("program", mode="before")
    @classmethod
    def normalize_program(cls, value: Any) -> Any:
        if isinstance(value, str) and value.strip().lower() == "dsba":
            return "pad"
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("subjects")
    @classmethod
    def unique_subjects(cls, value: list[str]) -> list[str]:
        if any(not re.fullmatch(r"[a-z0-9-]{1,100}", item) for item in value):
            raise ValueError("Некорректный идентификатор предмета")
        return sorted(set(value))

    @property
    def source_id(self) -> str:
        value = json.dumps(self.model_dump(), sort_keys=True, ensure_ascii=False).encode()
        return "wiki:" + hashlib.sha256(value).hexdigest()[:32]


class WikiYear(BaseModel):
    year: int = Field(ge=1, le=6)
    label: str
    groups: list[str]
    subgroups: list[str] = Field(default_factory=list)
    subjects: list[str]
    names: dict[str, str]
    pages: dict[str, str] = Field(default_factory=dict)


class WikiProgram(BaseModel):
    id: str
    name: str
    title: str
    years: list[WikiYear] = Field(min_length=1)


class WikiCatalog(BaseModel):
    academic_year: str
    source_name: str = "Вики ФКН"
    source_url: str = "https://wiki.cs.hse.ru/Wiki_%D0%A4%D0%9A%D0%9D"
    programs: list[WikiProgram] = Field(min_length=1, max_length=100)


class WikiStudyBatch(BaseModel):
    records: list[DocumentRecord] = Field(default_factory=list)
    errors: list[dict[str, str]] = Field(default_factory=list)
    complete_kinds: set[str] = Field(default_factory=set)
    has_more: bool = False


def subject_slug(page_title: str) -> str:
    digest = hashlib.sha1(page_title.strip().lower().encode("utf-8")).hexdigest()[:10]
    ascii_part = re.sub(r"[^a-z0-9]+", "-", page_title.lower()).strip("-")[:24]
    return f"{ascii_part}-{digest}" if ascii_part else f"course-{digest}"


def _wiki_base(settings: Settings) -> str:
    return settings.wiki_api_url.rsplit("/", 1)[0] + "/"


def _clean_space(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\u00a0", " ")).strip()


def _parse_academic_years(academic_year: str) -> tuple[int, int]:
    m = re.search(r"(20\d{2})\s*/\s*(?:20)?(\d{2})", academic_year or "")
    if m:
        start = int(m.group(1))
        end_short = int(m.group(2))
        end = (start // 100) * 100 + end_short
        if end < start:
            end += 100
        return start, end
    now = clock.now(UTC)
    start = now.year if now.month >= 8 else now.year - 1
    return start, start + 1


def _infer_academic_year(month: int, start_year: int, end_year: int) -> int:
    # Учебный год: сентябрь–декабрь относятся к start_year, январь–август — к end_year.
    return start_year if month >= 9 else end_year


def parse_wiki_deadline(
    raw: str, academic_year: str, zone: ZoneInfo
) -> tuple[datetime | None, date | None, str | None]:
    """Разбирает дедлайн из таблицы Вики ФКН. Время не выдумывает."""
    text = _clean_space(raw)
    if not text or RE_PLACEHOLDER.search(text):
        return None, None, None
    start_year, end_year = _parse_academic_years(academic_year)

    m = RE_DOT_DATETIME.search(text)
    if m:
        d, mo, y_raw, hh, mm = m.groups()
        year = int(y_raw)
        if year < 100:
            year += 2000
        try:
            day = date(year, int(mo), int(d))
        except ValueError:
            return None, None, None
        # Отбрасываем очевидные архивные даты из позапрошлых лет.
        if year < start_year or year > end_year + 1:
            return None, None, None
        if hh is not None and mm is not None:
            h, mi = int(hh), int(mm)
            if 0 <= h <= 23 and 0 <= mi <= 59:
                return datetime(day.year, day.month, day.day, h, mi, tzinfo=zone), None, m.group(0)
        return None, day, m.group(0)

    for pattern, is_day_first in ((RE_EN_MONTH_DAY, False), (RE_DAY_EN_MONTH, True)):
        m = pattern.search(text)
        if m:
            if is_day_first:
                d_raw, mo_raw, y_raw, hh, mm = m.groups()
            else:
                mo_raw, d_raw, y_raw, hh, mm = m.groups()
            month = MONTHS_EN.get(mo_raw[:3].lower())
            if not month:
                continue
            year = int(y_raw) if y_raw else _infer_academic_year(month, start_year, end_year)
            try:
                day = date(year, month, int(d_raw))
            except ValueError:
                return None, None, None
            if year < start_year or year > end_year + 1:
                return None, None, None
            if hh is not None and mm is not None:
                h, mi = int(hh), int(mm)
                if 0 <= h <= 23 and 0 <= mi <= 59:
                    return (
                        datetime(day.year, day.month, day.day, h, mi, tzinfo=zone),
                        None,
                        m.group(0),
                    )
            return None, day, m.group(0)

    m = RE_RU_DAY_MONTH.search(text)
    if m:
        d_raw, mo_raw, y_raw, hh, mm = m.groups()
        month = next((v for k, v in MONTHS_RU.items() if mo_raw.lower().startswith(k)), None)
        if month:
            year = int(y_raw) if y_raw else _infer_academic_year(month, start_year, end_year)
            try:
                day = date(year, month, int(d_raw))
            except ValueError:
                return None, None, None
            if year < start_year or year > end_year + 1:
                return None, None, None
            if hh is not None and mm is not None:
                h, mi = int(hh), int(mm)
                if 0 <= h <= 23 and 0 <= mi <= 59:
                    return (
                        datetime(day.year, day.month, day.day, h, mi, tzinfo=zone),
                        None,
                        m.group(0),
                    )
            return None, day, m.group(0)

    return None, None, None


def parse_wiki_catalog_html(html: str, base_url: str) -> WikiCatalog:
    """Разбирает главную страницу «Wiki ФКН» в каталог программ, курсов и предметов."""
    soup = BeautifulSoup(html, "html.parser")
    academic_year = "2026/2027"
    heading = soup.find("span", id="bachelors")
    if heading:
        m = re.search(r"20\d{2}\s*/\s*\d{2,4}", heading.get_text(" ", strip=True))
        if m:
            raw = m.group(0).replace(" ", "")
            left, right = raw.split("/")
            academic_year = f"{left}/20{right}" if len(right) == 2 else raw

    table = soup.select_one("table.wikitable.courses") or soup.select_one("table.wikitable")
    if table is None:
        raise WikiStudyError("wiki_catalog_table_missing")

    programs_raw: list[tuple[int, WikiProgram]] = []
    current_span: str | None = None
    current_label: str = ""

    for tr in table.select("tr"):
        cells = tr.find_all(["th", "td"], recursive=False)
        if len(cells) == 1 and cells[0].get("colspan") == "4":
            span = cells[0].find("span", id=True)
            current_span = span["id"] if span else None
            current_label = _clean_space(cells[0].get_text(" ", strip=True))
            continue
        if current_span and current_span in PROGRAM_META and len(cells) >= 4:
            prog_id, short_name, full_title, sort_order = PROGRAM_META[current_span]
            years: list[WikiYear] = []
            for year_idx, cell in enumerate(cells[:4], start=1):
                subjects: list[str] = []
                names: dict[str, str] = {}
                pages: dict[str, str] = {}
                for anchor in cell.select("a[href]"):
                    classes = anchor.get("class") or []
                    if "new" in classes:
                        continue
                    href = anchor.get("href", "")
                    if not href or href.startswith("#") or "redlink=1" in href:
                        continue
                    absolute = urljoin(base_url, href)
                    parsed = urlsplit(absolute)
                    if parsed.hostname != urlsplit(base_url).hostname:
                        continue
                    page_title = unquote(parsed.path.lstrip("/")).replace("_", " ").strip()
                    if not page_title or page_title.startswith(
                        ("Служебная:", "Special:", "Файл:", "File:", "index.php")
                    ):
                        continue
                    display = _clean_space(anchor.get_text(" ", strip=True)) or page_title
                    sid = subject_slug(page_title)
                    if sid not in names:
                        subjects.append(sid)
                        names[sid] = display
                        pages[sid] = page_title
                if subjects:
                    groups = list(DEFAULT_GROUPS_BY_PROGRAM_YEAR.get((prog_id, year_idx), []))
                    years.append(
                        WikiYear(
                            year=year_idx,
                            label=f"{year_idx} курс",
                            groups=groups,
                            subgroups=[],
                            subjects=subjects,
                            names=names,
                            pages=pages,
                        )
                    )
            if years:
                programs_raw.append(
                    (
                        sort_order,
                        WikiProgram(
                            id=prog_id,
                            name=short_name or current_label,
                            title=full_title,
                            years=years,
                        ),
                    )
                )
            current_span = None

    if not programs_raw:
        raise WikiStudyError("wiki_catalog_empty")

    programs_raw.sort(key=lambda item: item[0])
    return WikiCatalog(
        academic_year=academic_year,
        source_url=base_url + "Wiki_%D0%A4%D0%9A%D0%9D",
        programs=[p for _, p in programs_raw],
    )


def _expand_table(table: Tag, base_url: str) -> list[list[tuple[str, list[dict[str, str]]]]]:
    """Разворачивает wikitable с учётом colspan и rowspan в матрицу (текст, ссылки)."""
    grid: list[list[tuple[str, list[dict[str, str]]] | None]] = []
    for row_idx, tr in enumerate(table.find_all("tr", recursive=True)):
        if tr.find_parent("table") is not table:
            continue
        while len(grid) <= row_idx:
            grid.append([])
        col_idx = 0
        for cell in tr.find_all(["th", "td"], recursive=False):
            while col_idx < len(grid[row_idx]) and grid[row_idx][col_idx] is not None:
                col_idx += 1
            text = _clean_space(cell.get_text(" ", strip=True))
            links = _extract_cell_links(cell, base_url)
            try:
                colspan = max(1, min(20, int(cell.get("colspan") or 1)))
            except ValueError:
                colspan = 1
            try:
                rowspan = max(1, min(20, int(cell.get("rowspan") or 1)))
            except ValueError:
                rowspan = 1
            val = (text, links)
            for dr in range(rowspan):
                r = row_idx + dr
                while len(grid) <= r:
                    grid.append([])
                while len(grid[r]) < col_idx + colspan:
                    grid[r].append(None)
                for dc in range(colspan):
                    if grid[r][col_idx + dc] is None:
                        grid[r][col_idx + dc] = val
            col_idx += colspan
    return [[cell if cell is not None else ("", []) for cell in row] for row in grid if row]


def _extract_cell_links(node: Tag, base_url: str) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for anchor in node.select("a[href]"):
        classes = anchor.get("class") or []
        if "new" in classes:
            continue
        href = anchor.get("href", "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")) or "redlink=1" in href:
            continue
        absolute = urljoin(base_url, href)
        parsed = urlsplit(absolute)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            continue
        title = _clean_space(anchor.get_text(" ", strip=True))
        result.append({"url": absolute, "title": title})
    return result


def _cell_matches_group(cell_text: str, group: str) -> bool:
    if not group:
        return False
    tokens = RE_GROUP_TOKEN.findall(cell_text)
    if group in tokens:
        return True
    return cell_text.strip().lower() in {
        group.lower(),
        f"group {group}".lower(),
        f"группа {group}".lower(),
    }


def _find_group_header(
    grid: list[list[tuple[str, list[dict[str, str]]]]],
) -> tuple[int, dict[int, list[str]]] | None:
    """Ищет строку заголовка с номерами групп (3+ колонки вида 261, 262, ...)."""
    for r_idx in range(min(3, len(grid))):
        row = grid[r_idx]
        group_cols: dict[int, list[str]] = {}
        for c_idx, (text, _) in enumerate(row):
            found = RE_GROUP_TOKEN.findall(text)
            if found:
                group_cols[c_idx] = found
        if len(group_cols) >= 3:
            return r_idx, group_cols
    return None


def _is_staff_table(grid: list[list[tuple[str, list[dict[str, str]]]]]) -> bool:
    first_col = " ".join(row[0][0].lower() for row in grid[:6] if row)
    return any(kw in first_col for kw in STAFF_KEYWORDS)


def _is_old_year_navbox(
    grid: list[list[tuple[str, list[dict[str, str]]]]], academic_year: str
) -> bool:
    if not grid or not grid[0]:
        return False
    head = grid[0][0][0]
    m = re.search(r"(20\d{2})/(\d{2,4})", head)
    if not m:
        return False
    start_year, _ = _parse_academic_years(academic_year)
    return int(m.group(1)) < start_year


def _clean_hw_title(text: str) -> str:
    # Убираем даты в скобках и «Seminar_13 Notes» из заголовка задания LAaG.
    cleaned = re.split(r"\bSeminar[_\s]*\d+", text, maxsplit=1, flags=re.IGNORECASE)[0]
    cleaned = re.sub(r"\([^)]*\)", "", cleaned)
    cleaned = cleaned.replace("[", "").replace("]", "").replace("_", " ")
    return _clean_space(cleaned)


def _make_record(
    *,
    source_id: str,
    kind: str,
    key: str,
    course: str,
    title: str,
    text: str,
    url: str,
    fetched_at: datetime,
    links: list[dict[str, str]],
    facts: dict[str, Any],
    subject_id: str,
) -> DocumentRecord:
    digest = hashlib.sha256(
        json.dumps(
            {
                "kind": kind,
                "key": key,
                "course": course,
                "title": title,
                "facts": facts,
                "url": url,
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    return DocumentRecord(
        source_id=source_id,
        external_id=f"{kind}:{key}",
        title=f"{course} · {title}",
        text=text,
        raw_content=text,
        url=url,
        fetched_at=fetched_at,
        content_type="text/plain",
        revision_key=digest,
        content_hash=digest,
        links=links,
        attributes={
            "kind": kind,
            "subject_id": subject_id,
            "course": course,
            "facts": facts,
        },
    )


def parse_course_page_html(
    html: str,
    *,
    course_name: str,
    subject_id: str,
    page_url: str,
    base_url: str,
    source_id: str,
    group: str,
    academic_year: str,
    zone: ZoneInfo,
    fetched_at: datetime,
) -> list[DocumentRecord]:
    """Извлекает актуальные дедлайны и материалы одного курса Вики ФКН с учётом группы."""
    soup = BeautifulSoup(html, "html.parser")
    for junk in soup.select("script,style,noscript,.mw-editsection,.toc,.navbox"):
        junk.decompose()

    records: list[DocumentRecord] = []
    seen_material_urls: set[str] = set()
    seen_deadline_keys: set[str] = set()

    def add_material(title: str, url: str, note: str = "") -> None:
        clean_url = url.split("#", 1)[0] if "wiki.cs.hse.ru" not in url else url
        if clean_url in seen_material_urls:
            return
        seen_material_urls.add(clean_url)
        key = hashlib.sha1(f"{subject_id}|{clean_url}".encode()).hexdigest()[:16]
        body = f"{title}\nПредмет: {course_name}" + (f"\n{note}" if note else "")
        records.append(
            _make_record(
                source_id=source_id,
                kind="material",
                key=key,
                course=course_name,
                title=title[:140],
                text=body,
                url=url,
                fetched_at=fetched_at,
                links=[{"url": url, "title": title[:100]}],
                facts={},
                subject_id=subject_id,
            )
        )

    def add_deadline(
        title: str,
        due_at: datetime | None,
        due_date: date | None,
        due_raw: str,
        quote_text: str,
        item_links: list[dict[str, str]],
    ) -> None:
        if not title or (due_at is None and due_date is None):
            return
        # Просроченные задания держим только 1 день, затем автоматически убираем.
        cutoff_day = fetched_at.astimezone(zone).date() - timedelta(days=1)
        deadline_day = due_at.astimezone(zone).date() if due_at else due_date
        if deadline_day is not None and deadline_day < cutoff_day:
            return
        dedup_key = (
            f"{subject_id}|{title.lower()}|{due_at.isoformat() if due_at else due_date.isoformat()}"
        )
        if dedup_key in seen_deadline_keys:
            return
        seen_deadline_keys.add(dedup_key)
        key = hashlib.sha1(dedup_key.encode("utf-8")).hexdigest()[:16]
        facts = {
            "title": title[:140],
            "course": course_name,
            "due_at": due_at.isoformat() if due_at else None,
            "due_date": due_date.isoformat() if due_date else None,
            "due_raw": due_raw,
            "group": group or None,
        }
        lines = [title, f"Предмет: {course_name}", f"Срок на Вики ФКН: {due_raw}"]
        if due_date is not None and due_at is None:
            lines.append("На странице курса указана дата без точного времени.")
        if group:
            lines.append(f"Группа: {group}")
        if quote_text and quote_text != title:
            lines.append(quote_text[:200])
        records.append(
            _make_record(
                source_id=source_id,
                kind="deadline",
                key=key,
                course=course_name,
                title=title[:140],
                text="\n".join(lines),
                url=item_links[0]["url"] if item_links else page_url,
                fetched_at=fetched_at,
                links=item_links or [{"url": page_url, "title": "Страница курса на Вики ФКН"}],
                facts=facts,
                subject_id=subject_id,
            )
        )

    # 1. Всегда добавляем саму страницу курса на Вики ФКН как основной материал.
    add_material("Страница курса на Вики ФКН", page_url)

    # 2. Разбираем все видимые таблицы курса.
    tables_handled: set[int] = set()
    for table in soup.select("table"):
        if table.find_parent("table") is not None:
            continue
        grid = _expand_table(table, base_url)
        if not grid or _is_old_year_navbox(grid, academic_year):
            tables_handled.add(id(table))
            continue

        # A. Таблица ссылок по группам в одной строке (Calculus 1 Classroom / LAaG оценки)
        if len(grid) == 1 and len(grid[0]) >= 3:
            group_cells = [
                (c_idx, text, links)
                for c_idx, (text, links) in enumerate(grid[0])
                if RE_GROUP_TOKEN.search(text)
            ]
            if len(group_cells) >= 3:
                tables_handled.add(id(table))
                if group:
                    for _, text, links in group_cells:
                        if _cell_matches_group(text, group) and links:
                            for lnk in links:
                                host = urlsplit(lnk["url"]).hostname or ""
                                if "classroom.google.com" in host:
                                    label = f"Google Classroom · группа {group}"
                                elif "spreadsheets" in lnk["url"]:
                                    label = f"Таблица оценок · группа {group}"
                                else:
                                    label = f"{lnk['title'] or text} · группа {group}"
                                add_material(label, lnk["url"], f"Ссылка для группы {group}")
                continue

        # B. Таблица преподавателей и ассистентов: не тащим чужие контакты в материалы/дедлайны.
        if _is_staff_table(grid):
            tables_handled.add(id(table))
            continue

        # C. Таблицы с колонками по группам (LAaG Homework, Discrete Mathematics 1 Homework).
        group_hdr = _find_group_header(grid)
        if group_hdr is not None:
            tables_handled.add(id(table))
            hdr_row_idx, group_cols = group_hdr
            if not group:
                continue
            target_cols = [c for c, groups_in_col in group_cols.items() if group in groups_in_col]
            if not target_cols:
                continue
            col = target_cols[0]
            # Отдельная левая колонка с названием задания (как в DM1: col 0 = HW1a).
            has_label_col = 0 not in group_cols
            for row in grid[hdr_row_idx + 1 :]:
                if col >= len(row):
                    continue
                cell_text, cell_links = row[col]
                if not cell_text or RE_PLACEHOLDER.search(cell_text):
                    continue
                if has_label_col:
                    task_label, task_links = row[0]
                    due_at, due_date, due_raw = parse_wiki_deadline(cell_text, academic_year, zone)
                    if due_at or due_date:
                        add_deadline(
                            _clean_hw_title(task_label) or task_label,
                            due_at,
                            due_date,
                            due_raw or cell_text,
                            f"{task_label}: {cell_text}",
                            task_links or cell_links,
                        )
                        for lnk in task_links:
                            add_material(
                                lnk["title"] or task_label, lnk["url"], f"Задание · группа {group}"
                            )
                else:
                    # Формат LAaG: в самой ячейке группы лежит «HW_13 (13.01.27) Seminar_13 Notes».
                    due_at, due_date, due_raw = parse_wiki_deadline(cell_text, academic_year, zone)
                    hw_links = [
                        lnk for lnk in cell_links if "seminar" not in (lnk["title"] or "").lower()
                    ]
                    if due_at or due_date:
                        hw_title = _clean_hw_title(cell_text)
                        if hw_title:
                            add_deadline(
                                hw_title,
                                due_at,
                                due_date,
                                due_raw or cell_text,
                                cell_text,
                                hw_links or cell_links,
                            )
                    for lnk in cell_links:
                        if lnk["title"]:
                            add_material(
                                f"{lnk['title'].replace('_', ' ')} (группа {group})",
                                lnk["url"],
                                f"Материал группы {group}",
                            )
            continue

        # D. Общие таблицы дедлайнов без разбиения по группам (C++ Contests, C++ Labs и т.п.).
        header_row = [cell[0].lower() for cell in grid[0]]
        deadline_col = next(
            (idx for idx, h in enumerate(header_row) if any(kw in h for kw in DEADLINE_HEADERS)),
            None,
        )
        if deadline_col is not None and len(grid) >= 2:
            tables_handled.add(id(table))
            title_col = 0 if deadline_col != 0 else (1 if len(header_row) > 1 else 0)
            for row in grid[1:]:
                if max(title_col, deadline_col) >= len(row):
                    continue
                t_text, t_links = row[title_col]
                d_text, d_links = row[deadline_col]
                if not t_text or RE_PLACEHOLDER.search(t_text) or RE_PLACEHOLDER.search(d_text):
                    continue
                due_at, due_date, due_raw = parse_wiki_deadline(d_text, academic_year, zone)
                if due_at or due_date:
                    clean_title = _clean_hw_title(t_text) or t_text
                    add_deadline(
                        clean_title,
                        due_at,
                        due_date,
                        due_raw or d_text,
                        f"{clean_title} — {d_text}",
                        t_links or d_links,
                    )
                    for lnk in t_links:
                        add_material(clean_title, lnk["url"], f"Дедлайн: {due_raw or d_text}")

    # 3. Извлекаем учебные материалы вне таблиц (лекции, Google Drive, таблицы оценок, syllabus).
    material_count = len([r for r in records if r.attributes["kind"] == "material"])
    max_materials_per_course = 24
    current_heading = ""
    for elem in soup.find_all(["h2", "h3", "p", "li"]):
        if material_count >= max_materials_per_course:
            break
        if elem.find_parent("table") is not None:
            continue
        if elem.name in {"h2", "h3"}:
            current_heading = _clean_space(elem.get_text(" ", strip=True))
            continue
        heading_low = current_heading.lower()
        in_material_section = any(h in heading_low for h in MATERIAL_SECTION_HINTS)
        for lnk in _extract_cell_links(elem, base_url):
            if material_count >= max_materials_per_course:
                break
            url = lnk["url"]
            host = (urlsplit(url).hostname or "").lower()
            # Личные контакты преподавателей и ассистентов в Telegram/VK не добавляем в материалы.
            if host in {"t.me", "tlgg.ru", "vk.com"}:
                if not any(
                    kw in (lnk["title"] or "").lower() for kw in ("channel", "chat", "канал", "чат")
                ):
                    continue
            if "wiki.cs.hse.ru" in host and not in_material_section:
                continue
            is_material_host = any(h in host for h in MATERIAL_HOST_HINTS) or url.lower().endswith(
                ".pdf"
            )
            if not (in_material_section or is_material_host):
                continue
            # Не дублируем ссылки на чужие группы из текстовых абзацев.
            if group and RE_GROUP_TOKEN.search(lnk["title"] or ""):
                if not _cell_matches_group(lnk["title"], group):
                    continue
            title = lnk["title"]
            if not title or title.lower() in {
                "this link",
                "link",
                "here",
                "click here",
                "ссылка",
                "по ссылке",
                "тут",
                "здесь",
                "the table",
            }:
                if "spreadsheets" in url:
                    title = "Таблица оценок"
                elif "drive.google.com" in url:
                    title = "Материалы курса (Google Drive)"
                elif "dropbox.com" in url:
                    title = "Материалы курса (Dropbox)"
                elif current_heading:
                    title = current_heading
                else:
                    title = host
            elif "hse.ru" in host and "syllabus" in heading_low:
                title = "Программа курса (Syllabus)"
            before = len(seen_material_urls)
            add_material(
                title, url, current_heading if current_heading and current_heading != title else ""
            )
            if len(seen_material_urls) > before:
                material_count += 1

    return records


class WikiStudyConnector:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.base = _wiki_base(settings)
        self.client = httpx.AsyncClient(
            timeout=settings.wiki_request_timeout,
            follow_redirects=False,
            headers={"User-Agent": "HSEStudyAgent/0.1 (public educational content)"},
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.client.aclose()

    async def _fetch_rendered_html(self, page_title: str) -> tuple[str, str]:
        params = {
            "action": "parse",
            "page": page_title,
            "redirects": 1,
            "prop": "text",
            "format": "json",
            "formatversion": 2,
            "maxlag": 5,
        }
        try:
            response = await self.client.get(self.settings.wiki_api_url, params=params)
        except httpx.TimeoutException:
            raise WikiStudyError("wiki_timeout") from None
        except httpx.HTTPError:
            raise WikiStudyError("wiki_network_error") from None
        if response.status_code != 200:
            raise WikiStudyError(f"wiki_http_{response.status_code}")
        try:
            payload = response.json()
        except ValueError:
            raise WikiStudyError("wiki_invalid_json") from None
        if not isinstance(payload, dict) or "parse" not in payload:
            raise WikiStudyError("wiki_page_unavailable")
        parsed = payload["parse"]
        html = parsed.get("text", "")
        if isinstance(html, dict):
            html = html.get("*", "")
        resolved_title = str(parsed.get("title") or page_title)
        url = self.base + quote(resolved_title.replace(" ", "_"), safe="/():")
        return html, url

    async def catalog(self) -> WikiCatalog:
        html, _ = await self._fetch_rendered_html("Wiki ФКН")
        return parse_wiki_catalog_html(html, self.base)

    @staticmethod
    def validate(selection: WikiSelection, catalog: WikiCatalog) -> WikiYear:
        year = next(
            (
                y
                for p in catalog.programs
                if p.id == selection.program
                for y in p.years
                if y.year == selection.year
            ),
            None,
        )
        if year is None:
            raise WikiStudyError("wiki_invalid_selection")
        if selection.group and year.groups and selection.group not in year.groups:
            raise WikiStudyError("wiki_invalid_selection")
        if selection.subjects and not set(selection.subjects) <= set(year.subjects):
            raise WikiStudyError("wiki_invalid_selection")
        return year

    async def collect(self, selection: WikiSelection, catalog: WikiCatalog) -> WikiStudyBatch:
        year = self.validate(selection, catalog)
        target_ids = selection.subjects if selection.subjects else list(year.subjects)
        zone = ZoneInfo(self.settings.timezone)
        fetched_at = clock.now(UTC)
        sem = asyncio.Semaphore(5)

        async def fetch_one(sid: str):
            page_title = year.pages.get(sid)
            course_name = year.names.get(sid, sid)
            if not page_title:
                return [], None
            async with sem:
                try:
                    html, url = await self._fetch_rendered_html(page_title)
                except WikiStudyError as exc:
                    return [], {"title": course_name, "code": exc.code}
            recs = parse_course_page_html(
                html,
                course_name=course_name,
                subject_id=sid,
                page_url=url,
                base_url=self.base,
                source_id=selection.source_id,
                group=selection.group,
                academic_year=catalog.academic_year,
                zone=zone,
                fetched_at=fetched_at,
            )
            return recs, None

        results = await asyncio.gather(*(fetch_one(sid) for sid in target_ids))
        batch = WikiStudyBatch()
        for recs, err in results:
            batch.records.extend(recs)
            if err:
                batch.errors.append(err)
        if not batch.errors:
            batch.complete_kinds = {"deadline", "material"}
        return batch
