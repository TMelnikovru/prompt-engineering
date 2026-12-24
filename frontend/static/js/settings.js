// «Настройки»: часы учёбы, напоминания, календарь, тема и копия данных. Всё сохраняется сразу.
import { $, $$, STORE, animate, dateKey, load, node, save, setIcon, toast, tz, zoneOffset } from "./core.js";
import { reloadPersonal, saveSettings, state } from "./store.js";
import { askPermission, notificationsState } from "./reminders.js";

/* ---------- Форма ---------- */
export function renderSettings() {
  const form = $("#settings-form");
  if (form.contains(document.activeElement) && document.activeElement.type !== "radio") return;
  const { minutes, dayStart, dayEnd, notify, remind } = state.settings;
  form.elements.minutes.value = String(minutes);
  $("#minutes-value").textContent = minutes >= 60
    ? Math.floor(minutes / 60) + " ч" + (minutes % 60 ? " " + (minutes % 60) + " мин" : "") : minutes + " мин";
  form.elements.dayStart.value = dayStart || "";
  form.elements.dayEnd.value = dayEnd || "";
  form.elements.notify.checked = notify && notificationsState() === "granted";
  for (const input of $$("input[name=remind]", form)) input.checked = remind.includes(Number(input.value));
  $("#settings-zone").textContent = "Время показано по поясу " + tz() + " (" + zoneOffset() + ").";
  renderCalendar();
}

function setupForm() {
  const form = $("#settings-form");
  const saved = $("#settings-saved");
  let timer = null;
  const store = (patch) => {
    saveSettings(patch);
    saved.textContent = "Сохранено";
    clearTimeout(timer);
    timer = setTimeout(() => { saved.textContent = ""; }, 2500);
    renderSettings();
  };
  form.addEventListener("submit", (event) => event.preventDefault());
  form.elements.minutes.addEventListener("input", (event) => {
    const value = Number(event.target.value);
    $("#minutes-value").textContent = value >= 60
      ? Math.floor(value / 60) + " ч" + (value % 60 ? " " + (value % 60) + " мин" : "") : value + " мин";
  });
  form.addEventListener("change", async (event) => {
    const { name, value, checked } = event.target;
    if (name === "minutes") store({ minutes: Number(value) });
    if (name === "dayStart" || name === "dayEnd") {
      const next = { ...state.settings, [name]: value };
      const wrong = next.dayStart && next.dayEnd && next.dayEnd <= next.dayStart;
      $("#hours-error").hidden = !wrong;
      if (!wrong) store({ [name]: value });
    }
    if (name === "remind") {
      store({ remind: $$("input[name=remind]:checked", form).map((input) => Number(input.value)) });
    }
    if (name === "notify") {
      const allowed = checked ? await askPermission() : false;
      if (checked && !allowed) {
        toast("Браузер не разрешил уведомления", "Разреши их для этого сайта в настройках браузера или подпишись на календарь.", "error");
      }
      store({ notify: allowed });
      event.target.checked = allowed;
    }
  });
}

/* ---------- Календарь ---------- */
const calendarUrl = () => (state.sourceId && state.dataSource === "live"
  ? new URL("/api/v1/calendar.ics?" + new URLSearchParams({ source_id: state.sourceId }), location.origin).href : null);

function renderCalendar() {
  const url = calendarUrl();
  $("#calendar-ready").hidden = !url;
  $("#calendar-missing").hidden = Boolean(url);
  if (!url) return;
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  $("#calendar-url").value = url;
  $("#calendar-open").href = url.replace(/^https?:/, "webcal:");
  $("#calendar-google").href = "https://calendar.google.com/calendar/r?cid="
    + encodeURIComponent(url.replace(/^https?:/, "webcal:"));
  $("#calendar-google").hidden = local;
  $("#calendar-local").hidden = !local;
}

function setupCalendar() {
  $("#calendar-copy").addEventListener("click", async () => {
    const field = $("#calendar-url");
    try { await navigator.clipboard.writeText(field.value); toast("Ссылка скопирована"); } catch {
      field.focus();
      field.select();
      toast("Скопируй ссылку вручную", "Браузер не дал доступ к буферу обмена: ссылка уже выделена.");
    }
  });
}

/* ---------- Тема ---------- */
const dark = window.matchMedia("(prefers-color-scheme: dark)");
const preference = () => (["light", "dark"].includes(load("theme", "system")) ? load("theme", "system") : "system");
const effective = () => (preference() === "system" ? (dark.matches ? "dark" : "light") : preference());

function syncTheme() {
  const isDark = effective() === "dark";
  const control = $("#theme-button");
  control.setAttribute("aria-label", isDark ? "Включить светлую тему" : "Включить тёмную тему");
  setIcon($("svg", control), isDark ? "sun" : "moon");
  for (const input of $$("input[name=theme]")) input.checked = input.value === preference();
  $("meta[name=theme-color]").content = isDark ? "#0d1222" : "#f7f7fa";
}

function setTheme(next, origin) {
  const before = effective();
  save("theme", next);
  const apply = () => {
    if (next === "system") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = next;
    syncTheme();
  };
  if (before === effective() || !animate() || !document.startViewTransition) { apply(); return; }
  const x = origin?.x || innerWidth - 60;
  const y = origin?.y || 50;
  const radius = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
  document.documentElement.classList.add("theme-switching");
  const transition = document.startViewTransition(apply);
  transition.ready.then(() => document.documentElement.animate(
    { clipPath: [`circle(0px at ${x}px ${y}px)`, `circle(${radius}px at ${x}px ${y}px)`] },
    { duration: 480, easing: "cubic-bezier(.65, 0, .35, 1)", pseudoElement: "::view-transition-new(root)" },
  )).catch(() => {});
  transition.finished.finally(() => document.documentElement.classList.remove("theme-switching"));
}

export const toggleTheme = (origin) => setTheme(effective() === "dark" ? "light" : "dark", origin);

function setupTheme() {
  $("#theme-button").addEventListener("click", (event) => toggleTheme({ x: event.clientX, y: event.clientY }));
  for (const input of $$("input[name=theme]")) {
    input.addEventListener("change", () => {
      const box = input.parentElement.getBoundingClientRect();
      setTheme(input.value, { x: box.left + box.width / 2, y: box.top + box.height / 2 });
    });
  }
  dark.addEventListener("change", syncTheme);
  syncTheme();
}

/* ---------- Копия данных: перенос на другой телефон или компьютер ---------- */
const PORTABLE = ["done", "hidden", "overrides", "own-tasks", "settings", "timetable-classes", "grades", "rec-interests", "rec-saved", "rec-channels"];

export function backup() {
  const data = {};
  for (const key of PORTABLE) {
    const raw = localStorage.getItem(STORE + key);
    if (raw) data[key] = JSON.parse(raw);
  }
  return { app: "vasya", version: 1, data };
}

const isObject = (value) => Boolean(value) && typeof value === "object" && !Array.isArray(value);
const LISTS = {
  "own-tasks": (item) => isObject(item) && typeof item.id === "string" && typeof item.title === "string",
  "timetable-classes": (item) => isObject(item) && typeof item.course === "string"
    && typeof item.start === "string" && typeof item.end === "string",
};

/** Копия добавляется к тому, что уже есть: на телефоне и ноутбуке накапливается разное. */
function merged(key, now, copy) {
  if (key in LISTS) {
    const fresh = copy.filter(LISTS[key]);
    // Пары из файла заменяются целиком: иначе перенесённые остались бы и на старом месте.
    const dated = key === "timetable-classes" && fresh.some((item) => item.date);
    const same = new Set(fresh.map((item) => item.id));
    return [...now.filter((item) => !same.has(item.id) && !(dated && item.date)), ...fresh];
  }
  if (Array.isArray(copy)) return [...new Set([...now, ...copy.filter((item) => typeof item === "string")])];
  if (key !== "grades") return { ...now, ...copy };
  const courses = { ...now };
  for (const [name, entry] of Object.entries(copy)) {
    if (isObject(entry)) courses[name] = { ...now[name], ...entry, scores: { ...now[name]?.scores, ...entry.scores } };
  }
  return courses;
}

/** Возвращает количество восстановленных разделов; чужой файл не трогает данные. */
export function restore(text) {
  let file = null;
  try { file = JSON.parse(text); } catch { /* сообщение ниже */ }
  if (file?.app !== "vasya" || !isObject(file.data)) {
    throw new Error("Это не копия ВАСИ: выбери файл vasya-….json.");
  }
  let count = 0;
  for (const key of PORTABLE) {
    const copy = file.data[key];
    const list = !["overrides", "settings", "grades"].includes(key);
    if (list ? !Array.isArray(copy) : !isObject(copy)) continue;
    if (!save(key, merged(key, load(key, list ? [] : {}), copy))) {
      throw new Error("Хранилище браузера закрыто или заполнено.");
    }
    count += 1;
  }
  return count;
}

function setupBackup(onRestored) {
  $("#backup-save").addEventListener("click", () => {
    const link = node("a");
    const url = URL.createObjectURL(new Blob([JSON.stringify(backup(), null, 1)], { type: "application/json" }));
    link.href = url;
    link.download = "vasya-" + dateKey() + ".json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  $("#backup-file").addEventListener("change", async (event) => {
    const [file] = event.target.files;
    event.target.value = "";
    if (!file) return;
    try {
      if (file.size > 5_000_000) throw new Error("Файл слишком большой для копии ВАСИ.");
      restore(await file.text());
      reloadPersonal();
      onRestored();
      toast("Данные загружены", "Они добавлены к тем, что уже были в этом браузере.");
    } catch (error) { toast("Копия не загрузилась", error.message, "error"); }
  });
}

export function setupSettings(onRestored) {
  setupForm();
  setupCalendar();
  setupTheme();
  setupBackup(onRestored);
}
