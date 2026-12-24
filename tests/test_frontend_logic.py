"""Правила интерфейса, которые живут в браузере: план, календарь, напоминания, поиск, копия."""

import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parents[1] / "frontend/static/js"
STUBS = """
  import assert from 'node:assert/strict';
  const memory = new Map();
  globalThis.window = {matchMedia: () => ({matches: true, addEventListener() {}})};
  globalThis.document = {body: {dataset: {}}, querySelector: () => null};
  globalThis.localStorage = {
    getItem: key => memory.get(key) ?? null,
    setItem: (key, value) => memory.set(key, value),
    removeItem: key => memory.delete(key),
  };
"""


@pytest.fixture
def run_js(tmp_path):
    if shutil.which("node") is None:
        pytest.skip("Node.js проверяет логику интерфейса в CI")
    shutil.copytree(JS, tmp_path / "js")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")

    def run(script: str):
        entry = tmp_path / "check.js"
        entry.write_text(STUBS + script, encoding="utf-8")
        result = subprocess.run(
            ["node", str(entry)], capture_output=True, text=True, encoding="utf-8", timeout=20
        )
        assert result.returncode == 0, result.stdout + result.stderr

    return run


def test_plan_request_sends_no_titles_and_respects_the_day(run_js):
    run_js("""
      const {planRequest, state} = await import('./js/store.js');
      const settings = {minutes: 120, dayStart: '09:00', dayEnd: '22:00'};
      const tasks = [
        {id: 'a', title: 'Секретная тема', course: 'Курс', due_at: '2026-12-25T20:00:00Z',
          due_date: '2026-12-25', estimated_minutes: 40},
        {id: 'b', title: 'Готово', status: 'done'},
      ];
      const classes = [
        {dow: 4, start: '09:30', end: '10:50'},            // каждую пятницу
        {date: '2026-12-25', start: '11:10', end: '12:30'}, // из файла РУЗ
        {date: '2026-12-26', dow: 4, start: '13:00', end: '14:20'},
        {dow: 4, start: '15:00', end: '15:00'},
      ];
      state.overrides = {a: {minutes: 90, priority: 'high'}};
      const body = planRequest({tasks, classes, settings, day: '2026-12-25', spent: 45});
      assert.ok(!JSON.stringify(body).includes('Секретная'), 'Названия остаются в браузере');
      assert.deepEqual(body.busy,
        [{start: '09:30', end: '10:50'}, {start: '11:10', end: '12:30'}]);
      assert.equal(body.available_minutes, 75);
      assert.equal(body.day_start, '09:00');
      assert.equal(body.tasks.length, 1);
      assert.equal(body.tasks[0].estimated_minutes, 90);
      assert.equal(body.tasks[0].priority, 'high');
      assert.equal(body.tasks[0].due_date, null, 'Точное время важнее даты');
      const over = planRequest({tasks: [], classes: [], day: '2026-12-25', spent: 500,
        settings: {minutes: 120, dayStart: '22:00', dayEnd: '08:00'}});
      assert.equal(over.available_minutes, 0);
      assert.equal(over.day_start, undefined, 'Перевёрнутые часы не ломают план');
    """)


def test_calendar_file_becomes_dated_classes(run_js):
    run_js(r"""
      const {parseCalendar} = await import('./js/ics.js');
      const file = [
        'BEGIN:VCALENDAR',
        'BEGIN:VEVENT', 'DTSTART;TZID=Europe/Moscow:20270111T093000',
        'DTEND;TZID=Europe/Moscow:20270111T105000', 'SUMMARY:Линейная алгебра (Лекция)',
        'LOCATION:R204\\, Покровский', ' бульвар', 'RRULE:FREQ=WEEKLY;COUNT=4',
        'EXDATE;TZID=Europe/Moscow:20270118T093000',
        'BEGIN:VALARM', 'SUMMARY:Не это', 'END:VALARM', 'END:VEVENT',
        'BEGIN:VEVENT', 'DTSTART:20270112T213000Z', 'DTEND:20270112T225000Z',
        'SUMMARY:Seminar on Calculus', 'END:VEVENT',
        'BEGIN:VEVENT', 'DTSTART:20270113T100000', 'DTEND:20270113T110000',
        'SUMMARY:Отменили', 'STATUS:CANCELLED', 'END:VEVENT',
        'BEGIN:VEVENT', 'DTSTART;VALUE=DATE:20270114', 'SUMMARY:Каникулы', 'END:VEVENT',
        'END:VCALENDAR',
      ].join('\r\n');
      const classes = parseCalendar(file, 'Europe/Moscow');
      const algebra = classes.filter(item => item.course === 'Линейная алгебра');
      assert.deepEqual(algebra.map(item => item.date), ['2027-01-11', '2027-01-25', '2027-02-01']);
      assert.equal(algebra[0].kind, 'Лекция');
      assert.equal(algebra[0].room, 'R204, Покровскийбульвар');
      const calculus = classes.find(item => item.course.includes('Calculus'));
      assert.deepEqual([calculus.date, calculus.start, calculus.end, calculus.kind],
        ['2027-01-13', '00:30', '01:50', 'Семинар']);
      assert.equal(classes.length, 4, 'Отменённое и событие на весь день не занимают время');
      assert.throws(() => parseCalendar('<html>'), /не календарь/);
    """)


def test_reminders_fire_once_and_only_the_closest(run_js):
    run_js("""
      const {dueReminders} = await import('./js/reminders.js');
      const now = Date.parse('2026-12-25T10:00:00Z');
      const task = (id, due_at) => ({id, due_at});
      const tasks = [
        task('near', '2026-12-25T12:00:00Z'), task('day', '2026-12-26T09:00:00Z'),
        task('far', '2026-12-29T09:00:00Z'), task('past', '2026-12-25T09:00:00Z'),
        {id: 'date-only', due_date: '2026-12-25', due_at: null},
      ];
      const windows = [1440, 180];
      const first = dueReminders(tasks, windows, {}, now);
      assert.deepEqual(first.map(item => item.key), [
        'near|2026-12-25T12:00:00Z|180', 'day|2026-12-26T09:00:00Z|1440']);
      const sent = Object.fromEntries(first.map(item => [item.key, now]));
      assert.equal(dueReminders(tasks, windows, sent, now).length, 0);
      // Через сутки до «day» остаётся меньше трёх часов: второе окно срабатывает.
      const later = dueReminders(tasks, windows, sent, Date.parse('2026-12-26T07:00:00Z'));
      assert.deepEqual(later.map(item => item.task.id), ['day']);
      // Перенос срока — новое напоминание.
      const moved = [task('near', '2026-12-25T12:30:00Z')];
      assert.equal(dueReminders(moved, windows, sent, now).length, 1);
    """)


def test_search_requires_every_word_and_prefers_titles(run_js):
    run_js("""
      const {rank} = await import('./js/search.js');
      assert.equal(rank('графы', 'Графы и деревья'), 3);
      assert.equal(rank('деревья', 'Графы и деревья'), 2);
      assert.equal(rank('алгоритмы графы', 'Графы', 'Алгоритмы'), 1);
      assert.equal(rank('графы матан', 'Графы', 'Алгоритмы'), 0);
      assert.equal(rank('зачет', 'Зачёт по праву'), 3);
      assert.equal(rank('  ', 'Что угодно'), 0);
    """)


def test_backup_round_trip_and_foreign_files(run_js):
    run_js("""
      const {backup, restore} = await import('./js/settings.js');
      const {save, load} = await import('./js/core.js');
      save('own-tasks', [{id: 'own:1', title: 'Курсовая'}]);
      save('grades', {calculus: {values: {HW: 8}}});
      const copy = JSON.stringify(backup());
      memory.clear();
      assert.ok(restore(copy) >= 2);
      assert.equal(load('own-tasks', [])[0].title, 'Курсовая');
      assert.equal(load('grades', {}).calculus.values.HW, 8);
      for (const foreign of ['{}', 'не json', '[]', '{"app":"vasya","data":null}']) {
        assert.throws(() => restore(foreign), /Это не копия/);
      }
      restore('{"app":"vasya","data":{"own-tasks":"строка","чужой":{"a":1}}}');
      assert.equal(load('own-tasks', []).length, 1, 'Повреждённый раздел не стирает данные');
      assert.equal(load('чужой', null), null);
    """)
