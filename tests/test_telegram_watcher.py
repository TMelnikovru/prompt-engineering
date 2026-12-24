import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.schemas import Dashboard, DashboardMeta, DayPlan, Evidence, Source, Task
from app.config import Settings
from app.connectors.telegram import TelegramError
from app.main import create_app
from app.services.telegram_watcher import (
    ExtractedAction,
    WatchedMessage,
    WatcherError,
    WatcherItem,
    WatcherState,
    _actions_to_watcher_items,
    _analyze_messages_into_state,
    _commit_scan,
    apply_watcher_to_dashboard,
    extract_actions_with_gemini,
    is_study_relevant_message,
    load_watcher_state,
    save_watcher_state,
    scan_telegram_watcher,
    set_watcher_item_status,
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


def _sample_dashboard(settings: Settings) -> Dashboard:
    zone = ZoneInfo(settings.timezone)
    now = datetime(2026, 12, 10, 12, 0, tzinfo=zone)
    return Dashboard(
        meta=DashboardMeta(
            mode="live", generated_at=now, timezone=settings.timezone, notice="test"
        ),
        sources=[
            Source(id="wiki", name="Вики ФКН", description="Вики", status="connected"),
            Source(
                id="telegram",
                name="Telegram (папка ВШЭ)",
                description="Чаты",
                status="not_connected",
            ),
        ],
        tasks=[
            Task(
                id="wiki-dm-cw2",
                title="Контрольная работа 2",
                course="Дискретная математика",
                priority="high",
                due_date=date(2026, 12, 12),
                evidence=[
                    Evidence(
                        source_id="wiki",
                        title="Вики ФКН: Дискретная математика",
                        quote="КР 2 — 12.12.2026",
                        url="https://wiki.cs.hse.ru/DM",
                    )
                ],
            )
        ],
        plan=DayPlan(date=date(2026, 12, 10), available_minutes=120, note=""),
        materials=[],
    )


def test_prefilter_separates_study_updates_from_chatter():
    chatter = WatchedMessage(
        message_id="1",
        chat_id="-1001",
        chat_name="Флудилка",
        text="Привет, кто идёт на обед? 😂",
        published_at="2026-12-10T10:00:00+03:00",
    )
    contest = WatchedMessage(
        message_id="2",
        chat_id="-1002",
        chat_name="C++ ПАД",
        text="Открылся контест 6 по C++! Дедлайн 15.12 в 23:59",
        published_at="2026-12-10T10:05:00+03:00",
        links=[{"url": "https://contest.yandex.ru/contest/99999/", "text": "Contest 6"}],
    )
    postpone = WatchedMessage(
        message_id="3",
        chat_id="-1003",
        chat_name="Дискретная математика",
        text="Коллеги, переносим КР 2 на следующую пятницу 18 декабря.",
        published_at="2026-12-10T10:10:00+03:00",
    )

    assert not is_study_relevant_message(chatter)
    assert is_study_relevant_message(contest)
    assert is_study_relevant_message(postpone)


def test_gemini_extractor_parses_new_contest_and_postponed_cw(tmp_path, monkeypatch):
    settings = _settings(tmp_path, gemini_api_key="test-gemini-key")
    zone = ZoneInfo(settings.timezone)
    now = datetime(2026, 12, 10, 12, 0, tzinfo=zone)
    dashboard = _sample_dashboard(settings)

    messages = [
        WatchedMessage(
            message_id="101",
            chat_id="-10010",
            chat_name="C++ ПАД 251",
            sender="Лектор C++",
            text=(
                "Выложил новый контест 6 по C++. Сдать до 15.12 23:59 "
                "https://contest.yandex.ru/contest/12345/"
            ),
            published_at="2026-12-10T11:00:00+03:00",
            url="https://t.me/cpp_hse/101",
            links=[{"url": "https://contest.yandex.ru/contest/12345/", "text": "Contest 6"}],
        ),
        WatchedMessage(
            message_id="202",
            chat_id="-10020",
            chat_name="ДМ 2026",
            sender="Лектор ДМ",
            text="Ребята, КР 2 по ДМ переносится с 12 декабря на 18 декабря.",
            published_at="2026-12-10T11:30:00+03:00",
            url="https://t.me/dm_hse/202",
        ),
    ]

    extracted_payload = {
        "items": [
            {
                "action": "add_task",
                "message_id": "-10010:101",
                "course": "C++",
                "title": "Контест 6 по C++",
                "priority": "high",
                "due_at": "2026-12-15T23:59:00+03:00",
                "due_date": None,
                "estimated_minutes": 90,
                "material_urls": ["https://contest.yandex.ru/contest/12345/"],
                "evidence_quote": "Выложил новый контест 6 по C++. Сдать до 15.12 23:59",
            },
            {
                "action": "update_deadline",
                "message_id": "-10020:202",
                "course": "Дискретная математика",
                "title": "Контрольная работа 2",
                "priority": "high",
                "due_at": None,
                "due_date": "2026-12-18",
                "target_task_id": "wiki-dm-cw2",
                "reason": "Лектор ДМ перенёс КР 2 на 18 декабря",
                "evidence_quote": "Ребята, КР 2 по ДМ переносится с 12 декабря на 18 декабря.",
            },
            {
                "action": "cancel_task",
                "message_id": "-10020:202",
                "course": "Дискретная математика",
                "title": "Контрольная работа 2",
                "evidence_quote": "КР 2 отменяется",
            },
        ]
    }
    gemini_json = {
        "candidates": [
            {"content": {"parts": [{"text": json.dumps(extracted_payload, ensure_ascii=False)}]}}
        ]
    }

    async def fake_post(self, url, headers=None, json=None):
        assert "gemini-2.5-flash:generateContent" in url
        assert headers["x-goog-api-key"] == "test-gemini-key"
        return httpx.Response(200, json=gemini_json, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    actions = asyncio.run(extract_actions_with_gemini(messages, dashboard.tasks, settings, now))
    # Третья находка ссылается на фразу, которой в сообщении нет.
    assert len(actions) == 2
    assert actions[0].action == "add_task"
    assert actions[0].due_at == "2026-12-15T23:59:00+03:00"
    assert actions[1].action == "update_deadline"
    assert actions[1].target_task_id == "wiki-dm-cw2"
    assert actions[1].due_date == "2026-12-18"
    assert actions[1].due_at is None


def test_reconcile_applies_new_task_postponement_and_dismiss_reverts(tmp_path, freeze_clock):
    settings = _settings(tmp_path)
    zone = ZoneInfo(settings.timezone)
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    freeze_clock(now)

    state = WatcherState(
        last_run_at=now,
        last_status="connected",
        items=[
            WatcherItem(
                id="item-cpp6",
                action="add_task",
                status="applied",
                chat_id="-10010",
                chat_name="C++ ПАД",
                sender="Лектор C++",
                message_id="101",
                message_url="https://t.me/cpp_hse/101",
                evidence_quote="Открыт контест 6 по C++ до 15.12 23:59",
                published_at=now,
                detected_at=now,
                course="C++",
                title="Контест 6 по C++",
                priority="high",
                due_at=datetime(2026, 12, 15, 23, 59, tzinfo=zone),
                material_urls=["https://contest.yandex.ru/contest/12345/"],
            ),
            WatcherItem(
                id="item-dm-move",
                action="update_deadline",
                status="applied",
                chat_id="-10020",
                chat_name="ДМ 2026",
                sender="Лектор ДМ",
                message_id="202",
                message_url="https://t.me/dm_hse/202",
                evidence_quote="КР 2 переносится на 18 декабря",
                published_at=now,
                detected_at=now,
                course="Дискретная математика",
                title="Контрольная работа 2",
                priority="high",
                due_date=date(2026, 12, 18),
                target_task_id="wiki-dm-cw2",
                reason="Лектор перенёс КР 2 на 18 декабря",
            ),
        ],
    )
    save_watcher_state(settings, state)

    dash = _sample_dashboard(settings)
    applied = apply_watcher_to_dashboard(dash, settings)
    assert applied == 2
    assert len(dash.tasks) == 2

    cpp_task = next(t for t in dash.tasks if t.id == "tg-watch:item-cpp6")
    assert cpp_task.watcher_item_id == "item-cpp6"
    assert cpp_task.watcher_action == "add_task"
    assert cpp_task.evidence[0].source_id == "telegram"
    assert cpp_task.evidence[0].url == "https://t.me/cpp_hse/101"

    dm_task = next(t for t in dash.tasks if t.id == "wiki-dm-cw2")
    assert dm_task.due_date == date(2026, 12, 18)
    assert dm_task.previous_due_date == date(2026, 12, 12)
    assert dm_task.watcher_item_id == "item-dm-move"
    assert dm_task.watcher_action == "update_deadline"
    assert "Telegram" in (dm_task.deadline_changed or "")

    # Отменяем перенос срока: задача должна вернуться к исходному дедлайну 12.12.
    assert set_watcher_item_status(settings, "item-dm-move", "dismissed") is not None
    dash_after = _sample_dashboard(settings)
    apply_watcher_to_dashboard(dash_after, settings)
    dm_reverted = next(t for t in dash_after.tasks if t.id == "wiki-dm-cw2")
    assert dm_reverted.due_date == date(2026, 12, 12)
    assert dm_reverted.watcher_item_id is None


def test_watcher_http_test_analyze_dismiss_and_restore(tmp_path, freeze_clock, owner_client):
    freeze_clock(datetime(2026, 12, 10, 12, 0, tzinfo=UTC))
    settings = _settings(tmp_path)
    with TestClient(create_app(settings)) as api:
        status_resp = api.get("/api/v1/telegram/watcher/status")
        assert status_resp.status_code == 200
        assert status_resp.json()["applied_items"] == []

        analyze = api.post(
            "/api/v1/telegram/watcher/test-analyze",
            json={
                "messages": [
                    {
                        "chat_name": "C++ ПАД",
                        "sender": "Преподаватель",
                        "text": "Выложил новый контест 7 по C++, сдать до 16.12.2026 23:59 https://contest.yandex.ru/contest/777/",
                    }
                ]
            },
        )
        assert analyze.status_code == 200
        body = analyze.json()
        assert body["created"] == 1
        item_id = body["items"][0]["id"]

        dash = api.get("/api/v1/dashboard").json()
        assert any(t["watcher_item_id"] == item_id for t in dash["tasks"])

        dismiss = api.post(f"/api/v1/telegram/watcher/items/{item_id}/dismiss")
        assert dismiss.status_code == 200
        assert dismiss.json()["item"]["status"] == "dismissed"

        dash_dismissed = api.get("/api/v1/dashboard").json()
        assert all(t.get("watcher_item_id") != item_id for t in dash_dismissed["tasks"])

        restore = api.post(f"/api/v1/telegram/watcher/items/{item_id}/restore")
        assert restore.status_code == 200
        assert restore.json()["item"]["status"] == "applied"

        dash_restored = api.get("/api/v1/dashboard").json()
        assert any(t["watcher_item_id"] == item_id for t in dash_restored["tasks"])


def _message(text: str, message_id: str = "1", chat_id: str = "-1", **extra) -> WatchedMessage:
    return WatchedMessage(
        message_id=message_id,
        chat_id=chat_id,
        chat_name=extra.pop("chat_name", "ДМ 2026"),
        text=text,
        published_at=extra.pop("published_at", "2026-12-08T11:00:00+03:00"),
        **extra,
    )


def _run(settings, state, messages, now):
    tasks = _sample_dashboard(settings).tasks
    asyncio.run(_analyze_messages_into_state(messages, tasks, settings, state, now))
    save_watcher_state(settings, state)
    dashboard = _sample_dashboard(settings)
    apply_watcher_to_dashboard(dashboard, settings)
    return dashboard.tasks


def test_rumour_of_cancellation_does_not_remove_a_real_exam(tmp_path, freeze_clock):
    settings, now = _settings(tmp_path), datetime(2026, 12, 10, 9, tzinfo=UTC)
    freeze_clock(now)
    [task] = _run(settings, WatcherState(), [_message("КР 2 по дм отменили, ура")], now)
    assert task.id == "wiki-dm-cw2"
    assert task.possibly_cancelled
    assert task.due_date == date(2026, 12, 12)
    assert [e.source_id for e in task.evidence] == ["wiki", "telegram"]


@pytest.mark.parametrize(
    ("text", "due"),
    [
        # Сообщение от вторника 8 декабря прочитано десятого.
        ("ДЗ 7 по дм сдать завтра", date(2026, 12, 9)),
        ("ДЗ 7 по дм сдать в пятницу", date(2026, 12, 11)),
        ("Дедлайн ДЗ 7 по дм перенесли с 12 декабря на 18 декабря", date(2026, 12, 18)),
    ],
)
def test_relative_and_moved_dates_are_read_from_the_message(tmp_path, freeze_clock, text, due):
    settings, now = _settings(tmp_path), datetime(2026, 12, 10, 9, tzinfo=UTC)
    freeze_clock(now)
    tasks = _run(settings, WatcherState(), [_message(text)], now)
    assert next(t for t in tasks if t.id.startswith("tg-watch:")).due_date == due
    # Контрольная 2 из Вики к ДЗ 7 отношения не имеет.
    assert next(t for t in tasks if t.id == "wiki-dm-cw2").deadline_changed is None


def test_edited_message_replaces_what_it_said_before(tmp_path, freeze_clock):
    settings, now = _settings(tmp_path), datetime(2026, 12, 10, 9, tzinfo=UTC)
    freeze_clock(now)
    state = WatcherState()
    _run(settings, state, [_message("Новое ДЗ 7 по дм до 15.12")], now)
    tasks = _run(settings, state, [_message("Новое ДЗ 8 по дм до 16.12")], now)
    assert [t.title for t in tasks if t.id.startswith("tg-watch:")] == ["Новое ДЗ 8 по дм до 16.12"]


def test_same_message_number_in_two_chats_keeps_its_own_source(tmp_path, freeze_clock):
    settings, now = _settings(tmp_path), datetime(2026, 12, 10, 9, tzinfo=UTC)
    freeze_clock(now)
    messages = [
        _message("Новое ДЗ 7 по дм до 15.12", url="https://t.me/dm/1"),
        _message(
            "Новый контест 4 по c++ до 16.12",
            chat_id="-2",
            chat_name="C++",
            url="https://t.me/cpp/1",
        ),
    ]
    tasks = _run(settings, WatcherState(), messages, now)
    found = {t.title[:10]: t.evidence[0].url for t in tasks if t.id.startswith("tg-watch:")}
    assert found == {"Новое ДЗ 7": "https://t.me/dm/1", "Новый конт": "https://t.me/cpp/1"}


def test_absurd_date_and_broken_link_do_not_stop_the_scan(tmp_path):
    settings, now = _settings(tmp_path), datetime(2026, 12, 10, 9, tzinfo=UTC)
    message = _message("ДЗ 9 http://[курс", links=[{"url": "http://[курс"}])
    action = ExtractedAction(
        action="add_task",
        message_id=message.key,
        title="ДЗ 9",
        due_at="9999-12-31T23:59:00-11:00",
        url="https://evil.example/login",
        evidence_quote="ДЗ 9",
    )
    [item] = _actions_to_watcher_items([action], {message.key: message}, settings, now, "gemini")
    assert (item.due_at, item.due_date, item.url, item.material_urls) == (None, None, None, [])


def test_decision_made_during_a_scan_survives_it(tmp_path):
    settings, now = _settings(tmp_path), datetime(2026, 12, 10, 9, tzinfo=UTC)
    item = WatcherItem(
        id="item",
        action="add_task",
        chat_id="-1",
        chat_name="ДМ",
        message_id="1",
        evidence_quote="ДЗ 7",
        detected_at=now,
        course="ДМ",
        title="ДЗ 7",
    )
    save_watcher_state(settings, WatcherState(items=[item]))
    scan_copy = load_watcher_state(settings)
    set_watcher_item_status(settings, "item", "dismissed")
    _commit_scan(settings, scan_copy)
    assert load_watcher_state(settings).items[0].status == "dismissed"


def test_lost_telegram_login_is_not_shown_as_a_fresh_update(tmp_path, monkeypatch, freeze_clock):
    settings = _settings(tmp_path, telegram_watcher_enabled=True)
    worked = datetime(2026, 12, 9, 9, tzinfo=UTC)
    state = WatcherState(last_status="connected", last_run_at=worked, watched_chats=[{"id": "1"}])
    save_watcher_state(settings, state)

    async def refuse(*args):
        raise TelegramError("telegram_authorization_required")

    monkeypatch.setattr("app.services.telegram_watcher._collect_telegram_messages", refuse)
    freeze_clock(worked + timedelta(days=1))
    # Чаты не читались сутки: даже до новой попытки данные уже не свежие.
    dashboard = _sample_dashboard(settings)
    apply_watcher_to_dashboard(dashboard, settings)
    assert dashboard.sources[1].status == "stale"

    with pytest.raises(WatcherError):
        asyncio.run(scan_telegram_watcher(None, settings))
    dashboard = _sample_dashboard(settings)
    apply_watcher_to_dashboard(dashboard, settings)
    card = dashboard.sources[1]
    assert card.status == "error" and card.error_message
    assert card.last_synced_at == worked, "Неудачная попытка — не обновление"
