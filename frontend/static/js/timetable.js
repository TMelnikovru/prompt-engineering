// Раздел «Расписание»: недельная сетка (Пн–Вс) с парами, дедлайнами Вики ФКН,
// лекциями из Telegram-дайджестов и блоками плана дня + сводка активных курсов.

import { $, $$, addDays, clock, dateKey, dayMonth, emit, load, node, safeUrl, save, toast, tz, weekdayIndex } from "./core.js";
import { deadline, isDone, isStudy, state as app } from "./store.js";
import { parseCalendar } from "./ics.js";

const DAY_NAMES = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
const DAY_FULL = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"];
const HSE_SLOTS = [
  ["09:30", "10:50", "1 пара · 09:30–10:50"],
  ["11:10", "12:30", "2 пара · 11:10–12:30"],
  ["13:00", "14:20", "3 пара · 13:00–14:20"],
  ["14:40", "16:00", "4 пара · 14:40–16:00"],
  ["16:20", "17:40", "5 пара · 16:20–17:40"],
  ["18:10", "19:30", "6 пара · 18:10–19:30"],
  ["19:40", "21:00", "7 пара · 19:40–21:00"],
];

const mondayOf = (day) => addDays(day, -weekdayIndex(day));
export const loadClasses = () => load("timetable-classes", []);
/** Пара из файла стоит на своей дате, вписанная вручную повторяется каждую неделю. */
export const classesOn = (classes, day) => classes
  .filter((item) => (item.date ? item.date === day : item.dow === weekdayIndex(day)))
  .sort((a, b) => a.start.localeCompare(b.start));

export function createTimetableController({ getRecommendations }) {
  const state = {
    weekOffset: 0,
    filter: "all",
    classes: loadClasses(),
  };

  function persistClasses() {
    save("timetable-classes", state.classes);
    emit("personal"); // Пары занимают время: план дня пересчитывается.
  }

  function currentCourses() {
    const dash = app.dashboard;
    if (!dash) return [];
    const byCourse = new Map();
    for (const mat of dash.materials || []) {
      if (!byCourse.has(mat.course)) {
        byCourse.set(mat.course, { name: mat.course, materials: 0, deadlines: 0, wikiUrl: null });
      }
      const entry = byCourse.get(mat.course);
      entry.materials += 1;
      if (!entry.wikiUrl && mat.url?.includes("wiki.cs.hse.ru")) entry.wikiUrl = mat.url;
    }
    for (const task of dash.tasks || []) {
      if (isStudy(task) || isDone(task)) continue;
      if (!byCourse.has(task.course)) {
        byCourse.set(task.course, { name: task.course, materials: 0, deadlines: 0, wikiUrl: null });
      }
      if (task.due_at || task.due_date) byCourse.get(task.course).deadlines += 1;
    }
    return [...byCourse.values()].sort((a, b) => a.name.localeCompare(b.name, "ru"));
  }

  function syncCourseDatalist() {
    const dl = $("#tt-course-options");
    if (!dl) return;
    dl.replaceChildren(...currentCourses().map((c) => {
      const opt = document.createElement("option");
      opt.value = c.name;
      return opt;
    }));
  }

  function render() {
    const grid = $("#tt-grid");
    if (!grid) return;
    const dash = app.dashboard;
    const rec = getRecommendations?.();
    const todayIso = dash?.plan?.date || dateKey();
    const baseMonday = mondayOf(todayIso);
    const weekStart = addDays(baseMonday, state.weekOffset * 7);
    const weekDays = Array.from({ length: 7 }, (_, i) => addDays(weekStart, i));
    const weekSet = new Set(weekDays);

    const rangeLabel = $("#tt-week-range");
    if (rangeLabel) {
      rangeLabel.textContent = `${dayMonth(weekDays[0])} — ${dayMonth(weekDays[6])}`;
    }

    syncCourseDatalist();
    $("#tt-clear").hidden = !state.classes.some((item) => item.date);

    // Собираем события по дням недели.
    const byDay = new Map(weekDays.map((day) => [day, []]));

    // 1. Повторяющиеся пары студента.
    if (state.filter === "all" || state.filter === "class") {
      for (const day of weekDays) {
        for (const cls of classesOn(state.classes, day)) {
          byDay.get(day).push({
            kind: "class",
            id: cls.id,
            sortTime: cls.start || "09:30",
            timeLabel: cls.end && cls.end !== cls.start ? `${cls.start}–${cls.end}` : cls.start,
            title: cls.course,
            subtitle: cls.room || "",
            badge: cls.kind || "Пара",
            removable: true,
          });
        }
      }
    }

    // 2. Блоки «Плана на сегодня» из dashboard.
    if (dash && (state.filter === "all" || state.filter === "plan")) {
      const taskMap = new Map((dash.tasks || []).map((t) => [t.id, t]));
      for (const block of dash.plan?.blocks || []) {
        const day = dateKey(block.starts_at);
        if (!weekSet.has(day)) continue;
        const task = taskMap.get(block.task_id);
        if (!task || isDone(task)) continue;
        const startStr = clock(block.starts_at);
        byDay.get(day).push({
          kind: "plan",
          sortTime: startStr,
          timeLabel: `${startStr} · ${block.minutes} мин`,
          title: task.title,
          subtitle: task.course,
          badge: "План дня",
          taskId: task.id,
        });
      }
    }

    // 3. Дедлайны с Вики ФКН (и SmartLMS).
    if (dash && (state.filter === "all" || state.filter === "deadline")) {
      for (const task of dash.tasks || []) {
        const { day, time: tStr } = deadline(task);
        if (!day || !weekSet.has(day) || isDone(task)) continue;
        byDay.get(day).push({
          kind: "deadline",
          sortTime: tStr || "23:59",
          timeLabel: tStr ? (task.kind === "exam" ? tStr : `до ${tStr}`) : "время не указано",
          title: task.title,
          subtitle: task.course,
          badge: task.due_requires_confirmation ? "Срок уточняется" : task.kind === "exam" ? "Контрольная" : "Срок",
          taskId: task.id,
        });
      }
    }

    // 4. Лекции и события из Telegram-дайджестов (разделяем строго по категории).
    if (rec && (state.filter === "all" || state.filter === "lecture" || state.filter === "event")) {
      for (const item of rec.items || []) {
        const isLecture = item.category === "lecture";
        const itemFilter = isLecture ? "lecture" : "event";
        if (state.filter !== "all" && state.filter !== itemFilter) continue;
        const itemKind = isLecture ? "telegram" : "event";

        const day = item.starts_at ? dateKey(item.starts_at) : item.start_date;
        if (day && weekSet.has(day)) {
          const tStr = item.starts_at ? clock(item.starts_at) : "";
          byDay.get(day).push({
            kind: itemKind,
            sortTime: tStr || "18:00",
            timeLabel: tStr || item.date_text || "весь день",
            title: item.title,
            subtitle: item.organizer || item.source_title,
            badge: item.category_label,
            url: item.details_url || item.source_url,
          });
        }
        const regDay = item.registration_deadline_date;
        if (regDay && weekSet.has(regDay) && regDay !== day) {
          byDay.get(regDay).push({
            kind: itemKind,
            sortTime: "23:50",
            timeLabel: item.registration_deadline_text || "регистрация",
            title: "Регистрация: " + item.title,
            subtitle: item.source_title,
            badge: "Регистрация",
            url: item.details_url || item.source_url,
          });
        }
      }
    }

    // Рендер 7 колонок (Пн–Вс).
    grid.replaceChildren(...weekDays.map((day, idx) => {
      const col = node("section", "tt-day");
      col.classList.toggle("is-today", day === todayIso);
      col.classList.toggle("is-past", day < todayIso);
      col.classList.toggle("is-free", !byDay.get(day).length);
      const head = node("header", "tt-day-head");
      const titleWrap = node("div", "tt-day-title");
      titleWrap.append(node("strong", "", DAY_NAMES[idx]), node("span", "", dayMonth(day)));
      head.append(titleWrap);
      if (day === todayIso) head.append(node("span", "tt-today-pill", "Сегодня"));
      col.append(head);

      const items = byDay.get(day).sort((a, b) => a.sortTime.localeCompare(b.sortTime));
      const body = node("div", "tt-day-body");
      if (!items.length) {
        body.append(node("p", "tt-empty-day", "Свободно"));
      } else {
        for (const ev of items) {
          const card = node("article", `tt-item tt-item-${ev.kind}`);
          const top = node("div", "tt-item-top");
          top.append(node("span", "tt-item-time", ev.timeLabel), node("span", "tt-item-badge", ev.badge));
          if (ev.removable) {
            const del = node("button", "tt-item-del", "×");
            del.type = "button";
            del.title = "Удалить пару";
            del.setAttribute("aria-label", "Удалить пару: " + ev.title);
            del.addEventListener("click", () => {
              const removed = state.classes.find((c) => c.id === ev.id);
              const change = (classes) => { state.classes = classes; persistClasses(); render(); };
              change(state.classes.filter((c) => c.id !== ev.id));
              toast("Пара удалена", removed.course, "info", {
                label: "Вернуть", run: () => change([...state.classes, removed]),
              });
            });
            top.append(del);
          }
          card.append(top);
          const href = safeUrl(ev.url);
          if (ev.taskId) {
            const open = node("button", "tt-item-title", ev.title);
            open.type = "button";
            open.addEventListener("click", () => emit("open-task", ev.taskId));
            card.append(open);
          } else if (href) {
            const a = node("a", "tt-item-title", ev.title);
            a.href = href;
            a.target = "_blank";
            a.rel = "noopener noreferrer";
            card.append(a);
          } else {
            card.append(node("strong", "tt-item-title", ev.title));
          }
          if (ev.subtitle) card.append(node("span", "tt-item-sub", ev.subtitle));
          body.append(card);
        }
      }
      col.append(body);
      return col;
    }));

    // Сводка текущих курсов учебного плана с Вики ФКН.
    const coursesWrap = $("#tt-courses");
    if (coursesWrap) {
      const courses = currentCourses();
      if (!courses.length) {
        coursesWrap.replaceChildren(
          node("p", "settings-hint", "Курсы появятся, когда ВАСЯ прочитает страницы твоей программы.")
        );
      } else {
        coursesWrap.replaceChildren(...courses.map((c) => {
          const card = node("div", "tt-course-card");
          const href = safeUrl(c.wikiUrl);
          if (href) {
            const a = node("a", "tt-course-name", c.name);
            a.href = href;
            a.target = "_blank";
            a.rel = "noopener noreferrer";
            card.append(a);
          } else {
            card.append(node("strong", "tt-course-name", c.name));
          }
          const stats = [];
          if (c.deadlines) stats.push(`сроков: ${c.deadlines}`);
          if (c.materials) stats.push(`материалов: ${c.materials}`);
          card.append(node("span", "tt-course-meta", stats.join(", ") || "Страница курса"));
          return card;
        }));
      }
    }
  }

  // Заполняем пресеты звонков ВШЭ.
  const slotSelect = $("#tt-slot");
  if (slotSelect) {
    slotSelect.replaceChildren(...HSE_SLOTS.map(([start, end, label]) => {
      const opt = document.createElement("option");
      opt.value = `${start}|${end}`;
      opt.textContent = label;
      return opt;
    }));
  }
  const daySelect = $("#tt-day-select");
  if (daySelect) {
    daySelect.replaceChildren(...DAY_FULL.slice(0, 6).map((name, idx) => {
      const opt = document.createElement("option");
      opt.value = String(idx);
      opt.textContent = name;
      return opt;
    }));
  }

  $("#tt-prev-week")?.addEventListener("click", () => { state.weekOffset -= 1; render(); });
  $("#tt-this-week")?.addEventListener("click", () => { state.weekOffset = 0; render(); });
  $("#tt-next-week")?.addEventListener("click", () => { state.weekOffset += 1; render(); });

  $$("[data-tt-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.filter = btn.dataset.ttFilter;
      $$("[data-tt-filter]").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
      render();
    });
  });

  $("#tt-add-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const course = form.elements.course.value.trim();
    if (!course) return;
    const [start, end] = (form.elements.slot.value || "09:30|10:50").split("|");
    state.classes.push({
      id: "cls-" + Date.now() + "-" + Math.random().toString(36).slice(2, 6),
      dow: Number(form.elements.dow.value),
      start,
      end,
      course,
      kind: form.elements.kind.value || "Лекция",
      room: form.elements.room.value.trim(),
    });
    persistClasses();
    form.elements.course.value = "";
    form.elements.room.value = "";
    const details = $("#tt-add-details");
    if (details) details.open = false;
    render();
  });

  $("#tt-file").addEventListener("change", async (event) => {
    const [file] = event.target.files;
    event.target.value = "";
    if (!file) return;
    try {
      if (file.size > 5_000_000) throw new Error("Файл больше 5 МБ: выбери период покороче.");
      const found = parseCalendar(await file.text(), tz());
      if (!found.length) throw new Error("В файле нет занятий со временем.");
      // Новый файл заменяет прошлый: перенесённые пары не остаются на старом месте.
      state.classes = [
        ...state.classes.filter((item) => !item.date),
        ...found.map((item, index) => ({ ...item, id: "ics-" + index })),
      ];
      persistClasses();
      const today = app.dashboard?.plan?.date || dateKey();
      const next = found.find((item) => item.date >= today);
      const target = mondayOf((next || found.at(-1)).date);
      state.weekOffset = Math.round((Date.parse(target) - Date.parse(mondayOf(today))) / (7 * 86400000));
      $("#tt-add-details").open = false;
      render();
      toast("Расписание загружено", "Занятий: " + found.length + ", с " + dayMonth(found[0].date) + " по " + dayMonth(found.at(-1).date) + ".");
    } catch (error) { toast("Файл не подошёл", error.message, "error"); }
  });

  $("#tt-clear").addEventListener("click", () => {
    const previous = state.classes;
    const change = (classes) => { state.classes = classes; persistClasses(); render(); };
    change(previous.filter((item) => !item.date));
    toast("Пары из файла удалены", "", "info", { label: "Вернуть", run: () => change(previous) });
  });

  return {
    render,
    reload: () => { state.classes = loadClasses(); render(); },
    classes: () => state.classes,
  };
}
