// HTTP-клиент: интерфейс не зависит от того, кто реализует Python-сервисы.
// Формат ответов зафиксирован в docs/openapi.json и доступен в /docs.
export class ApiError extends Error {
  constructor(message, status = 0, retryable = true, code = "") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.retryable = retryable;
    this.code = code;
  }
}

const OFFLINE = "Не получилось связаться с сервером. Проверь интернет или попробуй через минуту.";

async function request(path, { method = "GET", body, headers = {}, timeout = 20000, failure, slow, accept } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const response = await fetch(path, {
      method,
      signal: controller.signal,
      headers: {
        Accept: "application/json",
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
        ...headers,
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    let data = null;
    // Прокси при сбое отвечает страницей HTML: разбирать её как JSON нельзя.
    try { data = await response.json(); } catch { /* сообщение подставим ниже */ }
    if (!response.ok && !accept?.(data)) {
      throw new ApiError(data?.error?.message || failure || "Сервер не смог ответить. Попробуй ещё раз.",
        response.status, data?.error?.retryable ?? response.status >= 500, data?.error?.code || "");
    }
    if (data === null) throw new ApiError(failure || "Сервер вернул непонятный ответ. Попробуй ещё раз.", response.status);
    return data;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError(error.name === "AbortError" ? slow || "Сервер долго не отвечает. Попробуй ещё раз." : OFFLINE);
  } finally {
    clearTimeout(timer);
  }
}

/* ---------- Задания, план, оценки ---------- */
export function fetchDashboard(scenario = "default", sourceId = null, options = {}) {
  const query = new URLSearchParams({ scenario });
  if (options.dataSource === "fake") query.set("data_source", "fake");
  else {
    if (sourceId) query.set(sourceId.startsWith("wiki:") ? "wiki_source_id" : "dsba_source_id", sourceId);
    query.set("include_telegram", "true");
    if (options.program) query.set("program", options.program);
  }
  query.set("available_minutes", String(options.availableMinutes ?? 120));
  return request("/api/v1/dashboard?" + query, { failure: "Не удалось загрузить данные." });
}

export const fetchPlan = (body) => request("/api/v1/plan", { method: "POST", body, timeout: 15000 });

export const fetchGrading = (sourceId) =>
  request("/api/v1/grading?" + new URLSearchParams({ source_id: sourceId }));

export const fetchSummary = () =>
  request("/api/v1/knowledge/summary", { timeout: 15000, failure: "Сводка недоступна." });

/* ---------- Учебный профиль ---------- */
const WIKI = { timeout: 90000, failure: "Вики ФКН временно недоступна.", slow: "Вики ФКН долго не отвечает. Попробуй ещё раз." };
export const fetchWikiCatalog = () => request("/api/v1/integrations/wiki/catalog", WIKI);
// Частичная загрузка приходит с кодом ошибки, но с source_id: профиль уже можно открыть.
export const syncWikiProfile = (selection) => request("/api/v1/integrations/wiki/profile/sync", {
  ...WIKI, method: "POST", body: selection, accept: (data) => Boolean(data?.source_id),
});

/* ---------- Активности ---------- */
function activities(path, options, method) {
  const query = new URLSearchParams();
  if (options.interests?.length) query.set("interests", options.interests.join(","));
  if (options.program) query.set("program", options.program);
  if (options.category) query.set("category", options.category);
  if (options.daysAhead) query.set("days_ahead", String(options.daysAhead));
  if (options.channels?.length) query.set("channels", options.channels.join(","));
  if (options.includePast) query.set("include_past", "true");
  if (options.refresh && method === "GET") query.set("refresh", "true");
  const suffix = query.toString();
  return request(path + (suffix ? "?" + suffix : ""), {
    method,
    timeout: 25000,
    failure: "Не удалось загрузить активности.",
    slow: "Telegram-каналы отвечают слишком долго. Попробуй ещё раз.",
  });
}

export const fetchRecommendations = (options = {}) => activities("/api/v1/recommendations", options, "GET");
export const refreshRecommendations = (options = {}) => activities("/api/v1/recommendations/refresh", options, "POST");

/* ---------- Владелец сервера и его личные источники ---------- */
export const fetchOwner = () => request("/api/v1/owner/session");
export const loginOwner = (token) => request("/api/v1/owner/session", { method: "POST", body: { token } });
export const logoutOwner = () => request("/api/v1/owner/session", { method: "DELETE" });

const WATCHER = { failure: "Telegram-агент временно недоступен.", slow: "Telegram-агент отвечает слишком долго. Попробуй ещё раз." };
export const fetchWatcherStatus = () => request("/api/v1/telegram/watcher/status", WATCHER);
export const scanTelegramWatcher = (wikiSourceId = null) => request("/api/v1/telegram/watcher/scan", {
  ...WATCHER, method: "POST", timeout: 90000, body: wikiSourceId ? { wiki_source_id: wikiSourceId } : {},
});
const watcherItem = (id, action) =>
  request(`/api/v1/telegram/watcher/items/${encodeURIComponent(id)}/${action}`, { ...WATCHER, method: "POST" });
export const dismissWatcherItem = (id) => watcherItem(id, "dismiss");
export const restoreWatcherItem = (id) => watcherItem(id, "restore");
export const testAnalyzeTelegramMessage = (body) =>
  request("/api/v1/telegram/watcher/test-analyze", { ...WATCHER, method: "POST", timeout: 45000, body });

const CLASSROOM = { failure: "Google Classroom временно недоступен." };
export const fetchClassroomStatus = () => request("/api/v1/integrations/classroom/status", CLASSROOM);
export const syncGoogleClassroom = () =>
  request("/api/v1/integrations/classroom/sync", { ...CLASSROOM, method: "POST", timeout: 60000 });
export const disconnectGoogleClassroom = () =>
  request("/api/v1/integrations/classroom/disconnect", { ...CLASSROOM, method: "POST" });

export const operatorRequest = (path, token, method = "GET") =>
  request("/api/v1" + path, { method, timeout: 120000, headers: { "X-Ingestion-Token": token } });
