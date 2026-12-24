// Общие помощники интерфейса: хранилище браузера, элементы, даты и всплывающие сообщения.

export const STORE = "hse-agent:";
const ICONS = new URL("../icons.svg", import.meta.url).pathname;
const DEFAULT_ZONE = "Europe/Moscow";
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

export const $ = (selector, root = document) => root.querySelector(selector);
export const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
export const animate = () => !reducedMotion.matches;

/* ---------- Хранилище ---------- */
export function load(key, fallback) {
  try {
    const raw = localStorage.getItem(STORE + key);
    const value = raw ? JSON.parse(raw) : null;
    // Чужое или повреждённое значение не должно ломать страницу.
    if (value === null || (Array.isArray(fallback) && !Array.isArray(value))) return fallback;
    if (fallback && typeof fallback === "object" && (typeof value !== "object")) return fallback;
    return value;
  } catch {
    return fallback;
  }
}

export function save(key, value) {
  try {
    localStorage.setItem(STORE + key, JSON.stringify(value));
    return true;
  } catch {
    return false; // Приватный режим или переполнение: вкладка продолжает работать.
  }
}

export function forget(key) {
  try { localStorage.removeItem(STORE + key); } catch { /* приватный режим */ }
}

/* ---------- Элементы ---------- */
export function node(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined && text !== null) item.textContent = text;
  return item;
}

export function button(className, text, onClick, label) {
  const item = node("button", className, text);
  item.type = "button";
  if (label) item.setAttribute("aria-label", label);
  if (onClick) item.addEventListener("click", onClick);
  return item;
}

export function icon(name, className = "icon") {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", className);
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", ICONS + "#" + name);
  svg.append(use);
  return svg;
}

export function setIcon(svg, name) {
  $("use", svg).setAttribute("href", ICONS + "#" + name);
}

export function safeUrl(value) {
  if (!value || !/^https?:\/\//i.test(value)) return null;
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

export function outLink(className, text, href) {
  const link = node("a", className, text);
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

export function emptyBlock(title, text, action) {
  const block = node("div", "empty-state");
  block.append(node("strong", "", title), node("p", "", text));
  if (action) block.append(action);
  return block;
}

export function options(select, values, first) {
  const items = first === undefined ? values : [["", first], ...values];
  select.replaceChildren(...items.map(([value, label]) => {
    const option = node("option", "", label);
    option.value = String(value);
    return option;
  }));
}

/* ---------- Даты: всегда в часовом поясе сервера ---------- */
let zone = DEFAULT_ZONE;
export const tz = () => zone;
export function setTimezone(value) {
  try {
    new Intl.DateTimeFormat("ru-RU", { timeZone: value });
    zone = value;
  } catch { /* неизвестный пояс: остаёмся на прежнем */ }
}

export function dateKey(value = new Date()) {
  return new Intl.DateTimeFormat("sv-SE", {
    timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
  }).format(new Date(value));
}

export function clock(value) {
  return new Intl.DateTimeFormat("ru-RU", { timeZone: zone, hour: "2-digit", minute: "2-digit" })
    .format(new Date(value));
}

export function zoneOffset() {
  const part = new Intl.DateTimeFormat("ru-RU", { timeZone: zone, timeZoneName: "shortOffset" })
    .formatToParts(new Date()).find((item) => item.type === "timeZoneName");
  return part ? part.value : "";
}

const noon = (day) => new Date(day + "T12:00:00Z");

export function dayMonth(day, month = "short") {
  return new Intl.DateTimeFormat("ru-RU", { timeZone: "UTC", day: "numeric", month })
    .format(noon(day)).replace(".", "");
}

export function weekday(day, style = "short") {
  return new Intl.DateTimeFormat("ru-RU", { timeZone: "UTC", weekday: style }).format(noon(day));
}

/** 0 — понедельник, 6 — воскресенье. */
export const weekdayIndex = (day) => (noon(day).getUTCDay() + 6) % 7;

export const addDays = (day, count) =>
  new Date(noon(day).getTime() + count * 86400000).toISOString().slice(0, 10);

export const daysBetween = (from, to) => Math.round((noon(to) - noon(from)) / 86400000);

/** Когда получены данные: сегодня хватает времени, для вчерашних нужна и дата. */
export const since = (value) => (dateKey(value) === dateKey() ? clock(value) : moment(value));

export const moment = (value) => dayMonth(dateKey(value)) + " в " + clock(value);

/** «2026-10-28» и «18:00» в поясе сервера → точный момент ISO. */
export function zonedIso(day, time) {
  const wall = new Date(day + "T" + time + ":00Z");
  const shown = (date) => {
    const parts = Object.fromEntries(new Intl.DateTimeFormat("en-US", {
      timeZone: zone, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit",
    }).formatToParts(date).map((part) => [part.type, part.value]));
    return Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second);
  };
  let guess = wall.getTime();
  // Второй проход нужен рядом с переводом часов.
  for (let pass = 0; pass < 2; pass += 1) guess -= shown(new Date(guess)) - wall.getTime();
  return new Date(guess).toISOString();
}

export function plural(count, one, few, many) {
  const mod10 = count % 10;
  const mod100 = count % 100;
  if (mod10 === 1 && mod100 !== 11) return one;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return few;
  return many;
}

/** «Calculus 1 (modules 1-4)» → «Calculus 1»: модули нужны вики, а не студенту. */
export const courseName = (name) => name.replace(/\s*\((?:modules?|модул[ьи])\s[^)]*\)\s*$/i, "") || name;

export const counted = (count, one, few, many) => count + " " + plural(count, one, few, many);

export function duration(minutes) {
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (!hours) return rest + " мин";
  return hours + " ч" + (rest ? " " + rest + " мин" : "");
}

/* ---------- Плавный переезд элементов после пересчёта ---------- */
export function snapshot(list) {
  return new Map($$("[data-key]", list).map((item) => [item.dataset.key, item.getBoundingClientRect()]));
}

export function flip(list, before) {
  if (!animate() || !before.size) return;
  for (const item of $$("[data-key]", list)) {
    const old = before.get(item.dataset.key);
    if (!old) continue;
    const dy = old.top - item.getBoundingClientRect().top;
    if (Math.abs(dy) < 2) continue;
    item.animate(
      [{ transform: `translateY(${dy}px)` }, { transform: "none" }],
      { duration: 420, easing: "cubic-bezier(.22, 1, .36, 1)" },
    );
  }
}

/* ---------- Перерисовка без потери места: фокус и раскрытые карточки остаются ---------- */
const FOCUSABLE = "a[href], button, input, select, textarea, summary";

export function keepPlace(root, render) {
  const opened = new Set($$("details[open]", root).map((item) => item.closest("[data-key]")?.dataset.key));
  const active = root.contains(document.activeElement) ? document.activeElement : null;
  const owner = active?.closest("[data-key]")?.dataset.key;
  const place = owner ? $$(FOCUSABLE, active.closest("[data-key]")).indexOf(active) : -1;
  const role = active?.dataset.focus || (active?.tagName === "SUMMARY" ? "summary" : null);
  render();
  for (const item of $$("details", root)) {
    if (!opened.has(item.closest("[data-key]")?.dataset.key)) continue;
    item.open = true;
    item.fill?.();
  }
  if (!active || active.isConnected) return;
  const card = owner && $(`[data-key="${CSS.escape(owner)}"]`, root);
  const target = card && role
    ? $(role === "summary" ? "summary" : `[data-focus="${CSS.escape(role)}"]`, card)
    : null;
  const near = card && $$(FOCUSABLE, card)[place];
  (target || (near?.tagName === active.tagName ? near : null) || root).focus?.({ preventScroll: true });
}

/**
 * Поле сообщает о правке, когда из него уходят. Перерисовать страницу в этот миг — значит
 * убрать из-под пальца кнопку, на которую нажимают. Поэтому ждём, пока нажатие закончится.
 */
let pressed = false;
if (typeof addEventListener === "function") {
  addEventListener("pointerdown", () => { pressed = true; }, true);
  for (const name of ["pointerup", "pointercancel"]) addEventListener(name, () => { pressed = false; }, true);
}
export function afterPress(run) {
  if (!pressed) { setTimeout(run); return; }
  const done = () => {
    removeEventListener("pointerup", done, true);
    removeEventListener("pointercancel", done, true);
    setTimeout(run);
  };
  addEventListener("pointerup", done, true);
  addEventListener("pointercancel", done, true);
}

/* ---------- Всплывающие сообщения ---------- */
export function toast(title, text, tone = "info", action = null) {
  const item = node("div", "toast");
  item.dataset.tone = tone;
  const mark = node("span", "toast-mark");
  mark.setAttribute("aria-hidden", "true");
  const copy = node("div", "toast-copy");
  copy.append(node("strong", "", title));
  if (text) copy.append(node("span", "", text));
  item.append(mark, copy);
  let timer = null;
  const close = () => {
    clearTimeout(timer);
    if (!item.isConnected) return;
    if (!animate()) { item.remove(); return; }
    item.classList.add("is-leaving");
    item.addEventListener("animationend", () => item.remove(), { once: true });
  };
  if (action) {
    item.append(button("toast-action", action.label, () => { action.run(); close(); }));
  }
  const wait = () => { timer = setTimeout(close, action ? 8000 : 5200); };
  // Пока на сообщении курсор или фокус, оно не исчезает.
  for (const name of ["pointerenter", "focusin"]) item.addEventListener(name, () => clearTimeout(timer));
  for (const name of ["pointerleave", "focusout"]) item.addEventListener(name, wait);
  const stack = $("#toasts");
  while (stack.children.length >= 3) stack.firstElementChild.remove();
  stack.append(item);
  wait();
  return close;
}

/* ---------- События приложения ---------- */
const bus = new EventTarget();
export const emit = (name, detail) => bus.dispatchEvent(new CustomEvent(name, { detail }));
export const on = (name, listener) => bus.addEventListener(name, (event) => listener(event.detail));
