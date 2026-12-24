import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MODULE = (ROOT / "frontend/static/js/grades-math.js").as_uri()


@pytest.fixture(scope="module")
def grades():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js не установлен")

    def run(expression: str):
        script = (
            f"import * as g from {json.dumps(MODULE)};"
            f"process.stdout.write(JSON.stringify({expression}) ?? 'null');"
        )
        done = subprocess.run(
            [node, "--input-type=module", "-e", script],
            capture_output=True,
            check=True,
            encoding="utf-8",
        )
        return json.loads(done.stdout)

    return run


def parse(grades, text):
    result = grades(f"g.parseFormula({json.dumps(text)})")
    assert result["ok"], result
    return {part["name"]: part["weight"] for part in result["components"]}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Итог = 0,3*ДЗ + 0.3 * КР + 0,4·Экзамен", {"ДЗ": 0.3, "КР": 0.3, "Экзамен": 0.4}),
        ("30% ДЗ + 70% Экзамен", {"ДЗ": 0.3, "Экзамен": 0.7}),
        ("ДЗ (30%) + Экзамен (70%)", {"ДЗ": 0.3, "Экзамен": 0.7}),
        ("Final = HW * 0.25 + Exam * 0.75", {"HW": 0.25, "Exam": 0.75}),
        ("30*ДЗ + 70*Экз", {"ДЗ": 0.3, "Экз": 0.7}),
    ],
)
def test_formula_notations(grades, text, expected):
    assert parse(grades, text) == expected


def test_nested_accumulated_grade_is_expanded(grades):
    text = "Накоп = 0.5*ДЗ + 0.5*КР\nИтог = 0.6*Накоп + 0.4*Экз"
    assert parse(grades, text) == {"ДЗ": 0.3, "КР": 0.3, "Экз": 0.4}


# Формулы с настоящих страниц курсов на Вики ФКН.
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Oитоговая = min(10; 0,2*Oэкз + 0,2*Oколлок + 0,5*Oдз + 0,1*Oсем)",
            {"Экз": 0.2, "Коллок": 0.2, "Дз": 0.5, "Сем": 0.1},
        ),
        (
            "Итог = Округление(0.3 * БДЗ + 0.25 * МДЗ + 0.15 ПР + 0.3 * Э)",
            {"БДЗ": 0.3, "МДЗ": 0.25, "ПР": 0.15, "Э": 0.3},
        ),
        (
            "О = 0.6 * ДЗ + 0.20 * (КР1+КР2) / 2 + 0.2 * Э",
            {"ДЗ": 0.6, "КР1": 0.1, "КР2": 0.1, "Э": 0.2},
        ),
        ("ИО = Round(2/5*КЛ1+1/5*КР+2/5*ЭК)", {"КЛ1": 0.4, "КР": 0.2, "ЭК": 0.4}),
        ("И = Round(0.3*ЭК + 0.7*Н) = Round(0.3*ЭК + 0.7*ДЗ)", {"ЭК": 0.3, "ДЗ": 0.7}),
        (
            "Итог = 0,4 × ДЗ + 0,2 × контрольная работа + 0,4 × Экз.",
            {"ДЗ": 0.4, "Контрольная работа": 0.2, "Экз": 0.4},
        ),
        ("О = 0.4 * О(КОН) + 0.6 * О(Э)", {"КОН": 0.4, "Э": 0.6}),
        # Буква О в обычных словах — часть слова, а не «оценка».
        (
            "Итог = 0.2 * Опросы + 0.3 * Отчёт + 0.5 * Онлайн-курс",
            {"Опросы": 0.2, "Отчёт": 0.3, "Онлайн-курс": 0.5},
        ),
        ("Final grade = round(0.6 × Quizzes + 0.40 × Exam, 2)", {"Quizzes": 0.6, "Exam": 0.4}),
        ("Накоп = Округление((0.3 * ДЗ + 0.3 * КР) / 0.6)", {"ДЗ": 0.5, "КР": 0.5}),
        ("0.6 * Homework + 0.4 * Hackathon (Exam)", {"Homework": 0.6, "Hackathon (Exam)": 0.4}),
    ],
)
def test_real_course_formulas(grades, text, expected):
    assert parse(grades, text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "просто текст",
        "Итог = min(8, 0.5*ДЗ + 0.5*Экз)",
        "Итог = max(Экз, 0.5*ДЗ + 0.5*Экз)",
        "G1 = 0.15*Quiz1*(2-Q1) + 0.85*Exam",
        "Итог = 0.5*ДЗ +",
        "Итог = 0.5*ДЗ - 0.5*Штраф",
        "Итог = " + "(" * 40 + "0.5*ДЗ",
    ],
)
def test_unclear_formula_is_refused_not_guessed(grades, text):
    result = grades(f"g.parseFormula({json.dumps(text)})")
    assert result["ok"] is False and result["error"]


def test_missing_score_is_unknown_not_zero(grades):
    totals = grades("g.courseTotals([{weight:0.6,score:8},{weight:0.4,score:null}])")
    assert totals["average"] == 8
    assert (totals["worst"], totals["best"]) == (4.8, 8.8)
    assert grades("g.finalGrade([{weight:0.6,score:8},{weight:0.4,score:null}])") is None


def test_needed_score_uses_rounding_threshold(grades):
    parts = "[{weight:0.6,score:6},{weight:0.4,score:null}]"
    # 0.6*6 = 3.6; для итоговых 6 нужно 5.5, то есть (5.5 - 3.6) / 0.4 = 4.75 → 4.8.
    assert grades(f"g.neededFor({parts}, 6)") == {"state": "possible", "score": 4.8}
    assert grades(f"g.neededFor({parts}, 4)") == {"state": "reached", "score": 0}
    assert grades(f"g.neededFor({parts}, 10)")["state"] == "impossible"


def test_final_grade_rounds_half_up(grades):
    assert grades("g.finalGrade([{weight:0.5,score:5},{weight:0.5,score:6}])") == 6
    assert grades("g.finalGrade([{weight:1,score:5.4}])") == 5


def test_bonus_is_added_on_top_and_never_required(grades):
    result = grades('g.parseFormula("Oитог = 0.7*Oнакоп + 0.3*Oэкз + Oбонус")')
    assert [part.get("bonus", False) for part in result["components"]] == [False, False, True]
    assert result["total"] == 1
    parts = "[{weight:0.7,score:8},{weight:0.3,score:null},{weight:1,bonus:true,score:null}]"
    assert grades(f"g.courseTotals({parts})")["remaining"] == 0.3
    with_bonus = parts.replace("bonus:true,score:null", "bonus:true,score:1")
    assert grades(f"g.courseTotals({with_bonus})")["earned"] == 6.6
    # «Бонус» внутри ста процентов — обычная часть.
    inside = grades('g.parseFormula("Итог = 0.9*Экз + 0.1*Bonus")')
    assert not any(part.get("bonus") for part in inside["components"])


def test_final_formula_is_offered_first(grades):
    lines = ["Накоп = 0.5*ДЗ + 0.5*КР", "Итог = 0.6*Накоп + 0.4*Экз", "Прочее = max(ДЗ, КР)"]
    result = grades(f"g.parseVariants({json.dumps(lines)})")
    assert [item["name"] for item in result["variants"]] == ["Итог", "Накоп"]
    assert [part["name"] for part in result["variants"][0]["components"]] == ["ДЗ", "КР", "Экз"]
    assert "условие" in result["error"]


@pytest.mark.parametrize(
    ("text", "score"),
    [
        ("8", 8),
        ("8,5", 8.5),
        ("17/20", 8.5),
        ("", None),
        ("11", None),
        ("-1", None),
        ("отл", None),
        ("5/0", None),
    ],
)
def test_score_input(grades, text, score):
    assert grades(f"g.parseScore({json.dumps(text)})") == score
