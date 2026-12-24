// Раздел «Курсы и лекции» и виджет на «Сегодня»: живые рекомендации из Telegram-дайджестов ВШЭ.
import { fetchRecommendations, refreshRecommendations } from "./api.js";
import { $, $$, dateKey, icon, load, node, safeUrl, save } from "./core.js";

const DEFAULT_CHANNELS = ["@fcs_hse", "@fcs_life", "@sci_fcs", "@cshsedpo", "@dsba_hse"];
/** «Регистрация: до 19 декабря» после 19 декабря превращается в «Регистрация закрыта». */
const registrationText = (item) => (item.registration_deadline_date && item.registration_deadline_date < dateKey()
  ? "Регистрация закрыта: была " + item.registration_deadline_text
  : "Регистрация: " + item.registration_deadline_text);
const URGENCY_LABELS = {
  today: "Сегодня",
  soon: "Скоро",
  this_week: "На неделе",
  upcoming: "В этом месяце",
  later: "Позже",
  past: "Прошло",
};

function formatWhen(item, tz) {
  if (item.starts_at) {
    const dt = new Date(item.starts_at);
    return new Intl.DateTimeFormat("ru-RU", {
      timeZone: tz,
      day: "numeric",
      month: "long",
      hour: "2-digit",
      minute: "2-digit",
    }).format(dt);
  }
  if (item.date_text) return item.date_text;
  if (item.start_date) {
    return new Intl.DateTimeFormat("ru-RU", {
      timeZone: "UTC",
      day: "numeric",
      month: "long",
    }).format(new Date(item.start_date + "T12:00:00Z"));
  }
  return "Дата уточняется";
}

export function createRecommendationsController({ getProgram, onToast, onUpdated }) {
  const state = {
    data: null,
    loading: false,
    request: 0,
    error: null,
    category: "all",
    daysAhead: "",
    query: "",
    channelFilter: "",
    interests: load("rec-interests", []),
    customChannels: load("rec-channels", []),
    saved: new Set(load("rec-saved", [])),
    hidden: new Set(load("rec-hidden", [])),
  };

  function effectiveChannels() {
    return state.customChannels.length ? state.customChannels : [];
  }

  function persistPrefs() {
    save("rec-interests", state.interests);
    save("rec-channels", state.customChannels);
    save("rec-saved", [...state.saved]);
    save("rec-hidden", [...state.hidden]);
  }

  function renderChannelBar() {
    const list = $("#rec-channels-list");
    if (!list) return;
    const channels = state.data?.channels || [];
    if (!channels.length) {
      list.replaceChildren(node("span", "rec-meta-muted", "Каналы ещё не загружены"));
      return;
    }
    const items = channels.map((ch) => {
      const btn = node("button", "rec-channel-pill");
      btn.type = "button";
      btn.dataset.status = ch.status;
      btn.setAttribute("aria-pressed", String(state.channelFilter === ch.channel));
      const dot = node("span", "rec-channel-dot");
      dot.setAttribute("aria-hidden", "true");
      const label = ch.status === "ok"
        ? `${ch.title} (${ch.events_count})`
        : `${ch.channel} · недоступен`;
      btn.append(dot, node("span", "", label));
      btn.title = ch.status === "ok"
        ? `${ch.channel}: прочитано постов ${ch.posts_count}, извлечено событий ${ch.events_count}`
        : `Ошибка чтения ${ch.channel}: ${ch.error || "недоступен"}`;
      btn.addEventListener("click", () => {
        state.channelFilter = state.channelFilter === ch.channel ? "" : ch.channel;
        renderAll();
      });
      return btn;
    });
    list.replaceChildren(...items);
  }

  function renderInterestChips() {
    const wrap = $("#rec-interests");
    if (!wrap) return;
    const topics = state.data?.available_topics || [
      "ИИ и ML", "Математика", "Алгоритмы", "Анализ данных",
      "Разработка", "Наука", "Карьера", "Биоинформатика", "Финансы", "Студжизнь",
    ];
    wrap.replaceChildren(...topics.map((topic) => {
      const active = state.interests.includes(topic);
      const btn = node("button", "rec-chip", topic);
      btn.type = "button";
      btn.setAttribute("aria-pressed", String(active));
      btn.addEventListener("click", () => {
        if (state.interests.includes(topic)) {
          state.interests = state.interests.filter((t) => t !== topic);
        } else {
          state.interests = [...state.interests, topic];
        }
        persistPrefs();
        loadData({ refresh: false });
      });
      return btn;
    }));
  }

  function filteredItems() {
    const all = state.data?.items || [];
    const q = state.query.trim().toLowerCase();
    return all.filter((item) => {
      if (state.hidden.has(item.id)) return false;
      if (state.category === "saved") {
        if (!state.saved.has(item.id)) return false;
      } else if (state.category !== "all" && item.category !== state.category) {
        return false;
      }
      if (state.channelFilter && item.source_channel !== state.channelFilter) return false;
      if (q) {
        const hay = `${item.title} ${item.organizer || ""} ${item.speaker || ""} ${item.location || ""} ${item.topics.join(" ")} ${item.evidence_quote}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function buildCard(item, tz) {
    const card = node("article", "rec-card");
    card.dataset.urgency = item.urgency;
    card.dataset.category = item.category;

    const head = node("div", "rec-card-head");
    const badges = node("div", "rec-badges");
    const urgBadge = node("span", "rec-badge rec-badge-" + item.urgency, URGENCY_LABELS[item.urgency] || item.urgency);
    const catBadge = node("span", "rec-badge rec-badge-cat", item.category_label);
    badges.append(urgBadge, catBadge);
    if (item.is_from_digest) {
      badges.append(node("span", "rec-badge rec-badge-digest", "Дайджест"));
    }
    if (item.is_free) {
      badges.append(node("span", "rec-badge rec-badge-free", "Бесплатно"));
    }
    head.append(badges);
    card.append(head);

    if (item.organizer) {
      card.append(node("p", "rec-org", item.organizer));
    }
    card.append(node("h3", "rec-title", item.title));

    const meta = node("div", "rec-meta");
    meta.append(node("span", "rec-when", formatWhen(item, tz)));
    if (item.speaker) meta.append(node("span", "", "Спикер: " + item.speaker));
    if (item.location) {
      meta.append(node("span", "", item.location));
    } else if (item.is_online === true) {
      meta.append(node("span", "", "Онлайн"));
    }
    card.append(meta);

    if (item.registration_deadline_text) {
      const reg = node("p", "rec-reg", registrationText(item));
      card.append(reg);
    }

    if (item.reasons?.length) {
      const reasons = node("ul", "rec-reasons");
      for (const reason of item.reasons) {
        reasons.append(node("li", "", reason));
      }
      card.append(reasons);
    }

    if (item.topics?.length) {
      const topics = node("div", "rec-topics");
      for (const topic of item.topics) {
        topics.append(node("span", "rec-topic", topic));
      }
      card.append(topics);
    }

    const actions = node("div", "rec-actions");
    const detailsHref = safeUrl(item.details_url);
    if (detailsHref) {
      const link = node("a", "button button-primary rec-btn-sm");
      link.href = detailsHref;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.append(node("span", "", "Подробнее"), icon("external"));
      actions.append(link);
    }
    const sourceHref = safeUrl(item.source_url);
    if (sourceHref) {
      const tg = node("a", "button button-ghost rec-btn-sm");
      tg.href = sourceHref;
      tg.target = "_blank";
      tg.rel = "noopener noreferrer";
      tg.append(node("span", "", item.source_title), icon("external"));
      actions.append(tg);
    }

    const saved = state.saved.has(item.id);
    const saveBtn = node("button", "rec-icon-btn");
    saveBtn.type = "button";
    saveBtn.setAttribute("aria-pressed", String(saved));
    saveBtn.append(icon("bookmark"), node("span", "", saved ? "Сохранено" : "В избранное"));
    saveBtn.addEventListener("click", () => {
      if (state.saved.has(item.id)) state.saved.delete(item.id);
      else state.saved.add(item.id);
      persistPrefs();
      renderAll();
    });
    actions.append(saveBtn);

    const hideBtn = node("button", "rec-icon-btn rec-hide-btn", "Скрыть");
    hideBtn.type = "button";
    hideBtn.addEventListener("click", () => {
      state.hidden.add(item.id);
      persistPrefs();
      renderAll();
    });
    actions.append(hideBtn);
    card.append(actions);

    if (item.evidence_quote) {
      const details = node("details", "rec-evidence");
      details.append(node("summary", "", "Фрагмент из поста Telegram"));
      const body = node("div", "rec-evidence-body");
      body.append(node("blockquote", "", item.evidence_quote));
      if (item.also_in?.length) {
        body.append(node("p", "rec-meta-muted", `Также упоминается ещё в ${item.also_in.length} постах`));
      }
      details.append(body);
      card.append(details);
    }
    return card;
  }

  function renderTodayWidget() {
    const list = $("#today-rec-list");
    const empty = $("#today-rec-empty");
    const summary = $("#today-rec-summary");
    if (!list || !empty) return;

    const tz = state.data?.timezone || "Europe/Moscow";
    const visible = (state.data?.items || []).filter((item) => !state.hidden.has(item.id));
    const navCount = $("#nav-rec-count");
    if (navCount) navCount.textContent = visible.length ? String(visible.length) : "";

    if (state.loading && !state.data) {
      if (summary) summary.textContent = "Читаем дайджесты ФКН…";
      list.replaceChildren();
      empty.hidden = true;
      return;
    }
    if (!visible.length) {
      if (summary) summary.textContent = "Открыть раздел";
      list.replaceChildren();
      empty.hidden = false;
      return;
    }
    empty.hidden = true;
    if (summary) summary.textContent = `Все активности: ${visible.length}`;
    list.replaceChildren(...visible.slice(0, 3).map((item) => {
      const li = node("li", "today-rec-item");
      const top = node("div", "today-rec-top");
      top.append(
        node("span", "rec-badge rec-badge-" + item.urgency, URGENCY_LABELS[item.urgency] || item.urgency),
        node("span", "rec-badge rec-badge-cat", item.category_label),
        node("span", "today-rec-when", formatWhen(item, tz)),
      );
      const title = node("strong", "today-rec-title", item.title);
      const subText = item.registration_deadline_text
        ? registrationText(item)
        : (item.location || item.reasons?.[0] || item.source_title);
      const sub = node("p", "today-rec-reason", subText);
      const links = node("div", "today-rec-links");
      const href = safeUrl(item.details_url || item.source_url);
      if (href) {
        const a = node("a", "guide-link");
        a.href = href;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.append(node("span", "", item.details_url ? "Подробнее" : item.source_title), icon("external"));
        links.append(a);
      }
      li.append(top, title, sub, links);
      return li;
    }));
  }

  function renderMainView() {
    const list = $("#rec-list");
    const empty = $("#rec-empty");
    const notice = $("#rec-notice");
    const restoreBtn = $("#rec-restore-hidden");
    if (!list || !empty) return;

    renderChannelBar();
    renderInterestChips();

    if (restoreBtn) {
      restoreBtn.hidden = state.hidden.size === 0;
      restoreBtn.textContent = `Показать скрытые (${state.hidden.size})`;
    }
    if (notice) {
      // Когда всё прочитано, говорить не о чем: сообщение нужно при сбое или в учебном примере.
      const hasTrouble = state.data && (state.data.source_mode === "empty"
        || (state.data.channels || []).some((channel) => channel.status !== "ok"));
      notice.textContent = state.error
        ? state.error
        : state.loading && !state.data
          ? "Читаем свежие дайджесты из каналов «ФКН НИУ ВШЭ» и «ФКН внеучебка»…"
          : hasTrouble ? state.data.notice : "";
      notice.hidden = !notice.textContent;
    }

    const items = filteredItems();
    const tz = state.data?.timezone || "Europe/Moscow";
    if (!items.length) {
      list.replaceChildren();
      empty.hidden = state.loading && !state.data;
      return;
    }
    empty.hidden = true;
    list.replaceChildren(...items.map((item) => buildCard(item, tz)));
  }

  function renderAll() {
    renderTodayWidget();
    renderMainView();
  }

  async function loadData({ refresh = false } = {}) {
    // Настройки поменяли, пока шла загрузка: важен последний запрос, ответ на прежний не нужен.
    const request = ++state.request;
    state.loading = true;
    state.error = null;
    const refreshBtn = $("#rec-refresh");
    if (refreshBtn) {
      refreshBtn.disabled = true;
      refreshBtn.classList.add("is-loading");
    }
    renderAll();
    try {
      const options = {
        interests: state.interests,
        program: getProgram?.() || undefined,
        daysAhead: state.daysAhead ? Number(state.daysAhead) : undefined,
        channels: effectiveChannels(),
      };
      const data = refresh
        ? await refreshRecommendations(options)
        : await fetchRecommendations(options);
      if (request !== state.request) return;
      state.data = data;
      if (refresh && onToast) {
        onToast("Каналы обновлены", `Найдено актуальных курсов и лекций: ${state.data.total_extracted}`);
      }
    } catch (error) {
      if (request !== state.request) return;
      state.error = error.message || "Не удалось загрузить рекомендации.";
      if (refresh && onToast) onToast("Ошибка обновления каналов", state.error, "error");
    } finally {
      if (request === state.request) {
        state.loading = false;
        if (refreshBtn) {
          refreshBtn.disabled = false;
          refreshBtn.classList.remove("is-loading");
        }
        renderAll();
        onUpdated?.(state.data);
      }
    }
  }

  // Привязка обработчиков интерфейса.
  $$("[data-rec-cat]").forEach((button) => {
    button.addEventListener("click", () => {
      state.category = button.dataset.recCat;
      $$("[data-rec-cat]").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
      renderMainView();
    });
  });

  $("#rec-horizon")?.addEventListener("change", (event) => {
    state.daysAhead = event.target.value;
    loadData({ refresh: false });
  });

  $("#rec-search")?.addEventListener("input", (event) => {
    state.query = event.target.value;
    renderMainView();
  });

  $("#rec-refresh")?.addEventListener("click", () => loadData({ refresh: true }));

  $("#rec-restore-hidden")?.addEventListener("click", () => {
    state.hidden.clear();
    persistPrefs();
    renderAll();
  });

  const channelInput = $("#rec-channels-input");
  if (channelInput) {
    channelInput.value = (state.customChannels.length ? state.customChannels : DEFAULT_CHANNELS).join(", ");
  }
  $("#rec-channels-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const raw = (channelInput?.value || "").split(/[,\s]+/).map((s) => s.trim()).filter(Boolean);
    state.customChannels = raw;
    state.channelFilter = "";
    persistPrefs();
    loadData({ refresh: true });
  });
  $("#rec-channels-reset")?.addEventListener("click", () => {
    state.customChannels = [];
    state.channelFilter = "";
    if (channelInput) channelInput.value = DEFAULT_CHANNELS.join(", ");
    persistPrefs();
    loadData({ refresh: true });
  });

  return {
    /** Избранное и интересы изменились в другой вкладке, пришли из копии или удалены при выходе. */
    reload: () => {
      const channels = JSON.stringify(state.customChannels);
      Object.assign(state, {
        interests: load("rec-interests", []),
        customChannels: load("rec-channels", []),
        saved: new Set(load("rec-saved", [])),
        hidden: new Set(load("rec-hidden", [])),
      });
      if (JSON.stringify(state.customChannels) !== channels) {
        state.channelFilter = "";
        if (channelInput) channelInput.value = (state.customChannels.length ? state.customChannels : DEFAULT_CHANNELS).join(", ");
        loadData({ refresh: false });
      } else if (state.data) renderAll();
    },
    load: () => loadData({ refresh: false }),
    refresh: () => loadData({ refresh: true }),
    getData: () => state.data,
    ensureLoaded: () => {
      if (!state.data && !state.loading) loadData({ refresh: false });
    },
  };
}
