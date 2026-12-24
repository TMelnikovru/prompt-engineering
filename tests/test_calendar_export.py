from datetime import UTC, date, datetime

from fastapi.testclient import TestClient

from app.api.schemas import Evidence, Task
from app.config import Settings
from app.main import create_app
from app.services.calendar_export import tasks_to_ics

NOW = datetime(2026, 12, 25, 9, tzinfo=UTC)


def make(task_id="t1", **fields):
    values = {
        "title": "Листок 5",
        "course": "Calculus 1 (modules 1-4)",
        "priority": "high",
        "evidence": [Evidence(source_id="wiki", title="Вики", quote="Срок: 13.01, сдавать; очно")],
        **fields,
    }
    return Task(id=task_id, **values)


def lines(*tasks):
    text = tasks_to_ics(tasks, name="ВАСЯ: сроки", now=NOW)
    assert text.endswith("END:VCALENDAR\r\n")
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    return text.replace("\r\n ", "").split("\r\n")


def test_date_without_time_is_an_all_day_event():
    feed = lines(make(due_date=date(2027, 1, 13)))
    assert "DTSTART;VALUE=DATE:20270113" in feed
    assert "DTEND;VALUE=DATE:20270114" in feed
    description = next(line for line in feed if line.startswith("DESCRIPTION:Время"))
    assert "Время сдачи в источнике не указано." in description
    assert "Срок: 13.01\\, сдавать\\; очно" in description


def test_exact_time_is_written_in_utc_with_two_reminders():
    feed = lines(make(due_at=datetime.fromisoformat("2026-12-27T20:00:00+03:00")))
    assert "DTSTART:20261227T170000Z" in feed
    assert [line for line in feed if line.startswith("TRIGGER")] == [
        "TRIGGER:-PT24H",
        "TRIGGER:-PT3H",
    ]


def test_titles_are_readable_and_an_exam_is_not_handed_in():
    due = date(2027, 1, 13)
    feed = lines(make(due_date=due), make("t2", title="Коллоквиум", kind="exam", due_date=due))
    assert "SUMMARY:Сдать: Листок 5 (Calculus 1)" in feed
    assert "SUMMARY:Коллоквиум (Calculus 1)" in feed


def test_finished_and_undated_tasks_are_left_out():
    feed = lines(make(), make("t2", status="done", due_date=date(2027, 1, 13)))
    assert "BEGIN:VEVENT" not in feed


def test_feed_route_rejects_personal_and_unknown_sources():
    with TestClient(create_app(Settings(_env_file=None))) as api:
        assert api.get("/api/v1/calendar.ics?source_id=mail").status_code == 422
        missing = api.get("/api/v1/calendar.ics?source_id=wiki:" + "0" * 32)
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "calendar_not_found"
