import asyncio
from datetime import timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app import __version__, clock
from app.api.ingestion import PRIVATE_SOURCE_IDS
from app.api.schemas import (
    ApiError,
    ApiErrorDetail,
    CourseGrading,
    Dashboard,
    PreviewScenario,
    Readiness,
    Source,
    Task,
)
from app.connectors.smartlms_calendar import is_smartlms_noise
from app.security import is_owner
from app.services.dashboard import get_dashboard
from app.services.dsba import dsba_materials, dsba_tasks, task_sort_key
from app.services.fake_data import get_fake_dashboard
from app.services.google_classroom import apply_classroom_to_dashboard
from app.services.library import list_sources
from app.services.planner import PlanPreferences, build_plan
from app.services.recommendations import telegram_curriculum_tasks
from app.services.reconcile import merge_same_tasks
from app.services.telegram_watcher import apply_watcher_to_dashboard
from app.services.wiki_study import (
    build_wiki_study_curriculum,
    wiki_study_grading,
    wiki_study_snapshot,
)

router = APIRouter(prefix="/api/v1", tags=["dashboard"])


def _drop_expired_tasks(
    tasks: list[Task], today, zone: ZoneInfo, max_overdue_days: int = 1
) -> list[Task]:
    """Держит просроченные дедлайны только max_overdue_days (1 день), затем убирает."""
    cutoff = today - timedelta(days=max_overdue_days)
    kept: list[Task] = []
    for task in tasks:
        day = task.due_at.astimezone(zone).date() if task.due_at else task.due_date
        if day is not None and day < cutoff:
            continue
        kept.append(task)
    return kept


@router.get(
    "/dashboard",
    response_model=Dashboard,
    summary="Задания, план дня и состояния источников",
    description=(
        "Задания и состояния источников. dsba_source_id выбирает только подключённую "
        "учебную группу DSBA; без него её задания не показываются. "
        "По умолчанию разработки возвращает явно помеченные учебные примеры. "
        "scenario=empty и scenario=error доступны только в демо-режиме."
        " data_source=fake явно выбирает изолированные фейк-данные даже на сервере. "
        "available_minutes и completed (идентификаторы через запятую) "
        "пересчитывают только фейк-план."
    ),
    responses={
        400: {"model": ApiError, "description": "Сценарий примера отключён"},
        404: {"model": ApiError, "description": "Фейк-данные отключены на сервере"},
        503: {"model": ApiError, "description": "Сценарий ошибки для разработки интерфейса"},
    },
)
async def dashboard(
    request: Request,
    scenario: PreviewScenario = PreviewScenario.DEFAULT,
    wiki_source_id: str | None = Query(default=None, pattern=r"^wiki:[0-9a-f]{32}$"),
    dsba_source_id: str | None = Query(default=None, pattern=r"^dsba:[0-9a-f]{32}$"),
    data_source: Literal["live", "fake"] = "live",
    available_minutes: int = Query(default=120, ge=0, le=720),
    completed: str = Query(default="", max_length=4000),
    hidden: str = Query(default="", max_length=4000),
    include_telegram: bool = Query(default=False),
    program: str | None = Query(default=None, max_length=64),
) -> Dashboard | JSONResponse:
    settings = request.app.state.settings
    if not settings.demo_mode and scenario != PreviewScenario.DEFAULT:
        return JSONResponse(
            status_code=400,
            content=ApiError(
                error=ApiErrorDetail(
                    code="preview_disabled",
                    message="Сценарии примеров доступны только в демо-режиме.",
                )
            ).model_dump(),
        )
    if scenario == PreviewScenario.ERROR:
        return JSONResponse(
            status_code=503,
            content=ApiError(
                error=ApiErrorDetail(
                    code="preview_unavailable",
                    message="Пример ошибки загрузки. Попробуй обновить страницу.",
                    retryable=True,
                )
            ).model_dump(),
        )
    if data_source == "fake" and not settings.fake_data_enabled:
        return JSONResponse(
            status_code=404,
            content=ApiError(
                error=ApiErrorDetail(
                    code="fake_data_disabled",
                    message="Фейк-данные отключены на этом сервере.",
                )
            ).model_dump(),
        )
    if data_source == "fake" and scenario == PreviewScenario.DEFAULT:
        example = get_fake_dashboard(settings, available_minutes, set(completed.split(",")))
        example.meta.owner = is_owner(request)
        return example
    result = get_dashboard(settings, scenario)
    database = request.app.state.database
    owner = result.meta.owner = is_owner(request)
    if not settings.demo_mode:
        total = 0
        connected_any = False
        if database is not None:
            try:
                stored_sources = await list_sources(database)
                visible = [
                    s
                    for s in stored_sources
                    if (
                        s["id"] in {dsba_source_id, wiki_source_id}
                        if s["kind"] in {"dsba", "wiki_study"}
                        else owner or s["id"] not in PRIVATE_SOURCE_IDS
                    )
                ]
                for stored in visible:
                    for index, source in enumerate(result.sources):
                        if source.id == stored["id"] or (
                            source.id == "wiki" and stored["id"] == wiki_source_id
                        ):
                            result.sources[index] = Source.model_validate(stored)
                if dsba_source_id:
                    result.tasks = await dsba_tasks(database, dsba_source_id)
                    result.materials = await dsba_materials(database, dsba_source_id)
                if owner:
                    lms_tasks = [
                        t
                        for t in await dsba_tasks(database, "smartlms", kind="smartlms")
                        if not is_smartlms_noise(t.title, t.course)
                    ]
                    result.tasks = sorted([*result.tasks, *lms_tasks], key=task_sort_key)
                total = sum(s["document_count"] for s in visible)
                connected_any = any(s["status"] == "connected" for s in visible)
            except SQLAlchemyError:
                result.meta.notice = "Хранилище источников временно недоступно."

        # Вики ФКН работает и с PostgreSQL, и в памяти процесса (если БД не подключена).
        if wiki_source_id:
            wiki_tasks, wiki_materials, wiki_source = await wiki_study_snapshot(
                database, wiki_source_id
            )
            if wiki_tasks:
                result.tasks = sorted([*result.tasks, *wiki_tasks], key=task_sort_key)
            if wiki_materials:
                result.materials = [*result.materials, *wiki_materials]
            if wiki_source is not None:
                for index, source in enumerate(result.sources):
                    if source.id == "wiki":
                        result.sources[index] = wiki_source
                        break
                connected_any = connected_any or wiki_source.status in {"connected", "partial"}

        # Добавляем задания и статусы сдачи из Google Classroom (если подключён OAuth).
        if owner and apply_classroom_to_dashboard(result, settings):
            connected_any = True

        # Применяем находки Telegram-агента (новые контесты/ДЗ, переносы сроков, отмены, материалы)
        # ДО отсечения просроченных дедлайнов, чтобы перенесённые КР/ДЗ вернулись в план.
        if owner and apply_watcher_to_dashboard(result, settings):
            connected_any = True

        # Одно задание могло прийти из Вики, SmartLMS и Classroom: оставляем одну карточку.
        result.tasks = sorted(
            merge_same_tasks(result.tasks, ZoneInfo(settings.timezone)), key=task_sort_key
        )

        # Просроченные дедлайны старше 1 дня убираем, чтобы не захламлять задания и план.
        zone = ZoneInfo(settings.timezone)
        now = clock.now(zone)
        result.tasks = _drop_expired_tasks(result.tasks, now.date(), zone, max_overdue_days=1)
        deadlines_count = len(result.tasks)

        # Проверяем статус Telegram-каналов для панели «Источники», не смешивая
        # лекции/события с домашними заданиями и дедлайнами сдачи в «Плане на сегодня».
        if include_telegram:
            _, tg_source = await telegram_curriculum_tasks(
                database,
                settings,
                program=program,
                now=now,
                stored=next((s for s in result.sources if s.id == "telegram_channels"), None),
            )
            if tg_source is not None:
                for index, source in enumerate(result.sources):
                    if source.id == "telegram_channels":
                        result.sources[index] = tg_source
                        break
                connected_any = connected_any or tg_source.status in {"connected", "partial"}

        # Для программ без таблицы дедлайнов на Вики ФКН добавляем учебные блоки по материалам,
        # чтобы ежедневный план («План на сегодня») работал для каждого студента.
        if wiki_source_id and result.materials and deadlines_count < 2:
            study_blocks = build_wiki_study_curriculum(
                result.materials, result.tasks, wiki_source_id
            )
            if study_blocks:
                result.tasks = sorted([*result.tasks, *study_blocks], key=task_sort_key)

        hidden_ids = {item for item in hidden.split(",") if item}
        result.tasks = [t for t in result.tasks if t.id not in hidden_ids]

        if result.tasks:
            done = {item for item in completed.split(",") if item}
            result.tasks, result.plan = build_plan(
                result.tasks,
                now,
                PlanPreferences(available_minutes=available_minutes, completed=done),
            )

        if total or result.tasks or result.materials or connected_any:
            result.meta.mode = "live"
            if wiki_source_id:
                result.meta.notice = (
                    ""
                    if deadlines_count
                    else "На страницах твоих курсов сейчас нет будущих сроков. "
                    f"Материалов: {len(result.materials)}."
                )
            elif include_telegram:
                result.meta.notice = (
                    "Выбери программу и группу в профиле, "
                    "чтобы увидеть задания и материалы с Вики ФКН."
                )
            else:
                result.meta.notice = (
                    f"В библиотеке {total} записей из подключённых источников. "
                    "Приоритеты и длительность — рекомендации."
                )
    return result


@router.get(
    "/grading",
    response_model=list[CourseGrading],
    summary="Формулы оценок со страниц курсов",
    description=(
        "Формулы взяты со страниц Вики ФКН выбранного профиля, рядом с каждой лежит цитата. "
        "Оценки студента сервер не получает: расчёт идёт в браузере."
    ),
)
async def grading(
    request: Request,
    source_id: Annotated[str, Query(pattern=r"^(wiki|dsba):[0-9a-f]{32}$")],
) -> list[CourseGrading]:
    if source_id.startswith("dsba:"):
        return []
    return await wiki_study_grading(request.app.state.database, source_id)


@router.get("/health", summary="Проверка HTTP-приложения")
def health(request: Request) -> dict[str, str]:
    return {
        "status": "ok",
        "version": __version__,
        "mode": "demo" if request.app.state.settings.demo_mode else "unconfigured",
    }


@router.get(
    "/ready",
    response_model=Readiness,
    summary="Готовность PostgreSQL",
    description=(
        "Выполняет SELECT 1 с ограничением времени. Проверяет доступность БД, "
        "но не версию миграций и не подключение университетских источников. "
        "Отсутствие настройки и недоступность БД возвращают 503."
    ),
    responses={503: {"model": ApiError, "description": "База не настроена или недоступна"}},
)
async def ready(request: Request) -> Readiness | JSONResponse:
    database = request.app.state.database
    if database is None:
        return JSONResponse(
            status_code=503,
            content=ApiError(
                error=ApiErrorDetail(
                    code="database_not_configured",
                    message="База данных не настроена.",
                )
            ).model_dump(),
        )
    try:
        await asyncio.wait_for(
            database.ping(),
            timeout=request.app.state.settings.db_connect_timeout + 1,
        )
    except (SQLAlchemyError, TimeoutError):
        return JSONResponse(
            status_code=503,
            content=ApiError(
                error=ApiErrorDetail(
                    code="database_unavailable",
                    message="База данных временно недоступна.",
                    retryable=True,
                )
            ).model_dump(),
        )
    return Readiness()
