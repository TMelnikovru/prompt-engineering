"""Интеграция Google Classroom через OAuth 2.0 (только чтение).

Получает активные курсы студента, задания (courseWork) с точными сроками сдачи
и статусы выполнения (studentSubmissions: TURNED_IN / RETURNED -> done).
Токены и кеш хранятся локально в .local_data/ (вне Git и браузера).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app import clock
from app.api.schemas import Dashboard, Evidence, Source, Task
from app.config import Settings
from app.services.dsba import task_sort_key

logger = logging.getLogger(__name__)
CLASSROOM_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/classroom.courses.readonly",
    "https://www.googleapis.com/auth/classroom.coursework.me.readonly",
    "https://www.googleapis.com/auth/classroom.student-submissions.me.readonly",
)
TOKENS_FILENAME = "google_classroom_tokens.json"
CACHE_FILENAME = "google_classroom.json"
OAUTH_STATE_TTL_SECONDS = 600
STALE_AFTER = timedelta(hours=2)
MAX_LIST_PAGES = 10

_PENDING_STATES: dict[str, float] = {}
_SYNC_LOCK = asyncio.Lock()


class ClassroomError(Exception):
    def __init__(self, code: str, message: str = ""):
        self.code = code
        self.message = message or code
        super().__init__(self.message)


class ClassroomTokens(BaseModel):
    model_config = ConfigDict(extra="ignore")

    access_token: str
    refresh_token: str | None = None
    expires_at: float = 0.0
    scope: str = ""
    connected_at: datetime


class ClassroomCourseSummary(BaseModel):
    id: str
    name: str
    section: str = ""
    alternate_link: str | None = None


class ClassroomCache(BaseModel):
    model_config = ConfigDict(extra="ignore")

    courses: list[ClassroomCourseSummary] = Field(default_factory=list)
    tasks: list[Task] = Field(default_factory=list)
    last_synced_at: datetime | None = None
    last_error: str | None = None
    partial: bool = Field(default=False, description="Часть курсов не ответила.")


def is_classroom_configured(settings: Settings) -> bool:
    return bool(
        settings.google_classroom_client_id
        and settings.google_classroom_client_secret is not None
        and settings.google_classroom_client_secret.get_secret_value().strip()
    )


def _tokens_path(settings: Settings) -> Path:
    return settings.local_data_dir / TOKENS_FILENAME


def _cache_path(settings: Settings) -> Path:
    return settings.local_data_dir / CACHE_FILENAME


def load_classroom_tokens(settings: Settings) -> ClassroomTokens | None:
    target = _tokens_path(settings)
    if not target.is_file():
        return None
    try:
        return ClassroomTokens.model_validate(json.loads(target.read_text(encoding="utf-8")))
    except (OSError, ValueError, ValidationError):
        return None


def save_classroom_tokens(settings: Settings, tokens: ClassroomTokens) -> None:
    if not settings.local_persistence:
        raise ClassroomError(
            "classroom_storage_disabled",
            "Вход не сохранится: на сервере выключено хранение данных (HSE_LOCAL_PERSISTENCE).",
        )
    target = _tokens_path(settings)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(tokens.model_dump(mode="json"), ensure_ascii=False), encoding="utf-8"
        )
        tmp.replace(target)
    except OSError as exc:
        logger.error("Токен Google Classroom не сохранён: %s", exc.strerror)
        raise ClassroomError(
            "classroom_storage_failed", "Сервер не смог сохранить вход в Google Classroom."
        ) from None


def load_classroom_cache(settings: Settings) -> ClassroomCache:
    target = _cache_path(settings)
    if not target.is_file():
        return ClassroomCache()
    try:
        return ClassroomCache.model_validate(json.loads(target.read_text(encoding="utf-8")))
    except (OSError, ValueError, ValidationError):
        return ClassroomCache()


def save_classroom_cache(settings: Settings, cache: ClassroomCache) -> None:
    if not settings.local_persistence:
        return
    target = _cache_path(settings)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(cache.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(target)
    except OSError as exc:
        logger.error("Задания Google Classroom не сохранены: %s", exc.strerror)


def _json_object(response: httpx.Response) -> dict[str, Any]:
    """Прокси и страницы входа отвечают HTML с кодом 200: это ошибка, а не пустой список."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise ClassroomError("classroom_invalid_response", "Google прислал непонятный ответ.")
    return body


async def _list_all(
    client: httpx.AsyncClient, url: str, key: str, headers: dict, params: dict
) -> list[dict[str, Any]]:
    """Читает список целиком: у активного курса заданий больше, чем на одной странице."""
    items: list[dict[str, Any]] = []
    token = ""
    for _ in range(MAX_LIST_PAGES):
        response = await client.get(
            url, headers=headers, params={**params, **({"pageToken": token} if token else {})}
        )
        if response.status_code == 401:
            raise ClassroomError(
                "classroom_token_expired", "Доступ Google Classroom истёк. Войди заново."
            )
        if response.status_code != 200:
            raise ClassroomError(
                f"classroom_api_http_{response.status_code}",
                f"Google Classroom ответил ошибкой HTTP {response.status_code}.",
            )
        body = _json_object(response)
        items += [item for item in body.get(key) or [] if isinstance(item, dict)]
        token = str(body.get("nextPageToken") or "")
        if not token:
            break
    return items


def disconnect_classroom(settings: Settings) -> None:
    for path in (_tokens_path(settings), _cache_path(settings)):
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass


def resolve_redirect_uri(settings: Settings, base_url: str) -> str:
    if settings.google_classroom_redirect_uri:
        return settings.google_classroom_redirect_uri.strip()
    return base_url.rstrip("/") + "/api/v1/integrations/classroom/callback"


def build_authorization_url(settings: Settings, redirect_uri: str) -> tuple[str, str]:
    if not is_classroom_configured(settings):
        raise ClassroomError(
            "classroom_not_configured",
            "На сервере не заданы HSE_GOOGLE_CLASSROOM_CLIENT_ID и "
            "HSE_GOOGLE_CLASSROOM_CLIENT_SECRET.",
        )
    now = time.monotonic()
    for key, expires in list(_PENDING_STATES.items()):
        if expires < now:
            _PENDING_STATES.pop(key, None)
    state = secrets.token_urlsafe(24)
    _PENDING_STATES[state] = now + OAUTH_STATE_TTL_SECONDS
    params = {
        "client_id": settings.google_classroom_client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(CLASSROOM_SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"{settings.google_classroom_auth_url}?{urlencode(params)}", state


def verify_oauth_state(state: str | None) -> bool:
    if not state:
        return False
    expires = _PENDING_STATES.pop(state, None)
    return expires is not None and expires >= time.monotonic()


async def exchange_code_for_tokens(
    settings: Settings, code: str, redirect_uri: str
) -> ClassroomTokens:
    if not is_classroom_configured(settings):
        raise ClassroomError("classroom_not_configured", "Google Classroom OAuth не настроен.")
    payload = {
        "client_id": settings.google_classroom_client_id,
        "client_secret": settings.google_classroom_client_secret.get_secret_value(),
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }
    try:
        async with httpx.AsyncClient(
            timeout=settings.google_classroom_request_timeout, follow_redirects=False
        ) as client:
            resp = await client.post(settings.google_classroom_token_url, data=payload)
    except httpx.TimeoutException:
        raise ClassroomError("classroom_timeout", "Google OAuth не ответил вовремя.") from None
    except httpx.HTTPError:
        raise ClassroomError(
            "classroom_network_error", "Не удалось связаться с Google OAuth."
        ) from None
    if resp.status_code != 200:
        raise ClassroomError(
            f"classroom_oauth_http_{resp.status_code}",
            "Google отклонил код авторизации. Попробуй войти ещё раз.",
        )
    body = _json_object(resp)
    access_token = str(body.get("access_token") or "").strip()
    if not access_token:
        raise ClassroomError("classroom_oauth_invalid", "Google не вернул access_token.")
    expires_in = int(body.get("expires_in") or 3600)
    previous = load_classroom_tokens(settings)
    refresh_token = str(body.get("refresh_token") or "").strip() or (
        previous.refresh_token if previous else None
    )
    tokens = ClassroomTokens(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=time.time() + max(60, expires_in - 60),
        scope=str(body.get("scope") or ""),
        connected_at=clock.now(UTC),
    )
    save_classroom_tokens(settings, tokens)
    return tokens


async def _ensure_access_token(settings: Settings, client: httpx.AsyncClient) -> str:
    tokens = load_classroom_tokens(settings)
    if tokens is None:
        raise ClassroomError("classroom_not_connected", "Google Classroom ещё не подключён.")
    if tokens.expires_at > time.time() + 30:
        return tokens.access_token
    if not tokens.refresh_token or not is_classroom_configured(settings):
        return tokens.access_token
    resp = await client.post(
        settings.google_classroom_token_url,
        data={
            "client_id": settings.google_classroom_client_id,
            "client_secret": settings.google_classroom_client_secret.get_secret_value(),
            "refresh_token": tokens.refresh_token,
            "grant_type": "refresh_token",
        },
    )
    if resp.status_code != 200:
        raise ClassroomError(
            "classroom_token_expired",
            "Токен Google Classroom истёк. Подключи Google Classroom заново.",
        )
    body = _json_object(resp)
    new_token = str(body.get("access_token") or "").strip()
    if not new_token:
        raise ClassroomError("classroom_token_expired", "Не удалось обновить токен Google.")
    expires_in = int(body.get("expires_in") or 3600)
    updated = tokens.model_copy(
        update={
            "access_token": new_token,
            "expires_at": time.time() + max(60, expires_in - 60),
        }
    )
    save_classroom_tokens(settings, updated)
    return new_token


def parse_classroom_due(
    due_date_obj: dict[str, Any] | None,
    due_time_obj: dict[str, Any] | None,
    zone: ZoneInfo,
) -> tuple[datetime | None, date | None]:
    """Разбирает dueDate/dueTime из Google Classroom API (dueTime в API всегда в UTC)."""
    if not isinstance(due_date_obj, dict):
        return None, None
    try:
        year = int(due_date_obj["year"])
        month = int(due_date_obj["month"])
        day = int(due_date_obj["day"])
        parsed_date = date(year, month, day)
    except (KeyError, TypeError, ValueError):
        return None, None

    if isinstance(due_time_obj, dict) and ("hours" in due_time_obj or "minutes" in due_time_obj):
        try:
            hours = int(due_time_obj.get("hours") or 0)
            minutes = int(due_time_obj.get("minutes") or 0)
            dt_utc = datetime(year, month, day, hours, minutes, tzinfo=UTC)
            return dt_utc.astimezone(zone), None
        except ValueError:
            pass
    return None, parsed_date


def coursework_to_task(
    course: ClassroomCourseSummary,
    work: dict[str, Any],
    submission_state: str | None,
    zone: ZoneInfo,
    fetched_at: datetime,
) -> Task | None:
    work_id = str(work.get("id") or "").strip()
    title = str(work.get("title") or "").strip()
    if not work_id or not title:
        return None
    due_at, due_date = parse_classroom_due(work.get("dueDate"), work.get("dueTime"), zone)
    is_done = submission_state in {"TURNED_IN", "RETURNED"}
    url = str(work.get("alternateLink") or course.alternate_link or "https://classroom.google.com")
    course_label = course.name
    if course.section and course.section.lower() not in course.name.lower():
        course_label = f"{course.name} ({course.section})"

    materials: list[str] = []
    if url.startswith(("http://", "https://")):
        materials.append(url)
    for item in work.get("materials") or []:
        if not isinstance(item, dict):
            continue
        link_url = (
            (item.get("link") or {}).get("url")
            or ((item.get("driveFile") or {}).get("driveFile") or {}).get("alternateLink")
            or (item.get("youtubeVideo") or {}).get("alternateLink")
        )
        if isinstance(link_url, str) and link_url.startswith(("http://", "https://")):
            if link_url not in materials:
                materials.append(link_url)

    due_note = (
        due_at.strftime("%d.%m.%Y %H:%M")
        if due_at
        else due_date.strftime("%d.%m.%Y")
        if due_date
        else "срок не указан"
    )
    status_ru = "Сдано в Google Classroom" if is_done else "Назначено в Google Classroom"
    quote = f"{title} — {due_note} ({status_ru})."
    description = str(work.get("description") or "").strip()
    if description:
        quote = f"{quote} {description[:180]}"

    digest = hashlib.sha1(f"{course.id}:{work_id}".encode()).hexdigest()[:16]
    return Task(
        id=f"gclass:{digest}",
        title=title[:160],
        course=course_label[:100],
        status="done" if is_done else "todo",
        priority="high" if due_at or due_date else "medium",
        due_at=due_at,
        due_date=due_date,
        materials=materials[:6],
        evidence=[
            Evidence(
                source_id="google_classroom",
                title=f"Google Classroom · {course_label}",
                quote=quote[:400],
                url=url if url.startswith(("http://", "https://")) else None,
                fetched_at=fetched_at,
                external_id=f"gclass:{course.id}:{work_id}",
            )
        ],
    )


async def sync_google_classroom(settings: Settings) -> dict[str, Any]:
    """Синхронизирует активные курсы, задания и статусы сдачи из Google Classroom API."""
    async with _SYNC_LOCK:
        zone = ZoneInfo(settings.timezone)
        now = clock.now(UTC)
        cache = load_classroom_cache(settings)
        base = settings.google_classroom_api_url.rstrip("/")

        try:
            async with httpx.AsyncClient(
                timeout=settings.google_classroom_request_timeout, follow_redirects=False
            ) as client:
                access_token = await _ensure_access_token(settings, client)
                headers = {"Authorization": f"Bearer {access_token}"}

                raw_courses = await _list_all(
                    client,
                    f"{base}/courses",
                    "courses",
                    headers,
                    {"courseStates": "ACTIVE", "pageSize": 50},
                )
                courses = [
                    ClassroomCourseSummary(
                        id=str(c["id"]),
                        name=str(c.get("name") or "Курс Google Classroom"),
                        section=str(c.get("section") or ""),
                        alternate_link=c.get("alternateLink"),
                    )
                    for c in raw_courses
                    if c.get("id")
                ]

                cutoff_day = (now.astimezone(zone) - timedelta(days=1)).date()
                tasks: list[Task] = []

                previous = {task.id: task for task in cache.tasks}
                failed: list[str] = []
                for course in courses:
                    course_url = f"{base}/courses/{course.id}/courseWork"
                    prefix = f"gclass:{course.id}:"
                    try:
                        works = await _list_all(
                            client,
                            course_url,
                            "courseWork",
                            headers,
                            {"courseWorkStates": "PUBLISHED", "pageSize": 50},
                        )
                    except ClassroomError as exc:
                        if exc.code == "classroom_token_expired":
                            raise
                        # Курс не ответил: оставляем его прошлые задания, остальные читаем дальше.
                        failed.append(course.name)
                        tasks += [
                            task
                            for task in cache.tasks
                            if (task.evidence[0].external_id or "").startswith(prefix)
                        ]
                        continue
                    if not works:
                        continue

                    sub_states: dict[str, str] | None = None
                    try:
                        submissions = await _list_all(
                            client,
                            f"{course_url}/-/studentSubmissions",
                            "studentSubmissions",
                            headers,
                            {"userId": "me", "pageSize": 100},
                        )
                        sub_states = {
                            str(sub["courseWorkId"]): str(sub.get("state") or "")
                            for sub in submissions
                            if sub.get("courseWorkId")
                        }
                    except ClassroomError as exc:
                        if exc.code == "classroom_token_expired":
                            raise
                        failed.append(f"{course.name} (сдачи)")

                    for work in works:
                        work_id = str(work.get("id") or "")
                        state = (sub_states or {}).get(work_id)
                        task = coursework_to_task(course, work, state, zone, now)
                        if task is None:
                            continue
                        if sub_states is None and task.id in previous:
                            # Сдачи не прочитались: сданное вчера не становится несданным.
                            task.status = previous[task.id].status
                        task_day = (
                            task.due_at.astimezone(zone).date() if task.due_at else task.due_date
                        )
                        if task_day is not None and task_day < cutoff_day:
                            continue
                        tasks.append(task)

            tasks.sort(key=task_sort_key)
            updated_cache = ClassroomCache(
                courses=courses,
                tasks=tasks,
                last_synced_at=now,
                last_error=("Прочитано не всё: " + ", ".join(failed[:4]) + "." if failed else None),
                partial=bool(failed),
            )
            save_classroom_cache(settings, updated_cache)
            return {
                "status": "partial" if failed else "connected",
                "courses_count": len(courses),
                "tasks_count": len(tasks),
                "last_synced_at": now.isoformat(),
            }
        except ClassroomError as exc:
            cache.last_error = exc.message
            cache.partial = False
            save_classroom_cache(settings, cache)
            raise
        except httpx.TimeoutException:
            cache.last_error = "Google Classroom не ответил вовремя."
            cache.partial = False
            save_classroom_cache(settings, cache)
            raise ClassroomError("classroom_timeout", cache.last_error) from None
        except httpx.HTTPError:
            cache.last_error = "Не удалось связаться с Google Classroom."
            cache.partial = False
            save_classroom_cache(settings, cache)
            raise ClassroomError("classroom_network_error", cache.last_error) from None


def get_classroom_status(settings: Settings, base_url: str = "http://127.0.0.1:8000") -> dict:
    configured = is_classroom_configured(settings)
    tokens = load_classroom_tokens(settings)
    cache = load_classroom_cache(settings)
    connected = tokens is not None
    return {
        "configured": configured,
        "connected": connected,
        "courses_count": len(cache.courses),
        "tasks_count": len(cache.tasks),
        "courses": [c.model_dump() for c in cache.courses],
        "last_synced_at": cache.last_synced_at.isoformat() if cache.last_synced_at else None,
        "last_error": cache.last_error,
        "redirect_uri": resolve_redirect_uri(settings, base_url),
        "scopes": list(CLASSROOM_SCOPES),
    }


def apply_classroom_to_dashboard(dashboard: Dashboard, settings: Settings) -> int:
    """Добавляет задания из Google Classroom в дашборд и обновляет карточку источника."""
    tokens = load_classroom_tokens(settings)
    cache = load_classroom_cache(settings)
    connected = tokens is not None

    status: str = "not_connected"
    if connected and cache.last_synced_at is None:
        status = "error" if cache.last_error else "syncing"
    elif connected and cache.partial:
        status = "partial"
    elif connected:
        overdue = clock.now(UTC) - cache.last_synced_at > STALE_AFTER
        status = "stale" if cache.last_error or overdue else "connected"
    elif cache.tasks:
        status = "stale"

    for idx, src in enumerate(dashboard.sources):
        if src.id == "google_classroom":
            desc = (
                f"Подключено курсов: {len(cache.courses)}, заданий: {len(cache.tasks)}"
                if connected and cache.courses
                else src.description
            )
            dashboard.sources[idx] = Source(
                id="google_classroom",
                name=src.name,
                description=desc,
                status=status,  # type: ignore[arg-type]
                last_synced_at=cache.last_synced_at,
                error_message=cache.last_error,
            )
            break

    if not cache.tasks:
        return 0

    existing_ids = {t.id for t in dashboard.tasks}
    added = 0
    merged = list(dashboard.tasks)
    for task in cache.tasks:
        if task.id not in existing_ids:
            merged.append(task)
            existing_ids.add(task.id)
            added += 1

    if added:
        dashboard.tasks = sorted(merged, key=task_sort_key)
    return added
