"""Сбор, разбор дайджестов и рекомендации ближайших курсов и лекций из Telegram-каналов ВШЭ.

Работает в двух режимах:
1. Из PostgreSQL (таблицы source_documents / document_versions, только публичные каналы
   telegram_channels), если база подключена и содержит записи.
2. Напрямую через публичные страницы t.me/s/<канал> с коротким кешем в памяти, если
   БД не настроена или публичные каналы ещё не синхронизированы — это позволяет сразу
   показывать живые лекции, семинары и курсы из каналов «ФКН НИУ ВШЭ» и «ФКН внеучебка».

Все тексты постов считаются недоверенными данными. Даты, время и цитаты не выдумываются:
если точное время не указано в посте, заполняется только start_date (без подстановки 23:59).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app import clock
from app.api.schemas import Evidence, Source, Task
from app.config import Settings
from app.connectors.base import DocumentRecord
from app.connectors.telegram_public import PublicChannelError, channel_name, fetch_channel
from app.db.models import DocumentVersion, SourceDocument
from app.db.session import Database
from app.services.source_catalog import source_description
from app.services.telegram_bot import sync_public_channels

logger = logging.getLogger(__name__)

EventCategory = Literal["lecture", "course", "workshop", "event"]
UrgencyBucket = Literal["today", "soon", "this_week", "upcoming", "later", "past"]

CATEGORY_LABELS: dict[EventCategory, str] = {
    "lecture": "Лекция / семинар",
    "course": "Курс / программа",
    "workshop": "Хакатон / воркшоп",
    "event": "Событие",
}

TOPIC_KEYWORDS: dict[str, tuple[str, ...]] = {
    "ИИ и ML": (
        "искусственн",
        "нейросет",
        "машинн",
        "глубинн",
        "подкреплени",
        "промпт",
        "ии-агент",
        "интеллектуальных ассистентов",
        "генеративн",
        "интерпретируем",
        "llm",
        "vlm",
        "nlp",
        "mlops",
        "neurips",
        "icml",
        "=ai",
        "=ml",
        "=ии",
    ),
    "Математика": (
        "математ",
        "статистик",
        "вероятн",
        "алгебр",
        "теорем",
        "неравенств",
        "энтропи",
        "байес",
        "bayes",
        "linearization",
        "affine",
        "decomposition",
        "log-concave",
        "гиперграф",
        "матриц",
        "правдоподоб",
    ),
    "Алгоритмы": (
        "алгоритм",
        "exponential time",
        "сложност",
        "контртест",
        "олимпиад",
        "комбинатор",
        "оптимизац",
        "граф",
    ),
    "Анализ данных": (
        "анализ данных",
        "аналитик",
        "датасет",
        "excel",
        "=sql",
        "python",
        "метрик",
        "data science",
        "=пад",
        "dsba",
        "=эад",
    ),
    "Разработка": (
        "программн",
        "архитектур",
        "микросервис",
        "разработ",
        "инженер",
        "docker",
        "=git",
        "=код",
        "системн",
        "эксплуатац",
    ),
    "Биоинформатика": (
        "геномик",
        "биомед",
        "биоинформ",
        "=гена",
        "=генов",
        "=геном",
        "транскрипц",
        "медицин",
        "ancestry",
        "omics",
    ),
    "Финансы": (
        "финанс",
        "маркет-мейк",
        "экономик",
        "цифровых актив",
        "риск",
        "сбер",
        "финтех",
    ),
    "Наука": (
        "научн",
        "лаборатор",
        "=нул",
        "=мл",
        "=пул",
        "=нуг",
        "журнальный клуб",
        "исследован",
        "публикац",
        "нирс",
        "конференц",
        "семинар",
    ),
    "Карьера": (
        "карьер",
        "рекрутер",
        "стажировк",
        "ментор",
        "собеседован",
        "магистратур",
        "авито",
        "яндекс",
        "=vk",
        "okko",
        "сбер",
        "т-банк",
    ),
    "Студжизнь": (
        "квиз",
        "шахмат",
        "дартс",
        "баскетбол",
        "первенств",
        "экскурс",
        "внеучебк",
        "cstati",
        "спорт",
        "клуб",
        "чемоданах",
        "квест",
        "рыбалк",
    ),
}

ALL_TOPICS: tuple[str, ...] = tuple(TOPIC_KEYWORDS.keys())

MONTHS_RU: dict[str, int] = {
    "январ": 1,
    "феврал": 2,
    "март": 3,
    "апрел": 4,
    "ма": 5,  # май / мая / мае
    "июн": 6,
    "июл": 7,
    "август": 8,
    "сентябр": 9,
    "октябр": 10,
    "ноябр": 11,
    "декабр": 12,
}

MONTH_PATTERN = (
    r"(?:январ[ьяе]|феврал[ьяе]|март[ае]?|апрел[ьяе]|ма[йяе]|июн[ьяе]|"
    r"июл[ьяе]|август[ае]?|сентябр[ьяе]|октябр[ьяе]|ноябр[ьяе]|декабр[ьяе])"
)

RE_NUM_RANGE = re.compile(
    r"(?<!\d)(\d{1,2})\.(\d{2})(?:\.(\d{4}))?\s*[–—-]\s*(\d{1,2})\.(\d{2})(?:\.(\d{4}))?(?!\d)"
)
RE_NUM_DATE = re.compile(r"(?<!\d)(\d{1,2})\.(\d{2})(?:\.(\d{4}))?(?!\d)")
RE_WORD_RANGE = re.compile(
    rf"(?:с\s+)?(\d{{1,2}})\s*(?:[–—-]|по)\s*(\d{{1,2}})\s+({MONTH_PATTERN})(?:\s+(\d{{4}}))?",
    re.IGNORECASE,
)
# «с 19 декабря по 17 января»: у начала и конца разные месяцы.
RE_WORD_CROSS_RANGE = re.compile(
    rf"(?<!\d)(\d{{1,2}})\s+({MONTH_PATTERN})(?:\s+(\d{{4}}))?\s*(?:г\.?\s*)?(?:[–—-]|по|до)\s*"
    rf"(\d{{1,2}})\s+({MONTH_PATTERN})(?:\s+(\d{{4}}))?",
    re.IGNORECASE,
)
RE_WORD_DATE = re.compile(
    rf"(?<!\d)(\d{{1,2}})\s+({MONTH_PATTERN})(?:\s+(\d{{4}}))?",
    re.IGNORECASE,
)
RE_TIME = re.compile(r"(?:в|с|,|\))\s*(\d{1,2}):(\d{2})(?!\d)|(?<!\d)(\d{1,2}):(\d{2})\s*[–—-]")
# «12.12» без года — дата, только если рядом есть явный признак: иначе «Python 3.12»
# превращается в 3 декабря.
RE_DATE_CUE = re.compile(
    r"когда|старт|начал[оа]|дедлайн|📆|🗓|\b(?:пн|вт|ср|чт|пт|сб|вс)\b|"
    r"понедельник|вторник|сред[ауы]\b|четверг|пятниц|суббот|воскресень|\d{1,2}:\d{2}",
    re.IGNORECASE,
)
RE_DATE_PREFIX = re.compile(r"(?:^\W*|(?<!\w)(?:до|с|со|по|на|от)\s+)$", re.IGNORECASE)
RE_TIME_BARE = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
RE_REG_DEADLINE = re.compile(
    r"(?:регистрац\w*|подать\s+заявк\w*|при[её]м\s+заявок|дедлайн(?:\s+(?:регистрац\w*|подачи\s+заявок))?|запись)"
    r"[^\n]{0,45}?(?:до|:)\s*([^\n;]+)",
    re.IGNORECASE,
)

# Ведущие служебные символы и маркеры списков.
ITEM_BULLET_CHARS = ("🗂️", "🗂", "📌", "➖", "⏺️", "⏺", "🔹", "🔸", "🎓", "📚", "🗓️", "🗓")
SECTION_HEADER_RE = re.compile(
    r"^(?:📌|🗂️?|⏸️?|📚|🎓)?\s*(?:программы|курсы|семинары|лекции|мастер-классы|воркшопы|"
    r"мероприятия|конференции|события|преподавателям|абитуриентам|всем желающим)[^:\n]{0,70}:?\s*$",
    re.IGNORECASE,
)
DIGEST_TITLE_RE = re.compile(
    r"дайджест|подборк[ауи]\s+(?:научных\s+)?мероприятий|подборк[ауи]\s+от\s+|"
    r"новые\s+образовательные\s+программы|на\s+ближайшую\s+неделю|на\s+эту\s+неделю",
    re.IGNORECASE,
)
SKIP_POST_RE = re.compile(
    r"розыгрыш|хочу\s+подарок|подарочных\s+наборов|счастливчиков|"
    r"обновили\s+фирменный\s+стиль|новый\s+выпуск\s+подкаста|"
    r"#интервью|#выпускники|#видео\b|#мобильност|студенты\s+на\s+мобильности|"
    r"читайте\s+в\s+интервью",
    re.IGNORECASE,
)
PAST_RECAP_RE = re.compile(
    r"прошл[аои]\s+перв|подвели\s+итоги|заняла\s+\d+\s+место|создали\s+проект|"
    r"представили\s+на\s+|переда[её]т\s+привет|в\s+начале\s+\w+\s+в\s+",
    re.IGNORECASE,
)
ANNOUNCEMENT_SIGNAL_RE = re.compile(
    r"приглашаем|открыт[ао]?\s+(?:при[её]м|регистрац|встреч|занят)|подать\s+заявк|"
    r"заканчивается\s+при[её]м|last\s+call|регистрация\s+до|когда:|старт[:\s]|"
    r"жд[её]м\s+вас|принять\s+участие|состоится|пройд[её]т|стартует",
    re.IGNORECASE,
)
# Анонсом одиночный пост делает строка «Когда/Где/Старт» или прямое приглашение. Одного слова
# «стартует» мало: оно встречается и в рассказах.
SINGLE_EVENT_RE = re.compile(
    r"(?:когда|старт|начало|где|место|дата|время)\s*:|📆|🗓|📍|регистрац|заявк|приглашаем|"
    r"жд[её]м\s+вас|принять\s+участие|при[её]м|состоится|пройд[её]т|открыт[ао]?\s|last\s+call",
    re.IGNORECASE,
)
RE_NAMED_EVENT = re.compile(
    r"(?:курс\w*|программ\w*|школ\w*|интенсив\w*|лекци\w*|семинар\w*|хакатон\w*|"
    r"мастер-класс\w*|конференци\w*|олимпиад\w*)\s+«([^»\n]{4,140})»",
    re.IGNORECASE,
)
META_PREFIX_RE = re.compile(r"^(?:📆|🗓️?|🗺️?|📍|🐭|↩️|🔗|❗️?|⚠️|🎙️?|⭐️?|✏️|💡|✔️|🔅|📦|📕|⚪️)\s*")


class ChannelStatus(BaseModel):
    channel: str
    title: str
    posts_count: int
    events_count: int
    status: Literal["ok", "error"]
    error: str | None = None
    last_post_at: AwareDatetime | None = None
    synced_at: AwareDatetime | None = Field(
        default=None, description="Когда канал последний раз удалось прочитать."
    )


class RecommendedEvent(BaseModel):
    id: str
    title: str
    category: EventCategory
    category_label: str
    organizer: str | None = None
    speaker: str | None = None
    starts_at: AwareDatetime | None = Field(
        default=None, description="Точное время начала с часовым поясом, только если указано."
    )
    start_date: date | None = Field(
        default=None, description="Дата начала без времени; не подменяется на 23:59."
    )
    end_date: date | None = None
    date_text: str | None = None
    registration_deadline_date: date | None = None
    registration_deadline_text: str | None = None
    registration_closed: bool = Field(
        default=False, description="Срок регистрации прошёл, а событие ещё не началось."
    )
    location: str | None = None
    is_online: bool | None = None
    is_free: bool | None = None
    topics: list[str] = Field(default_factory=list)
    is_from_digest: bool = False
    details_url: str | None = None
    source_channel: str
    source_title: str
    source_url: str
    also_in: list[str] = Field(default_factory=list)
    published_at: AwareDatetime
    evidence_quote: str
    score: int = Field(ge=0, le=100)
    urgency: UrgencyBucket
    reasons: list[str] = Field(default_factory=list)


class RecommendationsResponse(BaseModel):
    generated_at: AwareDatetime
    timezone: str
    source_mode: Literal["database", "live_channels", "empty"]
    channels: list[ChannelStatus]
    available_topics: list[str]
    total_extracted: int
    items: list[RecommendedEvent]
    notice: str


@dataclass
class PostInput:
    external_id: str
    source_id: str
    channel_id: str
    channel_title: str
    url: str
    text: str
    published_at: datetime
    links: list[dict[str, str]] = field(default_factory=list)
    line_links: dict[int, list[dict[str, str]]] = field(default_factory=dict)


@dataclass
class _LiveCacheEntry:
    fetched_at: float
    synced_utc: datetime
    posts: list[PostInput]
    status: ChannelStatus


# Кеш ведётся по каналам, а не по спискам каналов: перестановка имён в запросе не создаёт
# новую запись, а сбой одного канала не стирает его последний успешный снимок.
_LIVE_CACHE: OrderedDict[str, _LiveCacheEntry] = OrderedDict()
MAX_CACHED_CHANNELS = 50
# Пределы на один пост и канал: чужой канал не должен занимать сервер разбором тысяч строк.
MAX_EVENTS_PER_POST = 40
MAX_EVENTS_PER_CHANNEL = 200
MIN_REFRESH_SECONDS = 60


def clear_live_cache() -> None:
    _LIVE_CACHE.clear()


def _remember_channel(ref: str, entry: _LiveCacheEntry) -> None:
    _LIVE_CACHE[ref] = entry
    _LIVE_CACHE.move_to_end(ref)
    while len(_LIVE_CACHE) > MAX_CACHED_CHANNELS:
        _LIVE_CACHE.popitem(last=False)


def _telegram_cache_file(settings: Settings) -> Path:
    return settings.local_data_dir / "telegram_channels.json"


def _configured_channels(settings: Settings) -> set[str]:
    return {"@" + channel_name(ref).lower() for ref in settings.telegram_public_channels}


def _save_telegram_cache_to_disk(settings: Settings) -> None:
    if not settings.local_persistence:
        return
    configured = _configured_channels(settings)
    payload = {
        ref: {
            "synced_utc": entry.synced_utc.isoformat(),
            "status": entry.status.model_dump(mode="json"),
            "posts": [
                {
                    "external_id": p.external_id,
                    "source_id": p.source_id,
                    "channel_id": p.channel_id,
                    "channel_title": p.channel_title,
                    "url": p.url,
                    "text": p.text,
                    "published_at": p.published_at.isoformat(),
                    "links": p.links,
                    "line_links": {str(k): v for k, v in p.line_links.items()},
                }
                for p in entry.posts
            ],
        }
        for ref, entry in _LIVE_CACHE.items()
        if ref in configured
    }
    try:
        target = _telegram_cache_file(settings)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        logger.warning("Не удалось сохранить кеш Telegram-каналов", exc_info=True)


def load_persisted_telegram_cache(settings: Settings) -> int:
    """Загружает сохранённый кеш Telegram-каналов с диска после перезапуска приложения."""
    if not settings.local_persistence:
        return 0
    target = _telegram_cache_file(settings)
    if not target.is_file():
        return 0
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(raw, dict):
        return 0
    configured = _configured_channels(settings)
    now_mono = time.monotonic()
    now_utc = clock.now(UTC)
    loaded = 0
    for ref, entry in raw.items():
        if ref not in configured or ref in _LIVE_CACHE:
            continue
        try:
            synced_utc = datetime.fromisoformat(entry["synced_utc"]).astimezone(UTC)
            posts = [
                PostInput(
                    external_id=str(p["external_id"]),
                    source_id=str(p["source_id"]),
                    channel_id=str(p["channel_id"]),
                    channel_title=str(p["channel_title"]),
                    url=str(p["url"]),
                    text=str(p["text"]),
                    published_at=datetime.fromisoformat(p["published_at"]).astimezone(UTC),
                    links=list(p.get("links") or []),
                    line_links={
                        int(k): v
                        for k, v in (p.get("line_links") or {}).items()
                        if str(k).isdigit()
                    },
                )
                for p in entry.get("posts", [])
            ]
            status = ChannelStatus.model_validate(entry["status"])
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        age = max(0.0, (now_utc - synced_utc).total_seconds())
        _remember_channel(
            ref,
            _LiveCacheEntry(
                fetched_at=now_mono - age, synced_utc=synced_utc, posts=posts, status=status
            ),
        )
        loaded += 1
    return loaded


def _month_number(word: str) -> int | None:
    lowered = word.lower().strip()
    for prefix, number in MONTHS_RU.items():
        if lowered.startswith(prefix):
            return number
    return None


def _infer_year(day: int, month: int, explicit_year: str | None, ref_date: date) -> int | None:
    if explicit_year:
        year = int(explicit_year)
        # Защита от опечатки десятилетней давности в свежем дайджесте (09.12.2016 вместо 2026),
        # только если год отличается ровно на 10 лет в прошлом и дата в пределах 60 дней.
        if ref_date.year - year == 10:
            candidate = _safe_date(ref_date.year, month, day)
            if candidate and abs((candidate - ref_date).days) <= 60:
                return ref_date.year
        return year
    candidate = _safe_date(ref_date.year, month, day)
    if candidate is None:
        return None
    # Если событие (например, «10 февраля») опубликовано в декабре, значит оно в следующем году.
    distance = (candidate - ref_date).days
    if distance < -45:
        return ref_date.year + 1
    # И наоборот: «20 декабря» в январском посте — это прошедший декабрь, а не будущий.
    if distance > 270:
        return ref_date.year - 1
    return ref_date.year


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _parse_time_in_text(text: str) -> tuple[int, int] | None:
    for pattern in (RE_TIME, RE_TIME_BARE):
        match = pattern.search(text)
        if not match:
            continue
        groups = [g for g in match.groups() if g is not None]
        if len(groups) >= 2:
            hour, minute = int(groups[0]), int(groups[1])
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                return hour, minute
    return None


def parse_date_expression(
    text: str, ref_date: date, zone: ZoneInfo
) -> tuple[datetime | None, date | None, date | None, str | None]:
    """Разбирает дату/диапазон и необязательное время. Время не выдумывает."""
    # 1. Числовой диапазон: 24.11.2026 – 25.12.2026
    m = RE_NUM_RANGE.search(text)
    if m:
        d1, mo1, y1, d2, mo2, y2 = m.groups()
        year1 = _infer_year(int(d1), int(mo1), y1 or y2, ref_date)
        year2 = _infer_year(int(d2), int(mo2), y2 or y1, ref_date)
        start = _safe_date(year1, int(mo1), int(d1)) if year1 else None
        end = _safe_date(year2, int(mo2), int(d2)) if year2 else None
        if start:
            parsed_time = _parse_time_in_text(text)
            if parsed_time:
                h, mi = parsed_time
                return (
                    datetime(start.year, start.month, start.day, h, mi, tzinfo=zone),
                    None,
                    end,
                    m.group(0),
                )
            return None, start, end, m.group(0)

    # 2а. Диапазон через границу месяца: с 19 декабря по 17 января
    m = RE_WORD_CROSS_RANGE.search(text)
    if m:
        d1, word1, y1, d2, word2, y2 = m.groups()
        month1, month2 = _month_number(word1), _month_number(word2)
        if month1 and month2:
            year = _infer_year(int(d1), month1, y1, ref_date)
            start = _safe_date(year, month1, int(d1)) if year else None
            if start:
                end = _safe_date(int(y2) if y2 else start.year, month2, int(d2))
                if end and end < start and not y2:
                    end = _safe_date(start.year + 1, month2, int(d2))
                return None, start, end, m.group(0).strip()

    # 2б. Словесный диапазон: с 3 по 7 февраля / 23–24 октября
    m = RE_WORD_RANGE.search(text)
    if m:
        d1, d2, month_word, year_raw = m.groups()
        month = _month_number(month_word)
        if month:
            year = _infer_year(int(d1), month, year_raw, ref_date)
            start = _safe_date(year, month, int(d1)) if year else None
            end = _safe_date(year, month, int(d2)) if year else None
            if start:
                return None, start, end, m.group(0).strip()

    # 3. Словесная дата: 10 декабря в 13:30 / 16 января
    m = RE_WORD_DATE.search(text)
    if m:
        d1, month_word, year_raw = m.groups()
        month = _month_number(month_word)
        if month:
            year = _infer_year(int(d1), month, year_raw, ref_date)
            start = _safe_date(year, month, int(d1)) if year else None
            if start:
                tail = text[m.start() : m.end() + 28]
                parsed_time = _parse_time_in_text(tail)
                if parsed_time:
                    h, mi = parsed_time
                    starts_at = datetime(start.year, start.month, start.day, h, mi, tzinfo=zone)
                    raw = f"{m.group(0).strip()} в {h:02d}:{mi:02d}"
                    return starts_at, None, None, raw
                return None, start, None, m.group(0).strip()

    # 4. Числовая дата: 12.12 (суббота), 17:00 / 10.12.2026
    m = RE_NUM_DATE.search(text)
    if m:
        d1, mo1, y1 = m.groups()
        day_i, month_i = int(d1), int(mo1)
        looks_like_date = bool(
            y1 or RE_DATE_CUE.search(text) or RE_DATE_PREFIX.search(text[: m.start()])
        )
        if looks_like_date and 1 <= day_i <= 31 and 1 <= month_i <= 12:
            year = _infer_year(day_i, month_i, y1, ref_date)
            start = _safe_date(year, month_i, day_i) if year else None
            if start:
                tail = text[m.start() : m.end() + 32]
                parsed_time = _parse_time_in_text(tail)
                if parsed_time:
                    h, mi = parsed_time
                    starts_at = datetime(start.year, start.month, start.day, h, mi, tzinfo=zone)
                    raw = f"{m.group(0)} в {h:02d}:{mi:02d}"
                    return starts_at, None, None, raw
                return None, start, None, m.group(0)

    return None, None, None, None


def _parse_registration_deadline(
    text: str, ref_date: date, zone: ZoneInfo
) -> tuple[date | None, str | None]:
    match = RE_REG_DEADLINE.search(text)
    if not match:
        return None, None
    fragment = re.sub(r"[.,🐭✏️❤️\s]+$", "", match.group(1).strip())
    starts_at, start_date, _, date_raw = parse_date_expression(fragment, ref_date, zone)
    deadline_day = starts_at.date() if starts_at else start_date
    if deadline_day is None:
        return None, None
    return deadline_day, f"до {date_raw or fragment[:40]}"


def _clean_text(value: str) -> str:
    value = value.replace("\u00a0", " ").replace("\u200e", "").replace("💻", "")
    return re.sub(r"\s+", " ", value).strip()


def _strip_leading_decor(value: str) -> str:
    cleaned = _clean_text(value)
    while cleaned:
        updated = re.sub(
            r"^(?:🗂️?|📌|➖|⏺️?|⏸️?|🔹|🔸|•|—|–|-|⚡|⚡️|🌲|🎓|📚|📢|💼|❄️|⚙️|🌍|🌿|💡|✨|🔥|🎯|🗓️?|📆|❤️?)\s*",
            "",
            cleaned,
        )
        if updated == cleaned:
            break
        cleaned = updated.strip()
    return cleaned


def _split_organizer_and_title(raw_title: str) -> tuple[str | None, str]:
    cleaned = _strip_leading_decor(raw_title)
    # Если весь заголовок в кавычках («Промпт-инженерия: ...»), снимаем внешние кавычки.
    if len(cleaned) > 4 and (
        (cleaned.startswith("«") and cleaned.endswith("»") and cleaned.count("«") == 1)
        or (cleaned.startswith('"') and cleaned.endswith('"') and cleaned.count('"') == 2)
    ):
        return None, cleaned[1:-1].strip()
    # Паттерн: «МЛ геномики «Интерпретируемый ИИ...»» или «НУЛ АГП "Linearization..."»
    for open_q, close_q in (("«", "»"), ('"', '"')):
        idx = cleaned.find(open_q)
        end = cleaned.rfind(close_q)
        # Кавычки в середине фразы («цена ошибки: «Риски» в банке») названием не считаем.
        if idx > 2 and end > idx + 3 and not re.search(r"\w", cleaned[end + 1 :]):
            prefix = cleaned[:idx].strip(" :—–-")
            quoted = cleaned[idx + 1 : end].strip()
            # Не отрываем кавычки, если префикс — тип события («Лекция», «Хакатон», «Курс»).
            if prefix.lower() in {"лекция", "курс", "хакатон", "семинар", "воркшоп", "программа"}:
                return None, f"{prefix} «{quoted}»"
            if len(prefix) <= 80 and quoted:
                return prefix, quoted
    return None, cleaned


def _keyword_matches(haystack: str, keyword: str) -> bool:
    if keyword.startswith("="):
        word = re.escape(keyword[1:])
        return bool(re.search(rf"(?<![a-zа-яё0-9]){word}(?![a-zа-яё0-9])", haystack))
    return keyword in haystack


def _detect_topics(text: str, section_hint: str = "") -> list[str]:
    # Убираем названия аудиторий вроде «пространство Яндекса» (чтобы не было ложного тега Карьера).
    cleaned = re.sub(
        r"(?:пространств\w*|аудитори\w*|коворкинг\w*)\s+яндекса",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    own_haystack = f" {cleaned} ".lower()
    matched = [
        topic
        for topic, keywords in TOPIC_KEYWORDS.items()
        if any(_keyword_matches(own_haystack, kw) for kw in keywords)
    ]
    if not matched and section_hint:
        hint_haystack = f" {section_hint} ".lower()
        matched = [
            topic
            for topic, keywords in TOPIC_KEYWORDS.items()
            if any(_keyword_matches(hint_haystack, kw) for kw in keywords)
        ]
    return matched[:5]


SPORTS_OR_GAME_RE = re.compile(
    r"дартс|шахмат|баскетбол|футбол|волейбол|теннис|квиз|настольн|спорт|рыбалк|поездк|экскурс",
    re.IGNORECASE,
)


def _classify_category(
    title: str, text: str, section_hint: str = "", channel_id: str = ""
) -> EventCategory:
    combined = f"{section_hint} {title} {text}".lower()
    title_low = f"{section_hint} {title}".lower()

    # Спортивные турниры, первенства, квизы и развлекательные игры — это «Событие», не хакатон.
    if SPORTS_OR_GAME_RE.search(title_low):
        return "event"

    if any(
        kw in title_low
        for kw in (
            "хакатон",
            "хак-контест",
            "воркшоп",
            "мастер-класс",
            "олимпиад",
            "ai-спринт",
            "контест",
            "соревнован",
        )
    ):
        return "workshop"
    if (
        any(
            kw in title_low
            for kw in (
                "курс",
                "программ",
                "зимняя школа",
                "летняя школа",
                "осенняя школа",
                "весенняя школа",
                "факультатив",
                "майнор",
                "интенсив",
                "старт:",
            )
        )
        and "менторск" not in title_low
    ):
        return "course"
    if any(
        kw in title_low
        for kw in (
            "лекц",
            "семинар",
            "доклад",
            "журнальный клуб",
            "открытое занятие",
            "открытый диалог",
            "вебинар",
            "коллоквиум",
            "нул ",
            "мл ",
            "пул ",
            "нуг ",
            "дпи ",
            "lab ",
            "центр биомедтех",
        )
    ):
        return "lecture"
    if (
        "старт:" in combined
        or "старт " in combined
        and ("месяц" in combined or "дпо" in combined or channel_id == "@cshsedpo")
    ):
        return "course"
    if any(kw in combined for kw in ("семинар", "лекц", "открытое занятие", "вебинар")):
        return "lecture"
    if any(
        kw in combined for kw in ("хакатон", "хак-контест", "воркшоп", "мастер-класс", "олимпиад")
    ):
        return "workshop"
    return "event"


def _pick_block_link(
    post: PostInput, start_line: int, end_line: int, fallback_all: bool = False
) -> str | None:
    candidates: list[dict[str, str]] = []
    for idx in range(start_line, end_line + 1):
        candidates.extend(post.line_links.get(idx, []))
    if not candidates and fallback_all:
        candidates = list(post.links)
    # Отбрасываем пустые ссылки-иконки (напр. пустой <a> у эмодзи «🐭» в дайджестах ФКН)
    # и внутренние ссылки на сам канал или хэштеги.
    filtered = [
        item
        for item in candidates
        if item.get("url", "").startswith(("http://", "https://"))
        and not item["url"].rstrip("/").endswith(post.channel_id.lstrip("@"))
    ]
    if not filtered:
        return None
    # Приоритет 1: явные кнопки «Подробнее» / «Регистрация» / «Подать заявку» с непустым текстом.
    for item in filtered:
        label = (item.get("text") or "").lower()
        if label and any(
            kw in label for kw in ("подробнее", "регистрац", "заявк", "запис", "програм", "участв")
        ):
            return item["url"]
    # Приоритет 2: любая ссылка с непустым осмысленным текстом.
    for item in filtered:
        if (item.get("text") or "").strip():
            return item["url"]
    return filtered[-1]["url"]


def _extract_location(lines: list[str]) -> tuple[str | None, bool | None]:
    location: str | None = None
    is_online: bool | None = None
    full = " ".join(lines).lower()
    if any(kw in full for kw in ("онлайн", "online", "zoom", "трансляц", "вебинар")):
        is_online = True
    for line in lines:
        cleaned = _clean_text(line)
        m = re.search(r"(?:🗺️?|📍)?\s*(?:где|место|локация)\s*:\s*(.+)$", cleaned, re.IGNORECASE)
        if m:
            location = m.group(1).strip()
            break
        if any(
            kw in cleaned.lower()
            for kw in (
                "покровский бульвар",
                "старая басманная",
                "армянский переулок",
                "вороново",
                "центр культур",
                "ауд.",
                "аудитор",
                "корпус",
            )
        ):
            location = META_PREFIX_RE.sub("", cleaned).strip()
            if location.startswith(("Когда:", "Старт:")):
                location = None
            else:
                break
    if location and is_online is None:
        if any(kw in location.lower() for kw in ("онлайн", "online", "zoom")):
            is_online = True
        else:
            is_online = False
    return location, is_online


def _extract_speaker(lines: list[str]) -> str | None:
    for line in lines:
        cleaned = _clean_text(line)
        if cleaned.startswith("🎙"):
            return cleaned.lstrip("🎙️ ").strip() or None
        m = re.match(r"^(?:спикер|лектор|докладчик|ведущ\w*)\s*:\s*(.+)$", cleaned, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return None


def _is_bullet_line(line: str, marker: str) -> bool:
    stripped = line.lstrip()
    # Отбрасываем чисто декоративные разделители вроде «➖➖➖➖».
    if not re.search(r"[a-zа-яё0-9]", stripped, re.IGNORECASE):
        return False
    if marker == "🗂":
        return stripped.startswith(("🗂️", "🗂"))
    if marker == "📌":
        return stripped.startswith("📌")
    if marker == "⏺":
        return stripped.startswith(("⏺️", "⏺"))
    if marker == "➖":
        return stripped.startswith(("➖", "— «", "- «", "• «")) and not stripped.startswith("➖➖")
    return stripped.startswith(marker)


def _is_section_header(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.startswith(("⏸️", "⏸")):
        return True
    if stripped.startswith("📌") and stripped.endswith(":"):
        return True
    return bool(SECTION_HEADER_RE.match(stripped))


def _split_digest_blocks(lines: list[str]) -> list[tuple[int, int, str]]:
    """Возвращает список (start_line, end_line, section_hint) для пунктов дайджеста."""
    non_empty = [(i, line.strip()) for i, line in enumerate(lines) if line.strip()]
    if not non_empty:
        return []

    def _split_with_sections(starts: list[int]) -> list[tuple[int, int, str]]:
        section_by_line: dict[int, str] = {}
        current_section = ""
        for i, text in non_empty:
            if _is_section_header(text):
                current_section = _strip_leading_decor(text).rstrip(":")
            section_by_line[i] = current_section
        blocks: list[tuple[int, int, str]] = []
        for idx, start in enumerate(starts):
            end = (starts[idx + 1] - 1) if idx + 1 < len(starts) else len(lines) - 1
            for probe in range(start + 1, end + 1):
                t = lines[probe].strip()
                if t and (
                    _is_section_header(t)
                    or t.startswith(
                        (
                            "Все программы ",
                            "Канал ФКН в ",
                            "🔕 ",
                            "Как зафиксировать ",
                            "🫸Как зафиксировать",
                            "Сохраняйте дайджест",
                            "📕 Сохраняйте",
                            "🌲Добавляйте",
                        )
                    )
                ):
                    end = probe - 1
                    break
            while end > start:
                tail = lines[end].strip()
                if not tail or tail.startswith("#") or not re.search(r"[a-zа-яё0-9]", tail, re.I):
                    end -= 1
                else:
                    break
            blocks.append((start, end, section_by_line.get(start, "")))
        return blocks

    # Вариант 1: пункты «🗂️ ...» (еженедельные дайджесты ФКН / ФКН со звёздочкой)
    folder_items = [i for i, text in non_empty if _is_bullet_line(text, "🗂")]
    if len(folder_items) >= 2:
        return _split_with_sections(folder_items)

    # Вариант 2: пункты «➖ ...» или «⏺️ ...» (подборки курсов и программ ДПО ФКН)
    for marker in ("➖", "⏺"):
        items = [i for i, text in non_empty if _is_bullet_line(text, marker)]
        if len(items) >= 2:
            return _split_with_sections(items)

    # Вариант 3: пункты «📌 ...» (дайджесты ФКН внеучебка и ЦНО ФКН)
    pins = [i for i, text in non_empty if _is_bullet_line(text, "📌")]

    def _pin_has_date(start: int) -> bool:
        following = next((i for i in pins if i > start), len(lines))
        block = "\n".join(lines[start + 1 : following])
        return bool(RE_WORD_DATE.search(block) or RE_NUM_DATE.search(block))

    # «Что посетить?» — подзаголовок, а «Экскурсия в Okko: что под капотом?» с датой ниже — событие.
    pin_items = [
        i
        for i in pins
        if not lines[i].strip().endswith(":")
        and (not lines[i].strip().endswith("?") or _pin_has_date(i))
    ]
    if len(pin_items) >= 2:
        return _split_with_sections(pin_items)

    return []


def _event_id(channel_id: str, title: str, day_key: str) -> str:
    raw = f"{channel_id.lower()}|{_normalize_title_key(title)}|{day_key}"
    return "evt-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _normalize_title_key(title: str) -> str:
    lowered = re.sub(r"[^a-zа-яё0-9]+", " ", title.lower()).strip()
    return lowered[:90]


def _headline_for_single_post(title: str, lines: list[str]) -> str:
    """Если пост начинается с обычной фразы, берёт название из «курс «…»» ниже по тексту."""
    is_sentence = title.endswith((".", "!", "…")) and len(title.split()) >= 7
    if not is_sentence:
        return title
    named = RE_NAMED_EVENT.search("\n".join(lines))
    return _clean_text(named.group(1)) if named else title


def _build_event_from_block(
    post: PostInput,
    block_lines: list[str],
    start_line: int,
    end_line: int,
    *,
    section_hint: str,
    is_from_digest: bool,
    zone: ZoneInfo,
) -> RecommendedEvent | None:
    non_empty = [line for line in block_lines if line.strip()]
    if not non_empty:
        return None
    title_raw = non_empty[0]
    organizer, title = _split_organizer_and_title(title_raw)
    if not is_from_digest:
        title = _headline_for_single_post(title, non_empty)
    if len(title) < 4:
        return None
    block_text = "\n".join(non_empty)
    ref_date = post.published_at.astimezone(zone).date()

    # Ищем дату начала сначала в явных строках («Когда:», «Старт:», отдельные строки с датой),
    # исключая строки дедлайна регистрации, чтобы не спутать дату события с дедлайном заявки.
    starts_at: datetime | None = None
    start_date: date | None = None
    end_date: date | None = None
    date_text: str | None = None

    date_candidate_lines = [
        line
        for line in non_empty
        if not re.search(r"регистрац|подать\s+заявк|дедлайн|запись\s+до", line, re.IGNORECASE)
    ]
    priority_lines = [
        line
        for line in date_candidate_lines
        if re.search(r"когда|старт|начало|📆|🗓|^\s*(?:⚪️)?\s*\d{1,2}[.\s]", line, re.IGNORECASE)
    ]
    for line in priority_lines + date_candidate_lines:
        sa, sd, ed, raw = parse_date_expression(line, ref_date, zone)
        if sa or sd:
            starts_at, start_date, end_date, date_text = sa, sd, ed, raw
            break

    reg_date, reg_text = _parse_registration_deadline(block_text, ref_date, zone)
    if not (starts_at or start_date or reg_date):
        return None

    location, is_online = _extract_location(non_empty)
    speaker = _extract_speaker(non_empty)
    details_url = _pick_block_link(post, start_line, end_line, fallback_all=not is_from_digest)
    category = _classify_category(title, block_text, section_hint, post.channel_id)
    topics = _detect_topics(f"{title} {organizer or ''} {block_text}", section_hint)
    is_free = True if re.search(r"бесплатн|свободн\w*\s+вход", block_text, re.IGNORECASE) else None

    if not organizer and section_hint and category == "course":
        organizer = post.channel_title

    day_key = (
        starts_at.date().isoformat()
        if starts_at
        else start_date.isoformat()
        if start_date
        else reg_date.isoformat()
        if reg_date
        else "nodate"
    )
    quote = _clean_text(block_text)[:280]
    if len(_clean_text(block_text)) > 280:
        quote = quote.rsplit(" ", 1)[0] + "…"

    return RecommendedEvent(
        id=_event_id(post.channel_id, title, day_key),
        title=title[:180],
        category=category,
        category_label=CATEGORY_LABELS[category],
        organizer=organizer,
        speaker=speaker,
        starts_at=starts_at,
        start_date=start_date,
        end_date=end_date,
        date_text=date_text,
        registration_deadline_date=reg_date,
        registration_deadline_text=reg_text,
        location=location,
        is_online=is_online,
        is_free=is_free,
        topics=topics,
        is_from_digest=is_from_digest,
        details_url=details_url,
        source_channel=post.channel_id,
        source_title=post.channel_title,
        source_url=post.url,
        published_at=post.published_at,
        evidence_quote=quote,
        score=50,
        urgency="upcoming",
        reasons=[],
    )


def extract_events_from_post(post: PostInput, zone: ZoneInfo) -> list[RecommendedEvent]:
    """Извлекает курсы, лекции, семинары и события из одного Telegram-поста."""
    if not post.text.strip():
        return []
    if SKIP_POST_RE.search(post.text):
        return []

    lines = post.text.splitlines()
    blocks = _split_digest_blocks(lines)
    if blocks:
        # Проверяем, что это действительно дайджест/подборка мероприятий или курсов,
        # а не обычный пост со списком аргументов.
        is_digest = bool(DIGEST_TITLE_RE.search(post.text))
        extracted: list[RecommendedEvent] = []
        for start, end, section_hint in blocks:
            item = _build_event_from_block(
                post,
                lines[start : end + 1],
                start,
                end,
                section_hint=section_hint,
                is_from_digest=True,
                zone=zone,
            )
            if item is not None:
                extracted.append(item)
            if len(extracted) >= MAX_EVENTS_PER_POST:
                break
        if extracted and (is_digest or len(extracted) >= 2):
            return extracted

    # Одиночный анонс лекции, курса, школы, хакатона или встречи.
    if PAST_RECAP_RE.search(post.text) and not ANNOUNCEMENT_SIGNAL_RE.search(post.text):
        return []
    if not ANNOUNCEMENT_SIGNAL_RE.search(post.text) or not SINGLE_EVENT_RE.search(post.text):
        return []
    single = _build_event_from_block(
        post,
        lines,
        0,
        len(lines) - 1,
        section_hint="",
        is_from_digest=False,
        zone=zone,
    )
    return [single] if single else []


def _event_day(event: RecommendedEvent, zone: ZoneInfo) -> date | None:
    if event.starts_at is not None:
        return event.starts_at.astimezone(zone).date()
    if event.start_date is not None:
        return event.start_date
    return event.registration_deadline_date


def _clean_dedup_url(url: str | None) -> str | None:
    """Убирает метки рассылок, но сохраняет параметры, различающие события (`?event=17`)."""
    if not url:
        return None
    base, _, query = url.split("#", 1)[0].partition("?")
    base = base.rstrip("/").lower()
    if "://t.me/" in base:
        return base
    kept = sorted(
        part
        for part in query.split("&")
        if part and not part.lower().startswith(("utm_", "fbclid", "yclid", "gclid", "from="))
    )
    return base + ("?" + "&".join(kept) if kept else "")


def _same_day_or_unknown(a: RecommendedEvent, b: RecommendedEvent, zone: ZoneInfo) -> bool:
    """Общая ссылка объединяет карточки, только если их даты не противоречат друг другу."""

    def own_day(event: RecommendedEvent) -> date | None:
        if event.starts_at is not None:
            return event.starts_at.astimezone(zone).date()
        return event.start_date

    day_a, day_b = own_day(a), own_day(b)
    return day_a is None or day_b is None or day_a == day_b


def _title_stems(title: str) -> set[str]:
    stop = {"фкн", "ниу", "вшэ", "для", "как", "при", "или", "это", "игра", "сезона", "новый"}
    words = re.findall(r"[a-zа-яё]{4,}", title.lower())
    return {w[:5] for w in words if w not in stop}


def deduplicate_events(events: list[RecommendedEvent], zone: ZoneInfo) -> list[RecommendedEvent]:
    """Объединяет кросс-посты одного события между каналами, сохраняя лучшие детали и все ссылки."""
    by_key: dict[tuple[str, str], RecommendedEvent] = {}
    by_details_url: dict[str, RecommendedEvent] = {}
    by_standalone_source: dict[str, RecommendedEvent] = {}
    by_day: dict[str, list[tuple[RecommendedEvent, set[str]]]] = {}

    for item in events:
        day = _event_day(item, zone)
        day_str = day.isoformat() if day else ""
        key = (_normalize_title_key(item.title), day_str)
        details_clean = _clean_dedup_url(item.details_url)
        source_clean = _clean_dedup_url(item.source_url)

        existing = by_key.get(key)
        if existing is None and details_clean:
            existing = by_details_url.get(details_clean) or by_standalone_source.get(details_clean)
        if existing is None and not item.is_from_digest and source_clean:
            existing = by_details_url.get(source_clean)
        if (
            existing is not None
            and existing is not by_key.get(key)
            and not _same_day_or_unknown(existing, item, zone)
        ):
            existing = None
        item_stems = _title_stems(item.title)
        if existing is None and day_str:
            if len(item_stems) >= 2:
                for cand, cand_stems in by_day.get(day_str, ()):
                    if cand.source_url == item.source_url:
                        continue
                    shared = item_stems & cand_stems
                    if (
                        len(shared) >= 2
                        and len(shared) / min(len(item_stems), len(cand_stems)) >= 0.6
                    ):
                        existing = cand
                        break

        if existing is None:
            by_key[key] = item
            if day_str:
                by_day.setdefault(day_str, []).append((item, item_stems))
            if details_clean:
                by_details_url[details_clean] = item
            if not item.is_from_digest and source_clean:
                by_standalone_source[source_clean] = item
            continue

        # Обогащаем существующую карточку недостающими полями из более подробного поста.
        if existing.starts_at is None and item.starts_at is not None:
            existing.starts_at = item.starts_at
            existing.start_date = None
            existing.date_text = item.date_text or existing.date_text
        if (
            existing.start_date is None
            and existing.starts_at is None
            and item.start_date is not None
        ):
            existing.start_date = item.start_date
            existing.end_date = item.end_date or existing.end_date
            existing.date_text = item.date_text or existing.date_text
        if existing.location is None and item.location is not None:
            existing.location = item.location
        if existing.is_online is None and item.is_online is not None:
            existing.is_online = item.is_online
        if (
            existing.registration_deadline_date is None
            and item.registration_deadline_date is not None
        ):
            existing.registration_deadline_date = item.registration_deadline_date
            existing.registration_deadline_text = item.registration_deadline_text
        if existing.speaker is None and item.speaker is not None:
            existing.speaker = item.speaker
        if existing.organizer is None and item.organizer is not None:
            existing.organizer = item.organizer
        if existing.is_free is None and item.is_free is not None:
            existing.is_free = item.is_free
        if existing.details_url is None and item.details_url is not None:
            existing.details_url = item.details_url
        elif (
            existing.details_url
            and "t.me/" in existing.details_url
            and item.details_url
            and "t.me/" not in item.details_url
        ):
            existing.details_url = item.details_url
        for topic in item.topics:
            if topic not in existing.topics and len(existing.topics) < 5:
                existing.topics.append(topic)
        if item.source_url != existing.source_url and item.source_url not in existing.also_in:
            existing.also_in.append(item.source_url)

    return list(by_key.values())


def score_and_rank_events(
    events: list[RecommendedEvent],
    *,
    now: datetime,
    zone: ZoneInfo,
    interests: list[str] | None = None,
    program: str | None = None,
    include_past: bool = False,
) -> list[RecommendedEvent]:
    """Оценивает релевантность и срочность каждого курса/лекции с понятным объяснением."""
    now = now.astimezone(zone)
    today = now.astimezone(zone).date()
    wanted_topics = {item.strip().lower() for item in (interests or []) if item.strip()}
    program_low = (program or "").lower()
    dsba_profile = any(
        k in program_low
        for k in ("dsba", "pad", "пад", "анализ данных", "ami", "пми", "se", "пи", "compds", "фкн")
    )

    ranked: list[RecommendedEvent] = []
    for item in events:
        event_day = _event_day(item, zone)
        effective_end = item.end_date or event_day
        reg_day = item.registration_deadline_date

        # Проверяем, не прошло ли событие полностью.
        is_past = False
        if effective_end is not None and effective_end < today:
            if reg_day is None or reg_day < today:
                is_past = True
        # Лекция, начавшаяся два часа назад, уже закончилась: длительность в постах не пишут.
        started = item.starts_at is not None and item.starts_at <= now
        if (
            started
            and item.end_date is None
            and item.category == "lecture"
            and now - item.starts_at > timedelta(hours=2)
        ):
            is_past = True
        if is_past and not include_past:
            continue

        score = 22
        reasons: list[str] = []

        # 1. Приоритет курсов и лекций (главная цель рекомендаций).
        category_bonus = {"course": 22, "lecture": 20, "workshop": 14, "event": 8}[item.category]
        score += category_bonus

        # 2. Срочность наступления.
        days_left = (event_day - today).days if event_day else None
        if is_past:
            urgency: UrgencyBucket = "past"
            score = max(5, score - 25)
            reasons.append("Уже прошло")
        elif days_left is None:
            urgency = "upcoming"
        elif days_left < 0 and item.end_date is not None and item.end_date >= today:
            urgency = "today"
            score += 24
            reasons.append(f"Идёт сейчас (до {item.end_date.strftime('%d.%m')})")
        elif days_left <= 0:
            urgency = "today"
            score += 30
            when = (
                f"сегодня в {item.starts_at.astimezone(zone).strftime('%H:%M')}"
                if item.starts_at
                else "сегодня"
            )
            reasons.append(f"{'Началось' if started else 'Проходит'} {when}")
        elif days_left == 1:
            urgency = "soon"
            score += 26
            when = (
                f"завтра в {item.starts_at.astimezone(zone).strftime('%H:%M')}"
                if item.starts_at
                else "завтра"
            )
            reasons.append(f"Уже {when}")
        elif days_left <= 3:
            urgency = "soon"
            score += 22
            reasons.append(f"Совсем скоро: через {days_left} дн.")
        elif days_left <= 7:
            urgency = "this_week"
            score += 16
            reasons.append(f"На ближайшей неделе (через {days_left} дн.)")
        elif days_left <= 30:
            urgency = "upcoming"
            score += 11
            reasons.append(f"В этом месяце (через {days_left} дн.)")
        else:
            urgency = "later"
            score += 7
            if item.category == "course" and (reg_day is None or reg_day >= today):
                when_label = item.date_text or event_day.strftime("%d.%m")
                reasons.append(f"Открыт набор на ближайший поток ({when_label})")

        # 3. Дедлайн регистрации (очень важно не пропустить!).
        if reg_day is not None and reg_day >= today:
            reg_days = (reg_day - today).days
            if reg_days == 0:
                score += 20
                reasons.append("Регистрация закрывается сегодня!")
                if urgency not in {"today", "past"}:
                    urgency = "soon"
            elif reg_days <= 4:
                score += 16
                reasons.append(
                    f"Успей зарегистрироваться: {item.registration_deadline_text} "
                    f"(осталось {reg_days} дн.)"
                )
                if urgency in {"upcoming", "later"}:
                    urgency = "soon"
            elif reg_days <= 14:
                score += 8
                reasons.append(f"Открыта регистрация ({item.registration_deadline_text})")

        item.registration_closed = bool(
            reg_day is not None and reg_day < today and event_day is not None and event_day > today
        )
        if item.registration_closed:
            score -= 30
            reasons.insert(0, f"Регистрация закрыта {reg_day.strftime('%d.%m')}")

        # 4. Совпадение с интересами студента.
        if wanted_topics:
            matched = [t for t in item.topics if t.lower() in wanted_topics]
            if matched:
                score += min(30, 15 * len(matched))
                reasons.append("По твоим интересам: " + ", ".join(matched))

        # 5. Релевантность образовательной программе ФКН / ПАД.
        if dsba_profile and any(
            t in item.topics for t in ("ИИ и ML", "Анализ данных", "Математика", "Алгоритмы")
        ):
            score += 6
            if not wanted_topics:
                reasons.append("Подходит по профилю ФКН / анализа данных")

        # 6. Происхождение из дайджеста и бесплатность.
        if item.is_free:
            score += 4
            reasons.append("Бесплатное участие")
        if item.is_from_digest:
            score += 3
            reasons.append(f"Из дайджеста «{item.source_title}»")
        else:
            reasons.append(f"Анонс канала «{item.source_title}»")

        item.score = min(100, max(1, score))
        item.urgency = urgency
        item.reasons = reasons[:4]
        ranked.append(item)

    def sort_key(ev: RecommendedEvent):
        ev_day = _event_day(ev, zone) or date(2099, 12, 31)
        past_flag = 1 if ev.urgency == "past" else 0
        # Сначала актуальные, с высоким score, при близком score — ближайшие по дате.
        return (past_flag, -ev.score, ev_day, ev.title)

    return sorted(ranked, key=sort_key)


def _record_to_post(record: DocumentRecord) -> PostInput:
    raw_line_links = record.attributes.get("line_links") or {}
    line_links = {int(k): v for k, v in raw_line_links.items() if str(k).isdigit()}
    return PostInput(
        external_id=record.external_id,
        source_id=record.source_id,
        channel_id=str(record.attributes.get("chat_id") or ""),
        channel_title=str(record.attributes.get("chat_title") or record.title.split(" · ")[0]),
        url=record.url,
        text=record.text,
        published_at=record.published_at or record.fetched_at,
        links=list(record.links or []),
        line_links=line_links,
    )


async def _load_posts_from_db(
    database: Database, settings: Settings, channels_filter: set[str] | None = None
) -> tuple[list[PostInput], list[ChannelStatus]]:
    days = max(settings.telegram_history_days, settings.telegram_public_history_days, 30)
    cutoff = (clock.now(UTC) - timedelta(days=days)).isoformat()
    async with database.session() as session:
        rows = (
            await session.execute(
                select(SourceDocument, DocumentVersion)
                .join(DocumentVersion, SourceDocument.current_version_id == DocumentVersion.id)
                .where(
                    # Личные чаты и чаты бота сюда не попадают: рекомендации видны всем.
                    SourceDocument.source_id == "telegram_channels",
                    SourceDocument.is_active.is_(True),
                    DocumentVersion.attributes["published_at"].as_string() >= cutoff,
                )
                .order_by(DocumentVersion.attributes["published_at"].as_string().desc())
                .limit(500)
            )
        ).all()

    posts: list[PostInput] = []
    by_channel: dict[str, dict] = {}
    for doc, version in rows:
        attrs = version.attributes or {}
        chat_id = str(attrs.get("chat_username") or attrs.get("chat_id") or doc.source_id)
        if channels_filter and chat_id.lower() not in channels_filter:
            continue
        title = str(attrs.get("chat_title") or doc.title.split(" · ")[0])
        pub_raw = attrs.get("published_at")
        published_at = (
            datetime.fromisoformat(pub_raw).astimezone(UTC) if pub_raw else version.fetched_at
        )
        synced_at = doc.last_seen_at
        raw_line_links = attrs.get("line_links") or {}
        line_links = {int(k): v for k, v in raw_line_links.items() if str(k).isdigit()}
        post = PostInput(
            external_id=doc.external_id,
            source_id=doc.source_id,
            channel_id=chat_id,
            channel_title=title,
            url=doc.url,
            text=version.content_text,
            published_at=published_at,
            links=list(attrs.get("links") or []),
            line_links=line_links,
        )
        posts.append(post)
        entry = by_channel.setdefault(
            chat_id,
            {"title": title, "posts": 0, "last_post_at": published_at, "synced_at": synced_at},
        )
        entry["posts"] += 1
        entry["synced_at"] = max(entry["synced_at"], synced_at)
        if published_at > entry["last_post_at"]:
            entry["last_post_at"] = published_at

    statuses = [
        ChannelStatus(
            channel=ch,
            title=meta["title"],
            posts_count=meta["posts"],
            events_count=0,
            status="ok",
            last_post_at=meta["last_post_at"],
            synced_at=meta["synced_at"],
        )
        for ch, meta in sorted(by_channel.items())
    ]
    return posts, statuses


async def fetch_live_public_posts(
    channels: list[str],
    settings: Settings,
    *,
    force_refresh: bool = False,
    now: datetime | None = None,
    client: httpx.AsyncClient | None = None,
) -> tuple[list[PostInput], list[ChannelStatus]]:
    """Читает открытые Telegram-каналы напрямую с t.me/s/<канал> с кешем по TTL."""
    normalized = list(dict.fromkeys("@" + channel_name(ref).lower() for ref in channels))
    if not normalized:
        return [], []

    # Явное обновление тоже не чаще раза в минуту: иначе посетитель заставит сервер
    # непрерывно опрашивать t.me и канал заблокирует его адрес.
    ttl = settings.telegram_recommendations_cache_seconds
    max_age = min(ttl, MIN_REFRESH_SECONDS) if force_refresh else ttl
    cached: dict[str, _LiveCacheEntry] = {}
    if client is None:
        now_mono = time.monotonic()
        for ref in normalized:
            entry = _LIVE_CACHE.get(ref)
            if entry is not None and now_mono - entry.fetched_at < max_age:
                cached[ref] = entry
    missing = [ref for ref in normalized if ref not in cached]

    async def _fetch_one(http: httpx.AsyncClient, ref: str) -> _LiveCacheEntry | str:
        try:
            records = await fetch_channel(http, ref, settings, now=now)
        except PublicChannelError as exc:
            return exc.code
        posts = [_record_to_post(r) for r in records]
        synced_utc = clock.now(UTC)
        return _LiveCacheEntry(
            fetched_at=time.monotonic(),
            synced_utc=synced_utc,
            posts=posts,
            status=ChannelStatus(
                channel=ref,
                title=posts[-1].channel_title if posts else ref,
                posts_count=len(posts),
                events_count=0,
                status="ok",
                last_post_at=max((p.published_at for p in posts), default=None),
                synced_at=synced_utc,
            ),
        )

    async def _run(http: httpx.AsyncClient) -> list[_LiveCacheEntry | str]:
        return list(await asyncio.gather(*(_fetch_one(http, ref) for ref in missing)))

    fetched: list[_LiveCacheEntry | str] = []
    if missing and client is not None:
        fetched = await _run(client)
    elif missing:
        async with httpx.AsyncClient(
            timeout=settings.telegram_request_timeout,
            follow_redirects=True,
            headers={"User-Agent": "HSEStudyAgent/0.1 (public channel reader)"},
        ) as http:
            fetched = await _run(http)

    results: dict[str, tuple[list[PostInput], ChannelStatus]] = {
        ref: (entry.posts, entry.status.model_copy()) for ref, entry in cached.items()
    }
    changed = False
    for ref, outcome in zip(missing, fetched, strict=True):
        if isinstance(outcome, _LiveCacheEntry):
            results[ref] = (outcome.posts, outcome.status.model_copy())
            if client is None and ttl > 0:
                _remember_channel(ref, outcome)
                changed = True
            continue
        # Канал не ответил: показываем его последний снимок и честно помечаем ошибку.
        previous = _LIVE_CACHE.get(ref) if client is None else None
        results[ref] = (
            previous.posts if previous else [],
            ChannelStatus(
                channel=ref,
                title=previous.status.title if previous else ref,
                posts_count=len(previous.posts) if previous else 0,
                events_count=0,
                status="error",
                error=outcome,
                last_post_at=previous.status.last_post_at if previous else None,
                synced_at=previous.synced_utc if previous else None,
            ),
        )
    if changed:
        await asyncio.to_thread(_save_telegram_cache_to_disk, settings)

    all_posts = [post for ref in normalized for post in results[ref][0]]
    return all_posts, [results[ref][1] for ref in normalized]


def build_recommendations_from_posts(
    posts: list[PostInput],
    statuses: list[ChannelStatus],
    *,
    settings: Settings,
    source_mode: Literal["database", "live_channels", "empty"],
    interests: list[str] | None = None,
    program: str | None = None,
    category: EventCategory | None = None,
    days_ahead: int | None = None,
    include_past: bool = False,
    now: datetime | None = None,
) -> RecommendationsResponse:
    zone = ZoneInfo(settings.timezone)
    current = (now or clock.now(UTC)).astimezone(zone)

    raw_events: list[RecommendedEvent] = []
    per_channel_counts: dict[str, int] = {}
    for post in posts:
        channel_total = per_channel_counts.get(post.channel_id.lower(), 0)
        if channel_total >= MAX_EVENTS_PER_CHANNEL:
            continue
        extracted = extract_events_from_post(post, zone)[: MAX_EVENTS_PER_CHANNEL - channel_total]
        if extracted:
            raw_events.extend(extracted)
            per_channel_counts[post.channel_id.lower()] = per_channel_counts.get(
                post.channel_id.lower(), 0
            ) + len(extracted)

    deduped = deduplicate_events(raw_events, zone)
    ranked = score_and_rank_events(
        deduped,
        now=current,
        zone=zone,
        interests=interests,
        program=program,
        include_past=include_past,
    )

    filtered = ranked
    if category is not None:
        filtered = [item for item in filtered if item.category == category]
    if days_ahead is not None:
        today = current.date()
        limit_day = today + timedelta(days=days_ahead)
        filtered = [
            item
            for item in filtered
            if (
                ((d := _event_day(item, zone)) is not None and d <= limit_day)
                or (
                    item.registration_deadline_date is not None
                    and item.registration_deadline_date <= limit_day
                )
            )
        ]

    enriched_statuses = [
        s.model_copy(update={"events_count": per_channel_counts.get(s.channel.lower(), 0)})
        for s in statuses
    ]
    ok_channels = [s for s in enriched_statuses if s.status == "ok"]
    if not ok_channels and not filtered:
        notice = (
            "Не удалось получить посты из Telegram-каналов. "
            "Проверь список каналов или подключение к сети."
        )
    elif source_mode == "database":
        notice = (
            f"Найдено {len(ranked)} актуальных курсов и лекций из {len(ok_channels)} каналов. "
            "Даты и цитаты взяты напрямую из постов и дайджестов."
        )
    else:
        notice = (
            f"Живые данные из {len(ok_channels)} публичных каналов ВШЭ "
            f"(«ФКН НИУ ВШЭ», «ФКН внеучебка» и др.): найдено {len(ranked)} актуальных событий. "
            "Оценка релевантности — рекомендация."
        )

    return RecommendationsResponse(
        generated_at=current,
        timezone=settings.timezone,
        source_mode=source_mode if (posts or ok_channels) else "empty",
        channels=enriched_statuses,
        available_topics=list(ALL_TOPICS),
        total_extracted=len(ranked),
        items=filtered,
        notice=notice,
    )


async def get_recommendations(
    database: Database | None,
    settings: Settings,
    *,
    channels: list[str] | None = None,
    interests: list[str] | None = None,
    program: str | None = None,
    category: EventCategory | None = None,
    days_ahead: int | None = None,
    include_past: bool = False,
    force_refresh: bool = False,
    now: datetime | None = None,
) -> RecommendationsResponse:
    """Единая точка получения рекомендаций: из PostgreSQL или напрямую из публичных каналов."""
    target_channels = channels if channels is not None else list(settings.telegram_public_channels)
    custom_channels = channels is not None
    posts: list[PostInput] = []
    statuses: list[ChannelStatus] = []
    source_mode: Literal["database", "live_channels", "empty"] = "empty"

    if database is not None and not custom_channels:
        if force_refresh and target_channels:
            try:
                await sync_public_channels(database, settings)
            except Exception:
                logger.warning("Не удалось обновить публичные каналы Telegram", exc_info=True)
        try:
            posts, statuses = await _load_posts_from_db(database, settings)
            if posts:
                source_mode = "database"
        except SQLAlchemyError:
            posts, statuses = [], []

    if not posts and target_channels and settings.telegram_recommendations_live_fallback:
        posts, statuses = await fetch_live_public_posts(
            target_channels,
            settings,
            force_refresh=force_refresh,
            now=now,
        )
        source_mode = "live_channels"

    # Разбор текста занимает процессор, поэтому не блокируем им остальные запросы.
    return await asyncio.to_thread(
        build_recommendations_from_posts,
        posts,
        statuses,
        settings=settings,
        source_mode=source_mode,
        interests=interests,
        program=program,
        category=category,
        days_ahead=days_ahead,
        include_past=include_past,
        now=now,
    )


async def telegram_curriculum_tasks(
    database: Database | None,
    settings: Settings,
    *,
    program: str | None = None,
    now: datetime | None = None,
    stored: Source | None = None,
) -> tuple[list[Task], Source | None]:
    """Возвращает ближайшие лекции/семинары и дедлайны регистрации из Telegram для плана дня.

    stored — карточка источника из базы: она знает о неудачных обновлениях, а посты — нет.
    """
    if not settings.telegram_public_channels:
        return [], None
    try:
        result = await get_recommendations(
            database,
            settings,
            program=program,
            include_past=False,
            now=now,
        )
    except Exception:
        return [], None

    ok_channels = [ch for ch in result.channels if ch.status == "ok"]
    synced = [ch.synced_at for ch in result.channels if ch.synced_at is not None]
    source_view: Source | None = None
    if ok_channels:
        channel_names = ", ".join(ch.title for ch in ok_channels[:3])
        if len(ok_channels) > 3:
            channel_names += f" и ещё {len(ok_channels) - 3}"
        source_view = Source(
            id="telegram_channels",
            name="Telegram-каналы",
            description=f"{channel_names} ({result.total_extracted} актуальных событий)",
            status="connected" if len(ok_channels) == len(result.channels) else "partial",
            last_synced_at=min(ch.synced_at or result.generated_at for ch in ok_channels),
            error_message=(
                None
                if len(ok_channels) == len(result.channels)
                else "Не ответили: "
                + ", ".join(ch.title for ch in result.channels if ch.status != "ok")
            ),
        )
    elif result.channels:
        source_view = Source(
            id="telegram_channels",
            name="Telegram-каналы",
            description=source_description("telegram_channels"),
            status="stale" if synced else "error",
            last_synced_at=min(synced) if synced else None,
            error_message="Не удалось обновить публичные каналы Telegram.",
        )
    if (
        source_view is not None
        and stored is not None
        and result.source_mode == "database"
        and stored.status in {"stale", "error", "partial"}
    ):
        source_view.status = stored.status
        source_view.last_synced_at = stored.last_synced_at
        source_view.error_message = (
            stored.error_message or "Каналы давно не обновлялись. Показаны сохранённые посты."
        )

    zone = ZoneInfo(settings.timezone)
    today = result.generated_at.astimezone(zone).date()
    horizon = today + timedelta(days=4)
    tasks: list[Task] = []
    for item in result.items:
        # В учебный план дня добавляем только учебные форматы (лекции, курсы, хакатоны).
        if item.category not in {"lecture", "course", "workshop"}:
            continue
        link = item.details_url or item.source_url
        ev_day = _event_day(item, zone)
        reg_day = item.registration_deadline_date
        # 1. Лекция/семинар в ближайшие 4 дня.
        if (
            item.category == "lecture"
            and ev_day is not None
            and today <= ev_day <= horizon
            and not item.registration_closed
        ):
            tasks.append(
                Task(
                    id=f"tg:{item.id}",
                    title=f"{item.category_label}: {item.title}",
                    course=item.organizer or item.source_title,
                    priority="medium",
                    due_at=item.starts_at,
                    due_date=None if item.starts_at else item.start_date,
                    estimated_minutes=60,
                    materials=[link] if link else [],
                    evidence=[
                        Evidence(
                            source_id="telegram_channels",
                            title=f"{item.source_title} (дайджест)"
                            if item.is_from_digest
                            else item.source_title,
                            quote=item.evidence_quote,
                            url=item.source_url,
                            published_at=item.published_at,
                            fetched_at=result.generated_at,
                        )
                    ],
                )
            )
        # 2. Дедлайн регистрации на курс/школу/хакатон в ближайшие 4 дня.
        elif reg_day is not None and today <= reg_day <= horizon:
            tasks.append(
                Task(
                    id=f"tg-reg:{item.id}",
                    title=f"Регистрация: {item.title}",
                    course=item.organizer or item.source_title,
                    priority="medium",
                    due_date=reg_day,
                    estimated_minutes=20,
                    materials=[link] if link else [],
                    evidence=[
                        Evidence(
                            source_id="telegram_channels",
                            title=f"{item.source_title} ({item.registration_deadline_text})",
                            quote=item.evidence_quote,
                            url=item.source_url,
                            published_at=item.published_at,
                            fetched_at=result.generated_at,
                        )
                    ],
                )
            )
        if len(tasks) >= 4:
            break
    return tasks, source_view
