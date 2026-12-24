"""Разбор страницы курса Вики ФКН: сроки, контрольные и экзамены, материалы, формула оценки.

Страницы ведут вручную, поэтому срок может стоять в таблице с группами, в общей таблице,
в списке или в обычной фразе. Каждая запись хранит цитату, по которой её можно проверить.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Tag

from app.connectors.base import DocumentRecord
from app.connectors.wiki_dates import (
    RE_PLACEHOLDER,
    FoundDate,
    cell_matches_group,
    clean_space,
    find_dates,
    group_tokens,
    parse_academic_years,
    pick_deadline,
)

Cell = tuple[str, list[dict[str, str]]]
Grid = list[list[Cell]]

MAX_MATERIALS_PER_COURSE = 150
MAX_FORMULAS_PER_COURSE = 8
# Срок без года, до которого больше двух месяцев, мог остаться на странице с прошлого года.
DOUBTFUL_AFTER = timedelta(days=60)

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
MESSENGER_HOSTS = {"t.me", "tlgg.ru", "vk.com"}
# «Тут», «здесь»: такие подписи ничего не говорят о содержании.
POINTING_WORDS = {
    "this link",
    "link",
    "here",
    "click here",
    "the table",
    "ссылка",
    "ссылке",
    "ссылку",
    "по ссылке",
    "по этой ссылке",
    "тут",
    "здесь",
}
# «Слайды», «запись»: понятно что, но непонятно к какой теме.
BARE_KINDS = {
    "слайды",
    "slides",
    "презентация",
    "конспект",
    "notes",
    "запись",
    "видео",
    "video",
    "recording",
    "tex",
    "pdf",
    "github",
    "условие",
    "условия",
    "код",
    "code",
    "доска",
    "листок",
    "материалы",
    "форма",
    "statement",
}

RE_WEAK_TITLE = re.compile(r"^[\d\W_]*$")
RE_TITLE_HEADER = re.compile(
    r"^(?:дз\b|hw\b|homework|домашн|задани|набор задач|контест|contest|lab\b|labs\b|лаб|работа|"
    r"assignment|home problem|problem set)",
    re.I,
)
RE_TOPIC_HEADER = re.compile(r"^(?:тем[аы]|topic|лекци|lecture|содержани|раздел|title)", re.I)
RE_NUMBER_HEADER = re.compile(r"^(?:номер|№|#|дз|недел|тем)", re.I)

RE_DEADLINE_WORD = re.compile(
    r"(?:(?P<label>рекомендуем\w*|строг\w*|мягк\w*|ж[её]стк\w*|финальн\w*|soft|hard)\s+)?"
    r"(?:дедлайн\w*|deadline\w*|(?:крайний\s+)?срок\w*\s+(?:сдачи|подачи))",
    re.I,
)
_ORDINAL = r"(?:перв|втор|трет|четв[её]рт|пят|промежуточн|итогов|финальн|зимн|устн|письменн)\w*"
_EXAM = (
    r"(?:экзамен(?!ац)\w*|коллоквиум\w*|контрольн\w+(?:\s+работ\w*)?|\bКР\b|\bЭКЗ\b|\bКОЛЛ?\b|"
    r"\b(?:final\s+|midterm\s+)?exam\b|\bmidterm(?:\s+test)?\b|\bcolloquium\b)"
)
RE_EXAM_PHRASE = re.compile(
    rf"(?:{_ORDINAL}\s+){{0,2}}(?:(?:пересдач|переписывани|защит)\w*(?:\s+{_EXAM})?|{_EXAM})"
    r"(?:\s*[-№]?\s*(?:\d{1,2}(?![\d.:])|[IVX]{1,4}\b))?",
    re.I,
)
RE_EXAM_VERB = re.compile(
    r"состо(?:ится|ятся)|пройд(?:[её]т|ут)|буд(?:ет|ут)\s+проходить|назначен\w*|"
    r"will\s+(?:be\s+held|take\s+place)|is\s+scheduled",
    re.I,
)
RE_NOT_EXAM = re.compile(r"^(?:разбор|подготовка|демо|консультация|review|preparation)", re.I)
RE_PERSONAL_PATH = re.compile(r"/(?:en/)?(?:org/persons|staff)/")
RE_NAMED_PART = re.compile(r"часть формулы\s+(.+?)\s+назов[её]м\s+(\S+)", re.I)
RE_CONDITION = re.compile(r">=|<=|[≥≤]|\bесли\b|\bif\b|∑", re.I)
RE_EXPLANATION = re.compile(r",?\s*(?:\bгде\b|\bwhere\b|\bпри этом\b)|;\s*(?=[А-ЯЁA-Z])")
# Заголовок «Часть 1» понятен только вместе с разделом: «Лабораторная работа: Часть 1».
RE_NUMBERED_HEADING = re.compile(r"^(?:часть|номер|№|part|#)?\s*\d{1,2}\.?$", re.I)
RE_SERVICE_TEXT = re.compile(r"ссылк|скачать|правил|услови|сдавать|\bмск\b|форм[ауы]\b", re.I)
EXAM_NAMES = {"кол": "Коллоквиум", "колл": "Коллоквиум", "экз": "Экзамен"}
RE_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[А-ЯЁA-Z«(])")

RE_WEIGHT = re.compile(r"\d+[.,]\d+|\d+\s*%|\d+\s*/\s*\d+")
RE_GRADE_CONTEXT = re.compile(
    r"формул|оцен|накоп|итог|критери|grad(?:e|ing)|assessment|final|total", re.I
)


@dataclass
class _Deadline:
    title: str
    dates: list[tuple[str, FoundDate]]
    quote: str
    links: list[dict[str, str]]
    exam: bool = False
    doubtful: bool = False
    also: list[str] = field(default_factory=list)


def safe_url(base_url: str, href: str) -> str | None:
    """Полный адрес ссылки или None: одна испорченная ссылка не должна ронять всю страницу."""
    try:
        absolute = urljoin(base_url, href)
        parsed = urlsplit(absolute)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
    except ValueError:
        return None
    return absolute


def extract_links(node: Tag, base_url: str) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for anchor in node.select("a[href]"):
        if "new" in (anchor.get("class") or []):
            continue
        href = anchor.get("href", "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")) or "redlink=1" in href:
            continue
        absolute = safe_url(base_url, href)
        if absolute:
            title = clean_space(anchor.get_text(" ", strip=True))
            result.append({"url": absolute, "title": title})
    return result


def expand_table(table: Tag, base_url: str) -> Grid:
    """Разворачивает wikitable с учётом colspan и rowspan в матрицу (текст, ссылки)."""
    grid: list[list[Cell | None]] = []
    rows = [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]

    def span(cell: Tag, name: str) -> int:
        try:
            return max(1, min(20, int(cell.get(name) or 1)))
        except ValueError:
            return 1

    for row_idx, tr in enumerate(rows):
        while len(grid) <= row_idx:
            grid.append([])
        col_idx = 0
        for cell in tr.find_all(["th", "td"], recursive=False):
            while col_idx < len(grid[row_idx]) and grid[row_idx][col_idx] is not None:
                col_idx += 1
            value = (clean_space(cell.get_text(" ", strip=True)), extract_links(cell, base_url))
            colspan, rowspan = span(cell, "colspan"), span(cell, "rowspan")
            for r in range(row_idx, row_idx + rowspan):
                while len(grid) <= r:
                    grid.append([])
                while len(grid[r]) < col_idx + colspan:
                    grid[r].append(None)
                for c in range(col_idx, col_idx + colspan):
                    if grid[r][c] is None:
                        grid[r][c] = value
            col_idx += colspan
    return [[cell if cell is not None else ("", []) for cell in row] for row in grid if row]


def _find_group_header(grid: Grid, program: str) -> tuple[int, dict[int, list[str]]] | None:
    """Ищет строку заголовка с номерами групп (3+ колонки вида 261, 262, ...)."""
    for r_idx in range(min(3, len(grid))):
        columns = [c for c, (text, _) in enumerate(grid[r_idx]) if group_tokens(text)]
        if len(columns) >= 3:
            own = {c: group_tokens(grid[r_idx][c][0], program) for c in columns}
            return r_idx, own
    return None


def _is_staff_table(grid: Grid) -> bool:
    first_col = " ".join(row[0][0].lower() for row in grid[:6] if row)
    return any(kw in first_col for kw in STAFF_KEYWORDS)


def _is_old_year_navbox(grid: Grid, academic_year: str) -> bool:
    m = re.search(r"(20\d{2})/(\d{2,4})", grid[0][0][0]) if grid and grid[0] else None
    return bool(m) and int(m.group(1)) < parse_academic_years(academic_year)[0]


def _clean_hw_title(text: str) -> str:
    # Убираем даты в скобках и «Seminar_13 Notes» из заголовка задания LAaG.
    cleaned = re.split(r"\bSeminar[_\s]*\d+", text, maxsplit=1, flags=re.IGNORECASE)[0]
    cleaned = re.sub(r"\([^)]*\)", "", cleaned)
    cleaned = re.sub(r"\s*·\s*(?:GitHub|GitLab)\s*$", "", cleaned, flags=re.I)
    cleaned = cleaned.replace("[", "").replace("]", "").replace("_", " ")
    # Две ссылки с одной подписью в ячейке дают «Лабораторная 1 , Лабораторная 1».
    parts = [part.strip() for part in clean_space(cleaned).split(" , ")]
    return ", ".join(dict.fromkeys(part for part in parts if part))


def _capitalized(text: str) -> str:
    return text[:1].upper() + text[1:]


def _exam_title(phrase: str) -> str:
    """«ЭКЗ 2» → «Экзамен 2», «Кол» → «Коллоквиум»."""
    word, _, rest = clean_space(phrase).partition(" ")
    return _capitalized(clean_space(f"{EXAM_NAMES.get(word.lower(), word)} {rest}"))


def _numbered(header: str, text: str) -> str:
    """«1» под заголовком «Темы» → «Тема 1», «5–6» → «Темы 5–6»."""
    name = _capitalized(clean_space(re.sub(r"[№#]", "", header))) or "Задание"
    if name.lower() == "темы" and re.fullmatch(r"\s*\d+\s*", text):
        name = "Тема"
    return f"{name} {text}"


def _is_personal_link(url: str) -> bool:
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    return host.endswith("hse.ru") and bool(
        re.match(r"/(?:en/)?(?:org/persons|staff)/", parsed.path)
    )


def _is_bare(title: str) -> bool:
    low = title.lower().strip(" .,:;()[]")
    return low in POINTING_WORDS or low in BARE_KINDS or bool(RE_WEAK_TITLE.match(low))


def _own_text(elem: Tag) -> str:
    """Текст элемента без вложенных списков и таблиц: их пункты разбираются отдельно."""
    parts = []
    for string in elem.find_all(string=True):
        nested = string.find_parent(["ul", "ol", "table"])
        if nested is not None and nested is not elem and elem in nested.parents:
            continue
        parts.append(str(string))
    return "".join(parts)


class _CoursePage:
    def __init__(
        self,
        html: str,
        *,
        course_name: str,
        subject_id: str,
        page_url: str,
        base_url: str,
        source_id: str,
        group: str,
        program: str,
        academic_year: str,
        zone: ZoneInfo,
        fetched_at: datetime,
    ):
        self.soup = BeautifulSoup(html, "html.parser")
        for junk in self.soup.select("script,style,noscript,.mw-editsection,.toc,.navbox"):
            junk.decompose()
        for br in self.soup.find_all("br"):
            br.replace_with("\n")
        self.course, self.subject_id = course_name, subject_id
        self.page_url, self.base_url = page_url, base_url
        self.source_id, self.group, self.program = source_id, group, program
        self.year, self.zone, self.fetched_at = academic_year, zone, fetched_at
        self.today = fetched_at.astimezone(zone).date()
        self.records: list[DocumentRecord] = []
        self.deadlines: dict[str, _Deadline] = {}
        self.exam_days: set[tuple[str, Any]] = set()
        self.material_urls: set[str] = set()
        self.material_titles: dict[str, int] = {}
        self.materials_cut = False

    # --- записи -----------------------------------------------------------------------------

    def _record(
        self,
        kind: str,
        key: str,
        title: str,
        text: str,
        url: str,
        links: list[dict[str, str]],
        facts: dict[str, Any],
    ) -> None:
        digest = hashlib.sha256(
            json.dumps(
                {
                    "kind": kind,
                    "key": key,
                    "course": self.course,
                    "title": title,
                    "facts": facts,
                    "url": url,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        self.records.append(
            DocumentRecord(
                source_id=self.source_id,
                external_id=f"{kind}:{key}",
                title=f"{self.course} · {title}",
                text=text,
                raw_content=text,
                url=url,
                fetched_at=self.fetched_at,
                content_type="text/plain",
                revision_key=digest,
                content_hash=digest,
                links=links,
                attributes={
                    "kind": kind,
                    "subject_id": self.subject_id,
                    "course": self.course,
                    "facts": facts,
                },
            )
        )

    def add_material(self, title: str, url: str, note: str = "") -> None:
        if _is_personal_link(url):
            return
        clean_url = url if "wiki.cs.hse.ru" in url else url.split("#", 1)[0]
        if clean_url in self.material_urls:
            return
        if len(self.material_urls) >= MAX_MATERIALS_PER_COURSE:
            self.materials_cut = True
            return
        self.material_urls.add(clean_url)
        title = title[:140].strip() or "Материал курса"
        # Одинаковые подписи у разных ссылок различаем номером.
        repeat = self.material_titles.get(title.lower(), 0) + 1
        self.material_titles[title.lower()] = repeat
        if repeat > 1:
            title = f"{title} ({repeat})"
        self._record(
            "material",
            hashlib.sha1(f"{self.subject_id}|{clean_url}".encode()).hexdigest()[:16],
            title,
            f"{title}\nПредмет: {self.course}" + (f"\n{note}" if note else ""),
            url,
            [{"url": url, "title": title[:100]}],
            {},
        )

    def add_deadline(
        self,
        title: str,
        dates: list[tuple[str, FoundDate]],
        quote: str,
        links: list[dict[str, str]],
        *,
        exam: bool = False,
        doubtful: bool = False,
    ) -> None:
        title = clean_space(title).strip(" .,:;—–-")[:140]
        if not title or not dates:
            return
        # Прошедшее держим ещё день, чтобы студент успел отметить сданное.
        if max(found.day for _, found in dates) < self.today - timedelta(days=1):
            return
        item = _Deadline(title, dates, clean_space(quote)[:300], links, exam, doubtful)
        due = self._current(item)
        if exam:
            stem = RE_EXAM_PHRASE.search(title)
            exam_key = ((stem.group(0) if stem else title).lower()[-24:], due.day)
            if any(day == due.day and exam for _, day in self.exam_days):
                return
            self.exam_days.add(exam_key)
        key = title.lower()
        previous = self.deadlines.get(key)
        if previous is None:
            self.deadlines[key] = item
            return
        before = self._current(previous)
        if before.day == due.day:
            return
        if re.search(r"\d", title) or exam:
            # Один и тот же номер задания с двумя датами: показываем обе и просим уточнить.
            previous.doubtful = True
            previous.also.append(f"{due.raw} — {item.quote[:120]}")
            if due.day < before.day and due.day >= self.today:
                previous.dates = dates
            return
        self.deadlines[f"{key}|{due.raw}"] = _Deadline(
            f"{title} (до {due.day.strftime('%d.%m')})", dates, item.quote, links, exam, doubtful
        )

    def _current(self, item: _Deadline) -> FoundDate:
        """Ближайший ещё не прошедший срок, а если прошли все — последний."""
        ordered = sorted((found for _, found in item.dates), key=lambda found: found.day)
        return next((found for found in ordered if found.day >= self.today), ordered[-1])

    def flush_deadlines(self) -> None:
        for item in self.deadlines.values():
            due = self._current(item)
            # Весенняя дата без года на осенней странице часто осталась с прошлого года.
            doubtful = item.doubtful or (
                not due.year_given
                and due.day.year > parse_academic_years(self.year)[0]
                and due.day - self.today > DOUBTFUL_AFTER
            )
            named = [f"{label} {found.raw}".strip() for label, found in item.dates]
            due_raw = due.raw if len(named) == 1 else "; ".join(named)
            lines = [
                item.title,
                f"Предмет: {self.course}",
                ("Дата на Вики ФКН: " if item.exam else "Срок на Вики ФКН: ") + due_raw,
            ]
            if due.on is not None:
                lines.append("На странице курса указана дата без точного времени.")
            if doubtful and not item.also:
                lines.append("Дату стоит проверить: она предварительная или указана без года.")
            if item.also:
                lines.append("На странице есть и другая дата: " + "; ".join(item.also))
            if self.group:
                lines.append(f"Группа: {self.group}")
            if item.quote and item.quote != item.title:
                lines.append(item.quote)
            links = item.links or [
                {"url": self.page_url, "title": "Страница курса на Вики ФКН"},
            ]
            # Дата в ключ не входит: перенесённый срок остаётся тем же заданием.
            identity = f"{self.subject_id}|{item.title.lower()}|{self.group}"
            self._record(
                "deadline",
                hashlib.sha1(identity.encode("utf-8")).hexdigest()[:16],
                item.title,
                "\n".join(lines),
                links[0]["url"],
                links,
                {
                    "title": item.title,
                    "course": self.course,
                    "due_at": due.at.isoformat() if due.at else None,
                    "due_date": due.on.isoformat() if due.on else None,
                    "due_raw": due_raw,
                    "group": self.group or None,
                    "event": "exam" if item.exam else None,
                    "conflict": doubtful,
                },
            )

    def dates(self, text: str, *, loose: bool = True) -> list[FoundDate]:
        return find_dates(text, self.year, self.zone, loose=loose)

    def cell_deadline(self, text: str) -> FoundDate | None:
        if not text or RE_PLACEHOLDER.search(text):
            return None
        return pick_deadline(self.dates(text), text)

    # --- таблицы ----------------------------------------------------------------------------

    def read_tables(self) -> None:
        for table in self.soup.select("table"):
            if table.find_parent("table") is not None:
                continue
            grid = expand_table(table, self.base_url)
            if not grid or _is_old_year_navbox(grid, self.year):
                continue
            if self._group_links_row(grid) or _is_staff_table(grid):
                # Контакты преподавателей и ассистентов в материалы не попадают.
                continue
            header = _find_group_header(grid, self.program)
            if header is not None:
                self._group_table(grid, *header)
            elif not self._deadline_table(grid) and not self._transposed_table(grid):
                self._table_exams(grid)
                self._table_materials(grid)

    def _group_links_row(self, grid: Grid) -> bool:
        """Ссылки по группам в одной строке (Classroom, таблицы оценок)."""
        if len(grid) != 1:
            return False
        cells = [(text, links) for text, links in grid[0] if group_tokens(text)]
        if len(cells) < 3:
            return False
        for text, links in cells:
            if not cell_matches_group(text, self.group, self.program):
                continue
            for link in links:
                if "classroom.google.com" in link["url"]:
                    label = "Google Classroom"
                elif "spreadsheets" in link["url"]:
                    label = "Таблица оценок"
                else:
                    label = link["title"] or text
                self.add_material(
                    f"{label} · группа {self.group}", link["url"], f"Ссылка для группы {self.group}"
                )
        return True

    def _group_table(self, grid: Grid, header_idx: int, columns: dict[int, list[str]]) -> None:
        rows = grid[header_idx + 1 :]
        # Левая колонка с названием задания (HW1a), если сами группы начинаются правее.
        has_label = 0 not in columns
        if not self.group:
            # Группа не выбрана: сроки не угадываем, но материалы показываем с пометкой группы.
            for row in rows:
                label = _clean_hw_title(row[0][0]) if has_label and row else ""
                for col, (_, links) in enumerate(row):
                    names = columns.get(col)
                    suffix = f" · группа {'/'.join(names)}" if names else ""
                    for link in links:
                        base = link["title"].replace("_", " ")
                        title = f"{label} · {base}" if _is_bare(base) and label else base or label
                        self.add_material(title + suffix, link["url"])
            return
        target = next((c for c, names in columns.items() if self.group in names), None)
        if target is None:
            return
        note = f"группа {self.group}"
        for row in rows:
            if target >= len(row):
                continue
            text, links = row[target]
            if not text or RE_PLACEHOLDER.search(text):
                continue
            due = self.cell_deadline(text)
            if has_label:
                label, label_links = row[0]
                if due:
                    title = _clean_hw_title(label) or label
                    self.add_deadline(title, [("", due)], f"{label}: {text}", label_links or links)
                for link in label_links:
                    self.add_material(link["title"] or label, link["url"], f"Задание · {note}")
                for link in links:
                    self.add_material(f"{link['title'] or label} · {note}", link["url"])
                continue
            # Формат LAaG: в ячейке группы лежит «HW_13 (13.01.27) Seminar_13 Notes».
            homework = [link for link in links if "seminar" not in link["title"].lower()]
            if due and (title := _clean_hw_title(text)):
                self.add_deadline(title, [("", due)], text, homework or links)
            for link in links:
                if link["title"]:
                    self.add_material(
                        f"{link['title'].replace('_', ' ')} ({note})",
                        link["url"],
                        f"Материал группы {self.group}",
                    )

    def _row_title(self, header: list[str], row: list[Cell], skip: list[int]) -> tuple[str, int]:
        """Название задания из строки: колонка «ДЗ», затем тема, затем первая колонка."""

        def columns(pattern: re.Pattern) -> list[int]:
            return [i for i, name in enumerate(header) if pattern.match(name) and i not in skip]

        topic = next(
            (row[i][0] for i in columns(RE_TOPIC_HEADER) if i < len(row) and row[i][0]), ""
        )
        named = columns(RE_TITLE_HEADER)
        for i in named or [i for i in range(len(row)) if i not in skip][:1]:
            if i >= len(row):
                continue
            text = _clean_hw_title(row[i][0])
            if named and (not text or re.fullmatch(r"[\s—–-]+", text)):
                continue
            if not RE_WEAK_TITLE.match(text) and not _is_bare(text.split("·")[0]):
                return text, i
            if re.search(r"\d", text) and RE_WEAK_TITLE.match(text) and not topic.strip("—–- "):
                return _numbered(header[i] if i < len(header) else "", text), i
            if re.search(r"\d", text) and named and RE_WEAK_TITLE.match(text):
                return f"ДЗ {text}", i
        if topic.strip("—–- ") and not RE_WEAK_TITLE.match(topic):
            # Пустую последнюю ячейку редакторы пропускают: колонки «ДЗ» в строке может не быть.
            return _clean_hw_title(topic), named[0] if named and named[0] < len(row) else 0
        # «5–6» под заголовком «Темы» — это «Темы 5–6».
        first = next((i for i in range(len(row)) if i not in skip), 0)
        text = _clean_hw_title(row[first][0]) if row else ""
        if re.search(r"\d", text):
            return _numbered(header[first] if first < len(header) else "", text), first
        return "", first

    def _deadline_table(self, grid: Grid) -> bool:
        header = [cell[0].lower() for cell in grid[0]]
        columns = [i for i, name in enumerate(header) if any(k in name for k in DEADLINE_HEADERS)]
        if not columns or len(grid) < 2:
            return False
        for row in grid[1:]:
            if any(RE_PLACEHOLDER.search(row[i][0]) for i in range(len(row)) if i in columns):
                continue
            dates = []
            for i in columns:
                due = self.cell_deadline(row[i][0]) if i < len(row) else None
                if due and all(due.raw != found.raw for _, found in dates):
                    dates.append((header[i] if len(columns) > 1 else "", due))
            title, title_col = self._row_title(header, row, columns)
            if not dates or not title or RE_PLACEHOLDER.search(row[title_col][0]):
                continue
            links = list(row[title_col][1])
            links += [link for _, cell in row for link in cell if link not in links]
            quote = " | ".join(text for text, _ in row if text)
            self.add_deadline(title, dates, quote, links[:5])
        self._table_exams(grid)
        self._table_materials(grid)
        return True

    def _transposed_table(self, grid: Grid) -> bool:
        """Таблица, где задания идут по колонкам, а сроки — отдельной строкой."""
        for r_idx, row in enumerate(grid[1:], start=1):
            if not any(k in row[0][0].lower() for k in DEADLINE_HEADERS):
                continue
            if sum(self.cell_deadline(text) is not None for text, _ in row[1:]) < 2:
                continue
            numbers = next((g for g in grid[:r_idx] if RE_NUMBER_HEADER.match(g[0][0])), grid[0])
            for col, (text, links) in enumerate(row[1:], start=1):
                due = self.cell_deadline(text)
                number = numbers[col][0] if col < len(numbers) else ""
                if due and number:
                    title = f"ДЗ {number}" if RE_WEAK_TITLE.match(number) else number
                    self.add_deadline(title, [("", due)], f"{title}: {text}", links)
            self._table_materials(grid)
            return True
        return False

    def _table_exams(self, grid: Grid) -> None:
        """Строки расписания вида «05.12 | Коллоквиум»."""
        for row in grid[1:]:
            due = next((d for t, _ in row if len(t) <= 24 and (d := self.cell_deadline(t))), None)
            for text, links in row:
                phrase = RE_EXAM_PHRASE.match(text)
                if due and phrase and len(text) <= 60 and not self.dates(text):
                    self.add_deadline(
                        _exam_title(phrase.group(0)),
                        [("", due)],
                        " | ".join(t for t, _ in row if t),
                        links,
                        exam=True,
                    )
                    break

    def _table_materials(self, grid: Grid) -> None:
        header = [cell[0] for cell in grid[0]]
        topic_col = next((i for i, h in enumerate(header) if RE_TOPIC_HEADER.match(h)), None)
        for row in grid[1:] if len(grid) > 1 else grid:
            topic = row[topic_col][0] if topic_col is not None and topic_col < len(row) else ""
            if not topic or RE_WEAK_TITLE.match(topic):
                topic = next(
                    (t for t, _ in row if len(t) >= 6 and not self.dates(t) and not _is_bare(t)), ""
                )
            for col, (_, links) in enumerate(row):
                name = header[col] if col < len(header) and len(grid) > 1 else ""
                for link in links:
                    if self._skip_link(link["url"], link["title"], in_section=False):
                        continue
                    self.add_material(self._link_title(link, topic, name), link["url"], topic[:200])

    # --- ссылки и текст ---------------------------------------------------------------------

    def _skip_link(self, url: str, title: str, *, in_section: bool) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        if host in MESSENGER_HOSTS:
            # Личные контакты преподавателей в материалы не добавляем, каналы и чаты — да.
            return not re.search(r"channel|chat|канал|чат", title, re.I)
        if "wiki.cs.hse.ru" in host and not in_section:
            return True
        names = group_tokens(title, self.program)
        return bool(self.group and names and self.group not in names)

    def _link_title(self, link: dict[str, str], context: str, heading: str) -> str:
        title, url = link["title"].replace("_", " "), link["url"]
        if title.startswith(("http://", "https://")):
            title = ""
        if title and not _is_bare(title):
            return title
        low = title.lower().strip(" .,:;()[]")
        context = clean_space(context)[:80].rstrip(" ,;:(—–-")
        kind = "" if low in POINTING_WORDS or RE_WEAK_TITLE.match(low) else title
        if not kind:
            if "spreadsheets" in url:
                kind = "Таблица оценок" if RE_GRADE_CONTEXT.search(context + heading) else "Таблица"
            elif "drive.google.com" in url:
                kind = "Материалы курса (Google Drive)"
            elif "dropbox.com" in url:
                kind = "Материалы курса (Dropbox)"
        useful = len(context) >= 6 and not _is_bare(context)
        if useful and re.search(r"\d|лекц|семинар|тема|lecture|seminar|week|недел", context, re.I):
            return f"{context} · {kind or heading or title}".rstrip(" ·")
        if kind and kind != title:
            return kind
        if useful:
            return f"{context} · {kind}" if kind else context
        return f"{heading} · {kind}" if heading and kind else heading or kind or "Материал курса"

    def _lines(self) -> Iterator[tuple[Tag, str, str, str]]:
        """Элемент, его строка, заголовок раздела и предыдущая строка."""
        heading = previous = parent = ""
        for elem in self.soup.find_all(["h2", "h3", "h4", "p", "li", "dd"]):
            if elem.find_parent("table") is not None:
                continue
            if elem.name in {"h2", "h3", "h4"}:
                heading, previous = clean_space(elem.get_text(" ", strip=True)), ""
                if parent and RE_NUMBERED_HEADING.match(heading):
                    heading = f"{parent}: {heading}"
                else:
                    parent = heading
                continue
            if elem.name == "p" and elem.find_parent(["li", "dd"]) is not None:
                continue
            for raw in _own_text(elem).split("\n"):
                if line := clean_space(raw):
                    yield elem, line, heading, previous
                    previous = line

    def read_text(self) -> None:
        for elem, line, heading, previous in self._lines():
            if len(line) > 6000 or RE_PLACEHOLDER.search(line):
                continue
            links = [
                link
                for link in extract_links(elem, self.base_url)
                if not self._skip_link(link["url"], link["title"], in_section=False)
            ][:5]
            if not self._text_deadline(line, heading, previous, links):
                for sentence in RE_SENTENCE.split(line):
                    self._text_exam(sentence, links)

    def _text_deadline(
        self, line: str, heading: str, previous: str, links: list[dict[str, str]]
    ) -> bool:
        words = list(RE_DEADLINE_WORD.finditer(line))
        dates: list[tuple[str, FoundDate]] = []
        first_date = None
        for i, word in enumerate(words):
            stop = min(words[i + 1].start() if i + 1 < len(words) else len(line), word.end() + 90)
            segment = line[word.end() : stop]
            due = pick_deadline(self.dates(segment), segment)
            if due and all(due.day != found.day for _, found in dates):
                dates.append(((word.group("label") or "").lower() if len(words) > 1 else "", due))
                first_date = first_date or (word, segment[: due.start], segment[due.end :])
        if first_date is None:
            return False
        word, between, rest = first_date
        title = self._deadline_title(line[: word.start()], between, rest, heading, previous)
        self.add_deadline(title, dates, line, links)
        return True

    def _deadline_title(
        self, prefix: str, between: str, rest: str, heading: str, previous: str
    ) -> str:
        if prefix.count("(") > prefix.count(")"):
            prefix = prefix[: prefix.rfind("(")]
        prefix = re.sub(r"^Выда(?:н\w*|ча)\s+", "", clean_space(prefix)).strip(" .,:;—–-+")
        prefix = re.split(r"\s+(?:будет|будут|выложен\w*|posted)\b", prefix, maxsplit=1)[0]
        prefix = re.sub(r"[\s,]*(?:то есть|т\.\s?е\.?)$", "", prefix)
        if len(prefix) > 100 or self.dates(prefix):
            sentences = [s.strip(" .") for s in RE_SENTENCE.split(prefix) if s.strip(" .")]
            undated = [s for s in sentences if not self.dates(s)]
            prefix = (undated or sentences)[-1]
        if len(re.sub(r"\W", "", prefix)) >= 3:
            topic = clean_space(rest).lstrip(" ).,;:—–-")
            if (
                len(prefix) <= 14
                and len(topic) >= 6
                and not rest.strip(" .,)").startswith("(")
                and not RE_SERVICE_TEXT.search(topic[:60])
            ):
                return f"{prefix}: {RE_SENTENCE.split(topic)[0][:90]}"
            return prefix[:120]
        subject = re.sub(r"\b(?:включительно|до|в|на|и|to|by)\b", " ", between, flags=re.I)
        if len(re.sub(r"\W", "", subject)) >= 4:
            return "Дедлайн " + clean_space(subject)[:90]
        if (
            previous
            and len(previous) <= 90
            and not RE_DEADLINE_WORD.search(previous)
            and not RE_SERVICE_TEXT.search(previous)
        ):
            return previous
        return heading or "Срок сдачи"

    def _text_exam(self, sentence: str, links: list[dict[str, str]]) -> None:
        phrases = list(RE_EXAM_PHRASE.finditer(sentence))
        verb = RE_EXAM_VERB.search(sentence)
        if not phrases or (verb is None and RE_NOT_EXAM.match(sentence)):
            return
        if verb:
            before = [m for m in phrases if m.end() <= verb.start() + 1]
            phrase = before[-1] if before else phrases[0]
            dates = self.dates(sentence)
        else:
            # «Экзамен — 22.12.26»: без глагола верим, только если строка с этого и начинается.
            phrase = phrases[0]
            tail = sentence[phrase.end() :]
            if phrase.start() > 2 or not re.match(r"\s*[—–:-]\s*\D{0,20}\d", tail):
                return
            dates = self.dates(tail[:60])
        if dates:
            self.add_deadline(
                _exam_title(phrase.group(0)),
                [("", dates[0])],
                sentence,
                links,
                exam=True,
                doubtful="предварительн" in sentence.lower(),
            )

    def read_materials(self) -> None:
        for elem in self.soup.find_all(["h2", "h3", "p", "li", "dd"]):
            if elem.find_parent("table") is not None:
                continue
            if elem.name in {"h2", "h3"}:
                heading = clean_space(elem.get_text(" ", strip=True))
                self.heading = heading
                continue
            heading = getattr(self, "heading", "")
            in_section = any(hint in heading.lower() for hint in MATERIAL_SECTION_HINTS)
            own = _own_text(elem)
            for link in extract_links(elem, self.base_url):
                url, host = link["url"], (urlsplit(link["url"]).hostname or "").lower()
                is_material = any(h in host for h in MATERIAL_HOST_HINTS) or url.lower().endswith(
                    ".pdf"
                )
                if not (in_section or is_material):
                    continue
                if self._skip_link(url, link["title"], in_section=in_section):
                    continue
                if "hse.ru" in host and "syllabus" in heading.lower():
                    title = "Программа курса (Syllabus)"
                else:
                    context = clean_space(own.split(link["title"], 1)[0] if link["title"] else own)
                    title = self._link_title(link, context, heading)
                self.add_material(title, url, heading if heading != title else "")

    # --- формула оценки ---------------------------------------------------------------------

    def read_formulas(self) -> None:
        heading, seen = "", set()
        for elem in self.soup.find_all(["h2", "h3", "h4", "p", "li", "dd", "pre", "td"]):
            if elem.name in {"h2", "h3", "h4"}:
                heading = clean_space(elem.get_text(" ", strip=True))
                # Формула иногда стоит прямо в заголовке: «Формула оценки: 0.2*Квизы + …».
            if elem.find(["p", "li", "dd", "pre", "td"]) is not None and elem.name != "li":
                continue
            for raw in _own_text(elem).split("\n"):
                line = clean_space(raw)
                formula = grade_formula(line, heading)
                if formula is None or formula.lower() in seen:
                    continue
                seen.add(formula.lower())
                self._record(
                    "grading",
                    hashlib.sha1(f"{self.subject_id}|{len(seen)}".encode()).hexdigest()[:16],
                    "Формула оценки" if len(seen) == 1 else f"Формула оценки ({len(seen)})",
                    line[:600],
                    self.page_url,
                    [{"url": self.page_url, "title": "Страница курса на Вики ФКН"}],
                    {"formula": formula, "heading": heading[:120], "order": len(seen)},
                )
                if len(seen) >= MAX_FORMULAS_PER_COURSE:
                    return

    def parse(self) -> list[DocumentRecord]:
        # Сама страница курса — всегда первый материал.
        self.add_material("Страница курса на Вики ФКН", self.page_url)
        self.read_tables()
        self.read_text()
        self.flush_deadlines()
        self.read_materials()
        self.read_formulas()
        return self.records


def grade_formula(line: str, heading: str = "") -> str | None:
    """Приводит формулу оценки из строки к виду «Итог = 0.3 * ДЗ + …». Дословная цитата
    хранится отдельно, поэтому здесь можно убрать пояснения и переставить название."""
    # NFKC превращает математический курсив и подстрочные цифры в обычные символы.
    line = clean_space(unicodedata.normalize("NFKC", line))
    if not 8 <= len(line) <= 900 or line.count("+") < 1 or len(RE_WEIGHT.findall(line)) < 2:
        return None
    if not RE_GRADE_CONTEXT.search(line) and not RE_GRADE_CONTEXT.search(heading):
        return None
    if named := RE_NAMED_PART.search(line):
        line = f"{named.group(2).strip(' .,')} = {named.group(1)}"
    cut = RE_EXPLANATION.split(line, maxsplit=1)[0]
    # Отрезаем предложения до и после самой формулы.
    parts = [part for part in RE_SENTENCE.split(cut) if part.count("+") >= 1]
    formula = max(parts, key=lambda part: len(RE_WEIGHT.findall(part)), default="").strip(" ,.;")
    if len(RE_WEIGHT.findall(formula)) < 2 or RE_CONDITION.search(formula):
        return None
    # У слагаемых должен быть вес, иначе это не формула, а пример или пояснение.
    if not re.search(r"\d\s*%?\s*[*·×∙⋅]|\d\s*%|[*·×∙⋅]\s*\d|\d[.,]\d+\s+[A-Za-zА-Яа-я]", formula):
        return None
    left, _, right = formula.rpartition("=")
    if left and len(RE_WEIGHT.findall(left)) > len(RE_WEIGHT.findall(right)):
        # «0.25 самостоятельные + … = оценка за курс»: название стоит справа.
        formula = f"{right.strip()} = {left.strip()}"
    elif not left:
        name, colon, body = formula.partition(":")
        if colon and not RE_WEIGHT.search(name):
            formula = f"{name.strip()} = {body.strip()}"
    return formula[:500]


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
    program: str = "",
) -> list[DocumentRecord]:
    """Извлекает сроки, материалы и формулы одного курса с учётом выбранной группы."""
    return _CoursePage(
        html,
        course_name=course_name,
        subject_id=subject_id,
        page_url=page_url,
        base_url=base_url,
        source_id=source_id,
        group=group,
        program=program,
        academic_year=academic_year,
        zone=zone,
        fetched_at=fetched_at,
    ).parse()
