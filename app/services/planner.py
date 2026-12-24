"""План дня: объяснимый, выполнимый и подстроенный под часы студента.

Приоритет и длительность — рекомендации, а не факты источника. Правки студента важнее
оценок агента. План не залезает на пары и за пределы часов учёбы, ставит работу до срока
сдачи и оставляет перерывы. Что не поместилось, показывается отдельно.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from app.api.schemas import DayPlan, PlanBlock, Task

DEFAULT_MINUTES = 60
HORIZON_DAYS = 14
MIN_CHUNK = 20
MAX_CHUNK = 90
WORK_BEFORE_BREAK = 50
BREAK_MINUTES = 10
# Правка приоритета двигает задание в очереди примерно на полнедели.
PRIORITY_SHIFT = {"high": -3, "medium": 0, "low": 3}


@dataclass
class PlanPreferences:
    available_minutes: int = 120
    completed: set[str] = field(default_factory=set)
    day_start: time | None = None
    day_end: time | None = None
    busy: list[tuple[time, time]] = field(default_factory=list)
    # Правки студента: идентификатор задания → минуты или приоритет.
    minutes_by_task: dict[str, int] = field(default_factory=dict)
    priorities: dict[str, str] = field(default_factory=dict)


def _due_day(task: Task, zone) -> date | None:
    if task.due_at is not None:
        return task.due_at.astimezone(zone).date()
    return task.due_date


def _priority(days_left: int | None) -> str:
    if days_left is None:
        return "low"
    if days_left <= 2:
        return "high"
    if days_left <= 7:
        return "medium"
    return "low"


def _days(count: int) -> str:
    tens, ones = count % 100, count % 10
    if ones == 1 and tens != 11:
        return f"{count} день"
    if 2 <= ones <= 4 and not 12 <= tens <= 14:
        return f"{count} дня"
    return f"{count} дней"


def _duration(minutes: int) -> str:
    hours, rest = divmod(minutes, 60)
    return " ".join(p for p in (f"{hours} ч" if hours else "", f"{rest} мин" if rest else "") if p)


def _reason(task: Task, days_left: int | None, estimated: bool, student_priority: str | None):
    if task.kind == "study":
        text = "Срочного мало: закрепи материал курса."
    elif task.due_requires_confirmation:
        text = "Источники расходятся в сроке: сначала уточни его."
    elif task.kind == "exam" and days_left is not None:
        text = (
            "Сегодня проверка знаний: повтори главное."
            if days_left == 0
            else "Проверка знаний завтра: повтори материал сегодня."
            if days_left == 1
            else f"До проверки знаний {_days(days_left)}: готовься понемногу."
        )
    elif days_left is None:
        text = "Срок не указан в источнике: можно заняться, если останется время."
    elif days_left < 0:
        text = f"Срок прошёл {_days(-days_left)} назад: проверь, можно ли ещё сдать."
    elif days_left == 0:
        text = "Сдать нужно сегодня."
    elif days_left == 1:
        text = "Срок завтра: лучше закончить сегодня."
    else:
        text = f"До срока {_days(days_left)}: начни заранее."
    if task.deadline_changed:
        text += " Срок недавно менялся."
    if student_priority == "high":
        text += " Высокий приоритет — твоя правка."
    if estimated and task.kind != "study":
        text += f" {DEFAULT_MINUTES} мин — примерная оценка, её можно поправить."
    return text


def _free_slots(
    start: datetime, end: datetime, busy: list[tuple[time, time]]
) -> list[tuple[datetime, datetime]]:
    slots, cursor = [], start
    for first, last in sorted(busy):
        begin = datetime.combine(start.date(), first, start.tzinfo)
        finish = datetime.combine(start.date(), last, start.tzinfo)
        if finish <= cursor or begin >= end:
            continue
        if begin > cursor:
            slots.append((cursor, begin))
        cursor = max(cursor, finish)
    if cursor < end:
        slots.append((cursor, end))
    return slots


def _minutes_between(start: datetime, end: datetime) -> int:
    return max(0, int((end - start).total_seconds() // 60))


class _Day:
    """Свободное время дня: выдаёт куски работы с перерывами и помнит остаток."""

    def __init__(self, slots, budget: int):
        self.slots = [list(slot) for slot in slots]
        self.budget = budget
        self.worked = 0

    def take(self, need: int, limit: datetime | None) -> list[tuple[datetime, int]]:
        chunks = []
        while need > 0 and self.budget > 0 and self.slots:
            start, end = self.slots[0]
            if self.worked >= WORK_BEFORE_BREAK:
                start += timedelta(minutes=BREAK_MINUTES)
            free = _minutes_between(start, min(end, limit) if limit else end)
            size = min(need, free, self.budget, MAX_CHUNK)
            if size == MAX_CHUNK and 0 < need - size < MIN_CHUNK:
                # Не оставляем на потом хвост в несколько минут.
                size = need - MIN_CHUNK
            # Хвост короче минимального куска не отрываем: он либо целиком, либо никак.
            if size < need and size < MIN_CHUNK:
                if limit and min(end, limit) == limit:
                    break
                if size == self.budget:
                    break
                self.slots.pop(0)
                self.worked = 0
                continue
            chunks.append((start, size))
            finish = start + timedelta(minutes=size)
            self.worked = size if start != self.slots[0][0] else self.worked + size
            self.slots[0][0] = finish
            self.budget -= size
            need -= size
        return chunks


def build_plan(
    tasks: list[Task], now: datetime, preferences: PlanPreferences
) -> tuple[list[Task], DayPlan]:
    prefs, today, zone = preferences, now.date(), now.tzinfo
    midnight = datetime.combine(today + timedelta(days=1), time(), zone)
    for task in tasks:
        if task.id in prefs.completed:
            task.status = "done"
        due = _due_day(task, zone)
        task.priority = prefs.priorities.get(task.id) or _priority(
            (due - today).days if due else None
        )

    def urgency(task: Task):
        # Сначала то, что ещё можно сдать в срок, затем просроченное и задания без срока.
        due, shift = _due_day(task, zone), PRIORITY_SHIFT.get(prefs.priorities.get(task.id), 0)
        if due is None:
            if shift < 0:
                return (0, 3, midnight.timestamp(), task.id)
            return (3 if task.kind == "study" else 2, 0, 0, task.id)
        days = (due - today).days
        if days < 0 or (task.due_at is not None and task.due_at <= now):
            return (1, -days, 0, task.id)
        moment = task.due_at or datetime.combine(due, time.max, zone)
        return (0, 0 if days == 0 else max(days + shift, 0.5), moment.timestamp(), task.id)

    def over(task: Task) -> bool:
        # К прошедшей контрольной готовиться поздно, а сдать её «с опозданием» нельзя.
        if task.kind != "exam":
            return False
        due = _due_day(task, zone)
        return bool(due and due < today) or bool(task.due_at and task.due_at <= now)

    candidates = [
        task
        for task in sorted(tasks, key=urgency)
        if task.status != "done"
        and not over(task)
        and ((due := _due_day(task, zone)) is None or (due - today).days <= HORIZON_DAYS)
    ]

    # Ближайший пятиминутный слот; работу не переносим на завтра.
    start = now.replace(second=0, microsecond=0)
    start += timedelta(minutes=-start.minute % 5 or (5 if now > start else 0))
    end = midnight
    if prefs.day_start:
        start = max(start, datetime.combine(today, prefs.day_start, zone))
    if prefs.day_end and (not prefs.day_start or prefs.day_end > prefs.day_start):
        end = datetime.combine(today, prefs.day_end, zone)
    slots = _free_slots(start, end, prefs.busy) if start < end else []
    day = _Day(slots, prefs.available_minutes)

    blocks, unscheduled, at_risk = [], [], []
    for task in candidates:
        due = _due_day(task, zone)
        days_left = (due - today).days if due else None
        known = prefs.minutes_by_task.get(task.id) or task.estimated_minutes
        need = known or DEFAULT_MINUTES
        limit = task.due_at.astimezone(zone) if days_left == 0 and task.due_at else None
        overdue_today = limit is not None and limit <= now
        chunks = day.take(need, None if overdue_today else limit)
        done = sum(size for _, size in chunks)
        reason = _reason(task, days_left, not known, prefs.priorities.get(task.id))
        if overdue_today:
            reason = "Срок прошёл сегодня: проверь, можно ли ещё сдать."
        if 0 < done < need:
            reason += f" Сегодня {_duration(done)} из {_duration(need)}, остальное не помещается."
        blocks += [
            PlanBlock(task_id=task.id, starts_at=moment, minutes=size, reason=reason)
            for moment, size in chunks
        ]
        if done < need:
            if not chunks:
                unscheduled.append(task.id)
            if days_left == 0 and not overdue_today:
                at_risk.append(task.id)

    blocks.sort(key=lambda block: block.starts_at)
    return tasks, DayPlan(
        date=today,
        available_minutes=prefs.available_minutes,
        blocks=blocks,
        unscheduled_task_ids=unscheduled,
        at_risk_task_ids=at_risk,
        note=_note(tasks, candidates, unscheduled, blocks, slots, prefs, zone),
    )


def _note(tasks, candidates, unscheduled, blocks, slots, prefs, zone) -> str:
    if not candidates:
        note = "На ближайшие две недели заданий нет, сегодня можно отдохнуть."
    elif not slots:
        note = "Время учёбы на сегодня закончилось. План на завтра появится утром."
    elif not blocks:
        note = "Сегодня ни одно задание не помещается в свободное время."
    else:
        note = "План учитывает сроки, твои часы и пары. Длительность и приоритет можно поправить."
        # Советы повторить материал необязательны: их не считаем отставанием.
        left = sum(1 for task in candidates if task.id in unscheduled and task.kind != "study")
        if left:
            note += f" Не поместилось: {left}."
    later = sum(
        1
        for task in tasks
        if task.status != "done" and task not in candidates and _due_day(task, zone) is not None
    )
    if later:
        note += f" Ещё {later} со сроком позже двух недель в план не включены."
    return note
