// Экран «Сегодня»: сводка дня, лента на две недели, план и ближайшие сроки.
import { $, button, clock, counted, dayMonth, daysBetween, duration, emit, flip, keepPlace, node, snapshot, weekday, weekdayIndex } from "./core.js";
import {
  compareTasks, deadline, dueShort, isDone, isOverdue, isStudy, isToday, minutesFor, nextDays, sourceName, spentToday, state, taskById, today,
} from "./store.js";
import { dateTile, doneButton, marks, materialLinks } from "./task-card.js";
import { classesOn, loadClasses } from "./timetable.js";

const WEEKDAY_IN = ["в понедельник", "во вторник", "в среду", "в четверг", "в пятницу", "в субботу", "в воскресенье"];

const active = () => state.dashboard.tasks.filter((task) => !isDone(task) && !isStudy(task));

function greeting(steps, risky, overdue) {
  const hour = Number(clock(new Date()).slice(0, 2));
  if (risky) return "Вааась, сегодня плотно";
  if (overdue) return "Вааась, есть хвосты";
  if (!steps) return hour < 5 ? "Вааась, иди спать" : "Вааась, выдохни";
  if (hour >= 5 && hour < 12) return "Вааась, доброе утро";
  return "Вааась, не кипишуй";
}

export function renderHero() {
  const { plan } = state.dashboard;
  const tasks = active();
  const planned = plan.blocks.filter((block) => { const task = taskById(block.task_id); return task && !isDone(task); });
  const urgent = planned.filter((block) => !isStudy(taskById(block.task_id)));
  const minutes = urgent.reduce((sum, block) => sum + block.minutes, 0);
  const steps = new Set(urgent.map((block) => block.task_id)).size;
  const overdue = tasks.filter(isOverdue);
  $("#hero-eyebrow").textContent = greeting(steps, plan.at_risk_task_ids.length, overdue.length);
  $("#hero-title").textContent = steps
    ? "На сегодня " + counted(steps, "дело", "дела", "дел") + " на " + duration(minutes).replace(/ /g, "\u00a0")
    : spentToday() ? "Всё важное на сегодня сделано"
    : state.planFailed && !planned.length ? "Нет связи, план не пересчитан"
    : planned.length ? "Срочного нет, можно повторить материал"
      : tasks.length ? "На сегодня ничего срочного" : "Сроков пока нет, день свободен";

  const facts = [];
  const next = tasks.filter((task) => deadline(task).day && !isOverdue(task)).sort(compareTasks)[0];
  if (next) facts.push(["Ближайший срок", next.title + ": " + dueShort(next), isToday(next)]);
  const week = tasks.filter((task) => {
    const day = deadline(task).day;
    return day && !isOverdue(task) && daysBetween(today(), day) <= 7;
  });
  if (week.length) {
    const byDay = new Map();
    for (const task of week) byDay.set(deadline(task).day, (byDay.get(deadline(task).day) || 0) + 1);
    const [peak, count] = [...byDay].sort((a, b) => b[1] - a[1])[0];
    facts.push(["За неделю", counted(week.length, "срок", "срока", "сроков")
      + (count > 1 ? ", больше всего " + WEEKDAY_IN[weekdayIndex(peak)] : "")]);
  }
  if (overdue.length) facts.push(["Просрочено", counted(overdue.length, "задание", "задания", "заданий"), true]);
  const done = state.dashboard.tasks.filter((task) => isDone(task)).length;
  if (done) facts.push(["Уже готово", counted(done, "задание", "задания", "заданий")]);
  $("#hero-facts").replaceChildren(...facts.slice(0, 3).map(([label, value, hot]) => {
    const item = node("div", "fact");
    item.append(node("dt", "", label), node("dd", hot ? "is-hot" : "", value));
    return item;
  }));
}

/* ---------- Лента на две недели: видно, где сроки встают плотно ---------- */
export function renderStrip() {
  const byDay = new Map();
  for (const task of active()) {
    const day = deadline(task).day;
    if (day && !isOverdue(task)) byDay.set(day, [...(byDay.get(day) || []), task]);
  }
  const list = $("#fortnight");
  list.classList.toggle("is-new", !list.childElementCount);
  list.replaceChildren(...nextDays(14).map((day, index) => {
    const tasks = (byDay.get(day) || []).sort(compareTasks);
    const item = node("li");
    item.style.setProperty("--i", index);
    const names = tasks.map((task) => task.title).join(", ");
    const cell = button("fortnight-day", null, () => emit("open-day", day),
      weekday(day, "long") + ", " + dayMonth(day, "long") + ": "
      + (tasks.length ? counted(tasks.length, "срок", "срока", "сроков") + ". " + names : "сроков нет"));
    if (index === 0) cell.classList.add("is-today");
    if (weekdayIndex(day) > 4) cell.classList.add("is-weekend");
    cell.disabled = !tasks.length;
    if (names) cell.title = names;
    const dots = node("span", "fortnight-dots");
    for (const task of tasks.slice(0, tasks.length > 4 ? 3 : 4)) {
      dots.append(node("i", task.kind === "exam" ? "is-exam" : ""));
    }
    if (tasks.length > 4) dots.append(node("b", "", "+" + (tasks.length - 3)));
    cell.append(node("span", "fortnight-week", weekday(day)), node("strong", "", String(Number(day.slice(8)))), dots);
    item.append(cell);
    return item;
  }));
}

/* ---------- План ---------- */
/** Пары стоят в плане рядом с делами: так видно весь день. */
function dayRows(plan) {
  const lessons = classesOn(loadClasses(), today()).map((lesson) => ({ lesson, at: lesson.start }));
  const blocks = plan.blocks.map((block) => ({ block, at: clock(block.starts_at) }));
  return [...lessons, ...blocks].sort((a, b) => a.at.localeCompare(b.at));
}

function lessonRow(lesson) {
  const item = node("li", "plan-item is-class");
  item.dataset.key = "class:" + lesson.id;
  const time = node("div", "plan-time");
  time.append(node("strong", "", lesson.start), node("span", "", lesson.end > lesson.start ? "до " + lesson.end : ""));
  const rail = node("div", "plan-rail");
  rail.setAttribute("aria-hidden", "true");
  rail.append(node("span", "plan-node"), node("span", "plan-line"));
  const card = node("div", "plan-card");
  const copy = node("div", "plan-copy");
  copy.append(node("span", "plan-course", [lesson.kind, lesson.room].filter(Boolean).join(", ")),
    node("strong", "plan-lesson", lesson.course));
  card.append(copy);
  item.append(time, rail, card);
  return item;
}

export function renderPlan() {
  const { plan } = state.dashboard;
  const list = $("#plan-list");
  const planned = plan.blocks.reduce((sum, block) => sum + block.minutes, 0);
  const spent = spentToday();
  const total = plan.available_minutes + spent;
  $("#budget-fill").style.width = (total ? Math.min((planned + spent) / total, 1) * 100 : 0) + "%";
  $("#budget-text").textContent = !total ? "Время на учёбу не задано"
    : spent && !planned ? "Сделано на " + duration(spent) + ", на сегодня хватит"
      : "Занято " + duration(planned + spent) + " из " + duration(total) + (spent ? ", сделано " + duration(spent) : "");

  const before = snapshot(list);
  keepPlace(list, () => list.replaceChildren(...dayRows(plan).map(({ block, lesson }, index) => {
    if (lesson) return lessonRow(lesson);
    const task = taskById(block.task_id);
    const item = node("li", "plan-item");
    item.dataset.key = block.task_id + ":" + (index && plan.blocks.indexOf(block));
    if (isToday(task)) item.classList.add("is-due-today");
    if (isDone(task)) item.classList.add("is-done");
    if (state.fresh.has(task.id)) item.classList.add("just-changed");
    const time = node("div", "plan-time");
    time.append(node("strong", "", clock(block.starts_at)), node("span", "", block.minutes + " мин"));
    const rail = node("div", "plan-rail");
    rail.setAttribute("aria-hidden", "true");
    rail.append(node("span", "plan-node"), node("span", "plan-line"));
    const card = node("div", "plan-card");
    const copy = node("div", "plan-copy");
    const course = node("span", "plan-course", task.course + (isStudy(task) ? "" : ", " + dueShort(task)));
    course.append(...marks(task).filter((mark) => !mark.classList.contains("chip-exam")));
    const title = button("plan-title", task.title, () => emit("open-task", task.id));
    title.dataset.focus = "title";
    copy.append(course, title, node("p", "plan-reason", block.reason));
    if (task.materials.length) copy.append(materialLinks(task));
    card.append(copy, doneButton(task));
    item.append(time, rail, card);
    return item;
  })));
  flip(list, before);
  $("#plan-empty").hidden = plan.blocks.length > 0;
  if (!plan.blocks.length) {
    const waiting = active().length;
    const [title, text] = state.planFailed
      ? ["План не пересчитан", "Нет связи с сервером. Задания и сроки на месте, план появится, когда связь вернётся."]
      : spent ? ["План на сегодня выполнен", "Остальное подождёт до завтра."]
      : !waiting ? ["Планировать пока нечего", "Добавь дело строкой выше, и ВАСЯ найдёт ему время."]
        : !total ? ["Время на учёбу не задано", "Выбери часы в настройках, и ВАСЯ разложит задания."]
          : ["На сегодня ничего срочного", "Все сроки дальше, чем ВАСЯ планирует заранее."];
    $("#plan-empty-title").textContent = title;
    $("#plan-empty-text").textContent = text;
  }

  const risky = plan.at_risk_task_ids.map(taskById).filter((task) => task && !isDone(task));
  const alert = $("#plan-risk");
  alert.hidden = !risky.length;
  if (risky.length) {
    alert.replaceChildren(node("strong", "", "Сегодня может не хватить времени"),
      node("p", "", risky.map((task) => "«" + task.title + "»").join(", ")
        + ": до срока всё не помещается. Начни с " + (risky.length > 1 ? "них" : "него") + " или добавь время."));
  }

  const later = plan.unscheduled_task_ids.map(taskById)
    .filter((task) => task && !isDone(task) && !isStudy(task));
  $("#overload").hidden = !later.length;
  if (later.length) {
    $("#overload-title").textContent = "Сегодня не помещается: " + counted(later.length, "задание", "задания", "заданий");
    $("#overload-list").replaceChildren(...later.slice(0, 6).map((task) => {
      const item = node("li");
      const minutes = minutesFor(task);
      item.append(button("link-button", task.title, () => emit("open-task", task.id)),
        node("span", "", dueShort(task) + (minutes ? ", около " + duration(minutes) : "")));
      return item;
    }));
    if (later.length > 6) {
      $("#overload-list").append(node("li", "overload-more", "и ещё " + (later.length - 6)));
    }
  }
  $("#plan-note").textContent = plan.note;
  // Пустой план уже объясняет карточка выше.
  $("#plan-note").hidden = !plan.note || !plan.blocks.length;
}

export function renderDeadlines() {
  const list = $("#deadline-list");
  const tasks = active().filter((task) => deadline(task).day || task.due_requires_confirmation)
    .sort(compareTasks).slice(0, 6);
  const before = snapshot(list);
  keepPlace(list, () => list.replaceChildren(...tasks.map((task) => {
    const item = node("li", "deadline-item");
    item.dataset.key = task.id;
    if (state.fresh.has(task.id)) item.classList.add("just-changed");
    const copy = node("div", "deadline-copy");
    const title = button("deadline-title", task.title, () => emit("open-task", task.id));
    title.dataset.focus = "title";
    const due = deadline(task);
    const far = due.day && daysBetween(today(), due.day) > 1;
    const note = due.kind === "date" ? ", время не указано" : far ? ", до " + due.time : "";
    const meta = node("span", "deadline-meta", task.course + note);
    copy.append(title, meta);
    const chips = marks(task);
    if (chips.length) { const row = node("span", "task-meta"); row.append(...chips); copy.append(row); }
    if (task.evidence[0]) copy.append(node("span", "deadline-source", sourceName(task.evidence[0].source_id)));
    item.append(dateTile(task), copy, doneButton(task));
    return item;
  })));
  flip(list, before);
  $("#deadlines-empty").hidden = tasks.length > 0;
}

export function renderToday() {
  renderHero();
  renderStrip();
  renderPlan();
  renderDeadlines();
}
