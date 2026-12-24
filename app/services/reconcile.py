"""Сопоставление одного и того же задания в разных источниках.

Сравниваем три признака: предмет, вид работы и её номер. Если хотя бы один известный признак
расходится, задания считаются разными: лишняя карточка безопаснее потерянного срока.
"""

from __future__ import annotations

import re
from zoneinfo import ZoneInfo

from app.api.schemas import Task

# Как студенты и преподаватели называют предметы ФКН.
COURSE_ALIASES: dict[str, tuple[str, ...]] = {
    "cpp": ("c++", "с++", "cpp", "плюсы", "плюсам", "плюсов", "оип"),
    "dm": ("дм", "dm", "дискретка", "дискретке", "дискретной", "дискретная математика", "discrete"),
    "calc": ("матан", "матану", "матанализ", "calculus", "мат. анализ", "математический анализ"),
    "laag": ("линал", "линалу", "laag", "линейная алгебра", "линейной алгебре", "linear algebra"),
    "algebra": ("алгебра", "алгебре", "алгебры", "algebra"),
    "algo": ("аисд", "алгосы", "алгосам", "алгоритмы", "algorithms", "ads"),
    "python": ("питон", "python", "пайтон"),
    "prob": ("тервер", "тв", "теория вероятностей", "теории вероятностей", "probability"),
    "stats": ("матстат", "статистика", "статистике", "математическая статистика", "statistics"),
    "ml": ("мо", "ml", "машинное обучение", "machine learning"),
    "micro": ("микра", "микре", "микроэконом", "microeconomics"),
    "macro": ("макра", "макре", "макроэконом", "macroeconomics"),
    "econometrics": ("эконометр", "econometrics"),
    "econ": ("экономика", "экономике", "экономику", "economics"),
    "hist": ("история", "history"),
    "english": ("англ", "английский", "english"),
}

_KINDS = {
    "test": re.compile(r"\bкр(?![а-я])|к/р|контрольн|\bcw(?![a-z])|midterm|\bcontrol work", re.I),
    "contest": re.compile(r"контест|contest", re.I),
    "homework": re.compile(r"\bи?дз(?![а-я])|домаш|\bhw(?![a-z])|homework|\bha(?![a-z])", re.I),
    "lab": re.compile(r"\bлаб|\blab", re.I),
    "colloquium": re.compile(r"коллокв|colloq", re.I),
    "exam": re.compile(r"\bэкзамен|\bexam", re.I),
    "quiz": re.compile(r"\bквиз|\bquiz|\bтест(?![а-я]{3})", re.I),
}
_MONTHS = (
    r"янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек|"
    r"jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
)
# Числа из дат и времени не являются номером задания.
_RE_DATE_PARTS = re.compile(
    rf"\d{{1,2}}[./]\d{{1,2}}(?:[./]\d{{2,4}})?|\d{{1,2}}:\d{{2}}|\d{{1,2}}\s*(?:{_MONTHS})\w*|"
    rf"(?:{_MONTHS})\w*\s+\d{{1,2}}|\b(?:19|20)\d\d\b",
    re.I,
)
# Чему верим в первую очередь, когда задание есть в нескольких местах.
_SOURCE_ORDER = {"wiki": 0, "smartlms": 1, "google_classroom": 2, "telegram": 3}


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").lower().replace("ё", "е")).strip()


def course_bucket(text: str) -> str | None:
    low = normalize_text(text)
    for bucket, aliases in COURSE_ALIASES.items():
        for alias in aliases:
            # Имя начинается с начала слова: «микроэкономика» — не «экономика».
            end = r"(?![a-zа-я0-9])" if len(alias) <= 3 else ""
            if re.search(rf"(?<![a-zа-я0-9]){re.escape(alias)}{end}", low):
                return bucket
    return None


def work_kinds(text: str) -> set[str]:
    low = normalize_text(text)
    return {kind for kind, pattern in _KINDS.items() if pattern.search(low)}


def work_numbers(text: str) -> set[str]:
    rest = _RE_DATE_PARTS.sub(" ", text or "")
    # Трёхзначные числа — это номера групп.
    return {str(int(n)) for n in re.findall(r"(?<![\d.])\d{1,2}(?![\d])", rest)}


def same_course(a: str, b: str) -> bool:
    left, right = course_bucket(a), course_bucket(b)
    if left and right:
        # «Математический анализ 1» и «Математический анализ 2» — разные курсы.
        parts = work_numbers(a), work_numbers(b)
        return left == right and not (all(parts) and parts[0].isdisjoint(parts[1]))
    one, two = normalize_text(a), normalize_text(b)
    if not one or not two or one == two:
        return bool(one and two)
    return len(one) > 5 and bool(re.search(rf"(?<![a-zа-я0-9]){re.escape(one)}", two))


def _signature(task: Task) -> tuple[str, str] | None:
    kinds, numbers = work_kinds(task.title), work_numbers(task.title)
    return (min(kinds), min(numbers)) if len(kinds) == 1 and len(numbers) == 1 else None


def _source_rank(task: Task) -> int:
    source = task.evidence[0].source_id.split(":")[0] if task.evidence else ""
    return _SOURCE_ORDER.get(source, 0)


def due_day(task: Task, zone: ZoneInfo):
    return task.due_at.astimezone(zone).date() if task.due_at else task.due_date


def merge_same_tasks(tasks: list[Task], zone: ZoneInfo) -> list[Task]:
    """Склеивает карточки одного задания из разных источников и отмечает расхождение сроков."""
    result: list[Task] = []
    for task in sorted(tasks, key=_source_rank):
        signature = _signature(task)
        twin = next(
            (
                index
                for index, other in enumerate(result)
                if signature
                and _signature(other) == signature
                and other.evidence
                and task.evidence
                and other.evidence[0].source_id != task.evidence[0].source_id
                and same_course(other.course, task.course)
            ),
            None,
        )
        if twin is None:
            result.append(task)
            continue
        result[twin] = merge_task(result[twin], task, zone)
    return result


def merge_task(main: Task, extra: Task, zone: ZoneInfo) -> Task:
    main_day, extra_day = due_day(main, zone), due_day(extra, zone)
    changes: dict = {
        "evidence": [*main.evidence, *extra.evidence],
        "materials": list(dict.fromkeys([*main.materials, *extra.materials])),
        "status": "done" if "done" in {main.status, extra.status} else "todo",
        "estimated_minutes": main.estimated_minutes or extra.estimated_minutes,
        "watcher_item_id": main.watcher_item_id or extra.watcher_item_id,
        "watcher_action": main.watcher_action or extra.watcher_action,
    }
    if main_day is None and extra_day is not None:
        changes |= {"due_at": extra.due_at, "due_date": extra.due_date}
    elif extra_day is not None and main_day != extra_day:
        # Источники спорят: берём раннюю дату, чтобы не опоздать, и просим проверить.
        changes["due_requires_confirmation"] = True
        if extra_day < main_day:
            changes |= {"due_at": extra.due_at, "due_date": extra.due_date}
    elif main.due_at is None and extra.due_at is not None:
        changes |= {"due_at": extra.due_at, "due_date": None}
    return main.model_copy(update=changes)
