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
import logging
import re
import time
from datetime import UTC
from typing import Any
from urllib.parse import quote, unquote, urlsplit
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import clock
from app.config import Settings
from app.connectors.base import DocumentRecord
from app.connectors.wiki_course import parse_course_page_html, safe_url
from app.connectors.wiki_dates import clean_space, parse_wiki_deadline

logger = logging.getLogger(__name__)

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
    ("ami", 1): [f"26{n}" for n in range(1, 16)],
    ("ami", 2): [f"25{n}" for n in range(1, 16)],
    ("se", 1): [f"26{n}" for n in range(1, 11)],
    ("se", 2): ["251", "252", "253", "254", "255", "256", "257", "258"],
    ("compds", 1): ["261", "262", "263"],
    ("eda", 1): ["261", "262", "263", "264", "265", "266"],
}


PAGE_CACHE_SECONDS = 240
MAX_CACHED_PAGES = 200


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
    # Курсы, страницы которых не открылись: их прежние записи остаются в силе.
    failed_subjects: dict[str, str] = Field(default_factory=dict)
    has_more: bool = False


def subject_slug(page_title: str) -> str:
    digest = hashlib.sha1(page_title.strip().lower().encode("utf-8")).hexdigest()[:10]
    ascii_part = re.sub(r"[^a-z0-9]+", "-", page_title.lower()).strip("-")[:24]
    return f"{ascii_part}-{digest}" if ascii_part else f"course-{digest}"


def _wiki_base(settings: Settings) -> str:
    return settings.wiki_api_url.rsplit("/", 1)[0] + "/"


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
            current_label = clean_space(cells[0].get_text(" ", strip=True))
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
                    absolute = safe_url(base_url, href)
                    if absolute is None:
                        continue
                    parsed = urlsplit(absolute)
                    if parsed.hostname != urlsplit(base_url).hostname:
                        continue
                    page_title = unquote(parsed.path.lstrip("/")).replace("_", " ").strip()
                    if not page_title or page_title.startswith(
                        ("Служебная:", "Special:", "Файл:", "File:", "index.php")
                    ):
                        continue
                    display = clean_space(anchor.get_text(" ", strip=True)) or page_title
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


class WikiStudyConnector:
    def __init__(
        self, settings: Settings, page_cache: dict[str, tuple[float, str, str]] | None = None
    ):
        self.settings = settings
        self.base = _wiki_base(settings)
        # Соседние группы читают одни и те же страницы, поэтому сервис передаёт общий кеш.
        self.page_cache = {} if page_cache is None else page_cache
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

    async def _page(self, page_title: str) -> tuple[str, str]:
        cached = self.page_cache.get(page_title)
        if cached and time.monotonic() - cached[0] < PAGE_CACHE_SECONDS:
            return cached[1], cached[2]
        html, url = await self._fetch_rendered_html(page_title)
        if len(self.page_cache) >= MAX_CACHED_PAGES:
            self.page_cache.pop(min(self.page_cache, key=lambda key: self.page_cache[key][0]))
        self.page_cache[page_title] = (time.monotonic(), html, url)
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
        if selection.sub and selection.sub not in year.subgroups:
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
                    html, url = await self._page(page_title)
                except WikiStudyError as exc:
                    return [], {"title": course_name, "code": exc.code, "subject_id": sid}
            try:
                recs = await asyncio.to_thread(
                    parse_course_page_html,
                    html,
                    course_name=course_name,
                    subject_id=sid,
                    page_url=url,
                    base_url=self.base,
                    source_id=selection.source_id,
                    group=selection.group,
                    program=selection.program,
                    academic_year=catalog.academic_year,
                    zone=zone,
                    fetched_at=fetched_at,
                )
            except Exception:
                # Страницу правят люди: необычная вёрстка одного курса не отнимает остальные.
                logger.exception("Не удалось разобрать страницу курса %s", sid)
                return [], {"title": course_name, "code": "wiki_page_unreadable", "subject_id": sid}
            return recs, None

        results = await asyncio.gather(*(fetch_one(sid) for sid in target_ids))
        batch = WikiStudyBatch()
        for recs, err in results:
            batch.records.extend(recs)
            if err:
                batch.failed_subjects[err.pop("subject_id")] = err["title"]
                batch.errors.append(err)
        return batch


__all__ = [
    "WikiCatalog",
    "WikiSelection",
    "WikiStudyConnector",
    "WikiStudyError",
    "parse_course_page_html",
    "parse_wiki_catalog_html",
    "parse_wiki_deadline",
]
