// Карточка задания и её части: плитка даты, срок, подтверждение, правки студента.
import { $, afterPress, button, clock, dayMonth, daysBetween, duration, emit, icon, moment, node, outLink, safeUrl, toast } from "./core.js";
import {
  changeFor, deadline, deadlineText, isDone, isOverdue, isStudy, minutesFor, priorityFor, removeOwn,
  setDone, setHidden, setOverride, signatureText, sourceName, state, today,
} from "./store.js";
import { dismissWatcherItem } from "./api.js";

const PRIORITIES = { high: "высокий", medium: "средний", low: "низкий" };

export function doneButton(task, className = "check-button") {
  const done = isDone(task);
  const item = button(className, null, () => setDone(task, !done),
    (done ? "Вернуть в работу: " : "Отметить готовым: ") + task.title);
  item.setAttribute("aria-pressed", String(done));
  item.dataset.focus = "done";
  item.append(icon("check"));
  // Источник сам сообщил о сдаче: отменить это на нашей странице нельзя.
  if (task.status === "done" && !state.done.has(task.id)) {
    item.disabled = true;
    item.title = "Источник сообщил, что работа сдана";
  }
  return item;
}

export function dateTile(task) {
  const due = deadline(task);
  const tile = node("span", "date-tile");
  tile.setAttribute("aria-hidden", "true");
  const fill = (kind, top, bottom) => {
    if (kind) tile.classList.add(kind);
    tile.append(node("strong", "", top));
    if (bottom) tile.append(node("span", "", bottom));
    return tile;
  };
  if (isStudy(task)) { tile.classList.add("is-study"); tile.append(icon("spark")); return tile; }
  if (due.kind === "unknown") return fill("is-unknown", "?");
  const offset = daysBetween(today(), due.day);
  if (offset < 0 || (offset === 0 && isOverdue(task))) return fill("is-overdue", "срок", "прошёл");
  if (offset === 0) return fill("is-today", "сегодня", due.time || "весь день");
  if (offset === 1) return fill("is-tomorrow", "завтра", due.time || "весь день");
  return fill("", String(Number(due.day.slice(8))), dayMonth(due.day).split(" ")[1] || "");
}

/** Пометки, которые меняют смысл срока: перенос, спор источников, слух об отмене. */
export function marks(task) {
  const items = [];
  if (task.kind === "exam") items.push(node("span", "chip chip-exam", "контрольная"));
  if (task.possibly_cancelled) items.push(node("span", "chip chip-warn", "возможно, отменено"));
  if (task.due_requires_confirmation) items.push(node("span", "chip chip-warn", "источники расходятся"));
  if (changeFor(task)) items.push(node("span", "changed-chip", "срок перенесён"));
  if (task.own) items.push(node("span", "chip", "своё"));
  if (task.watcher_item_id) items.push(node("span", "tg-chip", "из Telegram"));
  return items;
}

export function materialLinks(task) {
  const list = node("ul", "material-list");
  const known = new Map((state.dashboard?.materials || []).map((item) => [cleanUrl(item.url), item.title]));
  for (const raw of task.materials) {
    const item = node("li", "material");
    const href = safeUrl(raw);
    item.append(icon("doc"));
    if (href) item.append(outLink("", known.get(cleanUrl(raw)) || linkTitle(href), href));
    else item.append(document.createTextNode(raw));
    list.append(item);
  }
  return list;
}

export const cleanUrl = (value) => (safeUrl(value) ? value.trim().replace(/\/+$/, "") : "");

export function linkTitle(href) {
  const url = new URL(href);
  let last = url.pathname.split("/").filter(Boolean).at(-1) || "";
  try { last = decodeURIComponent(last).replace(/_/g, " "); } catch { last = ""; } // Адрес не в UTF-8.
  const host = url.hostname.replace(/^www\./, "");
  return last && last.length <= 60 && /\p{L}/u.test(last) ? last + " · " + host : host;
}

function duePanel(task) {
  const due = deadline(task);
  const change = changeFor(task);
  const panel = node("div", "due-panel");
  if (isStudy(task)) {
    panel.append(node("span", "due-label", "Совет агента"),
      node("span", "due-zone", "Сроков на ближайшие дни мало, поэтому ВАСЯ предлагает повторить материал курса."));
    return panel;
  }
  if (task.due_requires_confirmation) {
    panel.classList.add("is-unknown");
    panel.append(node("span", "due-label", "Источники называют разные сроки"),
      node("strong", "due-new", deadlineText(task, { long: true })),
      node("span", "due-zone", "Здесь самый ранний из них. Обе версии ниже: сверь с преподавателем."));
    return panel;
  }
  if (due.kind === "unknown" && !change) {
    panel.classList.add("is-unknown");
    panel.append(node("span", "due-label", "Срок"),
      node("strong", "due-new", task.own ? "Без срока" : "Не указан в источнике"));
    if (!task.own) panel.append(node("span", "due-zone", "Уточни у преподавателя или в оригинале."));
    return panel;
  }
  panel.append(node("span", "due-label", change ? "Срок перенесён" : "Срок"));
  const value = node("div", "due-value");
  if (change) value.append(node("s", "due-old", signatureText(change.from)), icon("arrow", "icon due-arrow"));
  value.append(node("strong", "due-new", deadlineText(task, { long: true })));
  panel.append(value);
  const notes = [];
  if (due.kind === "date") notes.push(task.own ? "Время не задано." : "Источник указал дату без времени.");
  if (change) notes.push("Агент заметил перенос в " + clock(change.at) + ".");
  if (notes.length) panel.append(node("span", "due-zone", notes.join(" ")));
  return panel;
}

function evidenceBlock(task) {
  const wrap = node("div", "evidence-list");
  wrap.append(node("h3", "section-label", "Откуда это известно"));
  for (const entry of task.evidence) {
    const figure = node("figure", "evidence");
    figure.append(node("blockquote", "", entry.quote));
    const caption = node("figcaption");
    const href = safeUrl(entry.url);
    caption.append(href ? outLink("", entry.title, href) : document.createTextNode(entry.title));
    caption.append(document.createTextNode(", " + sourceName(entry.source_id) + "."));
    const moments = [];
    if (entry.published_at) moments.push("опубликовано " + moment(entry.published_at));
    if (entry.fetched_at) moments.push("получено " + moment(entry.fetched_at));
    if (moments.length) {
      const text = moments.join(", ");
      caption.append(document.createTextNode(" " + text[0].toUpperCase() + text.slice(1) + "."));
    }
    figure.append(caption);
    wrap.append(figure);
  }
  return wrap;
}

function corrections(task) {
  const row = node("div", "suggestions");
  const changed = state.overrides[task.id];
  row.append(node("span", "suggestions-label", changed || task.own ? "Твоя оценка:" : "Оценка агента:"));

  const priority = node("label", "suggestion", "приоритет ");
  const select = node("select");
  select.dataset.focus = "priority";
  select.setAttribute("aria-label", "Приоритет");
  for (const [value, label] of Object.entries(PRIORITIES)) {
    const option = node("option", "", label);
    option.value = value;
    option.selected = value === priorityFor(task);
    select.append(option);
  }
  select.addEventListener("change", () => setOverride(task, { priority: select.value }));
  priority.append(select);

  const minutes = node("label", "suggestion", "займёт ");
  const input = node("input");
  Object.assign(input, { type: "number", min: "5", max: "6000", step: "5", inputMode: "numeric", placeholder: "?" });
  input.value = minutesFor(task) ?? "";
  input.dataset.focus = "minutes";
  input.setAttribute("aria-label", "Сколько минут займёт");
  input.addEventListener("change", () => {
    const value = Math.round(Number(input.value));
    if (value >= 1 && value <= 6000) afterPress(() => setOverride(task, { minutes: value }));
    else input.value = minutesFor(task) ?? "";
  });
  minutes.append(input, document.createTextNode(" мин"));
  row.append(priority, minutes);
  if (!task.own) row.append(node("span", "suggestions-hint", "План пересчитается сразу."));
  return row;
}

function actions(task, onEdit) {
  const row = node("div", "task-actions");
  const original = task.evidence.find((entry) => safeUrl(entry.url));
  if (original) {
    const link = outLink("button button-ghost", "Открыть источник", safeUrl(original.url));
    link.prepend(icon("external"));
    row.append(link);
  }
  if (task.own) {
    row.append(
      button("button button-ghost", "Изменить", () => onEdit(task.id)),
      button("button button-ghost", "Удалить", () => removeOwn(task.id)),
    );
  } else {
    if (task.watcher_item_id && state.owner.owner) {
      const moved = task.watcher_action === "update_deadline";
      const revert = button("button button-ghost", moved ? "Отменить перенос" : "Это не задание", async () => {
        revert.disabled = true;
        try {
          await dismissWatcherItem(task.watcher_item_id);
          toast(moved ? "Перенос отменён" : "Находка убрана", "Вернуть её можно в разделе «Telegram».");
          emit("reload");
        } catch (error) {
          revert.disabled = false;
          toast("Не получилось отменить", error.message, "error");
        }
      });
      row.append(revert);
    }
    row.append(button("button button-ghost", "Скрыть", () => setHidden(task, true)));
  }
  if (task.status !== "done" || state.done.has(task.id)) {
    const done = isDone(task);
    row.append(button("button button-primary", done ? "Вернуть в работу" : "Готово", () => setDone(task, !done)));
  }
  return row;
}

export function taskCard(task, onEdit) {
  const item = node("li", "task");
  item.dataset.key = task.id;
  if (isDone(task)) item.classList.add("is-done");
  if (state.fresh.has(task.id)) item.classList.add("just-changed");
  const details = node("details");
  const summary = node("summary", "task-summary");
  const copy = node("span", "task-copy");
  copy.append(node("span", "task-course", task.course), node("span", "task-title", task.title));
  const meta = node("span", "task-meta");
  const tone = isDone(task) || isStudy(task) ? "" : isOverdue(task) ? " chip-overdue"
    : deadline(task).day === today() ? " chip-today" : "";
  meta.append(node("span", "chip" + tone, deadlineText(task)), ...marks(task));
  if (minutesFor(task)) meta.append(node("span", "task-minutes", "≈ " + duration(minutesFor(task))));
  copy.append(meta);
  const chevron = node("span", "task-chevron");
  chevron.setAttribute("aria-hidden", "true");
  chevron.append(icon("chevron"));
  const origin = task.evidence[0];
  summary.append(dateTile(task), copy, node("span", "task-source", origin ? sourceName(origin.source_id) : ""), chevron);
  details.append(summary);

  // Содержимое карточки собирается при первом раскрытии: список из сотни заданий остаётся лёгким.
  const fill = () => {
    if ($(".task-body", details)) return;
    const body = node("div", "task-body");
    if (task.possibly_cancelled) {
      body.append(node("p", "deadline-change", "В чате пишут, что это отменили. Источник курса отмену не подтвердил, поэтому задание осталось."));
    }
    if (task.deadline_changed && !changeFor(task)) body.append(node("p", "deadline-change", task.deadline_changed));
    body.append(duePanel(task));
    if (task.note) body.append(node("p", "task-note", task.note));
    if (task.evidence.length) body.append(evidenceBlock(task));
    if (task.materials.length) {
      const block = node("div", "evidence-list");
      block.append(node("h3", "section-label", "Материалы"), materialLinks(task));
      body.append(block);
    }
    body.append(corrections(task), actions(task, onEdit));
    details.append(body);
  };
  details.addEventListener("toggle", () => { if (details.open) fill(); });
  // При перерисовке карточку раскрывают программно: содержимое нужно сразу, до события toggle.
  Object.defineProperty(details, "fill", { value: fill });
  item.append(doneButton(task), details);
  return item;
}
