"""Синхронизация и выдача курсов, материалов и дедлайнов с Вики ФКН по профилю студента.

Работает в двух режимах:
- С PostgreSQL: сохраняет версии документов, отслеживает переносы сроков и хранит состояние.
- Без PostgreSQL (локальный запуск без БД): держит синхронизированный профиль в памяти
  процесса, поэтому вход на сайт, задания, материалы и план дня работают сразу.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError

from app import clock
from app.api.schemas import Evidence, Material, Source, Task
from app.config import Settings
from app.connectors.base import DocumentRecord
from app.connectors.wiki_study import (
    WikiCatalog,
    WikiSelection,
    WikiStudyConnector,
    WikiStudyError,
)
from app.db.models import DocumentVersion, IngestionRun, IngestionSource, SourceDocument
from app.db.session import Database
from app.services.dsba import dsba_materials, dsba_tasks, task_sort_key
from app.services.ingestion import ingestion_lock, store_page
from app.services.source_catalog import source_description

CATALOG_TTL_SECONDS = 900
PROFILE_CACHE_TTL_SECONDS = 60
MAX_MEMORY_PROFILES = 64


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


_CATALOG_CACHE: dict[str, _CatalogCache] = {}
_MEMORY_PROFILES: dict[str, _MemoryProfile] = {}


def clear_wiki_study_cache() -> None:
    _CATALOG_CACHE.clear()
    _MEMORY_PROFILES.clear()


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
            }
            for sid, p in _MEMORY_PROFILES.items()
        }
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        pass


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
            )
            _MEMORY_PROFILES[sid] = profile
            loaded += 1
        return loaded
    except (OSError, ValueError, KeyError):
        return 0


async def refresh_persisted_wiki_profiles(database: Database | None, settings: Settings) -> int:
    """Фоново обновляет все сохранённые профили Вики ФКН."""
    if not _MEMORY_PROFILES:
        load_persisted_profiles(settings)
    selections = [p.selection for p in list(_MEMORY_PROFILES.values())]
    updated = 0
    for sel in selections:
        try:
            await sync_wiki_profile(database, settings, sel, force=True)
            updated += 1
        except Exception:
            continue
    return updated


async def get_wiki_catalog(settings: Settings, *, force: bool = False) -> WikiCatalog:
    key = settings.wiki_api_url
    cached = _CATALOG_CACHE.get(key)
    if not force and cached and (time.monotonic() - cached.fetched_at) < CATALOG_TTL_SECONDS:
        return cached.catalog
    async with WikiStudyConnector(settings) as connector:
        catalog = await connector.catalog()
    _CATALOG_CACHE[key] = _CatalogCache(fetched_at=time.monotonic(), catalog=catalog)
    return catalog


def _records_to_tasks_and_materials(
    records: list[DocumentRecord], source_id: str
) -> tuple[list[Task], list[Material]]:
    tasks: list[Task] = []
    materials: list[Material] = []
    for rec in records:
        kind = rec.attributes.get("kind")
        if kind == "deadline":
            facts = rec.attributes.get("facts") or {}
            tasks.append(
                Task(
                    id=f"{source_id}:{rec.external_id}",
                    title=facts.get("title") or rec.title,
                    course=facts.get("course") or rec.attributes.get("course") or "Вики ФКН",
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
    tasks.sort(key=task_sort_key)
    materials.sort(key=lambda m: (m.course, m.title))
    return tasks, materials


def _store_memory_profile(
    selection: WikiSelection,
    program_name: str,
    records: list[DocumentRecord],
    status: str,
    errors: list[dict[str, str]],
    scope: dict,
    synced_at: datetime,
) -> _MemoryProfile:
    tasks, materials = _records_to_tasks_and_materials(records, selection.source_id)
    profile = _MemoryProfile(
        source_id=selection.source_id,
        selection=selection,
        program_name=program_name,
        synced_at=synced_at,
        status=status,
        tasks=tasks,
        materials=materials,
        document_count=len(records),
        errors=errors[:50],
        scope=scope,
    )
    if len(_MEMORY_PROFILES) >= MAX_MEMORY_PROFILES and selection.source_id not in _MEMORY_PROFILES:
        oldest = min(_MEMORY_PROFILES, key=lambda k: _MEMORY_PROFILES[k].synced_at)
        del _MEMORY_PROFILES[oldest]
    _MEMORY_PROFILES[selection.source_id] = profile
    return profile


async def sync_wiki_profile(
    database: Database | None,
    settings: Settings,
    selection: WikiSelection,
    *,
    force: bool = False,
) -> dict:
    """Синхронизирует курсы выбранной программы/курса/группы с Вики ФКН."""
    source_id = selection.source_id
    now = clock.now(UTC)

    # Быстрый повторный вызов в течение 60 секунд возвращает кеш.
    if not force:
        mem = _MEMORY_PROFILES.get(source_id)
        if mem and mem.synced_at > now - timedelta(seconds=PROFILE_CACHE_TTL_SECONDS):
            return {
                "source_id": source_id,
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

    catalog = await get_wiki_catalog(settings)
    program_obj = next((p for p in catalog.programs if p.id == selection.program), None)
    program_name = program_obj.name if program_obj else selection.program.upper()

    async with WikiStudyConnector(settings) as connector:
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
    _store_memory_profile(
        selection, program_name, batch.records, status, batch.errors, scope, finished_at
    )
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
        async with ingestion_lock(database, "hse:wiki-study:sync"):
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
                for kind in batch.complete_kinds:
                    current_ids = [
                        r.external_id for r in batch.records if r.attributes["kind"] == kind
                    ]
                    await session.execute(
                        update(SourceDocument)
                        .where(
                            SourceDocument.source_id == source_id,
                            SourceDocument.external_id.startswith(kind + ":"),
                            SourceDocument.external_id.not_in(current_ids),
                        )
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
                if status == "success":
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
    except SQLAlchemyError:
        # Даже если БД временно недоступна, профиль уже готов в памяти.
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


async def wiki_study_snapshot(
    database: Database | None, source_id: str
) -> tuple[list[Task], list[Material], Source | None]:
    """Возвращает задания, материалы и статус источника Вики ФКН (из БД или из памяти)."""
    if database is not None:
        try:
            async with database.session() as session:
                source_row = await session.get(IngestionSource, source_id)
            if source_row is not None and source_row.kind == "wiki_study":
                tasks = await dsba_tasks(database, source_id, kind="wiki_study")
                materials = await dsba_materials(database, source_id)
                status = (
                    "connected"
                    if source_row.last_synced_at and not source_row.last_error
                    else "partial"
                    if source_row.last_synced_at
                    else "error"
                    if source_row.last_error
                    else "not_connected"
                )
                return (
                    tasks,
                    materials,
                    Source(
                        id="wiki",
                        name=source_row.name,
                        description=source_description("wiki"),
                        status=status,
                        last_synced_at=source_row.last_synced_at,
                    ),
                )
        except SQLAlchemyError:
            pass

    mem = _MEMORY_PROFILES.get(source_id)
    if mem is None:
        return [], [], None
    status = (
        "connected"
        if mem.status == "success"
        else "partial"
        if mem.status == "partial"
        else "error"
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
        by_course.setdefault(mat.course, []).append(mat)

    recommendations: list[Task] = []
    for course, mats in by_course.items():
        if course in courses_with_tasks:
            continue
        links = [m.url for m in mats[:3] if m.url]
        top_titles = ", ".join(m.title for m in mats[:2])
        recommendations.append(
            Task(
                id=f"{source_id}:study:{len(recommendations) + 1}",
                title="Разобрать материалы курса",
                course=course,
                priority="low",
                estimated_minutes=45,
                materials=links,
                evidence=[
                    Evidence(
                        source_id="wiki",
                        title=f"Вики ФКН · {course}",
                        quote=(
                            f"Рекомендация для ежедневного плана по материалам курса "
                            f"({len(mats)} мат.): {top_titles}."
                        ),
                        url=links[0] if links else None,
                        fetched_at=mats[0].fetched_at,
                    )
                ],
            )
        )
        if len(recommendations) >= 3:
            break
    return recommendations


__all__ = [
    "WikiStudyError",
    "build_wiki_study_curriculum",
    "clear_wiki_study_cache",
    "get_wiki_catalog",
    "load_persisted_profiles",
    "refresh_persisted_wiki_profiles",
    "sync_wiki_profile",
    "wiki_study_documents",
    "wiki_study_snapshot",
]
