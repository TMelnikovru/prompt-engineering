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


@pytest.mark.parametrize("text", ["", "просто текст", "Итог = min(10, 0.5*ДЗ + 0.5*Экз)"])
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
