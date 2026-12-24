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
      save('grades', {calculus: {scores: {HW: 8}}});
      const copy = JSON.stringify(backup());
      memory.clear();
      assert.ok(restore(copy) >= 2);
      assert.equal(load('own-tasks', [])[0].title, 'Курсовая');
      assert.equal(load('grades', {}).calculus.scores.HW, 8);
      for (const foreign of ['{}', 'не json', '[]', '{"app":"vasya","data":null}']) {
        assert.throws(() => restore(foreign), /Это не копия/);
      }
      restore('{"app":"vasya","data":{"own-tasks":"строка","чужой":{"a":1}}}');
      assert.equal(load('own-tasks', []).length, 1, 'Повреждённый раздел не стирает данные');
      assert.equal(load('чужой', null), null);
    """)


def test_backup_is_added_to_what_the_browser_already_has(run_js):
    run_js("""
      const {restore} = await import('./js/settings.js');
      const {save, load} = await import('./js/core.js');
      save('own-tasks', [{id: 'phone', title: 'С телефона'}, {id: 'both', title: 'Старое'}]);
      save('done', ['a']);
      save('grades', {calculus: {scores: {HW: 5, Exam: 7}}});
      save('timetable-classes', [
        {id: 'ics-0', date: '2027-01-11', course: 'Старый файл', start: '09:30', end: '10:50'},
        {id: 'cls-1', dow: 0, course: 'Вручную', start: '11:10', end: '12:30'}]);
      restore(JSON.stringify({app: 'vasya', version: 1, data: {
        'own-tasks': [
          {id: 'both', title: 'Новое'}, {id: 'laptop', title: 'С ноутбука'}, {id: 5}, null],
        done: ['b', 'a', 7],
        grades: {calculus: {scores: {HW: 9}}, broken: 'строка'},
        'timetable-classes': [
          {id: 'ics-0', date: '2027-01-12', course: 'Новый файл', start: '09:30', end: '10:50'}],
      }}));
      assert.deepEqual(load('own-tasks', []).map(item => item.title),
        ['С телефона', 'Новое', 'С ноутбука']);
      assert.deepEqual(load('done', []), ['a', 'b']);
      assert.deepEqual(load('grades', {}), {calculus: {scores: {HW: 9, Exam: 7}}});
      assert.deepEqual(load('timetable-classes', []).map(item => item.course),
        ['Вручную', 'Новый файл']);
    """)


def test_days_are_counted_from_the_clock_not_from_the_last_answer(run_js):
    run_js("""
      const {compose, dueShort, spentToday, state} = await import('./js/store.js');
      const {addDays, dateKey, save, since} = await import('./js/core.js');
      const now = dateKey();
      const yesterday = addDays(now, -1);
      const task = {id: 't', title: 'Т', course: 'К', due_date: now, materials: [], evidence: []};
      const block = {task_id: 't', starts_at: yesterday + 'T09:00:00Z', minutes: 60, reason: ''};
      const plan = {date: yesterday, blocks: [block], unscheduled_task_ids: [], note: ''};
      save('done-today', {day: yesterday, items: {t: 120}});
      Object.assign(state, {raw: {tasks: [task], materials: [], sources: [], plan}, plan});
      compose();
      assert.equal(dueShort(task), 'сдать сегодня', 'Без связи срок не отодвигается на завтра');
      assert.equal(state.dashboard.plan.date, now);
      assert.equal(state.dashboard.plan.blocks.length, 0, 'Вчерашний план — не сегодняшний');
      assert.equal(spentToday(), 0, 'Вчерашние минуты не съедают сегодняшние');
      assert.match(since(Date.now()), /^\\d\\d:\\d\\d$/);
      assert.match(since(Date.now() - 2 * 86400000), / в \\d\\d:\\d\\d$/);
    """)


def test_own_task_keeps_a_single_estimate(run_js):
    run_js("""
      const {minutesFor, ownToTask, saveOwn, setOverride, state} = await import('./js/store.js');
      state.overrides = {own: {minutes: 90}};
      saveOwn({id: 'own', title: 'Курсовая', minutes: 60});
      assert.equal(minutesFor(ownToTask(state.own[0])), 60);
      assert.deepEqual(state.overrides, {});
      setOverride({id: 'own'}, {minutes: 45});
      assert.equal(state.own[0].minutes, 45);
      assert.equal(minutesFor(ownToTask(state.own[0])), 45);
    """)


def test_link_with_a_broken_address_does_not_stop_the_page(run_js):
    run_js("""
      const {linkTitle} = await import('./js/task-card.js');
      assert.equal(linkTitle('https://example.com/%CB%E5%EA%F6%E8%FF.pdf'), 'example.com');
      assert.equal(linkTitle('https://example.com/50%_off'), 'example.com');
      assert.equal(linkTitle('https://example.com/lecture_1.pdf'), 'lecture 1.pdf · example.com');
    """)


def test_offline_copy_is_ready_before_the_old_one_is_removed(run_js, tmp_path):
    shutil.copy(JS.parent / "sw.js", tmp_path / "sw.js")
    run_js("""
      import {readFileSync} from 'node:fs';
      const stores = new Map([['vasya-old', new Map([['/', 'old']])]]);
      const listeners = {};
      const steps = [];
      globalThis.Request = class { constructor(url) { this.url = url; } };
      globalThis.caches = {
        keys: async () => [...stores.keys()],
        delete: async name => { steps.push('delete ' + name); return stores.delete(name); },
        open: async name => {
          if (!stores.has(name)) stores.set(name, new Map());
          return {addAll: async list => {
            steps.push('fill ' + name);
            for (const item of list) stores.get(name).set(item.url ?? item, 'new');
          }};
        },
      };
      globalThis.self = {
        addEventListener: (name, run) => { listeners[name] = run; },
        skipWaiting: async () => {}, clients: {claim: async () => {}},
      };
      const source = readFileSync(new URL('./sw.js', import.meta.url), 'utf8')
        .replaceAll('__VERSION__', 'new').replace('__FILES__', '["js/app.js"]');
      new Function(source)();
      const fire = async name => {
        let work;
        listeners[name]({waitUntil: value => { work = value; }});
        await work;
      };
      await fire('install');
      await fire('activate');
      assert.deepEqual(steps, ['fill vasya-new', 'delete vasya-old']);
      assert.deepEqual([...stores.get('vasya-new').keys()], ['/', '/static/new/js/app.js']);
    """)
