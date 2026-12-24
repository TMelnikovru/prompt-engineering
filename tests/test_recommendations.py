import asyncio
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from telethon.tl import functions, types

from app.api.schemas import Source
from app.config import DEFAULT_HSE_PUBLIC_CHANNELS, Settings
from app.connectors.telegram import TelegramError, list_dialog_folders, resolve_folder_peers
from app.connectors.telegram_public import parse_channel_page
from app.main import create_app
from app.services.recommendations import (
    ChannelStatus,
    PostInput,
    build_recommendations_from_posts,
    clear_live_cache,
    deduplicate_events,
    extract_events_from_post,
    fetch_live_public_posts,
    score_and_rank_events,
    telegram_curriculum_tasks,
)

MSK = ZoneInfo("Europe/Moscow")
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=MSK)

FCS_DIGEST_HTML = """<html>
<div class="tgme_channel_info_header_title"><span>ФКН НИУ ВШЭ</span></div>
<div class="tgme_widget_message" data-post="fcs_hse/6200">
  <div class="tgme_widget_message_text">Дайджест мероприятий<br><br>
Семинары:<br>
➖➖➖➖<br>
🗂️ AIMF Lab «Неравенства Маркова, Чебышева, Чернова и энтропия»<br>
📆 Когда: 10 декабря в 13:30<br>
🐭 <a href="https://cs.hse.ru/csonline/announcements/1148463580.html"> </a><a href="https://cs.hse.ru/iai/aimf/announcements/1223630227.html">Подробнее</a><br><br>
🗂️ Математический семинар ФКН «Оценки максимального правдоподобия»<br>
📆 Когда: 11 декабря в 18:10<br>
🐭 <a href="https://cs.hse.ru/csonline/announcements/1148463580.html"> </a><a href="https://cs.hse.ru/announcements/1223641150.html">Подробнее</a><br><br>
Абитуриентам:<br>
➖➖➖➖➖<br>
🗂️ Зимняя школа по компьютерным наукам 2027<br>
📆 Дедлайн регистрации: 13 декабря<br>
🐭 <a href="https://www.hse.ru/winter/cs/">Подробнее</a>
  </div>
  <span class="tgme_widget_message_meta"><a class="tgme_widget_message_date">
    <time datetime="2026-12-07T10:26:37+00:00">13:26</time></a></span>
</div>
<div class="tgme_widget_message" data-post="fcs_hse/6203">
  <div class="tgme_widget_message_text">Новый год — новые образовательные программы ФКН<br><br>
📌 Программы по искусственному интеллекту:<br>
➖«Промпт-инженерия: нейросети для человека»<br>
Старт: 10 февраля<br>
↩️ <a href="https://www.hse.ru/edu/dpo/1019520835?utm_source=tg&amp;utm_medium=soc">Подробнее</a><br><br>
➖«Основы ИИ-агентов для автоматизации процессов»<br>
Старт: 15 февраля<br>
↩️ <a href="https://www.hse.ru/edu/dpo/1113913545?utm_source=tg&amp;utm_medium=soc">Подробнее</a>
  </div>
  <span class="tgme_widget_message_meta"><a class="tgme_widget_message_date">
    <time datetime="2026-12-08T09:03:01+00:00">12:03</time></a></span>
</div>
</html>"""

FCS_LIFE_HTML = """<html>
<div class="tgme_channel_info_header_title"><span>ФКН внеучебка</span></div>
<div class="tgme_widget_message" data-post="fcs_life/415">
  <div class="tgme_widget_message_text">Первенство ФКН по дартсу<br><br>
Приглашаем студентов проверить свою меткость. В истории факультета турнир проводится впервые.<br>
📆 Когда: 13 декабря, 11:00<br>
🗺️ Где: Армянский переулок, д.4, стр.2<br>
🐭 <a href="https://cs.hse.ru/abitur/polls/1218045211.html">Регистрация</a> до 10 декабря.
  </div>
  <span class="tgme_widget_message_meta"><a class="tgme_widget_message_date">
    <time datetime="2026-11-21T14:03:45+00:00">17:03</time></a></span>
</div>
<div class="tgme_widget_message" data-post="fcs_life/417">
  <div class="tgme_widget_message_text">Создаем новогодний вайб на Квизе компьютерных наук!<br><br>
⚪️12.12 (суббота), 17:00<br>
⚪️Старая Басманная, 21/4, Актовый зал<br>
⚪️ <a href="https://www.hse.ru/polls/1218045023.html">РЕГИСТРАЦИЯ</a> до 10.12 включительно
  </div>
  <span class="tgme_widget_message_meta"><a class="tgme_widget_message_date">
    <time datetime="2026-11-24T16:02:58+00:00">19:02</time></a></span>
</div>
<div class="tgme_widget_message" data-post="fcs_life/422">
  <div class="tgme_widget_message_text">Встречайте новый дайджест мероприятий!<br><br>
📌 Лекция «Принципы математичности»<br>
🎙️Андрей Гаврилюк<br>
10.12.2026<br>
<a href="https://t.me/olimpfak/416">Подробнее</a><br><br>
📌 Открытая встреча участников менторской программы ФКН<br>
09.12.2016<br>
<a href="https://t.me/fcs_life/418">Подробнее</a>
  </div>
  <span class="tgme_widget_message_meta"><a class="tgme_widget_message_date">
    <time datetime="2026-11-30T15:00:03+00:00">18:00</time></a></span>
</div>
<div class="tgme_widget_message" data-post="fcs_life/423">
  <div class="tgme_widget_message_text">Сессия сессией, а подарки по расписанию!<br>
Как стать участником розыгрыша 10 новогодних подарочных наборов? Нажать кнопку «Хочу подарок!».<br>
📆 15 декабря в 18:00 определим счастливчиков.
  </div>
  <span class="tgme_widget_message_meta"><a class="tgme_widget_message_date">
    <time datetime="2026-12-01T09:15:01+00:00">12:15</time></a></span>
</div>
</html>"""


def _records_to_posts(html: str, channel: str) -> list[PostInput]:
    _, records, _ = parse_channel_page(html, channel, NOW.astimezone(UTC))
    posts = []
    for rec in records:
        line_links = {
            int(k): v
            for k, v in (rec.attributes.get("line_links") or {}).items()
            if str(k).isdigit()
        }
        posts.append(
            PostInput(
                external_id=rec.external_id,
                source_id=rec.source_id,
                channel_id=rec.attributes["chat_id"],
                channel_title=rec.attributes["chat_title"],
                url=rec.url,
                text=rec.text,
                published_at=rec.published_at,
                links=rec.links,
                line_links=line_links,
            )
        )
    return posts


def test_default_public_channels_include_fcs_hse_and_fcs_life():
    settings = Settings(_env_file=None)
    assert "@fcs_hse" in settings.telegram_public_channels
    assert "@fcs_life" in settings.telegram_public_channels
    assert list(DEFAULT_HSE_PUBLIC_CHANNELS) == settings.telegram_public_channels


def test_extracts_all_seminars_and_courses_from_fcs_digests_with_exact_links():
    posts = _records_to_posts(FCS_DIGEST_HTML, "fcs_hse")
    events = [ev for post in posts for ev in extract_events_from_post(post, MSK)]
    by_title = {ev.title: ev for ev in events}

    assert len(events) == 5

    aimf = by_title["Неравенства Маркова, Чебышева, Чернова и энтропия"]
    assert aimf.category == "lecture"
    assert aimf.organizer == "AIMF Lab"
    assert aimf.starts_at == datetime(2026, 12, 10, 13, 30, tzinfo=MSK)
    assert aimf.start_date is None
    assert aimf.details_url == "https://cs.hse.ru/iai/aimf/announcements/1223630227.html"
    assert "Математика" in aimf.topics
    assert aimf.is_from_digest is True

    winter = by_title["Зимняя школа по компьютерным наукам 2027"]
    assert winter.category == "course"
    assert winter.starts_at is None
    assert winter.registration_deadline_date == date(2026, 12, 13)
    assert winter.details_url == "https://www.hse.ru/winter/cs/"

    prompt_course = by_title["Промпт-инженерия: нейросети для человека"]
    assert prompt_course.category == "course"
    assert prompt_course.start_date == date(2027, 2, 10)
    assert prompt_course.starts_at is None
    assert "&amp;" not in (prompt_course.details_url or "")
    assert "ИИ и ML" in prompt_course.topics
    assert (
        "Биоинформатика" not in prompt_course.topics
    )  # «инженерия» не должна срабатывать на «ген»

    agents_course = by_title["Основы ИИ-агентов для автоматизации процессов"]
    assert agents_course.start_date == date(2027, 2, 15)


def test_fcs_life_extracts_speaker_reg_deadline_location_and_skips_giveaways():
    posts = _records_to_posts(FCS_LIFE_HTML, "fcs_life")
    events = [ev for post in posts for ev in extract_events_from_post(post, MSK)]
    titles = [ev.title for ev in events]

    # Розыгрыш подарков должен быть отфильтрован.
    assert not any("подарк" in t.lower() or "сессия" in t.lower() for t in titles)

    darts = next(ev for ev in events if "дартс" in ev.title.lower())
    assert darts.category == "event"  # спортивное первенство — не хакатон
    assert darts.starts_at == datetime(2026, 12, 13, 11, 0, tzinfo=MSK)
    assert darts.registration_deadline_date == date(2026, 12, 10)
    assert darts.location == "Армянский переулок, д.4, стр.2"
    assert "ИИ и ML" not in darts.topics  # «истории» не должно срабатывать на «ИИ»

    quiz = next(ev for ev in events if "квиз" in ev.title.lower())
    assert quiz.category == "event"
    assert quiz.starts_at == datetime(2026, 12, 12, 17, 0, tzinfo=MSK)
    assert quiz.registration_deadline_date == date(2026, 12, 10)

    lecture = next(ev for ev in events if "математичности" in ev.title.lower())
    assert lecture.category == "lecture"
    assert lecture.speaker == "Андрей Гаврилюк"
    assert lecture.start_date == date(2026, 12, 10)
    assert lecture.details_url == "https://t.me/olimpfak/416"

    mentor = next(ev for ev in events if "менторск" in ev.title.lower())
    assert mentor.start_date == date(2026, 12, 9)  # опечатка 09.12.2016 исправлена на 2026


def test_deduplication_merges_cross_posts_without_collapsing_digest_items():
    posts = _records_to_posts(FCS_DIGEST_HTML, "fcs_hse")
    # Добавляем кросс-пост того же курса из другого канала.
    posts.append(
        PostInput(
            external_id="@cshsedpo:2027",
            source_id="telegram_channels",
            channel_id="@cshsedpo",
            channel_title="ЦНО ФКН",
            url="https://t.me/cshsedpo/2027",
            text=(
                "⏸️ Программы по искусственному интеллекту\n"
                "⏺️«Промпт-инженерия: нейросети для человека»\n"
                "Старт: 10 февраля 2027 года.\n"
                "🔗Подробнее о программе\n\n"
                "⏺️«Глубинное обучение»\n"
                "Старт: 16 января 2027 года.\n"
                "🔗Подробнее о программе"
            ),
            published_at=datetime(2026, 12, 7, 13, 0, tzinfo=UTC),
            links=[],
            line_links={
                3: [
                    {
                        "url": "https://www.hse.ru/edu/dpo/1019520835",
                        "text": "Подробнее о программе",
                    }
                ],
                7: [
                    {"url": "https://www.hse.ru/edu/dpo/555524434", "text": "Подробнее о программе"}
                ],
            },
        )
    )
    raw = [ev for post in posts for ev in extract_events_from_post(post, MSK)]
    deduped = deduplicate_events(raw, MSK)
    prompt_items = [ev for ev in deduped if "Промпт-инженерия" in ev.title]
    assert len(prompt_items) == 1
    assert "https://t.me/cshsedpo/2027" in prompt_items[0].also_in
    # Оба разных курса из одного поста сохраняются отдельно.
    assert any("Основы ИИ-агентов" in ev.title for ev in deduped)
    assert any("Глубинное обучение" in ev.title for ev in deduped)


def test_scoring_prioritizes_interests_and_soon_events():
    posts = _records_to_posts(FCS_DIGEST_HTML, "fcs_hse") + _records_to_posts(
        FCS_LIFE_HTML, "fcs_life"
    )
    raw = deduplicate_events([ev for p in posts for ev in extract_events_from_post(p, MSK)], MSK)

    ml_ranked = score_and_rank_events(raw, now=NOW, zone=MSK, interests=["ИИ и ML"])
    ml_course = next(ev for ev in ml_ranked if "Промпт-инженерия" in ev.title)
    assert any("ИИ и ML" in reason for reason in ml_course.reasons)

    math_ranked = score_and_rank_events(raw, now=NOW, zone=MSK, interests=["Математика"])
    assert math_ranked[0].category == "lecture"
    assert "Математика" in math_ranked[0].topics


def test_recommendations_api_validates_channels_and_serves_live_posts(monkeypatch, freeze_clock):
    freeze_clock(NOW)
    clear_live_cache()
    settings = Settings(
        _env_file=None,
        demo_mode=False,
        telegram_public_channels=["@fcs_hse"],
        telegram_recommendations_cache_seconds=0,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "/s/fcs_hse" in str(request.url):
            return httpx.Response(200, text=FCS_DIGEST_HTML)
        return httpx.Response(200, text="<html>Telegram</html>")

    async def fake_fetch(channels, cfg, *, force_refresh=False, now=None, client=None):
        mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            return await fetch_live_public_posts(
                channels, cfg, force_refresh=True, now=NOW.astimezone(UTC), client=mock_client
            )
        finally:
            await mock_client.aclose()

    monkeypatch.setattr("app.services.recommendations.fetch_live_public_posts", fake_fetch)

    with TestClient(create_app(settings)) as api:
        bad = api.get("/api/v1/recommendations?channels=https://t.me/+invite")
        assert bad.status_code == 400

        res = api.get("/api/v1/recommendations?interests=Математика&category=lecture")
        assert res.status_code == 200
        body = res.json()
        assert body["source_mode"] == "live_channels"
        assert body["channels"][0]["channel"] == "@fcs_hse"
        assert all(item["category"] == "lecture" for item in body["items"])
        assert len(body["items"]) == 2

        refreshed = api.post("/api/v1/recommendations/refresh")
        assert refreshed.status_code == 200
        assert refreshed.json()["total_extracted"] == 5


def test_build_recommendations_respects_days_ahead_filter():
    posts = _records_to_posts(FCS_DIGEST_HTML, "fcs_hse")
    statuses = [
        ChannelStatus(
            channel="@fcs_hse",
            title="ФКН НИУ ВШЭ",
            posts_count=len(posts),
            events_count=0,
            status="ok",
        )
    ]
    res = build_recommendations_from_posts(
        posts,
        statuses,
        settings=Settings(_env_file=None),
        source_mode="live_channels",
        days_ahead=7,
        now=NOW,
    )
    # Курсы на февраль (через 2 месяца) не попадают в горизонт 7 дней,
    # а семинары и дедлайн 13 дек — попадают.
    assert not any("Промпт-инженерия" in item.title for item in res.items)
    assert any("Неравенства Маркова" in item.title for item in res.items)
    assert any("Зимняя школа" in item.title for item in res.items)


def test_telegram_folder_resolution_finds_vsh_folder_and_excludes_peers():
    fcs = types.Channel(
        id=101,
        title="ФКН НИУ ВШЭ",
        photo=types.ChatPhotoEmpty(),
        date=datetime.now(UTC),
        username="fcs_hse",
        broadcast=True,
    )
    life = types.Channel(
        id=102,
        title="ФКН внеучебка",
        photo=types.ChatPhotoEmpty(),
        date=datetime.now(UTC),
        username="fcs_life",
        broadcast=True,
    )
    excluded = types.Channel(
        id=103,
        title="Архив",
        photo=types.ChatPhotoEmpty(),
        date=datetime.now(UTC),
        username="old_chat",
        broadcast=True,
    )

    class FakeFolderClient:
        async def __call__(self, request):
            assert isinstance(request, functions.messages.GetDialogFiltersRequest)
            return types.messages.DialogFilters(
                filters=[
                    types.DialogFilterDefault(),
                    types.DialogFilter(
                        id=2,
                        title=types.TextWithEntities(text="ВШЭ", entities=[]),
                        pinned_peers=[types.InputPeerChannel(101, 0)],
                        include_peers=[
                            types.InputPeerChannel(102, 0),
                            types.InputPeerChannel(103, 0),
                        ],
                        exclude_peers=[types.InputPeerChannel(103, 0)],
                    ),
                ]
            )

        async def get_entity(self, peer):
            return {101: fcs, 102: life, 103: excluded}[peer.channel_id]

    async def run():
        client = FakeFolderClient()
        folders = await list_dialog_folders(client)
        assert len(folders) == 1 and folders[0]["title"] == "ВШЭ"
        peers = await resolve_folder_peers(client, "вшэ")
        assert [p["ref"] for p in peers] == ["@fcs_hse", "@fcs_life"]
        with pytest.raises(TelegramError, match="telegram_folder_not_found"):
            await resolve_folder_peers(client, "Несуществующая")

    asyncio.run(run())


def test_chess_tournament_is_event_not_hackathon_and_same_day_quizzes_deduplicate():
    chess_post = PostInput(
        external_id="@fcs_hse:6174",
        source_id="telegram_channels",
        channel_id="@fcs_hse",
        channel_title="ФКН НИУ ВШЭ",
        url="https://t.me/fcs_hse/6174",
        text=(
            "Финал шахматного турнира F5\n"
            "Приглашаем зрителей и участников.\n"
            "📆 Когда: 10 декабря в 18:00\n"
            "🗺️ Где: Покровский бульвар, 11, пространство Яндекса ауд. R309"
        ),
        published_at=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
    )
    chess_events = extract_events_from_post(chess_post, MSK)
    assert len(chess_events) == 1
    assert chess_events[0].category == "event"
    assert "Карьера" not in chess_events[0].topics

    quiz_posts = _records_to_posts(FCS_LIFE_HTML, "fcs_life") + [
        PostInput(
            external_id="@fcs_life:999",
            source_id="telegram_channels",
            channel_id="@fcs_life",
            channel_title="ФКН внеучебка",
            url="https://t.me/fcs_life/999",
            text=(
                "Встречайте новый дайджест мероприятий!\n"
                "📌 4-ая игра 5-ого сезона Квиза компьютерных наук\n"
                "12.12.2026\n"
                "📌 Лекция «Теория чисел»\n"
                "15.12.2026"
            ),
            published_at=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
        )
    ]
    raw = [ev for p in quiz_posts for ev in extract_events_from_post(p, MSK)]
    deduped = deduplicate_events(raw, MSK)
    quizzes = [ev for ev in deduped if "квиз" in ev.title.lower()]
    assert len(quizzes) == 1
    assert quizzes[0].starts_at == datetime(2026, 12, 12, 17, 0, tzinfo=MSK)


def test_failed_channel_keeps_its_last_posts_and_says_so(monkeypatch, freeze_clock):
    clear_live_cache()
    settings = Settings(_env_file=None)
    broken = False

    def handler(request: httpx.Request) -> httpx.Response:
        if broken and "/s/fcs_hse" in str(request.url):
            return httpx.Response(503)
        return httpx.Response(200, text=FCS_DIGEST_HTML)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        "app.services.recommendations.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    monkeypatch.setattr("app.services.recommendations.MIN_REFRESH_SECONDS", 0)

    def load(minutes: int):
        freeze_clock(NOW + timedelta(minutes=minutes))
        channels = ["@fcs_hse", "@fcs_life"]
        return asyncio.run(fetch_live_public_posts(channels, settings, force_refresh=True))

    posts, _ = load(0)
    broken = True
    again, statuses = load(10)
    assert len(again) == len(posts)
    by_channel = {status.channel: status for status in statuses}
    assert by_channel["@fcs_hse"].status == "error"
    assert by_channel["@fcs_life"].status != "error"
    assert by_channel["@fcs_hse"].synced_at < by_channel["@fcs_life"].synced_at
    clear_live_cache()


def test_guest_cannot_flood_telegram_through_custom_channels(monkeypatch):
    clear_live_cache()

    async def no_posts(channels, settings, **_):
        return [], []

    monkeypatch.setattr("app.services.recommendations.fetch_live_public_posts", no_posts)
    with TestClient(create_app(Settings(_env_file=None, demo_mode=False))) as api:
        codes = [
            api.get(f"/api/v1/recommendations?channels=@channel_{n:03}").status_code
            for n in range(25)
        ]
    assert codes[0] == 200
    assert codes[-1] == 429


@pytest.mark.parametrize(
    ("mode", "status"), [("database", "stale"), ("live_channels", "connected")]
)
def test_saved_posts_do_not_hide_a_failed_update(monkeypatch, freeze_clock, mode, status):
    freeze_clock(NOW)
    settings = Settings(_env_file=None)
    posts = _records_to_posts(FCS_DIGEST_HTML, "@fcs_hse")
    channel = ChannelStatus(
        channel="@fcs_hse",
        title="ФКН",
        posts_count=len(posts),
        events_count=0,
        status="ok",
        synced_at=NOW,
    )

    async def answer(*args, **kwargs):
        return build_recommendations_from_posts(
            posts, [channel], settings=settings, source_mode=mode, now=NOW
        )

    monkeypatch.setattr("app.services.recommendations.get_recommendations", answer)
    old = NOW - timedelta(days=5)
    stored = Source(
        id="telegram_channels",
        name="Telegram-каналы",
        description="",
        status="stale",
        last_synced_at=old,
    )
    _, card = asyncio.run(telegram_curriculum_tasks(None, settings, now=NOW, stored=stored))
    assert card.status == status
    assert (card.last_synced_at == old) is (mode == "database")
