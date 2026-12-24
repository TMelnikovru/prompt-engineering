"""Лента сроков в формате iCalendar (RFC 5545) для подписки в Google, Apple и Яндекс Календаре."""

import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from app.api.schemas import Task

REMINDER_HOURS = (24, 3)
_MODULES = re.compile(r"\s*\((?:modules?|модул[ьи])\s[^)]*\)\s*$", re.IGNORECASE)


def _escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
    )


def _fold(line: str) -> list[str]:
    """Строка не длиннее 75 октетов; символ UTF-8 не разрезается."""
    parts, current, size, limit = [], "", 0, 75
    for char in line:
        width = len(char.encode())
        if size + width > limit:
            parts.append(current)
            # Продолжение начинается с пробела, он тоже занимает октет.
            current, size, limit = "", 0, 74
        current += char
        size += width
    parts.append(current)
    return [parts[0], *(" " + part for part in parts[1:])]


def _utc(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _summary(task: Task) -> str:
    # «Calculus 1 (modules 1-4)» → «Calculus 1»: номера модулей нужны вики, а не студенту.
    course = _MODULES.sub("", task.course) or task.course
    # Контрольную пишут, а не сдают к сроку: у неё остаётся одно название.
    verb = "" if task.kind == "exam" else "Сдать: "
    return f"{verb}{task.title} ({course})"


def _description(task: Task) -> str:
    lines = []
    if task.deadline_changed:
        lines.append(task.deadline_changed)
    if task.due_requires_confirmation:
        lines.append("Срок требует уточнения: проверь источник.")
    if task.due_at is None:
        lines.append("Время сдачи в источнике не указано.")
    for item in task.evidence[:2]:
        lines.append(f"{item.title}: «{item.quote[:300]}»")
    return "\n".join(lines)


def tasks_to_ics(tasks: Iterable[Task], *, name: str, now: datetime) -> str:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//VASYA//HSE Study Agent//RU",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape(name)}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT1H",
        "X-PUBLISHED-TTL:PT1H",
    ]
    for task in tasks:
        if task.status == "done" or (task.due_at is None and task.due_date is None):
            continue
        lines += ["BEGIN:VEVENT", f"UID:{_escape(task.id)}@vasya", f"DTSTAMP:{_utc(now)}"]
        if task.due_at is not None:
            lines.append(f"DTSTART:{_utc(task.due_at)}")
            lines.append(f"DTEND:{_utc(task.due_at)}")
        else:
            # Срок без времени остаётся событием на весь день: время не выдумываем.
            lines.append(f"DTSTART;VALUE=DATE:{task.due_date:%Y%m%d}")
            lines.append(f"DTEND;VALUE=DATE:{task.due_date + timedelta(days=1):%Y%m%d}")
        lines.append(f"SUMMARY:{_escape(_summary(task))}")
        lines.append(f"DESCRIPTION:{_escape(_description(task))}")
        link = next(
            (e.url for e in task.evidence if e.url and e.url.startswith(("https://", "http://"))),
            None,
        )
        if link:
            lines.append(f"URL:{link}")
        lines.append("TRANSP:TRANSPARENT")
        for hours in REMINDER_HOURS if task.due_at else (12,):
            lines += [
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                f"DESCRIPTION:{_escape(task.title)}",
                f"TRIGGER:-PT{hours}H",
                "END:VALARM",
            ]
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(part for line in lines for part in _fold(line)) + "\r\n"
