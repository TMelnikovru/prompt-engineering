from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from app.api.schemas import Evidence, Task
from app.services.reconcile import merge_same_tasks, same_course, work_numbers

MSK = ZoneInfo("Europe/Moscow")


def task(source, title, course="Дискретная математика", **extra):
    return Task(
        id=f"{source}-{title}",
        title=title,
        course=course,
        priority="medium",
        evidence=[Evidence(source_id=source, title=source, quote=title)],
        **extra,
    )


def test_same_homework_from_two_sources_becomes_one_card():
    [merged] = merge_same_tasks(
        [
            task("google_classroom", "Homework 5", "Discrete Math", status="done"),
            task("wiki", "ДЗ 5", due_date=date(2026, 12, 20)),
        ],
        MSK,
    )
    assert merged.id == "wiki-ДЗ 5"
    assert merged.status == "done"
    assert merged.due_date == date(2026, 12, 20)
    assert {e.source_id for e in merged.evidence} == {"wiki", "google_classroom"}
    assert not merged.due_requires_confirmation


def test_disagreeing_sources_keep_the_earlier_date_and_ask_to_check():
    [merged] = merge_same_tasks(
        [
            task("wiki", "ДЗ 5", due_date=date(2026, 12, 20)),
            task("smartlms", "ДЗ 5", due_at=datetime(2026, 12, 18, 20, tzinfo=UTC)),
        ],
        MSK,
    )
    assert merged.due_at and merged.due_at.day == 18
    assert merged.due_requires_confirmation


@pytest.mark.parametrize(
    "other",
    [
        task("smartlms", "ДЗ 6"),
        task("smartlms", "Контрольная 5"),
        task("smartlms", "ДЗ 5", "Линейная алгебра"),
        task("smartlms", "Домашнее задание"),
        # Два задания одного источника автор страницы различает сам.
        task("wiki", "Домашнее задание 5"),
    ],
)
def test_different_work_is_never_merged(other):
    assert len(merge_same_tasks([task("wiki", "ДЗ 5"), other], MSK)) == 2


def test_dates_and_groups_are_not_assignment_numbers():
    assert work_numbers("КР 2 для группы 261 перенесли с 12 на 18 декабря в 14:40") == {"2", "12"}
    assert work_numbers("ДЗ 5 до 15.12.2026 23:59") == {"5"}


def test_consecutive_courses_are_different():
    assert not same_course("Математический анализ 1", "Математический анализ 2")
    assert same_course("Матан", "Математический анализ 2")


@pytest.mark.parametrize(
    ("one", "two"),
    [
        ("Микроэкономика", "Макроэкономика"),
        ("Экономика", "Микроэкономика"),
        ("Эконометрика", "Экономика"),
        ("Теория вероятностей", "Математическая статистика"),
        ("Алгебра", "Линейная алгебра и геометрия"),
        ("Геометрия", "Стереогеометрия"),
    ],
)
def test_courses_with_similar_names_are_different(one, two):
    assert not same_course(one, two) and not same_course(two, one)


def test_short_and_full_course_names_are_the_same():
    assert same_course("Микра", "Микроэкономика")
    assert same_course("Матстат", "Математическая статистика")
    assert same_course("линал", "Линейная алгебра и геометрия")
