import asyncio
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.google_classroom import (
    ClassroomCache,
    ClassroomCourseSummary,
    ClassroomError,
    ClassroomTokens,
    coursework_to_task,
    load_classroom_cache,
    parse_classroom_due,
    save_classroom_cache,
    save_classroom_tokens,
    sync_google_classroom,
)


def _settings(tmp_path, **extra) -> Settings:
    return Settings(
        _env_file=None,
        demo_mode=False,
        local_data_dir=tmp_path / ".local_data",
        local_persistence=True,
        local_auto_refresh=False,
        **extra,
    )


def test_parse_classroom_due_handles_utc_time_and_date_only():
    zone = ZoneInfo("Europe/Moscow")
    due_at, due_date = parse_classroom_due(
        {"year": 2026, "month": 12, "day": 15},
        {"hours": 20, "minutes": 59},
        zone,
    )
    assert due_date is None
    assert due_at == datetime(2026, 12, 15, 23, 59, tzinfo=zone)

    due_at_only, due_date_only = parse_classroom_due(
        {"year": 2026, "month": 12, "day": 18},
        None,
        zone,
    )
    assert due_at_only is None
    assert due_date_only == date(2026, 12, 18)


def test_coursework_to_task_maps_turned_in_to_done():
    zone = ZoneInfo("Europe/Moscow")
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    course = ClassroomCourseSummary(
        id="869408708716",
        name="Calculus 1",
        section="DSBA 262",
        alternate_link="https://classroom.google.com/c/ODY5NDA4NzA4NzE2",
    )
    work = {
        "id": "902061846857",
        "title": "HW12",
        "dueDate": {"year": 2026, "month": 12, "day": 16},
        "dueTime": {"hours": 20, "minutes": 59},
        "alternateLink": "https://classroom.google.com/c/ODY5NDA4NzA4NzE2/a/OTAyMDYxODQ2ODU3/details",
    }
    todo_task = coursework_to_task(course, work, "CREATED", zone, now)
    assert todo_task is not None
    assert todo_task.status == "todo"
    assert todo_task.course == "Calculus 1 (DSBA 262)"
    assert todo_task.due_at == datetime(2026, 12, 16, 23, 59, tzinfo=zone)
    assert todo_task.evidence[0].source_id == "google_classroom"

    done_task = coursework_to_task(course, work, "TURNED_IN", zone, now)
    assert done_task is not None
    assert done_task.status == "done"


def test_classroom_http_status_auth_and_dashboard_merge(tmp_path, freeze_clock, owner_client):
    freeze_clock(datetime(2026, 12, 10, 12, 0, tzinfo=UTC))
    settings = _settings(tmp_path)
    with TestClient(create_app(settings)) as api:
        st = api.get("/api/v1/integrations/classroom/status")
        assert st.status_code == 200
        body = st.json()
        assert body["configured"] is False
        assert body["connected"] is False
        assert body["redirect_uri"].endswith("/api/v1/integrations/classroom/callback")

        # Без OAuth client ID возвращает 503.
        auth = api.get("/api/v1/integrations/classroom/auth", follow_redirects=False)
        assert auth.status_code == 503

    configured = _settings(
        tmp_path,
        google_classroom_client_id="client-123.apps.googleusercontent.com",
        google_classroom_client_secret="secret-xyz",
    )
    zone = ZoneInfo(configured.timezone)
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    course = ClassroomCourseSummary(id="1", name="Calculus 1", section="262")
    task = coursework_to_task(
        course,
        {
            "id": "hw12",
            "title": "HW12",
            "dueDate": {"year": 2026, "month": 12, "day": 18},
        },
        "CREATED",
        zone,
        now,
    )
    assert task is not None
    save_classroom_tokens(
        configured,
        ClassroomTokens(access_token="tok", expires_at=9999999999.0, connected_at=now),
    )
    save_classroom_cache(
        configured,
        ClassroomCache(courses=[course], tasks=[task], last_synced_at=now),
    )

    with TestClient(create_app(configured)) as api:
        auth_ok = api.get("/api/v1/integrations/classroom/auth", follow_redirects=False)
        assert auth_ok.status_code == 302
        assert "accounts.google.com" in auth_ok.headers["location"]
        assert "classroom.courses.readonly" in auth_ok.headers["location"]

        dash = api.get("/api/v1/dashboard").json()
        assert any(t["id"] == task.id and t["title"] == "HW12" for t in dash["tasks"])
        src = next(s for s in dash["sources"] if s["id"] == "google_classroom")
        assert src["status"] == "connected"

        disc = api.post("/api/v1/integrations/classroom/disconnect")
        assert disc.status_code == 200
        assert disc.json()["connected"] is False


def test_one_broken_course_keeps_its_tasks_and_the_done_marks(tmp_path, monkeypatch, freeze_clock):
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    freeze_clock(now)
    settings = _settings(tmp_path)
    save_classroom_tokens(
        settings, ClassroomTokens(access_token="tok", expires_at=9999999999.0, connected_at=now)
    )
    broken: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if any(part in path for part in broken):
            return httpx.Response(500)
        if path.endswith("/courses"):
            courses = [{"id": "1", "name": "Матанализ"}, {"id": "2", "name": "Алгебра"}]
            return httpx.Response(200, json={"courses": courses})
        course = path.split("/courses/")[1].split("/")[0]
        if path.endswith("studentSubmissions"):
            done = [{"courseWorkId": f"w{course}", "state": "TURNED_IN"}]
            return httpx.Response(200, json={"studentSubmissions": done})
        due = {"year": 2026, "month": 12, "day": 18}
        work = [{"id": f"w{course}", "title": f"ДЗ {course}", "dueDate": due}]
        return httpx.Response(200, json={"courseWork": work})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        "app.services.google_classroom.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    assert asyncio.run(sync_google_classroom(settings))["status"] == "connected"
    broken |= {"/courses/1/courseWork", "/courses/2/courseWork/-/studentSubmissions"}
    assert asyncio.run(sync_google_classroom(settings))["status"] == "partial"
    cache = load_classroom_cache(settings)
    assert {t.title: t.status for t in cache.tasks} == {"ДЗ 1": "done", "ДЗ 2": "done"}
    assert "Матанализ" in cache.last_error


def test_html_answer_from_google_is_an_error_not_an_empty_list(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    connected = datetime(2026, 12, 10, tzinfo=UTC)
    save_classroom_tokens(
        settings,
        ClassroomTokens(access_token="tok", expires_at=9999999999.0, connected_at=connected),
    )
    page = httpx.MockTransport(lambda request: httpx.Response(200, text="<html>Sign in</html>"))
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        "app.services.google_classroom.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=page, **kwargs),
    )
    with pytest.raises(ClassroomError) as error:
        asyncio.run(sync_google_classroom(settings))
    assert error.value.code == "classroom_invalid_response"
