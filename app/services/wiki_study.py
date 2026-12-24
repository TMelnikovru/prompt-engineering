"""Синхронизация и выдача курсов, материалов и дедлайнов с Вики ФКН по профилю студента.

Работает в двух режимах:
- С PostgreSQL: сохраняет версии документов, отслеживает переносы сроков и хранит состояние.
- Без PostgreSQL (локальный запуск без БД): держит синхронизированный профиль в памяти
  процесса, поэтому вход на сайт, задания, материалы и план дня работают сразу.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError

from app import clock
from app.api.schemas import CourseGrading, Evidence, GradeFormula, Material, Source, Task
from app.config import Settings
from app.connectors.base import DocumentRecord
from app.connectors.wiki_study import (
    WikiCatalog,
    WikiSelection,
    WikiStudyBatch,
    WikiStudyConnector,
    WikiStudyError,
)
from app.db.models import DocumentVersion, IngestionRun, IngestionSource, SourceDocument
from app.db.session import Database
from app.services.dsba import dsba_materials, dsba_tasks, task_sort_key
from app.services.ingestion import SyncBusy, ingestion_lock, store_page
from app.services.source_catalog import source_description, source_error_message

logger = logging.getLogger(__name__)
CATALOG_TTL_SECONDS = 900
PROFILE_CACHE_TTL_SECONDS = 600
# Профиль с ошибками перечитываем скорее: вики могла уже ответить.
PROFILE_RETRY_TTL_SECONDS = 60
MAX_MEMORY_PROFILES = 128
# Профиль, который никто не открывал две недели, в фоне не обновляем.
UNUSED_AFTER = timedelta(days=14)
STALE_AFTER = timedelta(hours=1)
RE_STUDY_MATERIAL = re.compile(
    r"дз|домашн|листок|лекци|семинар|задани|лаб|hw|homework|lecture|seminar|week|недел", re.I
)


@dataclass
class _CatalogCache:
    fetched_at: float
    catalog: WikiCatalog


@dataclass
class _MemoryProfile:
    source_id: str
    selection: WikiSelection
    program_name: str
    synced_at: datetime
    status: str
    tasks: list[Task]
    materials: list[Material]
    document_count: int
    errors: list[dict[str, str]]
    scope: dict
    used_at: datetime
    grading: list[CourseGrading] = field(default_factory=list)
    # Последняя попытка не удалась целиком: показываем сохранённое и говорим об этом.
    last_error: str | None = None


_CATALOG_CACHE: dict[str, _CatalogCache] = {}
_MEMORY_PROFILES: dict[str, _MemoryProfile] = {}
_PAGE_CACHE: dict[str, tuple[float, str, str]] = {}


def clear_wiki_study_cache() -> None:
    _CATALOG_CACHE.clear()
    _MEMORY_PROFILES.clear()
    _PAGE_CACHE.clear()


def _profiles_file(settings: Settings) -> Path:
    return settings.local_data_dir / "wiki_profiles.json"


def _save_profiles_to_disk(settings: Settings) -> None:
    if not settings.local_persistence:
        return
    try:
        target = _profiles_file(settings)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            sid: {
                "source_id": p.source_id,
                "selection": p.selection.model_dump(),
                "program_name": p.program_name,
                "synced_at": p.synced_at.isoformat(),
                "status": p.status,
                "tasks": [t.model_dump(mode="json") for t in p.tasks],
                "materials": [m.model_dump(mode="json") for m in p.materials],
                "document_count": p.document_count,
                "errors": p.errors,
                "scope": p.scope,
                "used_at": p.used_at.isoformat(),
                "grading": [g.model_dump(mode="json") for g in p.grading],
                "last_error": p.last_error,
            }
            for sid, p in _MEMORY_PROFILES.items()
        }
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
    except OSError as exc:
        logger.warning("Профили Вики ФКН не сохранены на диск: %s", exc.strerror)


def load_persisted_profiles(settings: Settings) -> int:
    """Загружает сохранённые профили Вики ФКН с диска после перезапуска приложения."""
    if not settings.local_persistence:
        return 0
    target = _profiles_file(settings)
    if not target.is_file():
        return 0
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return 0
        loaded = 0
        for sid, entry in raw.items():
            if not isinstance(entry, dict) or sid in _MEMORY_PROFILES:
                continue
            profile = _MemoryProfile(
                source_id=str(entry["source_id"]),
                selection=WikiSelection.model_validate(entry["selection"]),
                program_name=str(entry.get("program_name") or ""),
                synced_at=datetime.fromisoformat(entry["synced_at"]),
                status=str(entry.get("status") or "success"),
                tasks=[Task.model_validate(t) for t in entry.get("tasks", [])],
                materials=[Material.model_validate(m) for m in entry.get("materials", [])],
                document_count=int(entry.get("document_count") or 0),
                errors=list(entry.get("errors") or []),
                scope=dict(entry.get("scope") or {}),
                used_at=datetime.fromisoformat(entry.get("used_at") or entry["synced_at"]),
                grading=[CourseGrading.model_validate(g) for g in entry.get("grading") or []],
                last_error=entry.get("last_error"),
            )
            _MEMORY_PROFILES[sid] = profile
            loaded += 1
        return loaded
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("Файл с профилями Вики ФКН повреждён, профили загрузятся заново")
        return 0


async def refresh_persisted_wiki_profiles(database: Database | None, settings: Settings) -> int:
    """Фоново обновляет все сохранённые профили Вики ФКН."""
    if not _MEMORY_PROFILES:
        load_persisted_profiles(settings)
    fresh = clock.now(UTC) - UNUSED_AFTER
    selections = [p.selection for p in list(_MEMORY_PROFILES.values()) if p.used_at >= fresh]
    updated = 0
    for sel in selections:
        try:
            await sync_wiki_profile(database, settings, sel, force=True)
            updated += 1
        except Exception as exc:
            logger.warning("Профиль Вики ФКН не обновлён: %s", exc)
    return updated


async def get_wiki_catalog(settings: Settings, *, force: bool = False) -> WikiCatalog:
    key = settings.wiki_api_url
    cached = _CATALOG_CACHE.get(key)
    if not force and cached and (time.monotonic() - cached.fetched_at) < CATALOG_TTL_SECONDS:
        return cached.catalog
    try:
        async with WikiStudyConnector(settings) as connector:
            catalog = await connector.catalog()
    except WikiStudyError:
        # Список программ меняется раз в год: прошлая версия лучше пустой страницы входа.
        if cached:
            return cached.catalog
        raise
    _CATALOG_CACHE[key] = _CatalogCache(fetched_at=time.monotonic(), catalog=catalog)
    return catalog


def _records_to_tasks_and_materials(
    records: list[DocumentRecord], source_id: str
) -> tuple[list[Task], list[Material], list[CourseGrading]]:
    tasks: list[Task] = []
    materials: list[Material] = []
    grading: dict[str, CourseGrading] = {}
    for rec in records:
        kind = rec.attributes.get("kind")
        if kind == "deadline":
            facts = rec.attributes.get("facts") or {}
            tasks.append(
                Task(
                    id=f"{source_id}:{rec.external_id}",
                    title=facts.get("title") or rec.title,
                    course=facts.get("course") or rec.attributes.get("course") or "Вики ФКН",
                    kind=facts.get("event") or "assignment",
                    due_requires_confirmation=bool(facts.get("conflict")),
                    priority="medium",
                    due_at=facts.get("due_at"),
                    due_date=facts.get("due_date"),
                    materials=[item["url"] for item in rec.links if item.get("url")],
                    evidence=[
                        Evidence(
                            source_id="wiki",
                            title=rec.title,
                            quote=rec.text,
                            url=rec.url,
                            fetched_at=rec.fetched_at,
                            external_id=rec.external_id,
                        )
                    ],
                )
            )
        elif kind == "material":
            course = rec.attributes.get("course") or "Предмет не указан"
            materials.append(
                Material(
                    id=f"{source_id}:{rec.external_id}",
                    title=rec.title.removeprefix(course + " · "),
                    course=course,
                    source_id="wiki",
                    url=rec.url,
                    fetched_at=rec.fetched_at,
                )
            )
        elif kind == "grading":
            add_grading(grading, rec.attributes, rec.text, rec.url, rec.fetched_at)
    tasks.sort(key=task_sort_key)
    # Внутри курса сохраняем порядок страницы: лекции там уже идут по датам.
    materials.sort(key=lambda m: m.course)
    return tasks, materials, sorted(grading.values(), key=lambda g: g.course)


def add_grading(
    result: dict[str, CourseGrading], attributes: dict, quote: str, url: str, fetched_at: datetime
) -> None:
    course = attributes.get("course") or "Предмет не указан"
    facts = attributes.get("facts") or {}
    if not facts.get("formula"):
        return
    entry = result.setdefault(
        course, CourseGrading(course=course, url=url, fetched_at=fetched_at, formulas=[])
    )
    entry.formulas.append(
        GradeFormula(formula=facts["formula"], quote=quote, heading=facts.get("heading") or "")
    )


def _due_text(task: Task) -> str:
    if task.due_at:
        return task.due_at.strftime("%d.%m.%Y %H:%M")
    return task.due_date.strftime("%d.%m.%Y") if task.due_date else "не указан"


def _mark_deadline_changes(tasks: list[Task], previous: list[Task]) -> None:
    """Сравнивает сроки с прошлой загрузкой: перенос должен быть виден студенту."""
    before = {task.id: task for task in previous}
    for task in tasks:
        old = before.get(task.id)
        if old is None:
            continue
        if (old.due_at, old.due_date) == (task.due_at, task.due_date):
            task.deadline_changed = old.deadline_changed
            task.previous_due_at = old.previous_due_at
            task.previous_due_date = old.previous_due_date
            task.evidence.extend(old.evidence[1:])
            continue
        task.deadline_changed = f"Срок на Вики ФКН изменился: {_due_text(old)} → {_due_text(task)}"
        task.previous_due_at = old.due_at
        task.previous_due_date = old.due_date
        if old.evidence:
            task.evidence.append(
                old.evidence[0].model_copy(update={"title": "Предыдущая версия срока"})
            )


def _store_memory_profile(
    selection: WikiSelection,
    program_name: str,
    batch: WikiStudyBatch,
    status: str,
    scope: dict,
    synced_at: datetime,
) -> _MemoryProfile | None:
    previous = _MEMORY_PROFILES.get(selection.source_id)
    if status == "failed":
        # Ни одна страница не открылась: прошлые данные не трогаем и свежими не называем.
        if previous is not None:
            previous.last_error = batch.errors[0]["code"]
        return previous
    tasks, materials, grading = _records_to_tasks_and_materials(batch.records, selection.source_id)
    if previous is not None:
        failed = set(batch.failed_subjects.values())
        tasks += [t for t in previous.tasks if t.course in failed]
        materials += [m for m in previous.materials if m.course in failed]
        grading += [g for g in previous.grading if g.course in failed]
        _mark_deadline_changes([t for t in tasks if t.course not in failed], previous.tasks)
        tasks.sort(key=task_sort_key)
        materials.sort(key=lambda m: m.course)
    profile = _MemoryProfile(
        source_id=selection.source_id,
        selection=selection,
        program_name=program_name,
        synced_at=synced_at,
        status=status,
        tasks=tasks,
        materials=materials,
        document_count=len(batch.records),
        errors=batch.errors[:50],
        scope=scope,
        used_at=previous.used_at if previous else synced_at,
        grading=grading,
    )
    if len(_MEMORY_PROFILES) >= MAX_MEMORY_PROFILES and previous is None:
        # Вытесняем профиль, который дольше всех не открывали.
        oldest = min(_MEMORY_PROFILES, key=lambda k: _MEMORY_PROFILES[k].used_at)
        del _MEMORY_PROFILES[oldest]
    _MEMORY_PROFILES[selection.source_id] = profile
    return profile


def cached_wiki_profile(selection: WikiSelection) -> dict | None:
    """Недавно прочитанный профиль: на такой запрос вики не нужна. Свежесть держит фон."""
    now = clock.now(UTC)
    mem = _MEMORY_PROFILES.get(selection.source_id)
    if mem is None:
        return None
    mem.used_at = now
    healthy = mem.status == "success" and not mem.last_error
    ttl = PROFILE_CACHE_TTL_SECONDS if healthy else PROFILE_RETRY_TTL_SECONDS
    if mem.synced_at <= now - timedelta(seconds=ttl):
        return None
    return {
        "source_id": selection.source_id,
        "run_id": str(uuid4()),
        "status": mem.status,
        "created": 0,
        "updated": 0,
        "unchanged": mem.document_count,
        "errors": mem.errors,
        "has_more": False,
        "scope": mem.scope,
        "cached": True,
    }


async def sync_wiki_profile(
    database: Database | None,
    settings: Settings,
    selection: WikiSelection,
    *,
    force: bool = False,
) -> dict:
    """Синхронизирует курсы выбранной программы/курса/группы с Вики ФКН."""
    source_id = selection.source_id
    if not force and (ready := cached_wiki_profile(selection)):
        return ready

    catalog = await get_wiki_catalog(settings)
    program_obj = next((p for p in catalog.programs if p.id == selection.program), None)
    program_name = program_obj.name if program_obj else selection.program.upper()

    async with WikiStudyConnector(settings, _PAGE_CACHE) as connector:
        connector.validate(selection, catalog)
        batch = await connector.collect(selection, catalog)

    status = (
        "partial" if batch.errors and batch.records else "failed" if batch.errors else "success"
    )
    scope = {
        "selection": selection.model_dump(),
        "academic_year": catalog.academic_year,
        "program_name": program_name,
        "transport": "direct",
        "has_more": batch.has_more,
    }
    finished_at = clock.now(UTC)
    _store_memory_profile(selection, program_name, batch, status, scope, finished_at)
    _save_profiles_to_disk(settings)

    # Если PostgreSQL не настроен, работаем полностью из памяти без ошибки 503.
    if database is None:
        return {
            "source_id": source_id,
            "run_id": str(uuid4()),
            "status": status,
            "created": len(batch.records),
            "updated": 0,
            "unchanged": 0,
            "errors": batch.errors[:50],
            "has_more": batch.has_more,
            "scope": scope,
            "cached": False,
        }

    # При наличии PostgreSQL сохраняем записи в БД (с историей версий и переносов сроков).
    try:
        # Замок свой у каждой группы: студенты из разных групп друг друга не ждут.
        async with ingestion_lock(database, "hse:" + source_id):
            async with database.session() as session, session.begin():
                source = await session.get(IngestionSource, source_id)
                label = f"Вики ФКН · {program_name} · {selection.year} курс" + (
                    f" · {selection.group}" if selection.group else ""
                )
                if source is None:
                    source = IngestionSource(
                        id=source_id,
                        kind="wiki_study",
                        name=label,
                        base_url=settings.wiki_api_url,
                        config=scope,
                    )
                    session.add(source)
                else:
                    source.name = label
                    source.config = scope
                    source.base_url = settings.wiki_api_url
                run = IngestionRun(source_id=source_id, status="running", scope=scope)
                session.add(run)
                await session.flush()
                run_id = run.id

            counts = {"created": 0, "updated": 0, "unchanged": 0}
            for record in batch.records:
                counts[await store_page(database, record)] += 1

            async with database.session() as session, session.begin():
                if status != "failed":
                    # Пропавшие записи убираем только у курсов, чьи страницы открылись.
                    outdated = (
                        select(SourceDocument.id)
                        .join(
                            DocumentVersion,
                            SourceDocument.current_version_id == DocumentVersion.id,
                        )
                        .where(
                            SourceDocument.source_id == source_id,
                            SourceDocument.is_active.is_(True),
                            SourceDocument.external_id.not_in(
                                [r.external_id for r in batch.records]
                            ),
                            func.coalesce(
                                DocumentVersion.attributes["subject_id"].astext, ""
                            ).not_in(list(batch.failed_subjects)),
                        )
                    )
                    await session.execute(
                        update(SourceDocument)
                        .where(SourceDocument.id.in_(outdated.scalar_subquery()))
                        .values(is_active=False)
                    )
                run = await session.get(IngestionRun, run_id)
                run.status = status
                run.finished_at = finished_at
                run.created_count = counts["created"]
                run.updated_count = counts["updated"]
                run.unchanged_count = counts["unchanged"]
                run.errors = batch.errors[:50]
                run.scope = scope
                source = await session.get(IngestionSource, source_id)
                source.last_error = batch.errors[0]["code"] if batch.errors else None
                if status != "failed":
                    source.last_synced_at = finished_at
                return {
                    "source_id": source_id,
                    "run_id": str(run_id),
                    "status": status,
                    **counts,
                    "errors": batch.errors[:50],
                    "has_more": batch.has_more,
                    "scope": scope,
                    "cached": False,
                }
    except (SQLAlchemyError, SyncBusy):
        # БД недоступна или эту же группу уже записывает другой запрос: профиль готов в памяти.
        return {
            "source_id": source_id,
            "run_id": str(uuid4()),
            "status": status,
            "created": len(batch.records),
            "updated": 0,
            "unchanged": 0,
            "errors": batch.errors[:50],
            "has_more": batch.has_more,
            "scope": scope,
            "cached": False,
        }


def _source_state(
    synced_at: datetime | None, status: str, last_error: str | None, failed: list[str]
) -> tuple[str, str | None]:
    """Состояние источника для студента: ошибка обновления не выдаётся за свежие данные."""
    if synced_at is None:
        return "error", source_error_message(last_error or "wiki_network_error")
    if last_error and status == "failed":
        return "stale", "Последнее обновление не удалось. Показаны сохранённые данные."
    if clock.now(UTC) - synced_at > STALE_AFTER:
        return "stale", "Данные давно не обновлялись. Проверь сроки на странице курса."
    if status == "partial":
        names = ", ".join(failed[:3]) + (" и ещё" if len(failed) > 3 else "")
        return "partial", f"Не открылись страницы курсов: {names}." if failed else None
    return "connected", None


async def wiki_study_grading(database: Database | None, source_id: str) -> list[CourseGrading]:
    """Формулы оценок со страниц курсов выбранного профиля."""
    if database is not None:
        try:
            async with database.session() as session:
                rows = (
                    await session.execute(
                        select(SourceDocument, DocumentVersion)
                        .join(
                            DocumentVersion,
                            SourceDocument.current_version_id == DocumentVersion.id,
                        )
                        .where(
                            SourceDocument.source_id == source_id,
                            SourceDocument.is_active.is_(True),
                            SourceDocument.external_id.startswith("grading:"),
                        )
                        .limit(500)
                    )
                ).all()
            result: dict[str, CourseGrading] = {}
            for doc, ver in sorted(
                rows, key=lambda row: (row[1].attributes.get("facts") or {}).get("order", 0)
            ):
                add_grading(result, ver.attributes, ver.content_text, doc.url, ver.fetched_at)
            if result:
                return sorted(result.values(), key=lambda g: g.course)
        except SQLAlchemyError:
            logger.warning("Формулы оценок не прочитаны из БД, берём профиль из памяти")
    mem = _MEMORY_PROFILES.get(source_id)
    return [g.model_copy(deep=True) for g in mem.grading] if mem else []


async def wiki_study_snapshot(
    database: Database | None, source_id: str
) -> tuple[list[Task], list[Material], Source | None]:
    """Возвращает задания, материалы и статус источника Вики ФКН (из БД или из памяти)."""
    if database is not None:
        try:
            async with database.session() as session:
                source_row = await session.get(IngestionSource, source_id)
                run = await session.scalar(
                    select(IngestionRun)
                    .where(
                        IngestionRun.source_id == source_id, IngestionRun.finished_at.is_not(None)
                    )
                    .order_by(IngestionRun.started_at.desc())
                    .limit(1)
                )
            if source_row is not None and source_row.kind == "wiki_study":
                tasks = await dsba_tasks(database, source_id, kind="wiki_study")
                materials = await dsba_materials(database, source_id)
                if source_row.last_synced_at is None and not source_row.last_error:
                    status, message = "not_connected", None
                else:
                    status, message = _source_state(
                        source_row.last_synced_at,
                        run.status if run else "success",
                        source_row.last_error,
                        [item["title"] for item in run.errors] if run else [],
                    )
                if source_id in _MEMORY_PROFILES:
                    _MEMORY_PROFILES[source_id].used_at = clock.now(UTC)
                return (
                    tasks,
                    materials,
                    Source(
                        id="wiki",
                        name=source_row.name,
                        description=source_description("wiki"),
                        status=status,
                        last_synced_at=source_row.last_synced_at,
                        error_message=message,
                    ),
                )
        except SQLAlchemyError:
            pass

    mem = _MEMORY_PROFILES.get(source_id)
    if mem is None:
        return [], [], None
    mem.used_at = clock.now(UTC)
    status, message = _source_state(
        mem.synced_at,
        "failed" if mem.last_error else mem.status,
        mem.last_error,
        [item["title"] for item in mem.errors],
    )
    label = f"Вики ФКН · {mem.program_name} · {mem.selection.year} курс" + (
        f" · {mem.selection.group}" if mem.selection.group else ""
    )
    return (
        [t.model_copy(deep=True) for t in mem.tasks],
        [m.model_copy(deep=True) for m in mem.materials],
        Source(
            id="wiki",
            name=label,
            description=source_description("wiki"),
            status=status,
            last_synced_at=mem.synced_at,
            error_message=message,
        ),
    )


async def wiki_study_documents(database: Database | None, source_id: str) -> list[dict]:
    """Список материалов выбранного профиля (для совместимости с API библиотеки)."""
    if database is not None:
        try:
            async with database.session() as session:
                rows = (
                    await session.execute(
                        select(SourceDocument, DocumentVersion)
                        .join(
                            DocumentVersion,
                            SourceDocument.current_version_id == DocumentVersion.id,
                        )
                        .where(
                            SourceDocument.source_id == source_id,
                            SourceDocument.is_active.is_(True),
                        )
                        .limit(200)
                    )
                ).all()
                if rows:
                    return [
                        {
                            "id": str(doc.id),
                            "title": doc.title,
                            "url": doc.url,
                            "excerpt": ver.content_text[:240],
                        }
                        for doc, ver in rows
                    ]
        except SQLAlchemyError:
            pass
    mem = _MEMORY_PROFILES.get(source_id)
    if not mem:
        return []
    return [
        {"id": m.id, "title": f"{m.course} · {m.title}", "url": m.url, "excerpt": m.course}
        for m in mem.materials
    ]


def build_wiki_study_curriculum(
    materials: list[Material], existing_tasks: list[Task], source_id: str
) -> list[Task]:
    """Формирует учебные блоки по материалам Вики ФКН, если у программы нет таблицы дедлайнов.

    Сроки не выдумываются (due_at=None, due_date=None): планировщик ставит такие блоки только
    при наличии свободного времени после задач с реальными сроками.
    """
    courses_with_tasks = {t.course for t in existing_tasks}
    by_course: dict[str, list[Material]] = {}
    for mat in materials:
        if mat.course not in courses_with_tasks:
            by_course.setdefault(mat.course, []).append(mat)
    if not by_course:
        return []

    # Каждый день начинаем со следующего курса, чтобы план не предлагал одно и то же.
    courses = sorted(by_course)
    shift = clock.now(UTC).toordinal() % len(courses)
    recommendations: list[Task] = []
    for course in (courses[shift:] + courses[:shift])[:3]:
        latest = _latest_materials(by_course[course])
        links = [m.url for m in latest if m.url]
        recommendations.append(
            Task(
                id=f"{source_id}:study:{hashlib.sha1(course.encode()).hexdigest()[:12]}",
                title="Разобрать материалы курса",
                course=course,
                kind="study",
                priority="low",
                estimated_minutes=45,
                materials=links,
                evidence=[
                    Evidence(
                        source_id="wiki",
                        title=f"Вики ФКН · {course}",
                        quote=(
                            "Совет, а не задание: срока на странице курса нет. Начни с этого: "
                            + ", ".join(m.title for m in latest)
                            + "."
                        ),
                        url=links[0] if links else None,
                        fetched_at=latest[0].fetched_at,
                    )
                ],
            )
        )
    return recommendations


def _latest_materials(materials: list[Material]) -> list[Material]:
    """Последние лекции и листки курса: у них самый большой номер в названии."""

    def number(material: Material) -> int:
        found = re.search(r"\d{1,2}(?![\d.])", material.title)
        return int(found.group()) if found else 0

    useful = [m for m in materials if RE_STUDY_MATERIAL.search(m.title)]
    return sorted(useful, key=number, reverse=True)[:3] or materials[:3]


__all__ = [
    "WikiStudyError",
    "build_wiki_study_curriculum",
    "clear_wiki_study_cache",
    "get_wiki_catalog",
    "load_persisted_profiles",
    "refresh_persisted_wiki_profiles",
    "sync_wiki_profile",
    "wiki_study_documents",
    "wiki_study_grading",
    "wiki_study_snapshot",
]
