"""Пересчёт плана под студента и лента сроков для календаря."""

from datetime import date, time
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import SQLAlchemyError

from app import clock
from app.api.ingestion import error
from app.api.schemas import ApiError, DayPlan, Task
from app.services.calendar_export import tasks_to_ics
from app.services.dsba import dsba_tasks
from app.services.planner import PlanPreferences, build_plan
from app.services.wiki_study import wiki_study_snapshot

router = APIRouter(prefix="/api/v1", tags=["planning"])


class PlanTask(BaseModel):
    """Только то, что нужно для расчёта: название и текст задания на сервер не уходят."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=300)
    kind: Literal["assignment", "exam", "study"] = "assignment"
    due_at: AwareDatetime | None = None
    due_date: date | None = None
    estimated_minutes: int | None = Field(default=None, ge=1, le=6000)
    priority: Literal["high", "medium", "low"] | None = Field(
        default=None, description="Правка студента; оценка агента сюда не передаётся."
    )
    due_requires_confirmation: bool = False
    deadline_changed: bool = False

    @model_validator(mode="after")
    def one_deadline(self) -> "PlanTask":
        if self.due_at is not None and self.due_date is not None:
            raise ValueError("Укажите due_at или due_date, но не оба сразу")
        return self


class BusyInterval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: time
    end: time

    @model_validator(mode="after")
    def ordered(self) -> "BusyInterval":
        if self.start.tzinfo or self.end.tzinfo or self.end <= self.start:
            raise ValueError("Конец занятия должен быть позже начала, без часового пояса")
        return self


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tasks: list[PlanTask] = Field(max_length=500)
    available_minutes: int = Field(default=120, ge=0, le=720)
    day_start: time | None = None
    day_end: time | None = None
    busy: list[BusyInterval] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def valid_hours(self) -> "PlanRequest":
        if any(value and value.tzinfo for value in (self.day_start, self.day_end)):
            raise ValueError("Часы учёбы указываются без часового пояса")
        if self.day_start and self.day_end and self.day_end <= self.day_start:
            raise ValueError("Конец учёбы должен быть позже начала")
        return self


@router.post(
    "/plan",
    response_model=DayPlan,
    summary="План дня с учётом часов учёбы, пар и правок студента",
    description=(
        "Ничего не сохраняет. Принимает незавершённые задания, включая добавленные студентом, "
        "и возвращает план на сегодня в часовом поясе сервера."
    ),
)
def plan(request: Request, body: PlanRequest) -> DayPlan:
    tasks = [
        Task(
            id=item.id,
            title="",
            course="",
            kind=item.kind,
            priority="medium",
            due_at=item.due_at,
            due_date=item.due_date,
            estimated_minutes=item.estimated_minutes,
            due_requires_confirmation=item.due_requires_confirmation,
            deadline_changed="changed" if item.deadline_changed else None,
            evidence=[],
        )
        for item in {task.id: task for task in body.tasks}.values()
    ]
    _, result = build_plan(
        tasks,
        clock.now(ZoneInfo(request.app.state.settings.timezone)),
        PlanPreferences(
            available_minutes=body.available_minutes,
            day_start=body.day_start,
            day_end=body.day_end,
            busy=[(item.start, item.end) for item in body.busy],
            priorities={task.id: task.priority for task in body.tasks if task.priority},
        ),
    )
    return result


@router.get(
    "/calendar.ics",
    response_class=Response,
    summary="Подписка на сроки для Google, Apple и Яндекс Календаря",
    description=(
        "Лента iCalendar по публичному учебному профилю. Личные источники, свои задания "
        "и отметки «Готово» в неё не входят: ссылка открывается без входа."
    ),
    responses={
        200: {"content": {"text/calendar": {}}},
        404: {"model": ApiError},
        503: {"model": ApiError},
    },
)
async def calendar(
    request: Request,
    source_id: Annotated[str, Query(pattern=r"^(wiki|dsba):[0-9a-f]{32}$")],
) -> Response:
    database = request.app.state.database
    try:
        if source_id.startswith("wiki:"):
            tasks, _, source = await wiki_study_snapshot(database, source_id)
            known = source is not None
        else:
            tasks = await dsba_tasks(database, source_id) if database is not None else []
            known = bool(tasks)
    except SQLAlchemyError:
        return error(503, "database_unavailable", "Хранилище источников недоступно.")
    if not known:
        return error(404, "calendar_not_found", "Такой учебный профиль не подключён.")
    return Response(
        tasks_to_ics(tasks, name="ВАСЯ: сроки", now=clock.now()),
        media_type="text/calendar; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="vasya.ics"',
            "Cache-Control": "public, max-age=900",
        },
    )
