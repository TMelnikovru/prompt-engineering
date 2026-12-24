// Быстрый поиск (Ctrl+K): задания, материалы, курсы, активности и разделы в одном окне.
import { $, emit, node, safeUrl } from "./core.js";
import { dueShort, state } from "./store.js";
import { collectMaterials } from "./materials.js";
import { openTaskDialog } from "./tasks.js";
import { toggleTheme } from "./settings.js";

const LIMIT = 6;
const go = (hash) => () => { location.hash = hash; };
const SECTIONS = [
  ["Сегодня", "план дня", go("today")], ["Задания", "сроки, дедлайны, домашка", go("tasks")],
  ["Расписание", "пары, неделя", go("timetable")], ["Оценки", "баллы, формула, экзамен", go("grades")],
  ["Материалы", "лекции, конспекты", go("materials")], ["Активности", "лекции, хакатоны, события", go("recommendations")],
  ["ФКН", "стипендии, факультативы, справки", go("fkn")], ["Источники", "вики, telegram, подключения", go("sources")],
  ["Настройки", "часы, напоминания, календарь, тема", go("settings")], ["Аккаунт", "профиль, группа, выйти", go("account")],
];

let getActivities = () => [];
let results = [];
let selected = 0;

/** Все слова запроса должны найтись; совпадение с начала названия важнее. */
export function rank(query, title, extra = "") {
  const text = (title + " " + extra).toLowerCase().replace(/ё/g, "е");
  const words = query.toLowerCase().replace(/ё/g, "е").split(/\s+/).filter(Boolean);
  if (!words.length || !words.every((word) => text.includes(word))) return 0;
  const name = title.toLowerCase().replace(/ё/g, "е");
  if (name.startsWith(words[0])) return 3;
  return words.every((word) => name.includes(word)) ? 2 : 1;
}

function find(query) {
  const found = [];
  const push = (group, items) => {
    items.filter((item) => item.score).sort((a, b) => b.score - a.score).slice(0, LIMIT)
      .forEach((item) => found.push({ group, ...item }));
  };
  const actions = [
    { title: "Добавить задание", note: "своё, со сроком или без", words: "новое создать", run: () => openTaskDialog() },
    { title: "Обновить данные", note: "", words: "refresh", run: () => emit("reload") },
    { title: "Сменить тему", note: "светлая или тёмная", words: "dark", run: () => toggleTheme() },
  ];
  if (!query) {
    push("Действия", actions.map((item) => ({ ...item, score: 1 })));
    push("Разделы", SECTIONS.map(([title, note, run]) => ({ title, note, run, score: 1 })));
    return found;
  }
  const { tasks } = state.dashboard;
  push("Задания", tasks.map((task) => ({
    title: task.title, note: task.course + ", " + dueShort(task),
    score: rank(query, task.title, task.course + " " + (task.note || "")), run: () => emit("open-task", task.id),
  })));
  push("Материалы", collectMaterials().map((item) => ({
    title: item.title, note: item.course, score: rank(query, item.title, item.course),
    run: () => { const href = safeUrl(item.url); if (href) window.open(href, "_blank", "noopener"); else location.hash = "materials"; },
  })));
  push("Активности", getActivities().map((item) => ({
    title: item.title, note: item.source_title, score: rank(query, item.title, (item.topics || []).join(" ") + " " + (item.organizer || "")),
    run: () => { const href = safeUrl(item.details_url || item.source_url); if (href) window.open(href, "_blank", "noopener"); },
  })));
  push("Разделы", SECTIONS.map(([title, note, run]) => ({ title, note, run, score: rank(query, title, note) })));
  push("Действия", actions.map((item) => ({ ...item, score: rank(query, item.title, item.words) })));
  return found;
}

function select(index) {
  selected = results.length ? (index + results.length) % results.length : 0;
  results.forEach((_, position) => {
    const item = $("#search-item-" + position);
    item.setAttribute("aria-selected", String(position === selected));
    if (position === selected) item.scrollIntoView({ block: "nearest" });
  });
  if (results.length) $("#search-input").setAttribute("aria-activedescendant", "search-item-" + selected);
  else $("#search-input").removeAttribute("aria-activedescendant");
}

function open(item) {
  $("#search-dialog").close();
  item?.run();
}

function render() {
  const query = $("#search-input").value.trim();
  results = state.dashboard ? find(query) : [];
  const list = $("#search-results");
  const rows = [];
  results.forEach((item, index) => {
    if (item.group !== results[index - 1]?.group) {
      const heading = node("li", "search-group", item.group);
      heading.setAttribute("role", "presentation");
      rows.push(heading);
    }
    const row = node("li", "search-item");
    row.id = "search-item-" + index;
    row.setAttribute("role", "option");
    row.append(node("strong", "", item.title));
    if (item.note) row.append(node("span", "", item.note));
    row.addEventListener("click", () => open(item));
    row.addEventListener("pointermove", () => { if (selected !== index) select(index); });
    rows.push(row);
  });
  list.replaceChildren(...rows);
  $("#search-empty").hidden = results.length > 0;
  select(0);
}

export function openSearch() {
  const dialog = $("#search-dialog");
  if (dialog.open || $("dialog[open]")) return;
  $("#search-input").value = "";
  dialog.showModal();
  render();
  $("#search-input").focus();
}

export function setupSearch(activities) {
  getActivities = activities;
  const dialog = $("#search-dialog");
  const input = $("#search-input");
  $("#search-button").addEventListener("click", openSearch);
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey && event.code === "KeyK") {
      event.preventDefault();
      if (dialog.open) dialog.close(); else openSearch();
    }
  });
  input.addEventListener("input", render);
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown") select(selected + 1);
    else if (event.key === "ArrowUp") select(selected - 1);
    else if (event.key === "Enter") open(results[selected]);
    else return;
    event.preventDefault();
  });
  dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
}
