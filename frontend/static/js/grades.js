// Раздел «Оценки»: формула курса, свои баллы и ответ на вопрос «сколько нужно на экзамене».
import { $, button, courseName, emptyBlock, keepPlace, load, moment, node, options, outLink, plural, safeUrl, save, toast } from "./core.js";
import { state } from "./store.js";
import { fetchGrading } from "./api.js";
import { courseTotals, finalGrade, neededFor, parseFormula, parseScore, parseVariants } from "./grades-math.js";

const TARGETS = [[4, "зачёт"], [6, "хорошо"], [8, "отлично"]];
const DEMO = [{
  course: "Алгоритмы и структуры данных", url: null, fetched_at: null,
  formulas: [{ formula: "Итог = 0.3 * ДЗ + 0.2 * Семинары + 0.2 * Коллоквиум + 0.3 * Экзамен", quote: "Итог = 0.3 * ДЗ + 0.2 * Семинары + 0.2 * Коллоквиум + 0.3 * Экзамен", heading: "Пример" }],
}];

let courses = load("grades", {}); // курс → { variant, scores, own: [{name, weight}] }
let grading = [];
let loadedFor = null;
let failed = "";

const format = (value, digits = 2) => String(Math.round(value * 10 ** digits) / 10 ** digits).replace(".", ",");
const percent = (weight) => format(weight * 100, 1) + "%";
const persist = () => save("grades", courses);

function entryFor(name) {
  courses[name] ||= { variant: 0, scores: {} };
  courses[name].scores ||= {};
  return courses[name];
}

function courseView(name) {
  const page = grading.find((item) => item.course === name);
  const entry = courses[name] || { variant: 0, scores: {} };
  const parsed = page ? parseVariants(page.formulas.map((item) => item.formula)) : { variants: [], error: null };
  const variant = parsed.variants[entry.variant] || parsed.variants[0];
  const base = entry.own?.length ? entry.own : variant?.components || [];
  return {
    name, page, entry, parsed, variant,
    components: base.map((part) => ({ ...part, score: entry.scores?.[part.name] ?? null })),
  };
}

/* ---------- Шкала 0–10: набрано, ещё возможно и границы 4, 6, 8 ---------- */
function scaleBar(totals) {
  const bar = node("div", "grade-scale");
  bar.setAttribute("role", "img");
  bar.setAttribute("aria-label", "Уже набрано " + format(totals.worst) + " из 10, возможный максимум " + format(totals.best));
  const earned = node("span", "grade-earned");
  const possible = node("span", "grade-possible");
  earned.style.width = totals.worst * 10 + "%";
  possible.style.width = Math.max(0, totals.best - totals.worst) * 10 + "%";
  bar.append(earned, possible);
  for (const [target] of TARGETS) {
    const mark = node("i", "grade-mark", String(target));
    mark.style.left = target * 10 + "%";
    bar.append(mark);
  }
  return bar;
}

function answers(components, totals) {
  const list = node("ul", "grade-targets");
  const final = finalGrade(components);
  if (final !== null) {
    const item = node("li", "grade-final");
    item.append(node("span", "", "Итог"), node("strong", "", String(final)));
    list.append(item);
    return list;
  }
  const left = components.filter((part) => !part.bonus && part.score === null);
  for (const [target, label] of TARGETS) {
    const need = neededFor(components, target);
    const item = node("li", "grade-target");
    item.dataset.state = need.state;
    const text = need.state === "reached" ? "уже есть" : need.state === "impossible" ? "не выйдет" : "от " + format(need.score, 1);
    item.append(node("span", "", target + ", " + label), node("strong", "", text));
    list.append(item);
  }
  const block = node("div", "grade-answers");
  const what = left.length === 1 ? "за «" + left[0].name + "»"
    : totals.gradedWeight ? "в среднем за оставшееся" : "в среднем за всё";
  block.append(node("p", "grade-question", "Сколько нужно " + what), list);
  return block;
}

function scoreRow(view, part, onScore) {
  const row = node("label", "grade-part");
  const name = node("span", "grade-part-name", part.name);
  name.append(node("small", "", part.bonus ? "бонус × " + format(part.weight) : percent(part.weight)));
  const input = node("input", "input grade-input");
  Object.assign(input, { type: "text", inputMode: "decimal", placeholder: "—", autocomplete: "off", maxLength: 9 });
  input.dataset.focus = "score:" + part.name;
  input.setAttribute("aria-label", part.name + ": оценка от 0 до 10");
  input.value = part.score === null ? "" : format(part.score);
  input.addEventListener("change", () => {
    const entry = entryFor(view.name);
    const text = input.value.trim();
    const score = parseScore(text);
    if (text && score === null) {
      input.setAttribute("aria-invalid", "true");
      toast("Оценка не понятна", "Введи число от 0 до 10 или дробь, например 17/20.", "error");
      return;
    }
    input.removeAttribute("aria-invalid");
    input.value = score === null ? "" : format(score);
    if (score === null) delete entry.scores[part.name];
    else entry.scores[part.name] = score;
    persist();
    onScore();
  });
  row.append(name, input);
  return row;
}

function formulaDetails(view) {
  const details = node("details", "grade-source");
  details.append(node("summary", "", view.entry.own?.length ? "Твоя формула" : "Формула курса"));
  const body = node("div", "grade-source-body");
  if (view.page) {
    for (const item of view.page.formulas) body.append(node("blockquote", "", item.quote || item.formula));
    const href = safeUrl(view.page.url);
    const note = node("p", "settings-hint");
    if (href) note.append(outLink("", "Страница курса", href), view.page.fetched_at ? ", прочитана " + moment(view.page.fetched_at) + ". " : ". ");
    note.append("Округление внутри модулей не учитывается: сверь со страницей.");
    body.append(note);
  }
  body.append(button("button button-quiet", "Изменить формулу", () => openCourseDialog(view.name)));
  details.append(body);
  return details;
}

function courseResults(components, totals) {
  const summary = node("p", "grade-summary");
  if (totals.gradedWeight) {
    summary.append(node("strong", "", format(totals.average)),
      node("span", "", "средний балл, учтено " + percent(totals.gradedWeight) + " итога"));
  } else summary.append(node("span", "", "Впиши первую оценку, и ВАСЯ посчитает остальное."));
  return [summary, scaleBar(totals), answers(components, totals)];
}

function courseCard(view) {
  const card = node("li", "grade-card");
  card.dataset.key = view.name;
  const head = node("div", "grade-head");
  head.append(node("h2", "grade-course", view.name));
  card.append(head);
  if (!view.components.length) {
    const reason = view.page
      ? (view.parsed.error || "Формулу не получилось разобрать.")
      : "На странице курса формула не нашлась.";
    card.append(node("p", "settings-hint", reason));
    if (view.page) card.append(node("blockquote", "grade-quote", view.page.formulas[0]?.quote || ""));
    card.append(button("button button-ghost", "Задать формулу", () => openCourseDialog(view.name)));
    return card;
  }
  if (view.parsed.variants.length > 1 && !view.entry.own?.length) {
    const label = node("label", "select-wrap", "Расчёт ");
    const select = node("select", "select");
    select.dataset.focus = "variant";
    options(select, view.parsed.variants.map((item, index) => [index, (item.name || "Вариант " + (index + 1)).slice(0, 48)]));
    select.value = String(view.parsed.variants.indexOf(view.variant));
    select.addEventListener("change", () => {
      entryFor(view.name).variant = Number(select.value);
      persist();
      renderGrades();
    });
    label.append(select);
    head.append(label);
  }
  const totals = courseTotals(view.components);
  let results = courseResults(view.components, totals);
  // Меняем только расчёт: поля остаются на месте, и следующую оценку можно вписывать сразу.
  const update = () => {
    const { components } = courseView(view.name);
    const next = courseResults(components, courseTotals(components));
    results.forEach((item, index) => item.replaceWith(next[index]));
    results = next;
    renderOverview();
  };
  const parts = node("div", "grade-parts");
  parts.append(...view.components.map((part) => scoreRow(view, part, update)));
  card.append(...results, parts);
  if (Math.abs(totals.totalWeight - 1) > 0.011) {
    card.append(node("p", "settings-hint", totals.totalWeight > 1
      ? "Веса дают " + percent(totals.totalWeight) + ": лишнее работает как запас, выше 10 оценка не поднимется."
      : "Веса дают только " + percent(totals.totalWeight) + ": проверь, всё ли попало в формулу."));
  }
  card.append(formulaDetails(view));
  return card;
}

function allViews() {
  const names = new Set(grading.map((item) => item.course));
  for (const [name, entry] of Object.entries(courses)) {
    if (entry.own?.length || Object.keys(entry.scores || {}).length) names.add(name);
  }
  return [...names].map(courseView);
}

function renderOverview() {
  const graded = allViews().map((view) => courseTotals(view.components)).filter((totals) => totals.gradedWeight);
  const line = $("#grades-overview");
  line.hidden = graded.length < 2;
  if (line.hidden) return;
  const mean = graded.reduce((sum, totals) => sum + totals.average, 0) / graded.length;
  line.textContent = "Средний балл сейчас " + format(mean) + " по " + graded.length + " "
    + plural(graded.length, "курсу", "курсам", "курсам") + ".";
}

export function renderGrades() {
  const list = $("#grade-list");
  if (!list || !state.dashboard) return;
  const views = allViews();
  // Курсы, где уже есть оценки, и понятные формулы идут первыми.
  const rank = (view) => (Object.keys(view.entry.scores || {}).length ? 0 : view.components.length ? 1 : 2);
  views.sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name, "ru"));
  keepPlace(list, () => list.replaceChildren(...views.map(courseCard)));
  $("#grades-empty").replaceChildren(...(views.length ? [] : [emptyBlock(
    failed ? "Формулы не загрузились" : "Курсов с формулой пока нет",
    failed || "Добавь курс и вставь формулу из его программы: ВАСЯ посчитает, сколько нужно на экзамене.",
    button("button button-primary", "Добавить курс", () => openCourseDialog()),
  )]));
  renderOverview();
}

export async function loadGrades() {
  const key = state.dataSource + ":" + (state.sourceId || "");
  if (loadedFor === key) { renderGrades(); return; }
  failed = "";
  if (state.dataSource === "fake") grading = DEMO;
  else if (!state.sourceId?.startsWith("wiki:")) grading = [];
  else {
    try {
      const result = await fetchGrading(state.sourceId);
      if (key !== state.dataSource + ":" + (state.sourceId || "")) return;
      grading = result.map((item) => ({ ...item, course: courseName(item.course) }));
    } catch (error) {
      failed = error.message;
      renderGrades();
      return;
    }
  }
  loadedFor = key;
  renderGrades();
}

/** Баллы и формулы изменились в другой вкладке или пришли из копии. */
export function reloadGrades() {
  courses = load("grades", {});
  if (state.view === "grades") renderGrades();
}

export function resetGrades() {
  courses = load("grades", {});
  grading = [];
  loadedFor = null;
}

/* ---------- Форма курса ---------- */
let editing = null;

function openCourseDialog(name = null) {
  const form = $("#course-form");
  editing = name;
  form.reset();
  $("#course-error").hidden = true;
  $("#course-dialog-title").textContent = name ? "Формула курса" : "Новый курс";
  form.elements.name.value = name || "";
  form.elements.name.readOnly = Boolean(name);
  const view = name ? courseView(name) : null;
  if (view?.components.length) {
    form.elements.formula.value = view.components.map((part) => format(part.weight, 4) + " * " + part.name).join(" + ");
  }
  $("#course-delete").hidden = !name || !courses[name];
  $("#course-delete").textContent = view?.page ? "Вернуть формулу со страницы" : "Удалить курс";
  $("#course-dialog").showModal();
  form.elements[name ? "formula" : "name"].focus();
}

export function setupGrades() {
  const dialog = $("#course-dialog");
  const form = $("#course-form");
  const error = $("#course-error");
  $("#grade-add").addEventListener("click", () => openCourseDialog());
  $("#course-cancel").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
  form.elements.formula.addEventListener("input", () => { error.hidden = true; });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const name = form.elements.name.value.trim();
    const parsed = parseFormula(form.elements.formula.value);
    const problem = !name ? "Напиши название курса." : parsed.ok ? "" : parsed.error;
    if (problem) { error.textContent = problem; error.hidden = false; return; }
    const entry = entryFor(name);
    entry.own = parsed.components.map(({ name: part, weight, bonus }) => (bonus ? { name: part, weight, bonus } : { name: part, weight }));
    persist();
    dialog.close();
    renderGrades();
    toast(editing ? "Формула сохранена" : "Курс добавлен", name);
  });
  $("#course-delete").addEventListener("click", () => {
    const previous = courses[editing];
    const name = editing;
    if (grading.some((item) => item.course === name)) courses[name] = { ...previous, own: undefined };
    else delete courses[name];
    persist();
    dialog.close();
    renderGrades();
    toast("Готово", name, "info", { label: "Отменить", run: () => { courses[name] = previous; persist(); renderGrades(); } });
  });
}

export const gradeCourses = () => [...new Set([...grading.map((item) => item.course), ...Object.keys(courses)])];
