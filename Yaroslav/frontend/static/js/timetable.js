// Раздел «Расписание»: недельная сетка (Пн–Вс) с парами, дедлайнами Вики ФКН,
// лекциями из Telegram-дайджестов и блоками плана дня + сводка активных курсов.

const STORE = "hse-agent:";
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

function load(key, fallback) {
  try {
    const raw = localStorage.getItem(STORE + key);
    return raw ? JSON.parse(raw) : fallback;
  } catch {
    return fallback;
  }
}

function save(key, value) {
  try { localStorage.setItem(STORE + key, JSON.stringify(value)); } catch { /* приватный режим */ }
}

function node(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined) item.textContent = text;
  return item;
}

function safeHref(url) {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : null;
  } catch {
    return null;
  }
}

function isoDate(d) {
  const y = d.getUTCFullYear();
  const m = String(d.getUTCMonth() + 1).padStart(2, "0");
  const day = String(d.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function addDays(iso, delta) {
  const d = new Date(iso + "T12:00:00Z");
  d.setUTCDate(d.getUTCDate() + delta);
  return isoDate(d);
}

function mondayOf(iso) {
  const d = new Date(iso + "T12:00:00Z");
  const dow = (d.getUTCDay() + 6) % 7; // 0 = Пн .. 6 = Вс
  d.setUTCDate(d.getUTCDate() - dow);
  return isoDate(d);
}

function shortDayMonth(iso) {
  return new Intl.DateTimeFormat("ru-RU", { timeZone: "UTC", day: "numeric", month: "short" })
    .format(new Date(iso + "T12:00:00Z")).replace(".", "");
}

function dateInTz(isoDatetime, tz) {
  return new Intl.DateTimeFormat("sv-SE", {
    timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit",
  }).format(new Date(isoDatetime));
}

function timeInTz(isoDatetime, tz) {
  return new Intl.DateTimeFormat("ru-RU", {
    timeZone: tz, hour: "2-digit", minute: "2-digit",
  }).format(new Date(isoDatetime));
}

export function createTimetableController({ getDashboard, getRecommendations }) {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

  const state = {
    weekOffset: 0,
    filter: "all",
    classes: load("timetable-classes", []),
  };

  function persistClasses() {
    save("timetable-classes", state.classes);
  }

  function currentCourses() {
    const dash = getDashboard?.();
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
      if (task.evidence?.some((e) => e.source_id === "telegram_channels")) continue;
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
    const dash = getDashboard?.();
    const rec = getRecommendations?.();
    const tz = dash?.meta?.timezone || rec?.timezone || "Europe/Moscow";
    const todayIso = dash?.plan?.date || dateInTz(new Date().toISOString(), tz);
    const baseMonday = mondayOf(todayIso);
    const weekStart = addDays(baseMonday, state.weekOffset * 7);
    const weekDays = Array.from({ length: 7 }, (_, i) => addDays(weekStart, i));
    const weekSet = new Set(weekDays);

    const rangeLabel = $("#tt-week-range");
    if (rangeLabel) {
      rangeLabel.textContent = `${shortDayMonth(weekDays[0])} — ${shortDayMonth(weekDays[6])}`;
    }

    syncCourseDatalist();

    // Собираем события по дням недели.
    const byDay = new Map(weekDays.map((day) => [day, []]));

    // 1. Повторяющиеся пары студента.
    if (state.filter === "all" || state.filter === "class") {
      for (const cls of state.classes) {
        const day = weekDays[cls.dow];
        if (!day) continue;
        byDay.get(day).push({
          kind: "class",
          id: cls.id,
          sortTime: cls.start || "09:30",
          timeLabel: cls.end ? `${cls.start}–${cls.end}` : cls.start,
          title: cls.course,
          subtitle: [cls.kind, cls.room].filter(Boolean).join(" · "),
          badge: cls.kind || "Пара",
          removable: true,
        });
      }
    }

    // 2. Блоки «Плана на сегодня» из dashboard.
    if (dash && (state.filter === "all" || state.filter === "plan")) {
      const taskMap = new Map((dash.tasks || []).map((t) => [t.id, t]));
      for (const block of dash.plan?.blocks || []) {
        const day = dateInTz(block.starts_at, tz);
        if (!weekSet.has(day)) continue;
        const task = taskMap.get(block.task_id);
        if (!task) continue;
        const startStr = timeInTz(block.starts_at, tz);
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
        if (task.evidence?.some((e) => e.source_id === "telegram_channels")) continue;
        const day = task.due_at ? dateInTz(task.due_at, tz) : task.due_date;
        if (!day || !weekSet.has(day)) continue;
        const tStr = task.due_at ? timeInTz(task.due_at, tz) : "";
        byDay.get(day).push({
          kind: "deadline",
          sortTime: tStr || "23:59",
          timeLabel: tStr ? `до ${tStr}` : "в течение дня",
          title: task.title,
          subtitle: task.course,
          badge: "Дедлайн",
          taskId: task.id,
          url: task.materials?.[0] || task.evidence?.[0]?.url,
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

        const day = item.starts_at ? dateInTz(item.starts_at, tz) : item.start_date;
        if (day && weekSet.has(day)) {
          const tStr = item.starts_at ? timeInTz(item.starts_at, tz) : "";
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
      if (day === todayIso) col.classList.add("is-today");
      const head = node("header", "tt-day-head");
      const titleWrap = node("div", "tt-day-title");
      titleWrap.append(node("strong", "", DAY_NAMES[idx]), node("span", "", shortDayMonth(day)));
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
            del.setAttribute("aria-label", "Удалить пару");
            del.addEventListener("click", () => {
              state.classes = state.classes.filter((c) => c.id !== ev.id);
              persistClasses();
              render();
            });
            top.append(del);
          }
          card.append(top);
          const href = safeHref(ev.url);
          if (ev.taskId) {
            const a = node("a", "tt-item-title", ev.title);
            a.href = "#tasks";
            a.dataset.openTask = ev.taskId;
            card.append(a);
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
          node("p", "settings-hint", "Выбери программу и группу в профиле, чтобы увидеть список текущих курсов с Вики ФКН.")
        );
      } else {
        coursesWrap.replaceChildren(...courses.map((c) => {
          const card = node("div", "tt-course-card");
          const href = safeHref(c.wikiUrl);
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
          if (c.materials) stats.push(`материалов: ${c.materials}`);
          if (c.deadlines) stats.push(`акт. дедлайнов: ${c.deadlines}`);
          card.append(node("span", "tt-course-meta", stats.join(" · ") || "Курс Вики ФКН"));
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

  return { render };
}
