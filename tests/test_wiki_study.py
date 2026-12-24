from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.connectors.wiki_study import (
    WikiSelection,
    parse_course_page_html,
    parse_wiki_catalog_html,
    parse_wiki_deadline,
)
from app.main import create_app
from app.services.wiki_study import clear_wiki_study_cache

MSK = ZoneInfo("Europe/Moscow")
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)

CATALOG_HTML = """
<h2><span id="bachelors">Курсы за 2026/27 учебный год</span></h2>
<table class="wikitable courses">
  <tr><th>1 курс</th><th>2 курс</th><th>3 курс</th><th>4 курс</th></tr>
  <tr><td colspan="4"><span id="DSBA">ПАД</span></td></tr>
  <tr>
    <td>
      <a href="/C%2B%2B_Programming_Language_DSBA_2026/2027">C++ Programming (m1-2)</a>
      <a href="/LAaG_DSBA_2026/2027">Linear Algebra and Geometry (modules 1-4)</a>
      <a href="/Discrete_Mathematics_1_DSBA_2026/2027">Discrete Mathematics 1 (modules 1-3)</a>
      <a href="/Calculus_1_DSBA_2026/2027">Calculus 1 (modules 1-4)</a>
      <a class="new" href="/index.php?title=Missing&amp;redlink=1">Not Created Yet</a>
    </td>
    <td><a href="/Algorithms_2_DSBA_2026/2027">Algorithms 2</a></td>
    <td></td>
    <td></td>
  </tr>
  <tr><td colspan="4"><span id="AMI">ПМИ</span></td></tr>
  <tr>
    <td><a href="/Algebra_PMI_2026/2027">Алгебра (ПМИ)</a></td>
    <td></td><td></td><td></td>
  </tr>
</table>
"""

CPP_HTML = """
<h2>Contests</h2>
<table class="wikitable">
  <tr><th>Contest</th><th>Deadline</th></tr>
  <tr><td><a href="https://official.contest.yandex.ru/contest/1/">Contest 1</a></td>
      <td>10.09.2026 23:59</td></tr>
  <tr><td><a href="https://official.contest.yandex.ru/contest/6/">Contest 6</a></td>
      <td>13.12.2026 23:59</td></tr>
</table>
<h2>Labs</h2>
<table class="wikitable">
  <tr><th>Lab</th><th>Deadline</th></tr>
  <tr><td><a href="https://dropbox.com/lab4.pdf">Lab 4</a></td><td>08.12.2026 23:59</td></tr>
  <tr><td>[ Lab 666]</td><td>XX.XX.2026 23:59</td></tr>
</table>
<h2>Grades</h2>
<p>Results in <a href="https://docs.google.com/spreadsheets/d/abc/edit">This link</a>.</p>
"""

DM1_HTML = """
<h2>Homework</h2>
<table class="wikitable">
  <tr><th>Home problem set</th><th colspan="3">Deadline</th></tr>
  <tr><th></th><th>261</th><th>262</th><th>263</th></tr>
    <tr><td><a href="https://drive.google.com/file/d/hw1/view">HW1a</a></td>
        <td>Sep 17</td><td>Sep 22</td><td>Sep 22</td></tr>
    <tr><td><a href="https://drive.google.com/file/d/hw2b/view">HW2b</a></td>
        <td>Dec 9</td><td>Dec 6</td><td>Dec 8</td></tr>
    <tr><td><a href="https://drive.google.com/file/d/hw2c/view">HW2c</a></td>
        <td></td><td>Dec 20</td><td>Jan 12</td></tr>
</table>
"""

CALC_HTML = """
<h2>Homework submission</h2>
<table class="wikitable">
  <tr>
    <th>Links</th>
    <th><a href="https://classroom.google.com/c/grp261">Group 261</a></th>
    <th><a href="https://classroom.google.com/c/grp262">Group 262</a></th>
    <th><a href="https://classroom.google.com/c/grp263">Group 263</a></th>
  </tr>
</table>
<h2>Course Materials</h2>
<p><a href="https://drive.google.com/drive/folders/calc">google disk</a></p>
"""


def test_wiki_catalog_parses_pad_and_skips_redlinks():
    catalog = parse_wiki_catalog_html(CATALOG_HTML, "https://wiki.cs.hse.ru/")
    assert catalog.academic_year == "2026/2027"
    assert [p.id for p in catalog.programs] == ["pad", "ami"]
    pad = catalog.programs[0]
    assert pad.name == "ПАД"
    assert "Прикладной анализ данных" in pad.title
    year1 = pad.years[0]
    assert year1.year == 1
    assert "261" in year1.groups and "267" in year1.groups
    assert len(year1.subjects) == 4  # redlink пропущен
    assert "Not Created Yet" not in year1.names.values()


def test_group_filtering_returns_only_selected_group_deadlines_and_classroom():
    dm_261 = parse_course_page_html(
        DM1_HTML,
        course_name="Discrete Mathematics 1",
        subject_id="dm1",
        page_url="https://wiki.cs.hse.ru/Discrete_Mathematics_1_DSBA_2026/2027",
        base_url="https://wiki.cs.hse.ru/",
        source_id="wiki:" + "1" * 32,
        group="261",
        academic_year="2026/2027",
        zone=MSK,
        fetched_at=NOW,
    )
    dm_262 = parse_course_page_html(
        DM1_HTML,
        course_name="Discrete Mathematics 1",
        subject_id="dm1",
        page_url="https://wiki.cs.hse.ru/Discrete_Mathematics_1_DSBA_2026/2027",
        base_url="https://wiki.cs.hse.ru/",
        source_id="wiki:" + "2" * 32,
        group="262",
        academic_year="2026/2027",
        zone=MSK,
        fetched_at=NOW,
    )
    titles_261 = [
        r.attributes["facts"]["title"] for r in dm_261 if r.attributes["kind"] == "deadline"
    ]
    titles_262 = [
        r.attributes["facts"]["title"] for r in dm_262 if r.attributes["kind"] == "deadline"
    ]
    # Просроченное >1 дня отсекается: у 261 остаётся вчерашний HW2b (Dec 9),
    # у 262 — только предстоящий HW2c (Dec 20; Dec 6 старше 1 дня и убран).
    assert titles_261 == ["HW2b"]
    assert titles_262 == ["HW2c"]

    calc_261 = parse_course_page_html(
        CALC_HTML,
        course_name="Calculus 1",
        subject_id="calc1",
        page_url="https://wiki.cs.hse.ru/Calculus_1_DSBA_2026/2027",
        base_url="https://wiki.cs.hse.ru/",
        source_id="wiki:" + "1" * 32,
        group="261",
        academic_year="2026/2027",
        zone=MSK,
        fetched_at=NOW,
    )
    urls_261 = {r.url for r in calc_261}
    assert "https://classroom.google.com/c/grp261" in urls_261
    assert "https://classroom.google.com/c/grp262" not in urls_261
    assert "https://classroom.google.com/c/grp263" not in urls_261


def test_common_deadline_table_skips_placeholders_and_stale_tasks():
    recs = parse_course_page_html(
        CPP_HTML,
        course_name="C++",
        subject_id="cpp",
        page_url="https://wiki.cs.hse.ru/C++",
        base_url="https://wiki.cs.hse.ru/",
        source_id="wiki:" + "a" * 32,
        group="261",
        academic_year="2026/2027",
        zone=MSK,
        fetched_at=NOW,
    )
    deadlines = [r.attributes["facts"] for r in recs if r.attributes["kind"] == "deadline"]
    titles = [d["title"] for d in deadlines]
    # Contest 1 (сен), Lab 4 (8 дек — старше 1 дня) и Lab 666 (XX.XX) отфильтрованы.
    assert titles == ["Contest 6"]
    assert deadlines[0]["due_at"] == "2026-12-13T23:59:00+03:00"
    assert deadlines[0]["due_date"] is None


def test_parse_wiki_deadline_preserves_date_only_precision():
    due_at, due_date, raw = parse_wiki_deadline("Dec 20", "2026/2027", MSK)
    assert due_at is None and str(due_date) == "2026-12-20" and raw == "Dec 20"
    due_at2, due_date2, _ = parse_wiki_deadline("13.01.27", "2026/2027", MSK)
    assert due_at2 is None and str(due_date2) == "2027-01-13"
    assert parse_wiki_deadline("XX.XX.2026 23:59", "2026/2027", MSK) == (None, None, None)


def test_login_and_dashboard_work_without_database_using_wiki_fkn(monkeypatch, freeze_clock):
    freeze_clock(NOW)
    clear_wiki_study_cache()
    pages = {
        "Wiki ФКН": CATALOG_HTML,
        "C++ Programming Language DSBA 2026/2027": CPP_HTML,
        "Discrete Mathematics 1 DSBA 2026/2027": DM1_HTML,
        "Calculus 1 DSBA 2026/2027": CALC_HTML,
        "Linear Algebra and Geometry DSBA 2026/2027": "<p>LAaG</p>",
        "LAaG DSBA 2026/2027": "<p>LAaG</p>",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page", "")
        html = pages.get(page)
        if html is None:
            return httpx.Response(200, json={"error": {"code": "missingtitle"}})
        return httpx.Response(200, json={"parse": {"title": page, "text": html}})

    real_client = httpx.AsyncClient

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr("app.connectors.wiki_study.httpx.AsyncClient", mock_client)

    settings = Settings(_env_file=None, demo_mode=False, fake_data_enabled=False, database_url=None)
    with TestClient(create_app(settings)) as api:
        cat_res = api.get("/api/v1/integrations/wiki/catalog")
        assert cat_res.status_code == 200
        cat = cat_res.json()
        assert cat["programs"][0]["id"] == "pad"
        assert cat["programs"][0]["name"] == "ПАД"

        sync_res = api.post(
            "/api/v1/integrations/wiki/profile/sync",
            json={"program": "pad", "year": 1, "group": "262", "sub": "", "subjects": []},
        )
        assert sync_res.status_code == 200
        source_id = sync_res.json()["source_id"]
        assert source_id.startswith("wiki:")

        dash_res = api.get(f"/api/v1/dashboard?wiki_source_id={source_id}")
        assert dash_res.status_code == 200
        dash = dash_res.json()
        assert dash["meta"]["mode"] == "live"
        assert any(t["title"] == "Contest 6" for t in dash["tasks"])
        assert any(t["title"] == "HW2c" for t in dash["tasks"])
        assert any("grp262" in m["url"] for m in dash["materials"])
        assert not any("grp261" in m["url"] for m in dash["materials"])
        wiki_source = next(s for s in dash["sources"] if s["id"] == "wiki")
        assert wiki_source["status"] == "connected"
        assert "ПАД" in wiki_source["name"]
        # Никакого стороннего DSBA Online в списке источников.
        assert not any(s["id"] == "dsba" for s in dash["sources"])


def test_selection_normalizes_legacy_dsba_id_to_pad():
    sel = WikiSelection(program="dsba", year=1, group="261")
    assert sel.program == "pad"
    assert sel.source_id.startswith("wiki:")


def test_program_without_deadlines_gets_daily_study_curriculum(monkeypatch):
    clear_wiki_study_cache()
    pages = {
        "Wiki ФКН": CATALOG_HTML,
        "Algebra PMI 2026/2027": (
            "<h2>Course Materials</h2>"
            "<p><a href='https://drive.google.com/drive/folders/pmi'>Лекции</a></p>"
        ),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page", "")
        html = pages.get(page)
        if html is None:
            return httpx.Response(200, json={"error": {"code": "missingtitle"}})
        return httpx.Response(200, json={"parse": {"title": page, "text": html}})

    real_client = httpx.AsyncClient

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr("app.connectors.wiki_study.httpx.AsyncClient", mock_client)

    settings = Settings(_env_file=None, demo_mode=False, fake_data_enabled=False, database_url=None)
    with TestClient(create_app(settings)) as api:
        sync_res = api.post(
            "/api/v1/integrations/wiki/profile/sync",
            json={"program": "ami", "year": 1, "group": "261", "sub": "", "subjects": []},
        )
        assert sync_res.status_code == 200
        sid = sync_res.json()["source_id"]
        dash = api.get(f"/api/v1/dashboard?wiki_source_id={sid}").json()
        # Даже без таблицы дедлайнов студент ПМИ получает учебный блок в плане дня.
        assert dash["meta"]["mode"] == "live"
        assert dash["tasks"]
        assert dash["plan"]["blocks"]
        assert dash["tasks"][0]["title"] == "Разобрать материалы курса"


def test_local_persistence_survives_restart_without_database(monkeypatch, tmp_path, freeze_clock):
    freeze_clock(NOW)
    from app.services.wiki_study import load_persisted_profiles

    clear_wiki_study_cache()
    pages = {
        "Wiki ФКН": CATALOG_HTML,
        "C++ Programming Language DSBA 2026/2027": CPP_HTML,
        "Discrete Mathematics 1 DSBA 2026/2027": DM1_HTML,
        "Calculus 1 DSBA 2026/2027": CALC_HTML,
        "LAaG DSBA 2026/2027": "<p>LAaG</p>",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page", "")
        html = pages.get(page)
        if html is None:
            return httpx.Response(200, json={"error": {"code": "missingtitle"}})
        return httpx.Response(200, json={"parse": {"title": page, "text": html}})

    real_client = httpx.AsyncClient

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr("app.connectors.wiki_study.httpx.AsyncClient", mock_client)

    settings = Settings(
        _env_file=None,
        demo_mode=False,
        fake_data_enabled=False,
        database_url=None,
        local_data_dir=tmp_path,
        local_persistence=True,
        local_auto_refresh=False,
    )
    with TestClient(create_app(settings)) as api:
        sync_res = api.post(
            "/api/v1/integrations/wiki/profile/sync",
            json={"program": "pad", "year": 1, "group": "262", "sub": "", "subjects": []},
        )
        assert sync_res.status_code == 200
        sid = sync_res.json()["source_id"]

    assert (tmp_path / "wiki_profiles.json").is_file()
    # Имитируем полный перезапуск процесса: очищаем память и поднимаем приложение заново.
    clear_wiki_study_cache()
    assert load_persisted_profiles(settings) == 1
    with TestClient(create_app(settings)) as api:
        dash = api.get(f"/api/v1/dashboard?wiki_source_id={sid}").json()
        assert dash["meta"]["mode"] == "live"
        assert any(t["title"] == "Contest 6" for t in dash["tasks"])
        assert any(t["title"] == "HW2c" for t in dash["tasks"])


def test_course_materials_filter_personal_contacts_and_clean_generic_labels():
    html = """
    <h2>Course Materials</h2>
    <p>TA: <a href="https://t.me/fedor_ta">Fedor Simonenko</a></p>
    <p>Course <a href="https://t.me/dm_channel">Telegram channel</a></p>
    <h2>Lectures</h2>
    <p>Slides are <a href="https://drive.google.com/drive/folders/slides123">here</a>.</p>
    <p>Grades are <a href="https://docs.google.com/spreadsheets/d/grades123/edit">here</a>.</p>
    """
    recs = parse_course_page_html(
        html,
        course_name="Discrete Mathematics 1",
        subject_id="dm1",
        page_url="https://wiki.cs.hse.ru/DM1",
        base_url="https://wiki.cs.hse.ru/",
        source_id="wiki:" + "3" * 32,
        group="262",
        academic_year="2026/2027",
        zone=MSK,
        fetched_at=NOW,
    )
    titles = [r.title.split(" · ", 1)[-1] for r in recs if r.attributes["kind"] == "material"]
    assert "Fedor Simonenko" not in titles
    assert "here" not in titles
    assert "Telegram channel" in titles
    assert "Таблица оценок" in titles
    assert "Материалы курса (Google Drive)" in titles
