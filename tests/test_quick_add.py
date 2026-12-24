import json
import shutil
import subprocess
from pathlib import Path

import pytest

MODULE = (Path(__file__).resolve().parent.parent / "frontend/static/js/quick-add.js").as_uri()
TODAY = "2026-12-25"  # пятница

CASES = {
    "дз по матану до понедельника 18:00 2 ч": ("Дз по матану", "2026-12-28", "18:00", 120),
    "контест завтра": ("Контест", "2026-12-26", None, None),
    "Эссе к 28 декабря, 40 минут": ("Эссе", "2026-12-28", None, 40),
    "отчёт до 15.01": ("Отчёт", "2027-01-15", None, None),
    "проект 1.5 часа через 3 дня": ("Проект", "2026-12-28", None, 90),
    "сдать лабу в 23:00": ("Сдать лабу", "2026-12-25", "23:00", None),
    "прочитать главу 3": ("Прочитать главу 3", None, None, None),
    "ДЗ в пятницу": ("ДЗ", "2027-01-01", None, None),
    "сделать марафон задач": ("Сделать марафон задач", None, None, None),
    "встреча 32.13": ("Встреча 32.13", None, None, None),
    "разобрать 2 мая": ("Разобрать", "2027-05-02", None, None),
    "тест 7 марта 1 ч 30 мин": ("Тест", "2027-03-07", None, 90),
    # Дробь — это длительность или номер главы, а не день и месяц.
    "Эссе к вторнику 1.5 часа": ("Эссе", "2026-12-29", None, 90),
    "Прочитать главу 3.2 к вторнику": ("Прочитать главу 3.2", "2026-12-29", None, None),
    "отчёт к пятнице 15.01": ("Отчёт", "2027-01-15", None, None),
    "дз в следующую среду": ("Дз", "2026-12-30", None, None),
    "дз в следующую пятницу": ("Дз", "2027-01-01", None, None),
    "проект через 2 недели": ("Проект", "2027-01-08", None, None),
    "лаба до 18 ч": ("Лаба", "2026-12-25", "18:00", None),
    "Решить https://contest.yandex.ru/12.10 к вторнику": ("Решить", "2026-12-29", None, None),
    "https://www.youtube.com/watch?v=1": ("Открыть youtube.com", None, None, None),
}
LINKS = {
    "Решить https://contest.yandex.ru/12.10 к вторнику": "https://contest.yandex.ru/12.10",
    "https://www.youtube.com/watch?v=1": "https://www.youtube.com/watch?v=1",
}


def test_quick_add_understands_russian_and_never_invents_time():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js не установлен")
    script = (
        f"import {{ parseQuickTask }} from {json.dumps(MODULE)};"
        f"const cases = {json.dumps(list(CASES))};"
        f"process.stdout.write(JSON.stringify(cases.map((c) => parseQuickTask(c, '{TODAY}'))));"
    )
    done = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        check=True,
        encoding="utf-8",
    )
    results = json.loads(done.stdout)
    actual = {
        text: (r["title"], r["date"], r["time"], r["minutes"])
        for text, r in zip(CASES, results, strict=True)
    }
    assert actual == CASES
    links = {text: r["url"] for text, r in zip(CASES, results, strict=True) if r["url"]}
    assert links == LINKS
