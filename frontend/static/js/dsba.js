// Учебный профиль: группа с Вики ФКН, учебный пример или только свои задания.
import { $, $$, STORE, options, toast } from "./core.js";
import { fetchWikiCatalog, syncWikiProfile } from "./api.js";
import {
  FAKE_ENABLED, PROFILE_KEY, SELECTION_KEY, completeProfile, initials, normalizeName, savedSelection,
  selectedDataSource, selectionFromCatalog,
} from "./dsba-profile.js";

const RETRY = 60000;
const KEEP_ON_LOGOUT = new Set(["theme", "sidebar"].map((key) => STORE + key));

function read(key) {
  try { return JSON.parse(localStorage.getItem(key) || "null"); } catch { return null; }
}

function write(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* профиль живёт в этой вкладке */ }
}

/** Чистит всё личное, кроме темы и ширины меню. */
export function clearBrowserData() {
  try {
    for (const key of Object.keys(localStorage)) {
      if (key === SELECTION_KEY || (key.startsWith(STORE) && !KEEP_ON_LOGOUT.has(key))) localStorage.removeItem(key);
    }
  } catch { /* приватный режим */ }
}

export function setupProfile({ onChange, onLogout }) {
  const dialog = $("#signup");
  const form = $("#signup-form");
  const fields = $("#signup-dsba-fields");
  const error = $("#signup-error");
  const message = $("#signup-message");
  const submit = $("#signup-submit");
  const cancel = $("#signup-cancel");
  const { program, year, group, sub } = form.elements;
  let profile = read(PROFILE_KEY);
  let saved = savedSelection(profile, read(SELECTION_KEY));
  let catalog = null;
  let loading = null;
  let busy = false;
  let revision = 0; // Смена профиля отменяет ответы, начатые для прежнего.
  let timer = null;

  const current = () => ({
    dataSource: selectedDataSource(profile, saved),
    sourceId: selectedDataSource(profile, saved) === "live" ? saved?.source_id || null : null,
    program: selectedDataSource(profile, saved) === "live" ? saved?.selection.program || "" : "",
    complete: completeProfile(profile, saved),
  });

  const showError = (text) => { error.textContent = text; error.hidden = !text; };

  function store(next, selection = saved) {
    profile = next;
    saved = selection;
    write(PROFILE_KEY, profile);
    write(SELECTION_KEY, saved);
    renderProfile();
  }

  function renderProfile() {
    const name = normalizeName(profile?.name);
    const { dataSource, complete } = current();
    const choice = dataSource === "live" ? saved?.selection : null;
    const group_ = !complete ? "выбери группу" : dataSource === "fake" ? "учебный пример"
      : dataSource === "own" ? "свои задания" : choice.group ? "группа " + choice.group : choice.year + " курс";
    $("#account-name").textContent = name ? name.split(" ").slice(0, 2).join(" ") : "Профиль";
    $("#account-group").textContent = group_;
    $("#account-avatar").textContent = initials(name) || "В";
    const set = (id, value) => {
      const cell = $(id);
      cell.textContent = value || "";
      cell.closest("div").hidden = !value;
    };
    const names = Array.isArray(profile?.subject_names) ? profile.subject_names : [];
    set("#account-view-name", name);
    set("#account-view-program", dataSource === "fake" ? "Учебный пример" : dataSource === "own"
      ? "Только свои задания" : profile?.program_name || choice?.program.toUpperCase());
    set("#account-view-year", choice && choice.year + " курс");
    set("#account-view-group", choice && (choice.group || "Общие материалы курса"));
    set("#account-view-sub", choice?.sub);
    set("#account-view-subjects", choice && (names.join(", ")
      || (choice.subjects?.length ? "Выбрано: " + choice.subjects.length : "Все курсы твоего года")));
  }

  /* ---------- Каталог групп ---------- */
  const selectedYear = () => catalog?.programs.find((item) => item.id === program.value)
    ?.years.find((item) => item.year === Number(year.value));

  function fillGroup(choice = null) {
    const item = selectedYear();
    options(group, (item?.groups || []).map((value) => [value, value]),
      !item || item.groups.length ? "Выбери группу" : "Общая для курса");
    group.disabled = !item?.groups.length;
    group.value = item?.groups.includes(choice?.group) ? choice.group : "";
    options(sub, (item?.subgroups || []).map((value) => [value, value]), "Все подгруппы");
    sub.value = item?.subgroups.includes(choice?.sub) ? choice.sub : "";
    sub.closest("label").hidden = !item?.subgroups.length;
    $("#signup-subjects").replaceChildren(...(item?.subjects || []).map((id) => {
      const label = document.createElement("label");
      const input = document.createElement("input");
      Object.assign(input, { type: "checkbox", name: "subjects", value: id });
      input.checked = Boolean(choice?.subjects?.includes(id));
      label.append(input, item.names[id] || id);
      return label;
    }));
    $("#signup-subject-options").hidden = !item?.subjects.length;
  }

  function fillYear(choice = null) {
    const item = catalog?.programs.find((entry) => entry.id === program.value);
    options(year, (item?.years || []).map((value) => [value.year, value.label]), "Выбери курс");
    year.disabled = !item;
    year.value = item?.years.some((entry) => entry.year === choice?.year) ? String(choice.year) : "";
    if (!year.value && item?.years.length === 1) year.value = String(item.years[0].year);
    fillGroup(choice);
  }

  function renderForm() {
    fields.disabled = busy || !catalog;
    submit.disabled = busy || !catalog;
    cancel.disabled = busy;
    for (const other of $$(".signup-other button", form)) other.disabled = busy;
    $("#signup-retry").hidden = Boolean(catalog || loading);
    message.textContent = busy ? "Читаем страницы твоих курсов. Первый раз это занимает до минуты."
      : catalog ? "ВАСЯ прочитает страницы твоих курсов на Вики ФКН и соберёт сроки."
        : loading ? "Загружаем список программ с Вики ФКН…" : "";
  }

  async function loadCatalog() {
    if (catalog) return renderForm();
    loading ||= fetchWikiCatalog();
    renderForm();
    try {
      catalog = await loading;
      options(program, catalog.programs.map((item) => [item.id, item.title || item.name]), "Выбери программу");
      const choice = saved?.selection || null;
      // Старые профили DSBA переезжают на «Прикладной анализ данных».
      const id = choice?.program === "dsba" ? "pad" : choice?.program;
      program.value = catalog.programs.some((item) => item.id === id) ? id : "";
      fillYear(choice);
      showError("");
    } catch (reason) {
      showError(reason.message);
    }
    loading = null;
    renderForm();
  }

  function open() {
    if (dialog.open) return;
    form.elements.name.value = normalizeName(profile?.name);
    cancel.hidden = !completeProfile(profile, saved);
    showError("");
    dialog.showModal();
    // Фокус на заголовке: поле имени на телефоне сразу открыло бы клавиатуру.
    $("#signup-title").focus();
    loadCatalog();
  }

  /* ---------- Обновление профиля в фоне ---------- */
  const usable = (result) => /^(wiki|dsba):[a-f0-9]{32}$/.test(result.source_id)
    && ["success", "partial"].includes(result.status);

  /** Проверяет группу после захода: страницы обновляет сервер, вкладка просит только свежий срез. */
  async function resume() {
    clearTimeout(timer);
    if (dialog.open || current().dataSource !== "live" || !saved) return;
    const token = revision;
    const choice = saved;
    try {
      const result = await syncWikiProfile(choice.selection);
      if (token !== revision || !usable(result)) return;
      if (result.source_id !== choice.source_id) store({ ...profile, dsba: { ...choice, source_id: result.source_id } }, { ...choice, source_id: result.source_id });
      onChange({ ...current(), reset: result.source_id !== choice.source_id });
    } catch (reason) {
      if (token !== revision) return;
      if (reason.status === 400) {
        // Такой группы в каталоге больше нет: начался новый учебный год.
        toast("Твоя группа пропала из каталога", "Выбери её заново: список на Вики ФКН обновился.", "error");
        open();
      } else timer = setTimeout(resume, RETRY);
    }
  }

  function choose(dataSource) {
    revision += 1;
    clearTimeout(timer);
    store({ ...profile, name: normalizeName(form.elements.name.value), data_source: dataSource, dsba: saved });
    dialog.close();
    onChange({ ...current(), reset: true });
  }

  program.addEventListener("change", () => fillYear());
  year.addEventListener("change", () => fillGroup());
  $("#signup-retry").addEventListener("click", loadCatalog);
  $("#signup-demo", form)?.addEventListener("click", () => choose("fake"));
  $("#signup-own").addEventListener("click", () => {
    choose("own");
    toast("Веди задания сам", "Добавляй дела, пары и оценки: план и расчёт баллов работают без группы.");
  });
  cancel.addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", (event) => {
    if (busy || !completeProfile(profile, saved)) event.preventDefault();
  });
  $("#edit-profile-button").addEventListener("click", open);

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy || !catalog) return;
    const selection = selectionFromCatalog(catalog, {
      program: program.value, year: year.value, group: group.value, sub: sub.value,
      subjects: $$("#signup-subjects input:checked").map((input) => input.value),
    });
    if (!selection) {
      const missing = !program.value ? ["Выбери программу.", program] : !year.value ? ["Выбери курс.", year] : ["Выбери группу.", group];
      showError(missing[0]);
      missing[1].focus();
      return;
    }
    busy = true;
    revision += 1;
    clearTimeout(timer);
    showError("");
    submit.textContent = "Читаем вики…";
    renderForm();
    try {
      const result = await syncWikiProfile(selection);
      if (!usable(result)) throw new Error("Вики ФКН не отдала страницы. Попробуй ещё раз через минуту.");
      const item = selectedYear();
      const choice = { source_id: result.source_id, selection };
      const changed = choice.source_id !== saved?.source_id || current().dataSource !== "live";
      store({
        name: normalizeName(form.elements.name.value),
        data_source: "live",
        dsba: choice,
        program_name: catalog.programs.find((entry) => entry.id === selection.program).name,
        subject_names: selection.subjects.map((id) => item.names[id] || id),
      }, choice);
      dialog.close();
      onChange({ ...current(), reset: changed });
      if (result.status === "partial") toast("Прочитали не все страницы", "Остальные ВАСЯ дочитает сам.");
    } catch (reason) {
      showError(reason.message);
      if (reason.status === 400) catalog = null;
    }
    busy = false;
    submit.textContent = "Показать мои задания";
    renderForm();
  });

  $("#logout-button").addEventListener("click", () => {
    $("#logout-dialog").returnValue = "";
    $("#logout-dialog").showModal();
  });
  $("#logout-dialog").addEventListener("close", (event) => {
    if (event.target.returnValue !== "logout") return;
    revision += 1;
    clearTimeout(timer);
    clearBrowserData();
    profile = null;
    saved = null;
    renderProfile();
    onLogout(current());
    open();
  });

  renderProfile();
  return {
    current,
    resume,
    openIfNeeded: () => { if (document.body.dataset.demoMode !== "true" && !current().complete) open(); },
  };
}
