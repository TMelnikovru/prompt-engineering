// Напоминания в браузере: работают, пока ВАСЯ открыт. Вне вкладки напоминает подписка на календарь.
import { load, save } from "./core.js";
import { compareTasks, dueShort, isDone, isStudy, state } from "./store.js";

export const notificationsState = () => ("Notification" in window ? Notification.permission : "unsupported");

export async function askPermission() {
  if (notificationsState() === "granted") return true;
  if (notificationsState() !== "default") return false;
  return (await Notification.requestPermission()) === "granted";
}

/**
 * Какие напоминания пора показать. Для каждого срока — одно, самое близкое к нему:
 * открыв ноутбук за два часа до сдачи, не получишь сразу «за сутки» и «за три часа».
 */
export function dueReminders(tasks, windows, sent, now) {
  const found = [];
  for (const task of tasks) {
    if (!task.due_at) continue;
    const left = (new Date(task.due_at).getTime() - now) / 60000;
    if (left <= 0) continue;
    const window = [...windows].sort((a, b) => a - b).find((minutes) => left <= minutes);
    if (!window) continue;
    const key = task.id + "|" + task.due_at + "|" + window;
    // Меньшее окно уже сработало — большее опоздало навсегда.
    if (windows.some((minutes) => minutes <= window && sent[task.id + "|" + task.due_at + "|" + minutes])) continue;
    found.push({ task, key });
  }
  return found;
}

async function show(title, body, tag) {
  const options = { body, tag, icon: "/icon-192.png", badge: "/icon-192.png", data: { url: "/#tasks" }, lang: "ru" };
  const worker = await navigator.serviceWorker?.getRegistration();
  // На Android уведомления показывает только service worker.
  if (worker) await worker.showNotification(title, options);
  else new Notification(title, options).onclick = () => window.focus();
}

export async function checkReminders() {
  if (!state.settings.notify || notificationsState() !== "granted" || !state.dashboard || state.dataSource === "fake") return;
  // Отметки читаем каждый раз: ВАСЯ бывает открыт в двух вкладках.
  const sent = load("reminded", {});
  const now = Date.now();
  const tasks = state.dashboard.tasks.filter((task) => !isDone(task) && !isStudy(task)).sort(compareTasks);
  const found = dueReminders(tasks, state.settings.remind, sent, now);
  if (!found.length) return;
  for (const { key } of found) sent[key] = now;
  for (const [key, at] of Object.entries(sent)) if (now - at > 30 * 86400000) delete sent[key];
  save("reminded", sent);
  for (const { task, key } of found.slice(0, 5)) {
    try { await show(task.title, task.course + ", " + dueShort(task), key); } catch { return; }
  }
}
