"""Разбор страниц курсов: фрагменты повторяют настоящую разметку Вики ФКН."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from app.connectors.wiki_course import grade_formula, parse_course_page_html
from app.connectors.wiki_dates import find_dates

MSK = ZoneInfo("Europe/Moscow")
NOW = datetime(2026, 9, 2, 9, 0, tzinfo=UTC)


def parse(html: str, *, now: datetime = NOW, group: str = "", program: str = "ami"):
    return parse_course_page_html(
        html,
        course_name="Курс",
        subject_id="course",
        page_url="https://wiki.cs.hse.ru/Course",
        base_url="https://wiki.cs.hse.ru/",
        source_id="wiki:test",
        group=group,
        program=program,
        academic_year="2026/2027",
        zone=MSK,
        fetched_at=now,
    )


def facts(records, kind="deadline"):
    return [r.attributes["facts"] for r in records if r.attributes["kind"] == kind]


def test_yearless_dates_get_the_year_from_the_academic_year():
    html = """<table><tr><th>№</th><th>Дедлайн</th></tr>
      <tr><td>1</td><td>17.09</td></tr><tr><td>2</td><td>17 января</td></tr></table>"""
    found = facts(parse(html, now=datetime(2026, 9, 10, tzinfo=UTC)))
    assert [f["due_date"] for f in found] == ["2026-09-17", "2027-01-17"]
    # Время на странице не указано, значит, его нет и у нас.
    assert all(f["due_at"] is None for f in found)


def test_soft_and_hard_deadlines_stay_one_task_with_both_dates():
    html = """<p>Домашнее задание 1. Мягкий дедлайн 27 сентября, жесткий дедлайн 4 октября</p>"""
    [before] = facts(parse(html))
    assert before["title"] == "Домашнее задание 1"
    assert before["due_date"] == "2026-09-27"
    assert "27 сентября" in before["due_raw"] and "4 октября" in before["due_raw"]
    # Мягкий срок прошёл — ближайшим становится жёсткий.
    [after] = facts(parse(html, now=datetime(2026, 9, 29, tzinfo=UTC)))
    assert after["due_date"] == "2026-10-04"


def test_moved_deadline_keeps_the_same_identifier():
    page = "<table><tr><th>ДЗ</th><th>Срок</th></tr><tr><td>ДЗ 1</td><td>{}</td></tr></table>"
    old, new = (
        [r for r in parse(page.format(day)) if r.attributes["kind"] == "deadline"][0]
        for day in ("17.09.2026", "20.09.2026")
    )
    assert old.external_id == new.external_id
    assert old.content_hash != new.content_hash


def test_exams_are_found_in_text_but_review_sessions_are_not():
    html = """<p>Коллоквиум состоится 12 декабря, в 13:00, в аудитории R503.</p>
      <p>Разбор контрольной работы 14 декабря.</p>
      <p>Контрольная работа проверяет темы 1-5.</p>"""
    [exam] = facts(parse(html))
    assert exam["event"] == "exam"
    assert exam["title"] == "Коллоквиум"
    assert exam["due_at"] == "2026-12-12T13:00:00+03:00"


def test_group_table_never_shows_another_group():
    html = """<table>
      <tr><th>ДЗ</th><th>261</th><th>262</th><th>263</th></tr>
      <tr><td><a href="https://drive.google.com/hw1">HW1</a></td>
        <td>Sep 17</td><td>Sep 22</td><td>Sep 24</td></tr></table>"""
    [own] = facts(parse(html, group="262"))
    assert own["due_date"] == "2026-09-22"
    # Группа не выбрана: сроки групп не угадываем.
    assert facts(parse(html)) == []


def test_one_broken_link_does_not_lose_the_page():
    html = """<h2>Материалы</h2><p><a href="http://[slides">слайды</a>
      <a href="https://drive.google.com/a">Лекция 1</a></p><p>Дедлайн ДЗ 1: 17.09.2026</p>"""
    records = parse(html)
    assert any(r.url == "https://drive.google.com/a" for r in records)
    assert len(facts(records)) == 1


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "Итог = Округление(0.3 * СМ + 0.3 * РФ + 0.4 * Э), где СМ — семинары",
            "Итог = Округление(0.3 * СМ + 0.3 * РФ + 0.4 * Э)",
        ),
        (
            "Формула оценки: 0.2*Квизы + 0.3*Коллоквиум + 0.5*Экзамен",
            "Формула оценки = 0.2*Квизы + 0.3*Коллоквиум + 0.5*Экзамен",
        ),
        (
            "0.4 экзамен + 0.6 домашние задания = оценка за курс",
            "оценка за курс = 0.4 экзамен + 0.6 домашние задания",
        ),
        ("Если оценка 0.3 * А + 0.7 * Б >= 8, экзамен можно не сдавать", None),
        ("На лекции 5 + 10% студентов", None),
    ],
)
def test_grade_formula(line, expected):
    assert grade_formula(line) == expected


def test_formula_keeps_the_line_it_was_taken_from():
    html = "<h2>Оценки</h2><p>О<sub>итог</sub> = 0,2*ДЗ + 0,8*Экзамен, где ДЗ — домашние</p>"
    [record] = [r for r in parse(html) if r.attributes["kind"] == "grading"]
    assert record.attributes["facts"]["formula"] == "Оитог = 0,2*ДЗ + 0,8*Экзамен"
    assert record.text.endswith("где ДЗ — домашние")


def test_row_without_the_last_cell_does_not_lose_the_page():
    html = """<table><tr><th>Тема</th><th>Дедлайн</th><th>ДЗ</th></tr>
      <tr><td>Графы и деревья</td><td>20.12.2026 23:59</td></tr>
      <tr><td>Потоки</td><td>27.12.2026</td><td>ДЗ 7</td></tr></table>"""
    assert [f["title"] for f in facts(parse(html))] == ["Графы и деревья", "ДЗ 7"]


@pytest.mark.parametrize(
    ("text", "time"),
    [
        ("15 December 2026, 11:59 pm", "23:59"),
        ("15 December 2026, 11:59 p.m.", "23:59"),
        ("15 December 2026, 12:30 am", "00:30"),
        ("15 December 2026, 9 am", "09:00"),
        ("11:59 pm, 15 December 2026", "23:59"),
        ("15 December 2026, 23:59", "23:59"),
        ("15 December 2026", None),
    ],
)
def test_english_time_knows_morning_from_evening(text, time):
    [found] = find_dates(text, "2026/2027", MSK, loose=True)
    assert found.day.isoformat() == "2026-12-15"
    assert (found.at.strftime("%H:%M") if found.at else None) == time
