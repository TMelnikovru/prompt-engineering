// Состояние страницы и правила, общие для всех разделов: срок, «Готово», скрытое, правки, свои задания.
import {
  addDays, clock, dateKey, dayMonth, daysBetween, emit, load, save, toast, weekdayIndex, zonedIso,
} from "./core.js";

export const DEFAULT_SETTINGS = Object.freeze({
  minutes: 120, dayStart: "09:00", dayEnd: "", notify: false, remind: [1440, 180],
});

export const state = {
  raw: null, // последний ответ сервера
  plan: null, // план с учётом правок, пар и своих заданий
  planFailed: false, // последний пересчёт не удался
  dashboard: null, // то, что видит студент: ответ сервера + свои задания − скрытые
  owner: { owner: false, login_available: false },
  sourceId: null,
  dataSource: "live",
  view: null,
  filter: "all",
  course: "",
  day: "",
  materials: { query: "", course: "", today: false, opened: new Set() },
  fresh: new Set(),
  changes: load("changes", {}),
  done: new Set(load("done", [])),
  hidden: new Set(load("hidden", [])),
  overrides: load("overrides", {}),
  own: load("own-tasks", []),
  settings: { ...DEFAULT_SETTINGS, ...load("settings", {}) },
};

export function reloadPersonal() {
  state.changes = load("changes", {});
  state.done = new Set(load("done", []));
  state.hidden = new Set(load("hidden", []));
  state.overrides = load("overrides", {});
  state.own = load("own-tasks", []);
  state.settings = { ...DEFAULT_SETTINGS, ...load("settings", {}) };
  state.fresh.clear();
}

/* ---------- Свои задания ---------- */
export function ownToTask(item) {
  return {
    id: item.id,
    own: true,
    title: item.title,
    course: item.course || "Моё",
    kind: item.kind === "exam" ? "exam" : "assignment",
    status: "todo",
    priority: "medium",
    due_at: item.date && item.time ? zonedIso(item.date, item.time) : null,
    due_date: item.date && !item.time ? item.date : null,
    estimated_minutes: item.minutes || null,
    materials: item.url ? [item.url] : [],
    note: item.note || "",
    evidence: [],
  };
}

/** Собирает то, что показываем: сервер ничего не знает о своих заданиях и скрытом. */
export function compose() {
  if (!state.raw) { state.dashboard = null; return; }
  const tasks = [...state.raw.tasks, ...state.own.map(ownToTask)].filter((task) => !state.hidden.has(task.id));
  const known = new Set(tasks.map((task) => task.id));
  const day = today();
  // Вчерашний план не выдаём за сегодняшний: без связи лучше честно пустой день.
  const base = [state.plan, state.raw.plan].find((plan) => plan?.date === day)
    || { ...state.raw.plan, blocks: [], unscheduled_task_ids: [], at_risk_task_ids: [], note: "" };
  state.dashboard = {
    ...state.raw,
    tasks,
    plan: {
      ...base,
      date: day,
      blocks: base.blocks.filter((block) => known.has(block.task_id)),
      unscheduled_task_ids: base.unscheduled_task_ids.filter((id) => known.has(id)),
      at_risk_task_ids: (base.at_risk_task_ids || []).filter((id) => known.has(id)),
    },
  };
}

/** Сегодня — по часам, а не по дате последнего плана: ответ сервера бывает вчерашним. */
export const today = () => dateKey();
export const taskById = (id) => state.dashboard?.tasks.find((task) => task.id === id);
export const isDone = (task) => task.status === "done" || state.done.has(task.id);
export const isStudy = (task) => task.kind === "study";
export const minutesFor = (task) => state.overrides[task.id]?.minutes ?? task.estimated_minutes;
export const priorityFor = (task) => state.overrides[task.id]?.priority ?? task.priority;

export function sourceName(id) {
  return state.dashboard?.sources.find((source) => source.id === id)?.name || id;
}

/* ---------- Срок: точное время, только дата или неизвестно ---------- */
export function deadline(task) {
  if (task.due_at) return { kind: "exact", day: dateKey(task.due_at), time: clock(task.due_at) };
  if (task.due_date) return { kind: "date", day: task.due_date, time: null };
  return { kind: "unknown", day: null, time: null };
}

export const isToday = (task) => deadline(task).day === today();
export const isOverdue = (task) => {
  if (task.due_at) return new Date(task.due_at) < new Date();
  return Boolean(task.due_date) && task.due_date < today();
};

export function deadlineText(task, { long = false } = {}) {
  const due = deadline(task);
  if (due.kind === "unknown") {
    if (isStudy(task)) return "Без срока";
    return task.due_requires_confirmation ? "Срок нужно уточнить" : "Срок не указан";
  }
  const offset = daysBetween(today(), due.day);
  let day = dayMonth(due.day, long ? "long" : "short");
  if (offset === 0) day = "Сегодня";
  else if (offset === 1) day = "Завтра";
  else if (offset < 0) day = "Срок прошёл " + day;
  return day + (due.time ? ", " + due.time : "") + (long && !due.time ? ", время не указано" : "");
}

/** Коротко для строки под названием: «сдать до 23:00», «сдать завтра до 18:00». */
export function dueShort(task) {
  const due = deadline(task);
  if (due.kind === "unknown") {
    if (isStudy(task)) return "совет агента";
    return task.due_requires_confirmation ? "срок нужно уточнить" : "срок не указан";
  }
  const offset = daysBetween(today(), due.day);
  if (offset < 0 || isOverdue(task)) return "срок прошёл " + (offset === 0 ? "в " + due.time : dayMonth(due.day));
  const verb = task.kind === "exam" ? "" : "сдать ";
  const day = offset === 0 ? (due.time ? "сегодня " : "сегодня") : offset === 1 ? "завтра " : dayMonth(due.day) + " ";
  const time = due.time ? (task.kind === "exam" ? "в " : "до ") + due.time : "";
  return (verb + day + time).trim();
}

const sortKey = (task) => task.due_at || (task.due_date ? zonedIso(task.due_date, "23:59") : "9999");
export function compareTasks(a, b) {
  return sortKey(a).localeCompare(sortKey(b)) || a.title.localeCompare(b.title, "ru");
}

/* ---------- Перенос срока: история источника или сравнение с прошлой загрузкой ---------- */
const signature = (task) => task.due_at || task.due_date || "";

export function signatureText(value) {
  if (!value) return "срок не указан";
  return value.includes("T") ? dayMonth(dateKey(value)) + ", " + clock(value) : dayMonth(value);
}

export function detectChanges(tasks) {
  const known = load("deadlines", {});
  const seen = {};
  const now = Date.now();
  state.fresh = new Set();
  for (const task of tasks) {
    if (task.own || isStudy(task)) continue;
    const current = signature(task);
    const previous = task.previous_due_at || task.previous_due_date || known[task.id];
    seen[task.id] = current;
    if (previous === undefined || previous === current) continue;
    const stored = state.changes[task.id];
    if (stored?.to === current) continue;
    state.changes[task.id] = { from: previous, to: current, at: now };
    // О переносе, который случился до первого захода, рассказывает карточка, а не сообщение.
    if (known[task.id] !== undefined) state.fresh.add(task.id);
  }
  // История источника повторяет старый перенос при каждой загрузке: пока она есть, запись не удаляем.
  const current = new Set(tasks.map((task) => task.id));
  for (const [id, change] of Object.entries(state.changes)) {
    if (now - change.at > 3 * 86400000 && !current.has(id)) delete state.changes[id];
  }
  save("deadlines", seen);
  save("changes", state.changes);
  for (const id of state.fresh) {
    const task = tasks.find((item) => item.id === id);
    const change = state.changes[id];
    toast("Срок изменился", task.title + ": " + signatureText(change.from) + " → " + signatureText(change.to));
  }
}

export function changeFor(task) {
  const change = state.changes[task.id];
  const recent = change && Date.now() - change.at < 3 * 86400000;
  return recent && change.to === signature(task) ? change : null;
}

/* ---------- Действия студента ---------- */
export function doneToday(day = today()) {
  const diary = load("done-today", {});
  return diary.day === day && diary.items ? diary : { day, items: {} };
}

export const spentToday = () => Object.values(doneToday().items).reduce((sum, minutes) => sum + minutes, 0);

export function setDone(task, done, { undo = true } = {}) {
  const day = today();
  const diary = doneToday(day);
  if (done) {
    state.done.add(task.id);
    // Сделанное занимало место в плане: без этой записи ВАСЯ выдал бы вместо него новое дело.
    const minutes = state.dashboard.plan.blocks
      .filter((block) => block.task_id === task.id).reduce((sum, block) => sum + block.minutes, 0);
    if (minutes) diary.items[task.id] = minutes;
  } else {
    state.done.delete(task.id);
    delete diary.items[task.id];
  }
  save("done-today", diary);
  save("done", [...state.done].slice(-1000));
  if (undo) {
    toast(done ? "Готово" : "Снова в работе", task.title, "info",
      { label: "Отменить", run: () => setDone(task, !done, { undo: false }) });
  }
  emit("personal");
}

export function setHidden(task, hidden, { undo = true } = {}) {
  if (hidden) state.hidden.add(task.id);
  else state.hidden.delete(task.id);
  save("hidden", [...state.hidden].slice(-1000));
  if (undo && hidden) {
    toast("Задание скрыто", task.title, "info",
      { label: "Вернуть", run: () => setHidden(task, false, { undo: false }) });
  }
  emit("personal");
}

export function showHidden() {
  state.hidden.clear();
  save("hidden", []);
  emit("personal");
}

export function setOverride(task, patch) {
  const own = state.own.find((item) => item.id === task.id);
  if (own && patch.minutes) { saveOwn({ ...own, minutes: patch.minutes }); return; }
  state.overrides[task.id] = { ...state.overrides[task.id], ...patch };
  save("overrides", state.overrides);
  emit("personal");
}

export function saveOwn(item) {
  const index = state.own.findIndex((entry) => entry.id === item.id);
  if (index < 0) state.own.push(item);
  else state.own[index] = item;
  // Длительность своего задания хранится в нём самом: старая правка её бы перекрыла.
  if (state.overrides[item.id]?.minutes) {
    delete state.overrides[item.id].minutes;
    if (!Object.keys(state.overrides[item.id]).length) delete state.overrides[item.id];
    save("overrides", state.overrides);
  }
  const stored = save("own-tasks", state.own);
  if (!stored) toast("Браузер не сохранил задание", "Хранилище закрыто или заполнено. Задание пропадёт после перезагрузки.", "error");
  emit("personal");
}

export function removeOwn(id) {
  const index = state.own.findIndex((entry) => entry.id === id);
  if (index < 0) return;
  const [item] = state.own.splice(index, 1);
  save("own-tasks", state.own);
  toast("Задание удалено", item.title, "info", { label: "Вернуть", run: () => saveOwn(item) });
  emit("personal");
}

export function saveSettings(patch) {
  state.settings = { ...state.settings, ...patch };
  save("settings", state.settings);
  emit("settings");
}

/* ---------- Запрос плана ---------- */
/** Только сроки и оценки времени: названия и тексты заданий на сервер не уходят. */
export function planRequest({ tasks, classes, settings, day, spent = 0 }) {
  const plannable = tasks.filter((task) => !isDone(task)).slice(0, 500);
  const busy = classes.filter((item) => (item.date ? item.date === day : item.dow === weekdayIndex(day)))
    .filter((item) => item.start && item.end > item.start)
    .slice(0, 20).map(({ start, end }) => ({ start, end }));
  const { dayStart, dayEnd } = settings;
  const hours = dayStart && dayEnd && dayEnd <= dayStart ? {} : {
    ...(dayStart ? { day_start: dayStart } : {}), ...(dayEnd ? { day_end: dayEnd } : {}),
  };
  return {
    available_minutes: Math.max(0, settings.minutes - spent),
    busy,
    ...hours,
    tasks: plannable.map((task) => ({
      id: task.id,
      kind: task.kind || "assignment",
      due_at: task.due_at || null,
      due_date: task.due_at ? null : task.due_date || null,
      estimated_minutes: minutesFor(task) || null,
      priority: state.overrides[task.id]?.priority || null,
      due_requires_confirmation: Boolean(task.due_requires_confirmation),
      deadline_changed: Boolean(changeFor(task) || task.deadline_changed),
    })),
  };
}

export const nextDays = (count) => Array.from({ length: count }, (_, index) => addDays(today(), index));
