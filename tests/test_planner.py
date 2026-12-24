from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.api.schemas import Evidence, Task
from app.services.planner import DEFAULT_MINUTES, PlanPreferences, build_plan

MSK = ZoneInfo("Europe/Moscow")
NOW = datetime(2026, 11, 18, 10, 2, tzinfo=MSK)


def task(task_id, due_at=None, due_date=None, minutes=None, **extra):
    return Task(
        id=task_id,
        title=task_id,
        course="Курс",
        priority="medium",
        due_at=due_at,
        due_date=due_date,
        estimated_minutes=minutes,
        evidence=[
            Evidence(
                source_id="smartlms",
                title=task_id,
                quote="Срок",
                url="https://edu.hse.ru",
                fetched_at=NOW,
            )
        ],
        **extra,
    )


def plan_for(tasks, now=NOW, minutes=120, **preferences):
    return build_plan(tasks, now, PlanPreferences(available_minutes=minutes, **preferences))


def spans(plan):
    return [(b.task_id, f"{b.starts_at:%H:%M}", b.minutes) for b in plan.blocks]


def test_urgent_first_with_reasons_and_default_estimate():
    tasks = [
        task("later", due_at=NOW + timedelta(days=5)),
        task("tomorrow", due_at=NOW + timedelta(days=1), minutes=30),
        task("overdue", due_at=NOW - timedelta(days=2)),
        task("no-date"),
    ]
    tasks, plan = plan_for(tasks, minutes=240)
    assert spans(plan) == [
        ("tomorrow", "10:05", 30),
        ("later", "10:35", 60),
        ("overdue", "11:45", 60),
        ("no-date", "12:55", 60),
    ]
    first, _, third = plan.blocks[:3]
    assert "завтра" in first.reason and "оценка" not in first.reason
    assert "прошёл 2 дня назад" in third.reason
    assert f"{DEFAULT_MINUTES} мин — примерная оценка" in third.reason
    assert {t.id: t.priority for t in tasks} == {
        "later": "medium",
        "tomorrow": "high",
        "overdue": "high",
        "no-date": "low",
    }


def test_overdue_task_does_not_push_out_an_upcoming_deadline():
    _, plan = plan_for(
        [
            task("closed-quiz", due_at=NOW - timedelta(days=4)),
            task("soon", due_at=NOW + timedelta(days=2)),
        ],
        minutes=60,
    )
    assert spans(plan) == [("soon", "10:05", 60)]
    assert plan.unscheduled_task_ids == ["closed-quiz"]


def test_overload_is_shown_instead_of_impossible_schedule():
    _, plan = plan_for([task(f"t{i}", due_at=NOW + timedelta(days=i + 1)) for i in range(4)])
    assert [b.task_id for b in plan.blocks] == ["t0", "t1"]
    assert plan.unscheduled_task_ids == ["t2", "t3"]
    assert "Не поместилось: 2" in plan.note


def test_completed_tasks_and_far_deadlines_are_not_planned():
    tasks, plan = plan_for(
        [
            task("done", due_at=NOW + timedelta(days=1)),
            task("far", due_date=date(2027, 1, 30)),
            task("soon", due_date=date(2026, 11, 20)),
        ],
        minutes=300,
        completed={"done"},
    )
    assert [b.task_id for b in plan.blocks] == ["soon"]
    assert next(t for t in tasks if t.id == "done").status == "done"
    assert "Ещё 1 со сроком позже" in plan.note


def test_plan_never_runs_past_midnight_and_says_what_is_left():
    late = NOW.replace(hour=23, minute=20)
    _, plan = plan_for([task("a", due_at=late + timedelta(hours=5))], late, 300)
    assert spans(plan) == [("a", "23:20", 40)]
    assert "Сегодня 40 мин из 1 ч" in plan.blocks[0].reason


def test_study_hours_and_classes_are_respected():
    _, plan = plan_for(
        [task("essay", due_at=NOW + timedelta(days=1), minutes=120)],
        minutes=240,
        day_start=time(16),
        day_end=time(22),
        busy=[(time(16, 20), time(17, 40)), (time(9, 30), time(10, 50))],
    )
    assert spans(plan) == [("essay", "16:00", 20), ("essay", "17:40", 80), ("essay", "19:10", 20)]


def test_nothing_is_scheduled_at_night_when_study_hours_are_over():
    night = NOW.replace(hour=22, minute=30)
    _, plan = plan_for(
        [task("a", due_at=NOW + timedelta(days=1))], night, day_start=time(9), day_end=time(22)
    )
    assert plan.blocks == [] and plan.unscheduled_task_ids == ["a"]
    assert "закончилось" in plan.note


def test_breaks_do_not_eat_the_budget_and_no_tiny_tail_is_left():
    _, plan = plan_for([task("long", due_at=NOW + timedelta(days=1), minutes=100)])
    assert spans(plan) == [("long", "10:05", 80), ("long", "11:35", 20)]


def test_work_is_placed_before_the_deadline_or_marked_at_risk():
    _, plan = plan_for([task("noon", due_at=NOW.replace(hour=11, minute=0), minutes=90)])
    assert spans(plan) == [("noon", "10:05", 55)]
    assert plan.at_risk_task_ids == ["noon"]


def test_student_corrections_change_the_plan():
    tasks = [
        task("a", due_at=NOW + timedelta(days=2), minutes=60),
        task("b", due_at=NOW + timedelta(days=4), minutes=60),
    ]
    tasks, plan = plan_for(tasks, minutes=60, priorities={"b": "high"}, minutes_by_task={"b": 30})
    assert spans(plan)[0] == ("b", "10:05", 30)
    assert next(t for t in tasks if t.id == "b").priority == "high"


def test_deadline_day_uses_student_timezone_not_utc():
    # 21:30 UTC 18 ноября — это уже 00:30 19 ноября по Москве.
    _, plan = plan_for([task("utc", due_at=datetime(2026, 11, 18, 21, 30, tzinfo=UTC))])
    assert "Срок завтра" in plan.blocks[0].reason


def test_zero_minutes_gives_an_empty_plan():
    _, plan = plan_for([task("a", due_date=NOW.date())], minutes=0)
    assert plan.blocks == [] and plan.unscheduled_task_ids == plan.at_risk_task_ids == ["a"]


def test_exam_is_prepared_for_not_submitted():
    now = datetime(2026, 10, 25, 12, tzinfo=MSK)
    exam = task("exam", kind="exam", due_date=date(2026, 10, 26), minutes=60)
    past = task("past", kind="exam", due_at=now - timedelta(hours=1), minutes=60)
    study = task("study", kind="study", minutes=30)
    undated = task("undated", minutes=30)
    _, plan = build_plan([study, undated, past, exam], now, PlanPreferences(available_minutes=240))
    assert [block.task_id for block in plan.blocks] == ["exam", "undated", "study"]
    assert "завтра" in plan.blocks[0].reason and "Сдать" not in plan.blocks[0].reason
    assert "закрепи" in plan.blocks[2].reason
