from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.google_classroom import (
    ClassroomCache,
    ClassroomCourseSummary,
    ClassroomTokens,
    coursework_to_task,
    parse_classroom_due,
    save_classroom_cache,
    save_classroom_tokens,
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
