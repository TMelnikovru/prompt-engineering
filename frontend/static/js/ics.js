// Расписание из файла .ics (РУЗ, SmartLMS, любой календарь). Файл разбирается в браузере.

const unescape = (text) => text.replace(/\\([nN,;\\])/g, (_, mark) => (/n/i.test(mark) ? "\n" : mark)).trim();

/** Дата и время события в поясе zone: «20261028T093000», «…Z» или с TZID. */
function readDate(value, params, zone) {
  const parts = /^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})?(Z?))?$/.exec(value.trim());
  if (!parts) return null;
  const [, year, month, day, hour, minute, , utc] = parts;
  if (hour === undefined) return { date: `${year}-${month}-${day}`, time: null };
  // Время с TZID или без пояса записано по часам вуза; в UTC его нужно перевести.
  if (!utc) return { date: `${year}-${month}-${day}`, time: `${hour}:${minute}` };
  const moment = new Date(Date.UTC(year, month - 1, day, hour, minute));
  const shown = new Intl.DateTimeFormat("sv-SE", {
    timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).format(moment);
  return { date: shown.slice(0, 10), time: shown.slice(11, 16) };
}

const KINDS = [[/лекци|lecture/i, "Лекция"], [/семинар|seminar/i, "Семинар"], [/практи|practice|practical/i, "Практика"],
  [/лаборатор|\blab\b/i, "Лабораторная"], [/консультац|consultation/i, "Консультация"], [/экзамен|exam/i, "Экзамен"], [/зач[её]т/i, "Зачёт"]];

function readEvent(fields, zone) {
  const start = fields.DTSTART && readDate(fields.DTSTART.value, fields.DTSTART.params, zone);
  const end = fields.DTEND && readDate(fields.DTEND.value, fields.DTEND.params, zone);
  const summary = unescape(fields.SUMMARY?.value || "");
  if (!start?.time || !summary || /CANCELLED/i.test(fields.STATUS?.value || "")) return null;
  const details = summary + " " + unescape(fields.DESCRIPTION?.value || "");
  const kind = KINDS.find(([pattern]) => pattern.test(details))?.[1] || "Пара";
  // «Линейная алгебра (Лекция)» → название без пометки: она уже показана отдельно.
  const course = summary.replace(/\s*[([](?:лекци|семинар|практи|лаборатор|lecture|seminar|practi)[^)\]]*[)\]]/gi, "").trim() || summary;
  return {
    date: start.date,
    start: start.time,
    end: end?.time && end.date === start.date && end.time > start.time ? end.time : start.time,
    course: course.slice(0, 200),
    kind,
    room: unescape(fields.LOCATION?.value || "").replace(/\s*\n\s*/g, ", ").slice(0, 200),
    weekly: /FREQ=WEEKLY/i.test(fields.RRULE?.value || "")
      ? { skip: (fields.EXDATE?.value || "").split(",").map((value) => readDate(value, "", zone)?.date),
        until: /UNTIL=(\d{4})(\d{2})(\d{2})/i.exec(fields.RRULE.value)?.slice(1, 4).join("-") || null,
        every: Number(/INTERVAL=(\d+)/i.exec(fields.RRULE.value)?.[1] || 1),
        count: Number(/COUNT=(\d+)/i.exec(fields.RRULE.value)?.[1] || 0) }
      : null,
  };
}

/** Возвращает занятия с датами. Повторяющиеся раскрываются не дальше чем на полгода. */
export function parseCalendar(text, zone = "Europe/Moscow") {
  if (!/BEGIN:VCALENDAR/i.test(text)) throw new Error("Это не календарь: нужен файл .ics.");
  const lines = text.replace(/\r\n?/g, "\n").replace(/\n[ \t]/g, "").split("\n");
  const events = [];
  let fields = null;
  let nested = 0;
  for (const line of lines) {
    if (/^BEGIN:VEVENT$/i.test(line)) { fields = {}; nested = 0; continue; }
    if (!fields) continue;
    if (/^BEGIN:/i.test(line)) { nested += 1; continue; }
    if (/^END:VEVENT$/i.test(line)) {
      const event = readEvent(fields, zone);
      if (event) events.push(event);
      fields = null;
      continue;
    }
    if (/^END:/i.test(line)) { nested -= 1; continue; }
    if (nested) continue; // Напоминания внутри события (VALARM) имеют свои поля.
    const match = /^([A-Z-]+)((?:;[^:;=]+=(?:"[^"]*"|[^:;]*))*):(.*)$/i.exec(line);
    if (!match) continue;
    const name = match[1].toUpperCase();
    // Отменённых дат бывает несколько строк, остальные поля берём первые.
    if (name === "EXDATE" && fields.EXDATE) fields.EXDATE.value += "," + match[3];
    else fields[name] ??= { params: match[2], value: match[3] };
  }
  const seen = new Set();
  const result = [];
  const add = ({ weekly, ...item }) => {
    const key = [item.date, item.start, item.end, item.course, item.room].join("|");
    if (seen.has(key)) return;
    seen.add(key);
    result.push(item);
  };
  for (const event of events) {
    add(event);
    if (!event.weekly) continue;
    const { until, every, count, skip } = event.weekly;
    for (let week = 1; week * every <= 26 && (!count || week < count); week += 1) {
      const date = new Date(Date.parse(event.date + "T12:00:00Z") + week * every * 7 * 86400000).toISOString().slice(0, 10);
      if (until && date > until) break;
      if (!skip.includes(date)) add({ ...event, date });
    }
  }
  return result.sort((a, b) => (a.date + a.start).localeCompare(b.date + b.start)).slice(0, 2000);
}
