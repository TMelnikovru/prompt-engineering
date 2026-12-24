// Быстрый ввод: «дз по матану до пятницы 18:00 2 ч» → название, срок, длительность.
// Чего в строке нет, остаётся неизвестным: время к дате не добавляем.

const MONTHS = ["янв", "фев", "мар", "апр", "ма", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];
const WEEKDAYS = [
  /^(пн|понедельник\p{L}*)$/u, /^(вт|вторник\p{L}*)$/u, /^(ср|сред\p{L}*)$/u,
  /^(чт|четверг\p{L}*)$/u, /^(пт|пятниц\p{L}*)$/u, /^(сб|суббот\p{L}*)$/u, /^(вс|воскресен\p{L}*)$/u,
];
const B = String.raw`(?<![\p{L}\d])`;
const E = String.raw`(?![\p{L}\d])`;
const PREP = String.raw`(?:(?:до|к|ко|на|в|во|не позднее)\s+)?`;
const rx = (source) => new RegExp(B + source + E, "iu");

const day = (iso) => new Date(iso + "T12:00:00Z");
const iso = (date) => date.toISOString().slice(0, 10);
const shift = (today, days) => iso(new Date(day(today).getTime() + days * 86400000));

function calendarDate(year, month, date) {
  const value = new Date(Date.UTC(year, month - 1, date, 12));
  return value.getUTCMonth() === month - 1 && value.getUTCDate() === date ? iso(value) : null;
}

/** Дата без года: ближайшая будущая. */
function upcoming(today, month, date) {
  const year = Number(today.slice(0, 4));
  const current = calendarDate(year, month, date);
  if (current && current >= today) return current;
  return calendarDate(year + 1, month, date);
}

function numeric(m, today) {
  const [date, month] = [Number(m[1]), Number(m[2])];
  if (!m[3]) return upcoming(today, month, date);
  return calendarDate(m[3].length === 2 ? 2000 + Number(m[3]) : Number(m[3]), month, date);
}

const weekdayOf = (value) => (day(value).getUTCDay() + 6) % 7;
const DAYS = String.raw`(пн|вт|ср|чт|пт|сб|вс|понедельник\p{L}*|вторник\p{L}*|сред[ауеы]|четверг\p{L}*|пятниц\p{L}*|суббот\p{L}*|воскресен\p{L}*)`;
const dayIndex = (word) => WEEKDAYS.findIndex((rule) => rule.test(word.toLowerCase()));

const NUMBER_DATE = rx(String.raw`(\d{1,2})\.(\d{1,2})`);
const DATE_RULES = [
  [rx(PREP + "послезавтра"), (m, today) => shift(today, 2)],
  [rx(PREP + "завтра"), (m, today) => shift(today, 1)],
  [rx(PREP + "сегодня"), (m, today) => today],
  [rx(String.raw`через\s+(\d{1,3})\s+(?:день|дня|дней)`), (m, today) => shift(today, Number(m[1]))],
  [rx(String.raw`через\s+неделю`), (m, today) => shift(today, 7)],
  [rx(String.raw`через\s+(\d{1,2})\s+недел[иь]`), (m, today) => shift(today, Number(m[1]) * 7)],
  // «к 5.12» и «5.12.26» — точно даты; голое «3.2» может быть номером главы, оно ниже.
  [rx(String.raw`(?:до|к|ко|на|в|во|не позднее)\s+(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?`), numeric],
  [rx(String.raw`(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})`), numeric],
  [rx(PREP + String.raw`(\d{1,2})\s+(янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек)\p{L}*`),
    (m, today) => upcoming(today, MONTHS.findIndex((x) => m[2].toLowerCase().startsWith(x)
      && (x !== "ма" || /^ма[йя]/i.test(m[2]))) + 1, Number(m[1]))],
  // «В следующую пятницу» — пятница следующей недели, а не ближайшая.
  [rx(PREP + String.raw`след(?:\.|ующ\p{L}*)\s*` + DAYS),
    (m, today) => shift(today, 7 - weekdayOf(today) + dayIndex(m[1]))],
  [rx(PREP + String.raw`(?:(?:ближайш\p{L}*|эт(?:от|у|о|ой))\s+)?` + DAYS),
    (m, today) => shift(today, (dayIndex(m[1]) - weekdayOf(today) + 7) % 7 || 7)],
  [NUMBER_DATE, numeric],
];
const TIME_RULES = [
  [rx(String.raw`(?:(?:до|к|в)\s+)?([01]?\d|2[0-3]):([0-5]\d)`), (m) => [m[1], m[2]]],
  [rx(String.raw`(?:до|к|в)\s+([01]?\d|2[0-3])\s*(?:часов|час(?:а|ам)?)`), (m) => [m[1], "00"]],
  // «До 2 ч» — длительность, «до 18 ч» — время: столько часов подряд не занимаются.
  [rx(String.raw`(?:(?:к|в)\s+([01]?\d|2[0-3])|до\s+(1\d|2[0-3]))\s*ч\.?`), (m) => [m[1] || m[2], "00"]],
];
const DURATION_RULES = [
  [rx(String.raw`[~≈]?\s*(\d{1,2})\s*ч(?:ас(?:а|ов)?)?\.?\s*(\d{1,2})\s*м(?:ин(?:ут[аы]?)?)?`),
    (m) => Number(m[1]) * 60 + Number(m[2])],
  [rx(String.raw`(\d{1,2}(?:[.,]\d)?)\s*ч(?:ас(?:а|ов)?)?`), (m) => Math.round(Number(m[1].replace(",", ".")) * 60)],
  [rx(String.raw`(\d{1,3})\s*м(?:ин(?:ут[аы]?)?)?`), (m) => Number(m[1])],
  [rx("полчаса"), () => 30],
];

export function parseQuickTask(text, today) {
  let rest = " " + String(text ?? "").replace(/\s+/g, " ").trim() + " ";
  const take = (rules, valid) => {
    for (const [rule, read] of rules) {
      const match = rest.match(rule);
      if (!match) continue;
      const value = read(match, today);
      if (!valid(value)) continue;
      rest = rest.slice(0, match.index) + " " + rest.slice(match.index + match[0].length);
      return value;
    }
    return null;
  };
  // Ссылку убираем первой: в адресе бывают и точки, и двоеточия, и числа.
  const url = take([[/https?:\/\/\S+/iu, (m) => m[0].replace(/[).,;!?»]+$/u, "")]], Boolean);
  const time = take(TIME_RULES, Boolean);
  // Длительность раньше даты: «1.5 часа» — это полтора часа, а не первое мая.
  const minutes = take(DURATION_RULES, (value) => value >= 5 && value <= 1440);
  let date = take(DATE_RULES, Boolean);
  // «К пятнице 1.01»: число уточняет день недели, если оно на него и приходится.
  const exact = date && take([[NUMBER_DATE, numeric]], (value) => Boolean(value) && weekdayOf(value) === weekdayOf(date));
  if (exact) date = exact;
  const title = rest.replace(/\s+/g, " ").replace(/\s+([.,;:!?])/g, "$1")
    .replace(/^[\s.,;:~≈-]+|[\s,;:~≈-]+$/g, "").replace(/\s+(?:до|к|в|на)$/iu, "");
  // Время без даты — это сегодня: иначе срок потерялся бы.
  if (!date && time) date = today;
  const name = title || (url ? "Открыть " + url.replace(/^https?:\/\/(?:www\.)?/iu, "").split(/[/?#]/)[0] : "");
  return {
    title: name ? name[0].toUpperCase() + name.slice(1) : "",
    date,
    time: time ? time[0].padStart(2, "0") + ":" + time[1] : null,
    minutes,
    url: url || "",
  };
}
