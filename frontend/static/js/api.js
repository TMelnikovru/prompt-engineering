// HTTP-клиент: интерфейс не зависит от того, кто реализует Python-сервисы.
// Формат ответов зафиксирован в docs/openapi.json и доступен в /docs.
export class ApiError extends Error {
  constructor(message, status = 0, retryable = true) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.retryable = retryable;
  }
}

export async function fetchDashboard(scenario = "default", profileSourceId = null, options = {}) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 20000);
  try {
    const query = new URLSearchParams({ scenario });
    if (profileSourceId) {
      if (profileSourceId.startsWith("wiki:")) query.set("wiki_source_id", profileSourceId);
      else query.set("dsba_source_id", profileSourceId);
    }
    const fake = options.dataSource === "fake";
    if (fake) query.set("data_source", "fake");
    else {
      query.set("include_telegram", "true");
      if (options.program) query.set("program", options.program);
    }
    // План дня считается на сервере и для реальных заданий: передаём время, «Готово» и скрытые.
    query.set("available_minutes", String(options.availableMinutes ?? 120));
    query.set("completed", (options.completed || [])
      .filter((id) => id.startsWith("fake-") === fake).slice(-50).join(","));
    if (!fake && options.hidden?.length) {
      query.set("hidden", options.hidden.slice(-50).join(","));
    }
    const response = await fetch("/api/v1/dashboard?" + query, {
      signal: controller.signal,
      headers: { Accept: "application/json" },
    });
    const body = await response.json();
    if (!response.ok) {
      throw new ApiError(
        body.error?.message || "Не удалось загрузить данные.",
        response.status,
        body.error?.retryable ?? response.status >= 500,
      );
    }
    return body;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError(
      error.name === "AbortError"
        ? "Сервер долго не отвечает. Попробуй ещё раз."
        : "Не получилось связаться с сервером. Попробуй обновить страницу через минуту.",
    );
  } finally {
    clearTimeout(timeout);
  }
}

async function studyRequest(path, options = {}) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 90000);
  try {
    const response = await fetch(path, { ...options, signal: controller.signal });
    const body = await response.json();
    if (!response.ok && !body.source_id) {
      throw new ApiError(body.error?.message || "Вики ФКН временно недоступна.", response.status);
    }
    return body;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError("Не получилось получить данные с Вики ФКН. Попробуй ещё раз.");
  } finally {
    clearTimeout(timeout);
  }
}

export const fetchWikiCatalog = () => studyRequest("/api/v1/integrations/wiki/catalog");
export const syncWikiProfile = (selection) => studyRequest("/api/v1/integrations/wiki/profile/sync", {
  method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" },
  body: JSON.stringify(selection),
});
export const fetchDsbaCatalog = fetchWikiCatalog;
export const syncDsba = syncWikiProfile;
export const fetchDocuments = (sourceId) => studyRequest(
  "/api/v1/documents?" + new URLSearchParams({ source_id: sourceId, limit: "100" }),
);

export async function fetchSummary() {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch("/api/v1/knowledge/summary", {
      signal: controller.signal, headers: { Accept: "application/json" },
    });
    const body = await response.json();
    if (!response.ok) {
      throw new ApiError(body.error?.message || "Сводка недоступна.", response.status, response.status >= 500);
    }
    return body;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError("Не получилось связаться с сервером. Попробуй обновить страницу через минуту.");
  } finally {
    clearTimeout(timeout);
  }
}

async function recommendationsRequest(path, options = {}, method = "GET") {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 25000);
  try {
    const query = new URLSearchParams();
    if (options.interests?.length) query.set("interests", options.interests.join(","));
    if (options.program) query.set("program", options.program);
    if (options.category) query.set("category", options.category);
    if (options.daysAhead) query.set("days_ahead", String(options.daysAhead));
    if (options.channels?.length) query.set("channels", options.channels.join(","));
    if (options.includePast) query.set("include_past", "true");
    if (options.refresh && method === "GET") query.set("refresh", "true");
    const suffix = query.toString() ? "?" + query.toString() : "";
    const response = await fetch(path + suffix, {
      method,
      signal: controller.signal,
      headers: { Accept: "application/json" },
    });
    const body = await response.json();
    if (!response.ok) {
      throw new ApiError(
        body.error?.message || "Не удалось загрузить рекомендации из Telegram.",
        response.status,
        body.error?.retryable ?? response.status >= 500,
      );
    }
    return body;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError(
      error.name === "AbortError"
        ? "Telegram-каналы отвечают слишком долго. Попробуй ещё раз."
        : "Не получилось получить рекомендации. Попробуй обновить.",
    );
  } finally {
    clearTimeout(timeout);
  }
}

export const fetchRecommendations = (options = {}) =>
  recommendationsRequest("/api/v1/recommendations", options, "GET");

export const refreshRecommendations = (options = {}) =>
  recommendationsRequest("/api/v1/recommendations/refresh", options, "POST");

async function watcherRequest(path, options = {}, timeoutMs = 45000) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(path, {
      ...options,
      signal: controller.signal,
      headers: { Accept: "application/json", ...(options.headers || {}) },
    });
    const body = await response.json();
    if (!response.ok) {
      throw new ApiError(
        body.error?.message || "Telegram-агент временно недоступен.",
        response.status,
        body.error?.retryable ?? response.status >= 500,
      );
    }
    return body;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError(
      error.name === "AbortError"
        ? "Telegram-агент отвечает слишком долго. Попробуй ещё раз."
        : "Не получилось связаться с Telegram-агентом.",
    );
  } finally {
    clearTimeout(timeout);
  }
}

export const fetchWatcherStatus = () =>
  watcherRequest("/api/v1/telegram/watcher/status", { method: "GET" }, 15000);

export const scanTelegramWatcher = (wikiSourceId = null) =>
  watcherRequest(
    "/api/v1/telegram/watcher/scan",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(wikiSourceId ? { wiki_source_id: wikiSourceId } : {}),
    },
    90000,
  );

export const dismissWatcherItem = (itemId) =>
  watcherRequest(`/api/v1/telegram/watcher/items/${encodeURIComponent(itemId)}/dismiss`, {
    method: "POST",
  });

export const restoreWatcherItem = (itemId) =>
  watcherRequest(`/api/v1/telegram/watcher/items/${encodeURIComponent(itemId)}/restore`, {
    method: "POST",
  });

export const testAnalyzeTelegramMessage = (payload) =>
  watcherRequest(
    "/api/v1/telegram/watcher/test-analyze",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    45000,
  );

export const fetchClassroomStatus = () =>
  watcherRequest("/api/v1/integrations/classroom/status", { method: "GET" }, 15000);

export const syncGoogleClassroom = () =>
  watcherRequest("/api/v1/integrations/classroom/sync", { method: "POST" }, 60000);

export const disconnectGoogleClassroom = () =>
  watcherRequest("/api/v1/integrations/classroom/disconnect", { method: "POST" }, 15000);
