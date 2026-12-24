// Раздел «Задания»: список по срокам, фильтры, быстрый ввод и форма своего задания.
import {
  $, $$, addDays, animate, button, counted, dayMonth, daysBetween, duration, emptyBlock, flip, keepPlace, node, options, safeUrl, snapshot, toast, weekday,
} from "./core.js";
import {
  compareTasks, deadline, isDone, isOverdue, isStudy, saveOwn, showHidden, state, today,
} from "./store.js";
import { parseQuickTask } from "./quick-add.js";
import { taskCard } from "./task-card.js";

const GROUPS = ["Просрочено", "Сегодня", "Завтра", "На этой неделе", "Позже", "Без срока", "Советы агента", "Готово"];

function groupOf(task) {
  if (isDone(task)) return "Готово";
  if (isStudy(task)) return "Советы агента";
  const { day } = deadline(task);
  if (!day) return "Без срока";
  if (isOverdue(task)) return "Просрочено";
  const offset = daysBetween(today(), day);
  if (offset === 0) return "Сегодня";
  if (offset === 1) return "Завтра";
  return offset <= 7 ? "На этой неделе" : "Позже";
}

function matches(task) {
  if (state.course && task.course !== state.course) return false;
  const { day } = deadline(task);
  if (state.day) return !isDone(task) && day === state.day;
  if (state.filter === "done") return isDone(task);
  if (state.filter === "all") return true;
  if (isDone(task) || isStudy(task)) return false;
  if (state.filter === "today") return day === today();
  if (state.filter === "week") return Boolean(day) && daysBetween(today(), day) <= 7;
  if (state.filter === "no-deadline") return !day;
  return true;
}

function renderCourses() {
  const courses = [...new Set(state.dashboard.tasks.map((task) => task.course))].sort((a, b) => a.localeCompare(b, "ru"));
  if (state.course && !courses.includes(state.course)) state.course = "";
  const select = $("#course-filter");
  options(select, courses.map((course) => [course, course]), "Все курсы");
  select.value = state.course;
  options($("#own-courses"), courses.map((course) => [course, course]));
}

function emptyList() {
  const all = state.dashboard.tasks.length;
  const add = button("button button-primary", "Добавить задание", () => openTaskDialog());
  if (!all) {
    return emptyBlock("Заданий пока нет",
      "На страницах твоих курсов будущих сроков не нашлось. Добавь своё: ВАСЯ поставит его в план.", add);
  }
  if (state.day) return emptyBlock("В этот день сроков нет", "Выбери другой день в ленте или сбрось дату.");
  if (state.filter === "done") return emptyBlock("Готовых заданий нет", "Отмечай сделанное кружком слева: оно соберётся здесь.");
  return emptyBlock("Здесь пусто", "Для этого фильтра заданий нет.");
}

export function renderTasks() {
  renderCourses();
  for (const item of $$("[data-filter]")) {
    item.setAttribute("aria-pressed", String(!state.day && item.dataset.filter === state.filter));
  }
  const day = $("#day-filter");
  day.hidden = !state.day;
  if (state.day) $("#day-filter-text").textContent = weekday(state.day) + ", " + dayMonth(state.day, "long");
  const list = $("#task-list");
  const before = snapshot(list);
  const visible = state.dashboard.tasks.filter(matches).sort(compareTasks);
  const groups = new Map(GROUPS.map((name) => [name, []]));
  for (const task of visible) groups.get(groupOf(task)).push(task);
  keepPlace(list, () => list.replaceChildren(...[...groups].filter(([, tasks]) => tasks.length).map(([name, tasks]) => {
    const section = node("section", "task-group");
    const heading = node("h2", "task-group-title", name);
    heading.append(node("span", "nav-count", String(tasks.length)));
    const items = node("ul", "task-list");
    items.append(...tasks.map((task) => taskCard(task, openTaskDialog)));
    section.append(heading, items);
    return section;
  }), ...(visible.length ? [] : [emptyList()])));
  flip(list, before);
  const restore = $("#tasks-restore-hidden");
  restore.hidden = !state.hidden.size;
  restore.textContent = "Вернуть скрытые: " + state.hidden.size;
}

/** Открывает карточку задания, сбросив фильтры. */
export function revealTask(id) {
  state.filter = "all";
  state.course = "";
  state.day = "";
  renderTasks();
  const card = $(`#task-list [data-key="${CSS.escape(id)}"]`);
  if (!card) return;
  const details = $("details", card);
  details.open = true;
  details.fill?.();
  requestAnimationFrame(() => {
    card.scrollIntoView({ block: "center", behavior: animate() ? "smooth" : "auto" });
    $("summary", card).focus({ preventScroll: true });
    if (animate()) card.animate([{ boxShadow: "0 0 0 4px rgb(112 86 172 / 45%)" }, { boxShadow: "0 0 0 0 rgb(112 86 172 / 0%)" }], { duration: 1400 });
  });
}

/* ---------- Быстрый ввод ---------- */
function describe(parsed) {
  const parts = [];
  if (parsed.date) {
    const offset = daysBetween(today(), parsed.date);
    const near = ["сегодня", "завтра"][offset];
    parts.push((near || weekday(parsed.date) + ", " + dayMonth(parsed.date, "long")) + (parsed.time ? " до " + parsed.time : ""));
  } else parts.push("без срока");
  if (parsed.minutes) parts.push("займёт " + duration(parsed.minutes));
  if (parsed.url) parts.push("со ссылкой");
  return parts.join(", ");
}

/** «матан: дз 5» → курс до двоеточия, если такой курс уже есть. */
function splitCourse(title) {
  const cut = title.search(/:(?!\/\/)/);
  if (cut < 2) return { title, course: "" };
  const prefix = title.slice(0, cut).trim();
  const course = [...new Set(state.dashboard.tasks.map((task) => task.course))]
    .find((name) => name.toLowerCase() === prefix.toLowerCase());
  const rest = title.slice(cut + 1).trim();
  return rest ? { title: rest[0].toUpperCase() + rest.slice(1), course: course || prefix } : { title, course: "" };
}

const newId = () => "own-" + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);

function setupQuickAdd() {
  const form = $("#quick-add");
  const input = $("#quick-add-input");
  const hint = $("#quick-add-hint");
  const idle = hint.textContent;
  input.addEventListener("input", () => {
    const parsed = parseQuickTask(input.value, today());
    hint.textContent = parsed.title ? "Добавим «" + parsed.title + "», " + describe(parsed) + "." : idle;
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const parsed = parseQuickTask(input.value, today());
    if (!parsed.title) { input.focus(); return; }
    saveOwn({ id: newId(), ...parsed, ...splitCourse(parsed.title), note: "" });
    toast("Добавлено в план", describe(parsed)[0].toUpperCase() + describe(parsed).slice(1) + ".");
    form.reset();
    hint.textContent = idle;
    input.focus();
  });
}

/* ---------- Форма своего задания ---------- */
let editing = null;

export function openTaskDialog(id = null) {
  const dialog = $("#task-dialog");
  const form = $("#task-form");
  editing = state.own.find((item) => item.id === id) || null;
  form.reset();
  $("#task-error").hidden = true;
  $("#task-dialog-title").textContent = editing ? "Изменить задание" : "Новое задание";
  $("#task-submit").textContent = editing ? "Сохранить" : "Добавить";
  const item = editing || {};
  for (const name of ["title", "course", "date", "time", "minutes", "note", "url"]) {
    form.elements[name].value = item[name] ?? "";
  }
  form.elements.exam.checked = item.kind === "exam";
  form.elements.date.max = addDays(today(), 730);
  if (!dialog.open) dialog.showModal();
  form.elements.title.focus();
}

function setupDialog() {
  const dialog = $("#task-dialog");
  const form = $("#task-form");
  const fail = (text, field) => {
    $("#task-error").textContent = text;
    $("#task-error").hidden = false;
    form.elements[field].focus();
  };
  $("#task-cancel").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const value = (name) => form.elements[name].value.trim();
    if (!value("title")) { fail("Напиши, что нужно сделать.", "title"); return; }
    if (value("time") && !value("date")) { fail("Время есть, а даты нет. Укажи день.", "date"); return; }
    if (value("url") && !safeUrl(value("url"))) { fail("Ссылка должна начинаться с https://", "url"); return; }
    const minutes = Math.round(Number(value("minutes")));
    saveOwn({
      id: editing?.id || newId(),
      title: value("title"),
      course: value("course"),
      date: value("date") || null,
      time: value("time") || null,
      minutes: minutes >= 5 ? minutes : null,
      note: value("note"),
      url: value("url"),
      kind: form.elements.exam.checked ? "exam" : "assignment",
    });
    toast(editing ? "Задание изменено" : "Добавлено в план", value("title"));
    dialog.close();
  });
}

export function setupTasks() {
  setupQuickAdd();
  setupDialog();
  for (const item of $$("[data-filter]")) {
    item.addEventListener("click", () => {
      state.filter = item.dataset.filter;
      state.day = "";
      if (state.dashboard) renderTasks();
    });
  }
  $("#course-filter").addEventListener("change", (event) => { state.course = event.target.value; renderTasks(); });
  $("#day-filter").addEventListener("click", () => { state.day = ""; renderTasks(); });
  $("#tasks-restore-hidden").addEventListener("click", () => {
    const count = state.hidden.size;
    showHidden();
    toast("Скрытые вернулись", counted(count, "задание", "задания", "заданий") + " снова в списке.");
  });
  for (const item of $$("[data-new-task]")) item.addEventListener("click", () => openTaskDialog());
}
