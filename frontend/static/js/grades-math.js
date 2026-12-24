// Расчёт оценок без обращения к странице и серверу: проверяется в tests/test_grades.py.

const NUMBER = String.raw`\d+(?:[.,]\d+)?`;
const TIMES = String.raw`[*·×∙⋅]`;
const WEIGHT_FIRST = new RegExp(String.raw`^(${NUMBER})\s*(%?)\s*${TIMES}?\s*(.+)$`, "u");
const WEIGHT_LAST = new RegExp(String.raw`^(.+?)\s*${TIMES}\s*(${NUMBER})\s*(%?)$`, "u");
const WEIGHT_IN_BRACKETS = new RegExp(String.raw`^(.+?)\s*\(\s*(${NUMBER})\s*%\s*\)$`, "u");
const MAX_COMPONENTS = 20;

const toNumber = (text) => Number(text.replace(",", "."));
const key = (name) => name.toLowerCase().replace(/[\s_.]+/g, "").replace(/ё/g, "е");
const round4 = (value) => Math.round(value * 10000) / 10000;

function cleanName(raw) {
  let name = raw.replace(/\s+/g, " ").trim().replace(/^[*·×∙⋅\s]+|[*·×∙⋅\s.,;]+$/gu, "");
  // Внешние скобки вокруг названия ничего не значат: «0.3 * (ДЗ)».
  while (/^\([^()]*\)$/.test(name)) name = name.slice(1, -1).trim();
  return name;
}

function parseTerm(raw) {
  const term = raw.trim();
  const bracket = term.match(WEIGHT_IN_BRACKETS);
  if (bracket) return { name: cleanName(bracket[1]), weight: toNumber(bracket[2]) / 100 };
  const first = term.match(WEIGHT_FIRST);
  if (first) {
    return { name: cleanName(first[3]), weight: toNumber(first[1]) / (first[2] ? 100 : 1) };
  }
  const last = term.match(WEIGHT_LAST);
  if (last) return { name: cleanName(last[1]), weight: toNumber(last[2]) / (last[3] ? 100 : 1) };
  return null;
}

/** Делит по знаку на верхнем уровне, не заходя в скобки. */
function splitTop(text, separator) {
  const parts = [];
  let depth = 0;
  let current = "";
  for (const char of text) {
    if (char === "(") depth += 1;
    if (char === ")") depth -= 1;
    if (char === separator && depth === 0) {
      parts.push(current);
      current = "";
    } else current += char;
  }
  parts.push(current);
  return parts;
}

function parseSum(text) {
  const terms = splitTop(text, "+").map((part) => part.trim()).filter(Boolean);
  const components = terms.map(parseTerm);
  if (!components.length || components.some((item) => !item || !item.name || !(item.weight > 0))) {
    return null;
  }
  return components;
}

/**
 * Разбирает формулу вида «Итог = 0,3*ДЗ + 0,7*Экз». Строки «Накоп = …» подставляются
 * в основную. Формулы с min, max или условиями не угадываем: возвращаем понятную ошибку.
 */
export function parseFormula(text) {
  const lines = String(text ?? "").split(/\n|;/).map((line) => line.trim()).filter(Boolean);
  if (!lines.length) return { ok: false, error: "Вставь формулу из программы курса." };
  const equations = [];
  for (const line of lines) {
    const cut = line.lastIndexOf("=");
    const left = cut < 0 ? "" : cleanName(line.slice(0, cut).split("=")[0]);
    const right = cut < 0 ? line : line.slice(cut + 1);
    if (/\b(min|max|round|if)\b|мин\s*\(|макс\s*\(|если/iu.test(right)) {
      return { ok: false, error: "В формуле есть условие или min/max. Добавь части вручную." };
    }
    const components = parseSum(right);
    if (components) equations.push({ left, components });
  }
  if (!equations.length) {
    return { ok: false, error: "Не получилось разобрать. Пример: 0,3*ДЗ + 0,3*КР + 0,4*Экзамен." };
  }
  // Основная формула — та, чьё имя не используется внутри других.
  const used = new Set(equations.flatMap((item) => item.components.map((part) => key(part.name))));
  const main = equations.find((item) => !item.left || !used.has(key(item.left))) || equations[0];
  const known = new Map(equations.filter((item) => item !== main && item.left)
    .map((item) => [key(item.left), item.components]));
  const expand = (components, scale, depth) => components.flatMap((part) => {
    const inner = depth < 4 ? known.get(key(part.name)) : null;
    return inner ? expand(inner, scale * part.weight, depth + 1)
      : [{ name: part.name, weight: round4(scale * part.weight) }];
  });
  const merged = new Map();
  for (const part of expand(main.components, 1, 0)) {
    const id = key(part.name);
    const same = merged.get(id);
    if (same) same.weight = round4(same.weight + part.weight);
    else merged.set(id, { ...part });
  }
  const components = [...merged.values()];
  if (components.length > MAX_COMPONENTS) return { ok: false, error: "Слишком много частей." };
  const total = round4(components.reduce((sum, part) => sum + part.weight, 0));
  // «30*ДЗ + 70*Экз» — те же проценты без знака.
  if (Math.abs(total - 100) < 0.5) {
    for (const part of components) part.weight = round4(part.weight / 100);
  }
  return { ok: true, components, total: Math.abs(total - 100) < 0.5 ? round4(total / 100) : total };
}

export const validScore = (value) =>
  typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 10;

/** Что уже набрано и что возможно. Пустая оценка — «ещё не выставлена», а не ноль. */
export function courseTotals(components) {
  let earned = 0;
  let gradedWeight = 0;
  let totalWeight = 0;
  for (const { weight, score } of components) {
    totalWeight += weight;
    if (!validScore(score)) continue;
    earned += weight * score;
    gradedWeight += weight;
  }
  const remaining = Math.max(0, round4(totalWeight - gradedWeight));
  return {
    earned: round4(earned),
    gradedWeight: round4(gradedWeight),
    totalWeight: round4(totalWeight),
    remaining,
    average: gradedWeight ? round4(earned / gradedWeight) : null,
    worst: round4(earned),
    best: round4(earned + remaining * 10),
  };
}

/**
 * Какой средний балл нужен за всё, что осталось, чтобы итог округлился до target.
 * Округление обычное: 5,5 превращается в 6. Курс может задать своё правило.
 */
export function neededFor(components, target) {
  const { earned, remaining } = courseTotals(components);
  const threshold = target - 0.5;
  // Сравниваем с допуском: 0.1 * 3 в двоичной арифметике чуть больше 0.3.
  if (earned + 1e-9 >= threshold) return { state: "reached", score: 0 };
  if (!remaining) return { state: "impossible", score: null };
  const score = (threshold - earned) / remaining;
  if (score > 10 + 1e-9) return { state: "impossible", score: null };
  return { state: "possible", score: Math.min(10, Math.ceil(score * 10 - 1e-9) / 10) };
}

export function finalGrade(components) {
  const { earned, remaining, totalWeight } = courseTotals(components);
  if (!totalWeight || remaining > 0) return null;
  return Math.floor(earned + 0.5 + 1e-9);
}
