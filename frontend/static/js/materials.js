// Раздел «Материалы»: библиотека курсов и ссылки из заданий.
import { $, button, emit, emptyBlock, icon, node, options, outLink, safeUrl } from "./core.js";
import { compareTasks, dueShort, isDone, isToday, sourceName, state } from "./store.js";
import { cleanUrl, linkTitle } from "./task-card.js";

const PREVIEW = 9;

/** Один материал — одна ссылка: у курса бывает несколько «Лекция 1» с разными файлами. */
export function collectMaterials() {
  const { tasks, plan } = state.dashboard;
  const planned = new Set(plan.blocks.map((block) => block.task_id));
  const entries = new Map();
  for (const material of state.dashboard.materials || []) {
    const id = cleanUrl(material.url) || material.course + "::" + material.title;
    if (!entries.has(id)) entries.set(id, { ...material, tasks: [], today: false });
  }
  for (const task of tasks) {
    for (const raw of task.materials) {
      const href = cleanUrl(raw);
      const id = href || task.course + "::" + raw;
      if (!entries.has(id)) {
        entries.set(id, {
          title: href ? linkTitle(href) : raw, url: href ? raw : null, course: task.course, tasks: [], today: false,
        });
      }
      const entry = entries.get(id);
      if (!entry.tasks.includes(task)) entry.tasks.push(task);
      if (!isDone(task) && (planned.has(task.id) || isToday(task))) entry.today = true;
    }
  }
  return [...entries.values()];
}

function highlight(text, query) {
  const fragment = document.createDocumentFragment();
  const index = query ? text.toLowerCase().indexOf(query) : -1;
  if (index < 0) { fragment.append(text); return fragment; }
  fragment.append(text.slice(0, index), node("mark", "", text.slice(index, index + query.length)), text.slice(index + query.length));
  return fragment;
}

function materialCard(entry, query) {
  const item = node("li", "material-card");
  if (entry.today) item.classList.add("is-today");
  const mark = node("span", "material-icon");
  mark.setAttribute("aria-hidden", "true");
  mark.append(icon("doc"));
  const body = node("div", "material-body");
  const href = safeUrl(entry.url);
  const title = href ? outLink("material-title", null, href) : node("strong", "material-title");
  title.append(highlight(entry.title, query));
  body.append(title);
  if (entry.today) body.append(node("span", "chip chip-today material-badge", "нужно сегодня"));
  if (entry.tasks.length) {
    const links = node("span", "material-tasks", "К заданию: ");
    entry.tasks.slice(0, 3).forEach((task, index) => {
      if (index) links.append(", ");
      const link = button("link-button", null, () => emit("open-task", task.id));
      link.append(highlight(task.title, query));
      links.append(link);
    });
    body.append(links);
    const first = [...entry.tasks].sort(compareTasks)[0];
    body.append(node("span", "material-meta", dueShort(first)));
  }
  const host = href ? new URL(href).hostname.replace(/^www\./, "") : "";
  const origin = entry.source_id ? sourceName(entry.source_id) : "";
  const meta = [host, origin].filter(Boolean).join(" · ");
  if (meta) body.append(node("span", "material-meta", meta));
  item.append(mark, body);
  return item;
}

export function renderMaterials() {
  const all = collectMaterials();
  const filters = state.materials;
  const query = filters.query.trim().toLowerCase();
  const select = $("#materials-course");
  const courses = [...new Set(all.map((entry) => entry.course))].sort((a, b) => a.localeCompare(b, "ru"));
  if (filters.course && !courses.includes(filters.course)) filters.course = "";
  options(select, courses.map((course) => [course, course]), "Все курсы");
  select.value = filters.course;
  const needed = all.filter((entry) => entry.today).length;
  if (!needed) filters.today = false;
  $("#materials-today").hidden = !needed;
  $("#materials-today-count").textContent = needed ? String(needed) : "";
  $("#materials-today").setAttribute("aria-pressed", String(filters.today));

  const visible = all.filter((entry) => {
    if (filters.course && entry.course !== filters.course) return false;
    if (filters.today && !entry.today) return false;
    return !query || [entry.title, entry.course, ...entry.tasks.map((task) => task.title)]
      .some((text) => text.toLowerCase().includes(query));
  });
  const groups = new Map(courses.map((course) => [course, []]));
  for (const entry of visible) groups.get(entry.course).push(entry);
  const focused = Boolean(query || filters.course || filters.today);
  const list = $("#materials-list");
  list.replaceChildren(...[...groups].filter(([, entries]) => entries.length).map(([course, entries]) => {
    const group = node("section", "material-group");
    const heading = node("div", "material-group-head");
    const name = node("h2", "material-course");
    name.append(highlight(course, query));
    heading.append(name, node("span", "nav-count", String(entries.length)));
    entries.sort((a, b) => Number(b.today) - Number(a.today));
    const opened = focused || filters.opened.has(course) || entries.length <= PREVIEW + 2;
    const cards = node("ul", "material-cards");
    cards.append(...(opened ? entries : entries.slice(0, PREVIEW)).map((entry) => materialCard(entry, query)));
    group.append(heading, cards);
    if (!opened) {
      group.append(button("button button-quiet", "Показать все материалы: " + entries.length, () => {
        filters.opened.add(course);
        renderMaterials();
      }));
    }
    return group;
  }));
  if (!visible.length) {
    list.append(all.length
      ? emptyBlock("Ничего не нашлось", "Попробуй другое слово или сбрось фильтры.",
        button("button button-ghost", "Сбросить фильтры", () => {
          Object.assign(filters, { query: "", course: "", today: false });
          $("#materials-search").value = "";
          renderMaterials();
        }))
      : emptyBlock("Материалов пока нет", "Конспекты, листочки и записи появятся, когда ВАСЯ прочитает страницы твоих курсов."));
  }
}

export function setupMaterials() {
  let timer = null;
  $("#materials-search").addEventListener("input", (event) => {
    state.materials.query = event.target.value;
    clearTimeout(timer);
    timer = setTimeout(renderMaterials, 120);
  });
  $("#materials-course").addEventListener("change", (event) => {
    state.materials.course = event.target.value;
    renderMaterials();
  });
  $("#materials-today").addEventListener("click", () => {
    state.materials.today = !state.materials.today;
    renderMaterials();
  });
}
