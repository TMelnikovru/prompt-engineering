// Раздел «Источники»: откуда берутся данные, вход владельца и Google Classroom.
import { $, button, counted, emit, moment, node, toast } from "./core.js";
import { sourceNeedsAttention, sourceStatusLabel } from "./source-status.js";
import { state } from "./store.js";
import {
  disconnectGoogleClassroom, fetchClassroomStatus, fetchOwner, loginOwner, logoutOwner, syncGoogleClassroom,
} from "./api.js";

const PERSONAL = ["google_classroom", "smartlms", "mail", "telegram", "telegram_bot"];
const PLANNED = ["ruz", "elk"];
let classroom = null;

function sourceCard(source) {
  const card = node("li", "source-card");
  const main = node("div", "source-main");
  main.append(node("h3", "source-name", source.name), node("p", "source-description", source.description));
  const side = node("div", "source-side");
  const status = node("span", "source-status", sourceStatusLabel(source.status));
  status.dataset.status = source.status;
  const dot = node("span", "status-dot");
  dot.setAttribute("aria-hidden", "true");
  status.prepend(dot);
  side.append(status);
  if (source.last_synced_at) side.append(node("span", "source-meta", "Обновлён " + moment(source.last_synced_at)));
  card.append(main, side);
  if (source.error_message) card.append(node("p", "source-error", source.error_message));
  if (source.id === "google_classroom" && classroom) card.append(classroomActions());
  return card;
}

function classroomActions() {
  const row = node("div", "source-actions");
  if (!classroom.connected) {
    if (classroom.configured) {
      const link = node("a", "button button-primary rec-btn-sm", "Войти через Google");
      link.href = "/api/v1/integrations/classroom/auth";
      row.append(link);
    } else row.append(node("p", "settings-hint", "Вход через Google ещё не настроен на сервере: шаги описаны в docs/DEPLOYMENT.md."));
    return row;
  }
  row.append(node("span", "settings-hint", counted(classroom.courses_count, "курс", "курса", "курсов")
    + ", " + counted(classroom.tasks_count, "задание", "задания", "заданий")));
  const run = async (control, work) => {
    control.disabled = true;
    try { await work(); } catch (error) { toast("Google Classroom не ответил", error.message, "error"); }
    control.disabled = false;
  };
  const sync = button("button button-ghost rec-btn-sm", "Обновить", () => run(sync, async () => {
    await syncGoogleClassroom();
    toast("Google Classroom обновлён");
    await loadClassroom();
    emit("reload");
  }));
  const leave = button("button button-ghost rec-btn-sm", "Отключить", () => run(leave, async () => {
    classroom = await disconnectGoogleClassroom();
    toast("Google Classroom отключён");
    emit("reload");
  }));
  row.append(sync, leave);
  return row;
}

function group(title, text, sources) {
  const section = node("section", "source-group");
  const heading = node("div", "source-group-head");
  heading.append(node("h2", "panel-title", title));
  if (text) heading.append(node("p", "settings-hint", text));
  const list = node("ul", "source-grid");
  list.append(...sources.map(sourceCard));
  section.append(heading, list);
  return section;
}

export function renderSources() {
  const { sources } = state.dashboard;
  const { owner, login_available: canLogin } = state.owner;
  const working = sources.filter((source) => !PLANNED.includes(source.id)
    && (source.status !== "not_connected" || !PERSONAL.includes(source.id)));
  const personal = sources.filter((source) => PERSONAL.includes(source.id) && source.status === "not_connected");
  const planned = sources.filter((source) => PLANNED.includes(source.id));
  const blocks = [group("Открытые источники", null, working)];
  if (owner && personal.length) {
    blocks.push(group("Можно подключить", "Это твой сервер. Личные источники настраиваются в его файле .env: порядок описан в README.", personal));
  } else if (personal.length) {
    const closed = node("section", "source-group source-closed");
    closed.append(node("h2", "panel-title", "Личные источники"),
      node("p", "", personal.map((source) => source.name).join(", ")
        + ". В них чужие письма и чаты, поэтому их видит только владелец сервера. Запустишь ВАСЮ у себя, и они заработают с твоими аккаунтами."));
    blocks.push(closed);
  }
  if (planned.length) {
    const soon = node("section", "source-group source-closed");
    soon.append(node("h2", "panel-title", "Пока не умеем"),
      node("p", "", planned.map((source) => source.name).join(" и ")
        + " открываются только из сети университета. Пары загрузи файлом или впиши в «Расписании»."));
    blocks.push(soon);
  }
  $("#source-groups").replaceChildren(...blocks);
  $("#owner-login").hidden = owner || !canLogin;
  $("#owner-state").hidden = !owner || !canLogin;
  $("#nav-source-alert").hidden = !sources.some((source) => sourceNeedsAttention(source.status));
}

/* ---------- Владелец ---------- */
function applyOwner(next) {
  state.owner = next;
  document.body.dataset.owner = String(next.owner);
  emit("owner");
}

export async function loadOwner() {
  try { applyOwner(await fetchOwner()); } catch { applyOwner({ owner: false, login_available: false }); }
  if (state.owner.owner) await loadClassroom();
}

/** Выход из профиля закрывает и личные источники: иначе следующий человек увидел бы чужие задания. */
export async function closeOwner() {
  if (!state.owner.owner || !state.owner.login_available) return;
  try {
    applyOwner(await logoutOwner());
    classroom = null;
  } catch { toast("Личные источники остались открытыми", "Нет связи с сервером. Закрой их в «Источниках».", "error"); }
}

async function loadClassroom() {
  try { classroom = await fetchClassroomStatus(); } catch { classroom = null; }
  if (state.dashboard) renderSources();
}

function classroomNotice() {
  const params = new URLSearchParams(location.search);
  const flag = params.get("classroom");
  if (!flag) return;
  if (flag === "connected") toast("Google Classroom подключён", "Задания и сроки уже в плане.");
  else if (flag === "denied") toast("Вход в Google отменён", "Подключить можно в любой момент.");
  else toast("Google Classroom не подключился", "Попробуй ещё раз. Код: " + (params.get("classroom_code") || "неизвестен"), "error");
  params.delete("classroom");
  params.delete("classroom_code");
  history.replaceState(null, "", location.pathname + (params.size ? "?" + params : "") + location.hash);
}

export function setupSources() {
  const form = $("#owner-form");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const field = form.elements.token;
    const submit = $("button", form);
    submit.disabled = true;
    try {
      applyOwner(await loginOwner(field.value));
      field.value = "";
      toast("Личные источники открыты", "Они видны только в этом браузере.");
      await loadClassroom();
      emit("reload");
    } catch (error) {
      toast("Ключ не подошёл", error.message, "error");
      field.select();
    }
    submit.disabled = false;
  });
  $("#owner-logout").addEventListener("click", async () => {
    try {
      applyOwner(await logoutOwner());
      classroom = null;
      toast("Личные источники закрыты");
      emit("reload");
    } catch (error) { toast("Не получилось выйти", error.message, "error"); }
  });
  classroomNotice();
}
