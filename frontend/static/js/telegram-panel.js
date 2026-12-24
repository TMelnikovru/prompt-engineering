// Раздел «Telegram»: находки агента в личных чатах. Виден только владельцу сервера.
import { $, button, counted, emit, moment, node, outLink, safeUrl, toast } from "./core.js";
import { signatureText, state } from "./store.js";
import { sourceStatusLabel } from "./source-status.js";
import {
  dismissWatcherItem, fetchWatcherStatus, operatorRequest, restoreWatcherItem, scanTelegramWatcher, testAnalyzeTelegramMessage,
} from "./api.js";

const ACTIONS = { add_task: "Новое задание", update_deadline: "Перенос срока", cancel_task: "Отмена", add_material: "Материал" };
const wikiSource = () => (state.sourceId?.startsWith("wiki:") ? state.sourceId : null);

function itemCard(item) {
  const card = node("li", "watcher-item" + (item.status === "dismissed" ? " is-dismissed" : ""));
  const main = node("div", "watcher-item-main");
  const head = node("div", "watcher-item-head");
  head.append(node("span", "tg-chip", ACTIONS[item.action] || item.action), node("strong", "", item.course + ": " + item.title));
  if (item.due_at || item.due_date) head.append(node("span", "chip", signatureText(item.due_at || item.due_date)));
  if (item.status === "dismissed") head.append(node("span", "chip", "отменено"));
  main.append(head);
  if (item.reason) main.append(node("p", "watcher-item-quote", item.reason));
  main.append(node("p", "watcher-item-quote", "«" + item.evidence_quote + "», " + item.chat_name));
  const actions = node("div", "watcher-item-actions");
  const href = safeUrl(item.message_url);
  if (href) actions.append(outLink("button button-ghost rec-btn-sm", "Сообщение", href));
  const applied = item.status === "applied";
  const toggle = button("button button-ghost rec-btn-sm", applied ? "Отменить" : "Вернуть", async () => {
    toggle.disabled = true;
    try {
      await (applied ? dismissWatcherItem : restoreWatcherItem)(item.id);
      toast(applied ? "Изменение отменено" : "Изменение вернулось", item.title);
      emit("reload");
      await loadWatcher();
    } catch (error) {
      toggle.disabled = false;
      toast("Не получилось", error.message, "error");
    }
  });
  actions.append(toggle);
  card.append(main, actions);
  return card;
}

function renderWatcher(data) {
  const chips = [
    data.telegram_authorized ? "Аккаунт подключён" : data.telegram_configured ? "Нужен вход в аккаунт" : "Telegram не настроен",
    data.gemini_configured ? "ИИ: " + data.gemini_model : "Разбор по правилам, без ИИ",
    data.all_groups ? "Все группы и каналы" : data.folder ? "Папка «" + data.folder + "»" : "Папка не выбрана",
  ];
  if (data.watched_chats?.length) chips.push(counted(data.watched_chats.length, "чат", "чата", "чатов"));
  if (data.last_run_at) chips.push("Проверено " + moment(data.last_run_at));
  $("#watcher-badges").replaceChildren(...chips.map((text) => node("span", "chip", text)));
  $("#watcher-error").hidden = !data.last_error;
  $("#watcher-error").textContent = data.last_error || "";

  const steps = [];
  if (!data.telegram_configured) steps.push("Впиши в .env HSE_TELEGRAM_API_ID и HSE_TELEGRAM_API_HASH с my.telegram.org/apps.");
  if (!data.telegram_authorized) steps.push("Войди в аккаунт один раз: python -m app.telegram_cli login");
  if (!data.scope_configured) steps.push("Выбери папку: HSE_TELEGRAM_FOLDER=ВШЭ");
  if (!data.gemini_configured) steps.push("Добавь GEMINI_API_KEY, чтобы сообщения разбирал ИИ, а не правила.");
  $("#watcher-setup").hidden = !steps.length;
  $("#watcher-setup-steps").replaceChildren(...steps.map((text) => node("li", "", text)));

  const active = data.applied_items || [];
  const items = [...active, ...(data.dismissed_items || [])];
  $("#nav-tg-count").textContent = active.length ? String(active.length) : "";
  $("#watcher-items-empty").hidden = items.length > 0;
  $("#watcher-items-list").replaceChildren(...items.map(itemCard));
}

export async function loadWatcher() {
  if (!state.owner.owner) return;
  try { renderWatcher(await fetchWatcherStatus()); } catch (error) {
    $("#watcher-error").hidden = false;
    $("#watcher-error").textContent = error.message;
  }
}

/* ---------- Сводка сохранённой переписки по ключу оператора ---------- */
let token = "";

function renderDigest(data) {
  const box = $("#tg-digest-content");
  box.replaceChildren();
  box.hidden = !data.summary;
  if (!data.summary) {
    $("#tg-digest-feedback").textContent = "Сводки пока нет. Нажми «Прочитать чаты».";
    return;
  }
  const digest = data.summary;
  const sources = new Map((digest.sources || []).map((source) => [source.message_id, source]));
  const scope = digest.scope || {};
  box.append(node("h3", "section-label", "Общая картина"), node("p", "", digest.summary),
    node("p", "settings-hint", "Сообщений: " + (scope.message_count || 0) + ", за " + (scope.history_days || "?") + " дн."
      + (scope.coverage === "partial" ? " Показана часть переписки." : "") + (data.stale ? " Сводка устарела." : "")));
  for (const [key, title] of [
    ["topics", "Что обсуждают"], ["agreements", "О чём договорились"], ["assignments", "Задания и сроки"],
    ["open_questions", "Что осталось выяснить"], ["conflicts", "Противоречия и изменения"],
  ]) {
    if (!digest[key]?.length) continue;
    const list = node("ul");
    for (const point of digest[key]) {
      const item = node("li");
      item.append(node("p", "", point.text || point.title));
      if (key === "assignments") {
        item.append(node("p", "settings-hint", point.due_text ? "Срок: " + point.due_text : "Срок не указан."));
        if (point.evidence_quote) item.append(node("blockquote", "", point.evidence_quote));
      }
      const cites = node("div", "tg-citations");
      for (const id of point.message_ids || [point.message_id]) {
        const href = safeUrl(sources.get(id)?.url);
        if (href) cites.append(outLink("", sources.get(id).title || "Сообщение", href));
      }
      if (cites.childNodes.length) item.append(cites);
      list.append(item);
    }
    box.append(node("h3", "section-label", title), list);
  }
}

async function loadDigest() {
  const [sources, digest] = await Promise.all([operatorRequest("/sources", token), operatorRequest("/knowledge/telegram", token)]);
  const source = sources.find((item) => item.id === "telegram");
  const box = $("#tg-digest-connection");
  box.replaceChildren(node("p", "settings-hint", "Статус: " + (source ? sourceStatusLabel(source.status) : "не подключён")
    + (source?.last_synced_at ? ", обновлено " + moment(source.last_synced_at) : "")));
  box.hidden = false;
  renderDigest(digest);
}

function setupDigest() {
  const feedback = $("#tg-digest-feedback");
  const run = async (control, start, work) => {
    control.disabled = true;
    feedback.textContent = start;
    try { feedback.textContent = (await work()) || ""; } catch (error) { feedback.textContent = error.message; }
    control.disabled = false;
  };
  $("#tg-access-form").addEventListener("submit", (event) => {
    event.preventDefault();
    token = $("#tg-access-token").value;
    $("#tg-access-token").value = "";
    run($("button", event.currentTarget), "Открываем…", async () => {
      await loadDigest();
      $("#tg-digest-controls").hidden = false;
      $("#tg-access-form").hidden = true;
      return $("#tg-digest-content").hidden ? feedback.textContent : "";
    });
  });
  $("#tg-digest-refresh").addEventListener("click", (event) => run(event.currentTarget, "Читаем чаты…", async () => {
    const sync = await operatorRequest("/integrations/telegram/sync", token, "POST");
    await operatorRequest("/knowledge/telegram/refresh", token, "POST");
    await loadDigest();
    return sync.has_more ? "Часть истории ещё загружается." : "Сводка обновлена.";
  }));
  $("#tg-digest-logout").addEventListener("click", () => {
    token = "";
    $("#tg-digest-controls").hidden = true;
    $("#tg-access-form").hidden = false;
    for (const id of ["#tg-digest-content", "#tg-digest-connection"]) { $(id).replaceChildren(); $(id).hidden = true; }
    feedback.textContent = "Доступ закрыт.";
  });
}

export function setupTelegram() {
  const scan = $("#watcher-scan-button");
  scan.addEventListener("click", async () => {
    scan.disabled = true;
    scan.classList.add("is-loading");
    try {
      const { stats = {} } = await scanTelegramWatcher(wikiSource());
      toast("Telegram проверен", "Чатов: " + (stats.chats_scanned || 0) + ", изменений: " + (stats.actions_created || 0) + ".");
      emit("reload");
    } catch (error) { toast("Telegram не проверен", error.message, "error"); }
    await loadWatcher();
    scan.disabled = false;
    scan.classList.remove("is-loading");
  });
  $("#watcher-test-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const text = form.elements.text.value.trim();
    if (!text) return;
    const submit = $("button", form);
    submit.disabled = true;
    try {
      const result = await testAnalyzeTelegramMessage({
        messages: [{
          chat_name: form.elements.chat_name.value.trim() || "Учебный чат",
          sender: form.elements.sender.value.trim() || "Преподаватель",
          text,
        }],
        wiki_source_id: wikiSource(),
      });
      const found = result.created + result.updated;
      toast(found ? "Найдено: " + counted(found, "изменение", "изменения", "изменений") : "Ничего не найдено",
        found ? "Оно уже в «Заданиях»." : "В сообщении нет нового задания, срока или материала.");
      if (found) form.elements.text.value = "";
      emit("reload");
      await loadWatcher();
    } catch (error) { toast("Сообщение не разобрано", error.message, "error"); }
    submit.disabled = false;
  });
  setupDigest();
}
