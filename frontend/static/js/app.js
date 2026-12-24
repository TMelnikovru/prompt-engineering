// Точка входа: навигация, загрузка данных и связь разделов между собой.
import { $, $$, animate, clock, courseName, dateKey, emit, forget, load, node, on, plural, moment, emptyBlock, save, setTimezone, since, STORE, toast, weekday, dayMonth } from "./core.js";
import { fetchDashboard, fetchPlan, fetchSummary } from "./api.js";
import { compose, detectChanges, isDone, isStudy, planRequest, reloadPersonal, spentToday, state } from "./store.js";
import { renderToday } from "./today.js";
import { renderTasks, revealTask, setupTasks } from "./tasks.js";
import { renderMaterials, setupMaterials } from "./materials.js";
import { closeOwner, loadOwner, renderSources, setupSources } from "./sources.js";
import { loadWatcher, setupTelegram } from "./telegram-panel.js";
import { loadGrades, reloadGrades, renderGrades, resetGrades, setupGrades } from "./grades.js";
import { renderSettings, setupSettings } from "./settings.js";
import { checkReminders } from "./reminders.js";
import { setupSearch } from "./search.js";
import { createSummaryLoader } from "./summary.js";
import { createRecommendationsController } from "./recommendations.js";
import { createTimetableController } from "./timetable.js";
import { setupProfile } from "./dsba.js";

const MAIN_VIEWS = ["today", "tasks", "timetable", "grades", "materials", "recommendations", "fkn", "telegram", "summary", "sources", "settings", "account"];
const REFRESH = 3 * 60000; // Источники обновляет сервер, странице достаточно заглядывать за новым.
const BACKGROUND_REFRESH = 10 * 60000;
const CACHE_LIMIT = 1_500_000;
const HOME_TITLE = document.title;
const scenario = new URLSearchParams(location.search).get("scenario") || "default";

/* ---------- Навигация ---------- */
const requestedView = () => {
  const name = location.hash.slice(1);
  if (!MAIN_VIEWS.includes(name)) return "today";
  if (name === "telegram" && !state.owner.owner) return "sources";
  return name;
};

function moveIndicator() {
  const indicator = $("#nav-indicator");
  const current = $(".nav-wrap .nav-link[aria-current='page']");
  indicator.style.opacity = current ? "1" : "0";
  if (!current) return;
  const box = current.getBoundingClientRect();
  indicator.style.height = box.height + "px";
  indicator.style.transform = `translateY(${box.top - $("#nav-wrap").getBoundingClientRect().top}px)`;
}

function applyView() {
  for (const view of $$("[data-view]")) view.hidden = view.dataset.view !== state.view || !state.dashboard;
  for (const link of $$("[data-nav]")) {
    if (link.dataset.nav === state.view) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const inMore = Boolean($(`#more-sheet [data-nav="${state.view}"]`));
  $("#more-button").toggleAttribute("data-current", inMore);
  moveIndicator();
}

const onOpen = {
  today: () => renderToday(),
  tasks: () => renderTasks(),
  timetable: () => { activities.ensureLoaded(); timetable.render(); },
  grades: () => loadGrades(),
  materials: () => renderMaterials(),
  recommendations: () => activities.ensureLoaded(),
  telegram: () => loadWatcher(),
  summary: () => { if (!summary.loaded) summary.load(); },
};

function showView({ focus = true } = {}) {
  const name = requestedView();
  if (name === state.view) return;
  const first = state.view === null;
  state.view = name;
  applyView();
  const title = $(`[data-view="${name}"] .view-title`)?.textContent;
  document.title = title ? title + " · ВАСЯ" : HOME_TITLE;
  if (state.dashboard) onOpen[name]?.();
  if (first || !focus) return;
  const view = $(`[data-view="${name}"]`);
  window.scrollTo({ top: 0, behavior: "instant" });
  view.focus({ preventScroll: true });
  if (animate()) view.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 160, easing: "ease-out" });
}

/* ---------- Отрисовка ---------- */
function renderMeta() {
  const { meta, tasks, plan } = state.dashboard;
  const label = $("#today-label");
  label.textContent = weekday(plan.date, "long") + ", " + dayMonth(plan.date, "long");
  label.dateTime = plan.date;
  const fake = state.dataSource === "fake";
  const notice = fake ? "Это учебный пример: задания и сроки выдуманы." : state.dataSource === "own" ? "" : meta.notice;
  $("#mode-notice-text").textContent = notice || "";
  $("#mode-notice-action").hidden = !fake;
  $("#mode-notice").hidden = !notice;
  const open = tasks.filter((task) => !isDone(task) && !isStudy(task)).length;
  $("#nav-task-count").textContent = open ? String(open) : "";
  for (const link of $$("[data-summary-only]")) link.hidden = !fake && !state.owner.owner;
}

/** Рисуем открытый раздел; остальные нарисуются, когда их откроют. */
function render() {
  if (!state.dashboard) return;
  renderMeta();
  renderSources();
  renderSettings();
  if (state.view === "today") renderToday();
  else if (state.view === "tasks") renderTasks();
  else if (state.view === "materials") renderMaterials();
  else if (state.view === "timetable") timetable.render();
  else if (state.view === "grades") renderGrades();
}

/* ---------- План: пересчёт без перезагрузки источников ---------- */
let planVersion = 0;
let lastPlan = "";

async function replan() {
  if (!state.raw) return;
  const version = ++planVersion;
  const day = dateKey();
  const { tasks } = state.dashboard;
  const body = planRequest({ tasks, classes: timetable.classes(), settings: state.settings, day, spent: spentToday() });
  // План начинается с текущего момента, поэтому один и тот же запрос устаревает через пять минут.
  const signature = JSON.stringify(body) + day + Math.floor(Date.now() / 300000);
  if (signature === lastPlan && state.plan) return;
  try {
    const plan = await fetchPlan(body);
    if (version !== planVersion) return;
    state.plan = plan;
    state.planFailed = false;
    lastPlan = signature;
    remember();
  } catch {
    if (version !== planVersion) return;
    // Без связи оставляем сегодняшний план: он ближе к правде, чем пустой день.
    if (state.plan?.date !== day) state.plan = null;
    state.planFailed = true;
    lastPlan = "";
  }
  compose();
  render();
}

/* ---------- Загрузка ---------- */
const profileKey = () => state.dataSource + ":" + (state.sourceId || "");
let loading = false;
let again = false;
let updatedAt = 0;
let shown = "";

function setSync(name, text, title = "") {
  $("#sync-state").dataset.state = name;
  $("#sync-text").textContent = text;
  $("#sync-state").title = title;
}

function accept(raw) {
  setTimezone(raw.meta.timezone);
  // Ничего нового: не трогаем страницу, чтобы не сбить чтение и ввод.
  const signature = JSON.stringify([raw.tasks, raw.materials, raw.sources, raw.meta.notice, raw.plan.date]);
  const same = signature === shown && state.dashboard;
  shown = signature;
  const named = (item) => ({ ...item, course: courseName(item.course) });
  state.raw = { ...raw, tasks: raw.tasks.map(named), materials: raw.materials.map(named) };
  if (!same) detectChanges(raw.tasks);
  compose();
  if (state.view === null) showView({ focus: false });
  applyView();
  if (!same) {
    render();
    onOpen[state.view]?.();
    summary.invalidate();
    if (state.view === "summary") summary.load();
  }
  replan();
  if (state.fresh.size) setTimeout(() => state.fresh.clear(), 4000);
  checkReminders();
  // Вход владельца мог случиться в другой вкладке или когда проверка не дошла до сервера.
  if (Boolean(raw.meta.owner) !== state.owner.owner) ownerReady.then(() => {
    if (state.raw && Boolean(state.raw.meta.owner) !== state.owner.owner) loadOwner();
  });
}

async function remember() {
  const { raw } = state;
  await ownerReady;
  // Личные письма и чаты владельца не оставляем в браузере. Ответ сервера надёжнее своей отметки.
  if (state.owner.owner || raw?.meta.owner) { forget("cache"); return; }
  if (!raw || raw !== state.raw) return; // Пока узнавали владельца, профиль сменили.
  const cache = { key: profileKey(), at: updatedAt, raw, plan: state.plan };
  if (JSON.stringify(cache).length < CACHE_LIMIT) save("cache", cache);
}

function showCached() {
  const cache = load("cache", {});
  if (cache.key !== profileKey() || !cache.raw?.plan || scenario !== "default") return;
  try {
    if (cache.plan?.date === dateKey()) state.plan = cache.plan;
    updatedAt = cache.at;
    accept(cache.raw);
    setSync("loading", "Обновляем…", "На экране данные от " + moment(cache.at));
    hideSplash();
  } catch { forget("cache"); state.raw = null; state.dashboard = null; }
}

async function loadDashboard() {
  if (loading) { again = true; return; }
  loading = true;
  const key = profileKey();
  const control = $("#refresh-button");
  control.classList.add("is-loading");
  if (!state.dashboard) setSync("loading", "Загружаем…");
  let raw = null;
  let problem = null;
  try {
    raw = await fetchDashboard(scenario, state.sourceId, {
      dataSource: state.dataSource, availableMinutes: state.settings.minutes, program: profile.current().program,
    });
  } catch (error) { problem = error; }
  loading = false;
  control.classList.remove("is-loading");
  if (key !== profileKey()) { again = false; loadDashboard(); return; }
  // Заставку убираем и тогда, когда показать данные не вышло: иначе страница зависла бы на ней.
  hideSplash();
  if (raw) {
    updatedAt = Date.now();
    $("#load-error").hidden = true;
    try { accept(raw); } catch (error) {
      setSync("error", "Не всё получилось показать", error.message);
      throw error; // Подробности останутся в консоли браузера.
    }
    remember();
    setSync(state.dataSource === "fake" ? "demo" : "ok", "Обновлено в " + clock(updatedAt));
  } else {
    setSync("error", updatedAt ? "Нет связи, данные от " + since(updatedAt) : "Нет связи", problem.message);
    if (!state.dashboard) {
      $("#load-error-text").textContent = problem.message;
      $("#load-error").hidden = false;
    }
  }
  if (again) { again = false; loadDashboard(); }
}

/** Просьба обновить вручную: вместе со страницей обновляем и активности. */
async function refresh() {
  await loadDashboard();
  if ($("#sync-state").dataset.state === "error") toast("Обновить не получилось", $("#sync-state").title, "error");
  activities.load();
}

function hideSplash() {
  const splash = $("#splash");
  if (splash.classList.contains("is-done")) return;
  splash.classList.add("is-done");
  // Приветствие показываем раз за сеанс, дальше страница открывается сразу.
  const seen = document.documentElement.dataset.seen === "true";
  try { sessionStorage.setItem("hse-agent:seen", "1"); } catch { /* приватный режим */ }
  setTimeout(() => { splash.hidden = true; profile.openIfNeeded(); }, seen || !animate() ? 0 : 700);
}

/* ---------- Сводка учебных страниц ---------- */
const summary = createSummaryLoader({
  getDashboard: () => state.dashboard,
  getDataSource: () => state.dataSource,
  fetchSummary,
  onLoading(active) {
    $("#summary-refresh").disabled = active;
    if (active) $("#summary-panel").replaceChildren(node("p", "settings-hint", "Загружаем сводку…"));
  },
  onResult(body) {
    const panel = $("#summary-panel");
    const text = body.summary;
    if (!text) {
      panel.replaceChildren(emptyBlock("Сводки пока нет", "ВАСЯ составит её, когда прочитает и разберёт учебные страницы."));
      return;
    }
    const points = node("ul", "summary-points");
    points.append(...(text.highlights || []).map((point) => {
      const item = node("li");
      const count = point.document_ids?.length || 0;
      item.append(node("p", "", point.text));
      if (!body.fake) item.append(node("span", "chip", count + " " + plural(count, "источник", "источника", "источников")));
      return item;
    }));
    panel.replaceChildren(node("p", "summary-text", text.summary), points, node("p", "settings-hint", body.fake
      ? "Обзор учебного примера: ИИ его не составлял."
      : "Составила модель " + body.model + " " + moment(body.created_at) + "."));
  },
  onError: (error) => $("#summary-panel").replaceChildren(emptyBlock("Сводка не загрузилась", error.message)),
});

/* ---------- Ширина меню: перетаскивание, стрелки, двойной клик ---------- */
const SIDEBAR = { min: 208, max: 380, initial: 256 };

function setSidebarWidth(width, persist = true) {
  const value = Math.round(Math.min(SIDEBAR.max, Math.max(SIDEBAR.min, Number(width) || SIDEBAR.initial)));
  $(".app-shell").style.setProperty("--sidebar-w", value + "px");
  const handle = $("#sidebar-resizer");
  handle.setAttribute("aria-valuenow", String(value));
  handle.setAttribute("aria-valuemin", String(SIDEBAR.min));
  handle.setAttribute("aria-valuemax", String(SIDEBAR.max));
  if (persist) save("sidebar", value);
  moveIndicator();
}

function setupSidebar() {
  const handle = $("#sidebar-resizer");
  const shell = $(".app-shell");
  setSidebarWidth(load("sidebar", SIDEBAR.initial), false);
  handle.addEventListener("pointerdown", (event) => {
    event.preventDefault();
    handle.setPointerCapture(event.pointerId);
    shell.classList.add("is-resizing");
    const move = (next) => setSidebarWidth(next.clientX, false);
    handle.addEventListener("pointermove", move);
    handle.addEventListener("lostpointercapture", (last) => {
      setSidebarWidth(last.clientX || handle.getAttribute("aria-valuenow"));
      shell.classList.remove("is-resizing");
      handle.removeEventListener("pointermove", move);
    }, { once: true });
  });
  handle.addEventListener("dblclick", () => setSidebarWidth(SIDEBAR.initial));
  handle.addEventListener("keydown", (event) => {
    const now = Number(handle.getAttribute("aria-valuenow"));
    const step = event.shiftKey ? 40 : 16;
    const next = { ArrowLeft: now - step, ArrowRight: now + step, Home: SIDEBAR.min, End: SIDEBAR.max }[event.key];
    if (next === undefined) return;
    setSidebarWidth(next);
    event.preventDefault();
  });
}

/* ---------- Связь разделов ---------- */
const profile = setupProfile({
  onChange({ dataSource, sourceId, reset }) {
    state.dataSource = dataSource;
    state.sourceId = sourceId;
    if (reset) {
      // Чужая группа не должна мелькнуть на экране, а свои задания и отметки остаются.
      state.raw = null;
      state.plan = null;
      state.dashboard = null;
      Object.assign(state, { course: "", filter: "all", day: "" });
      state.materials = { query: "", course: "", today: false, opened: new Set() };
      $("#materials-search").value = "";
      forget("cache");
      forget("deadlines");
      resetGrades();
      applyView();
    }
    loadDashboard();
    activities.load();
  },
  async onLogout({ dataSource, sourceId }) {
    reloadPersonal();
    resetGrades();
    activities.reload();
    Object.assign(state, { dataSource, sourceId, raw: null, plan: null, dashboard: null, course: "", filter: "all", day: "" });
    timetable.reload();
    location.hash = "today";
    applyView();
    await closeOwner();
    loadDashboard();
  },
});
const activities = createRecommendationsController({
  getProgram: () => profile.current().program,
  onToast: toast,
  onUpdated: () => { if (state.view === "timetable") timetable.render(); },
});
const timetable = createTimetableController({ getRecommendations: () => activities.getData() });

on("personal", () => { compose(); render(); replan(); });
on("settings", () => replan());
on("reload", refresh);
on("owner", () => {
  for (const link of $$("[data-owner-only]")) link.hidden = !state.owner.owner;
  $("#logout-owner").hidden = !(state.owner.owner && state.owner.login_available);
  if (state.owner.owner) { forget("cache"); loadWatcher(); }
  if (state.dashboard) { renderMeta(); renderSources(); }
  if (state.view && requestedView() !== state.view) showView({ focus: false });
  moveIndicator();
});
on("open-task", (id) => { location.hash = "tasks"; showView({ focus: false }); revealTask(id); });
on("open-day", (day) => { Object.assign(state, { day, course: "" }); state.view === "tasks" ? renderTasks() : (location.hash = "tasks"); });

setupTasks();
setupMaterials();
setupGrades();
setupSources();
setupTelegram();
setupSidebar();
setupSearch(() => activities.getData()?.items || []);
/** Своё читаем из браузера заново: после загрузки копии и после правки в другой вкладке. */
function rereadPersonal() {
  reloadPersonal();
  timetable.reload();
  reloadGrades();
  activities.reload();
  emit("personal");
}
setupSettings(rereadPersonal);

$("#refresh-button").addEventListener("click", refresh);
$("#retry-button").addEventListener("click", loadDashboard);
$("#summary-refresh").addEventListener("click", () => summary.load());
$("#mode-notice-action").addEventListener("click", () => $("#edit-profile-button").click());
$("#logout-backup").addEventListener("click", () => $("#backup-save").click());
$("#more-button").addEventListener("click", () => $("#more-sheet").showModal());
$("#more-sheet").addEventListener("click", (event) => {
  if (event.target === event.currentTarget || event.target.closest("a")) event.currentTarget.close();
});
for (const item of $$("[data-until]")) item.hidden = dateKey() > item.dataset.until;

window.addEventListener("hashchange", () => showView());
window.addEventListener("resize", moveIndicator);
window.addEventListener("offline", () => setSync("error", updatedAt ? "Нет сети, данные от " + since(updatedAt) : "Нет сети"));
window.addEventListener("online", loadDashboard);
document.fonts?.ready.then(moveIndicator);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && Date.now() - updatedAt > 60000) loadDashboard();
});

// Вторая вкладка пишет в то же хранилище. Без этого она вернула бы старое поверх нового.
const PERSONAL_KEYS = ["done", "done-today", "hidden", "overrides", "own-tasks", "settings", "timetable-classes", "grades", "changes", "rec-interests", "rec-channels", "rec-saved", "rec-hidden"];
let rereadTimer = 0;
window.addEventListener("storage", ({ key }) => {
  if (key === null || key === STORE + "profile") { location.reload(); return; }
  if (!PERSONAL_KEYS.some((name) => key === STORE + name)) return;
  clearTimeout(rereadTimer);
  rereadTimer = setTimeout(rereadPersonal, 50);
});

setInterval(() => {
  // В фоне вкладка нужна только напоминаниям: им важен свежий срок, но торопиться некуда.
  if (!document.hidden) loadDashboard();
  else if (state.settings.notify && Date.now() - updatedAt > BACKGROUND_REFRESH) loadDashboard();
}, REFRESH);
let day = dateKey();
setInterval(() => {
  if (day !== dateKey() && state.raw) {
    // Наступил новый день: «завтра» стало «сегодня», даже если связи нет.
    day = dateKey();
    compose();
    render();
    replan();
  }
  checkReminders();
}, 60000);
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => { /* сайт работает и без него */ });

Object.assign(state, { dataSource: profile.current().dataSource, sourceId: profile.current().sourceId });
const ownerReady = loadOwner();
showCached();
loadDashboard();
activities.ensureLoaded();
profile.resume();
