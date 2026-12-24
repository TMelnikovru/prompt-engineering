"""Обновление профиля Вики ФКН: перенос срока виден, сбой не стирает прошлые данные."""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.schemas import Material
from app.config import Settings
from app.connectors.wiki_course import parse_course_page_html
from app.connectors.wiki_study import WikiSelection, WikiStudyError
from app.main import create_app
from app.services import wiki_study
from app.services.ingestion import SyncBusy
from app.services.wiki_study import (
    build_wiki_study_curriculum,
    clear_wiki_study_cache,
    sync_wiki_profile,
    wiki_study_grading,
    wiki_study_snapshot,
)
from tests.test_wiki_study import CATALOG_HTML

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
SELECTION = WikiSelection(program="pad", year=1, group="262", subjects=[])
CPP = "C++ Programming Language DSBA 2026/2027"
CALC = "Calculus 1 DSBA 2026/2027"


def course(deadline: str) -> str:
    return (
        "<table><tr><th>Contest</th><th>Deadline</th></tr>"
        f"<tr><td>Contest 6</td><td>{deadline}</td></tr></table>"
        "<h2>Grading</h2><p>Final = 0.4 * HW + 0.6 * Exam</p>"
    )


@pytest.fixture
def wiki(monkeypatch, freeze_clock):
    """Вики из словаря страниц; пустое значение — страница не открылась."""
    clear_wiki_study_cache()
    freeze_clock(NOW)
    pages = {
        "Wiki ФКН": CATALOG_HTML,
        CPP: course("13.12.2026 23:59"),
        CALC: course("15.12.2026"),
        "LAaG DSBA 2026/2027": "<p>LAaG</p>",
        "Discrete Mathematics 1 DSBA 2026/2027": "<p>DM</p>",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page", "")
        if not pages.get(page):
            return httpx.Response(503)
        return httpx.Response(200, json={"parse": {"title": page, "text": pages[page]}})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        "app.connectors.wiki_study.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    yield pages
    clear_wiki_study_cache()


def sync(settings=None):
    # Кеш страниц живёт минуты; следующая синхронизация в тесте читает Вики заново.
    wiki_study._PAGE_CACHE.clear()
    settings = settings or Settings(_env_file=None)
    return asyncio.run(sync_wiki_profile(None, settings, SELECTION, force=True))


def snapshot():
    return asyncio.run(wiki_study_snapshot(None, SELECTION.source_id))


def test_moved_deadline_shows_both_versions(wiki):
    sync()
    wiki[CPP] = course("16.12.2026 23:59")
    sync()
    task = next(t for t in snapshot()[0] if "C++" in t.course)
    assert task.due_at.day == 16
    assert task.previous_due_at.day == 13
    assert "13.12.2026 23:59 → 16.12.2026 23:59" in task.deadline_changed
    assert "13.12.2026" in task.evidence[1].quote
    # Следующее обновление без изменений не теряет отметку о переносе.
    sync()
    task = next(t for t in snapshot()[0] if "C++" in t.course)
    assert task.previous_due_at.day == 13 and len(task.evidence) == 2


def test_unavailable_page_keeps_its_course_and_updates_the_others(wiki):
    sync()
    wiki[CPP] = ""
    wiki[CALC] = course("17.12.2026")
    assert sync()["status"] == "partial"
    tasks, materials, source = snapshot()
    assert sorted((t.due_at or t.due_date).day for t in tasks) == [13, 17]
    assert any("C++" in m.course for m in materials)
    assert source.status == "partial" and "C++" in source.error_message


def test_total_failure_is_reported_as_stale_not_as_fresh(wiki, freeze_clock):
    sync()
    for title in list(wiki):
        if title != "Wiki ФКН":
            wiki[title] = ""
    freeze_clock(NOW + timedelta(minutes=10))
    assert sync()["status"] == "failed"
    tasks, _, source = snapshot()
    assert len(tasks) == 2
    assert source.status == "stale" and source.last_synced_at == NOW


def test_old_data_is_marked_even_without_errors(wiki, freeze_clock):
    sync()
    freeze_clock(NOW + timedelta(hours=5))
    assert snapshot()[2].status == "stale"


def test_first_failure_does_not_create_an_empty_profile(wiki):
    for title in list(wiki):
        if title != "Wiki ФКН":
            wiki[title] = ""
    assert sync()["status"] == "failed"
    assert snapshot() == ([], [], None)


def test_unknown_subgroup_is_rejected(wiki):
    broken = SELECTION.model_copy(update={"sub": "9"})
    with pytest.raises(WikiStudyError):
        asyncio.run(sync_wiki_profile(None, Settings(_env_file=None), broken))


def test_grading_formula_comes_with_a_quote(wiki):
    sync()
    grading = asyncio.run(wiki_study_grading(None, SELECTION.source_id))
    assert [g.formulas[0].formula for g in grading] == ["Final = 0.4 * HW + 0.6 * Exam"] * 2


def test_study_advice_changes_daily_and_starts_with_the_latest_lecture(freeze_clock):

    materials = [
        Material(
            id=f"{name}{n}",
            title=f"Лекция {n}",
            course=name,
            source_id="wiki",
            url=f"https://wiki.cs.hse.ru/{name}{n}",
            fetched_at=NOW,
        )
        for name in ("А", "Б", "В", "Г")
        for n in (1, 2, 10)
    ]
    freeze_clock(NOW)
    today = build_wiki_study_curriculum(materials, [], "wiki:x")
    freeze_clock(NOW + timedelta(days=1))
    tomorrow = build_wiki_study_curriculum(materials, [], "wiki:x")
    assert [t.course for t in today] != [t.course for t in tomorrow]
    assert today[0].materials[0].endswith("10")
    # Отметка «Готово» держится за идентификатор, поэтому он не зависит от дня.
    shared = {t.course: t.id for t in today}
    assert all(shared.get(t.course, t.id) == t.id for t in tomorrow)


def test_unreadable_page_does_not_take_the_other_courses(wiki, monkeypatch):
    real = parse_course_page_html

    def parse(html, **kwargs):
        if kwargs["course_name"].startswith("Calculus"):
            raise IndexError("необычная таблица")
        return real(html, **kwargs)

    monkeypatch.setattr("app.connectors.wiki_study.parse_course_page_html", parse)
    result = asyncio.run(sync_wiki_profile(None, Settings(_env_file=None), SELECTION))
    assert result["status"] == "partial"
    assert [item["code"] for item in result["errors"]] == ["wiki_page_unreadable"]
    tasks, _, source = asyncio.run(wiki_study_snapshot(None, SELECTION.source_id))
    assert any(task.title == "Contest 6" for task in tasks)
    assert source.status == "partial" and "Calculus" in source.error_message


def test_one_address_opens_a_ready_group_any_number_of_times(wiki):
    settings = Settings(_env_file=None, demo_mode=False, local_auto_refresh=False)
    body = {"program": "pad", "year": 1, "group": "262", "sub": "", "subjects": []}
    with TestClient(create_app(settings)) as api:
        answers = [api.post("/api/v1/integrations/wiki/profile/sync", json=body) for _ in range(80)]
    assert {answer.status_code for answer in answers} == {200}
    assert not answers[0].json()["cached"] and answers[-1].json()["cached"]


def test_group_being_saved_by_another_request_is_still_ready(wiki, monkeypatch):
    @asynccontextmanager
    async def busy(database, name):
        assert SELECTION.source_id in name, "Замок свой у каждой группы"
        raise SyncBusy
        yield

    monkeypatch.setattr(wiki_study, "ingestion_lock", busy)
    result = asyncio.run(sync_wiki_profile(object(), Settings(_env_file=None), SELECTION))
    assert result["status"] == "success" and result["created"]
    tasks, _, _ = asyncio.run(wiki_study_snapshot(None, SELECTION.source_id))
    assert tasks
