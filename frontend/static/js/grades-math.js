// Расчёт оценок без обращения к странице и серверу: проверяется в tests/test_grades.py.
// Формула разбирается как сумма «вес × часть». Всё, что так не записать (условия, пределы
// ниже 10, произведение двух оценок), не угадываем, а возвращаем понятную ошибку.

const MAX_COMPONENTS = 20;
const MAX_LENGTH = 2000;
const TIMES = "*·×∙⋅•";
const ROUND = /^(округление|округлению|округл|окр|round\d*|ceil|floor)$/iu;
const MIN = /^(min|мин)$/iu;
const CONDITION = /^(max|макс|if|если|при|median)$/iu;
const EXTRA = /^доп(?:\.|\s|$|олнит)|^extra/iu;
const COMMENT = /\((?:no rounding|without rounding|без округления)[^)]*\)/giu;

const key = (name) => name.toLowerCase().replace(/[\s_.'’<>-]+/g, "").replace(/ё/g, "е")
  // Латинские O, C, K… в русских формулах неотличимы от кириллицы.
  .replace(/[aceopxkmhtb]/g, (char) => "асеорхкмнтв"["aceopxkmhtb".indexOf(char)]);
const round4 = (value) => Math.round(value * 10000) / 10000;

class FormulaError extends Error {}

function tokenize(text) {
  const tokens = [];
  let rest = text.replace(COMMENT, " ").replace(/[–—−]/g, "-").replace(/[<>]/g, "")
    .replace(/[{[]/g, "(").replace(/[}\]]/g, ")");
  while (rest) {
    let match = rest.match(/^\s+/);
    if (match) { rest = rest.slice(match[0].length); continue; }
    match = rest.match(/^(\d+(?:[.,]\d+)?)\s*(%?)/);
    if (match) {
      tokens.push({ type: "number", value: Number(match[1].replace(",", ".")) / (match[2] ? 100 : 1) });
      rest = rest.slice(match[0].length);
      continue;
    }
    // Название: буквы, цифры, «ДЗ1-5», «к/р», «Interim 2'», «вес 1 полугодия».
    match = rest.match(/^[\p{L}_](?:[\p{L}\d_'’"«».№:]|[-/](?=[\p{L}\d])|\s+(?=[\p{L}\d]))*/u);
    if (match) {
      tokens.push({ type: "name", value: match[0].replace(/\s+/g, " ").replace(/[\s.:]+$/, "") });
      rest = rest.slice(match[0].length);
      continue;
    }
    const char = rest[0];
    if (TIMES.includes(char)) tokens.push({ type: "*" });
    else if ("+-/(),;".includes(char)) tokens.push({ type: char === ";" ? "," : char });
    else throw new FormulaError("В формуле есть непонятный знак «" + char + "». Добавь части вручную.");
    rest = rest.slice(1);
  }
  return tokens;
}

// Линейное выражение: число плюс веса частей.
const constant = (value) => ({ constant: value, parts: new Map() });
const isConstant = (value) => value.parts.size === 0;

function scale(value, factor) {
  return {
    constant: value.constant * factor,
    parts: new Map([...value.parts].map(([id, part]) => [id, { ...part, weight: part.weight * factor }])),
  };
}

function add(left, right) {
  const parts = new Map(left.parts);
  for (const [id, part] of right.parts) {
    const same = parts.get(id);
    parts.set(id, same ? { ...same, weight: same.weight + part.weight } : part);
  }
  return { constant: left.constant + right.constant, parts };
}

function multiply(left, right) {
  if (isConstant(left)) return scale(right, left.constant);
  if (isConstant(right)) return scale(left, right.constant);
  throw new FormulaError("В формуле перемножаются оценки. Добавь части вручную.");
}

function parseExpression(tokens) {
  let position = 0;
  const peek = (offset = 0) => tokens[position + offset]?.type;

  function args() {
    position += 1;
    const values = [sum()];
    while (peek() === ",") { position += 1; values.push(sum()); }
    // Последняя скобка на странице иногда потеряна.
    if (peek() === ")") position += 1;
    else if (position < tokens.length) throw new FormulaError("Не сходятся скобки в формуле.");
    return values;
  }

  function call(name) {
    if (CONDITION.test(name)) {
      throw new FormulaError("В формуле есть условие. Добавь части вручную.");
    }
    if (ROUND.test(name)) return args()[0];
    if (MIN.test(name)) {
      const values = args();
      const limits = values.filter(isConstant);
      const rest = values.filter((value) => !isConstant(value));
      // Предел 10 — это сама шкала. Предел ниже меняет расчёт, его не угадываем.
      if (rest.length === 1 && limits.every((value) => value.constant >= 10)) return rest[0];
      throw new FormulaError("В формуле есть предел ниже 10. Добавь части вручную.");
    }
    return null;
  }

  function factor() {
    const token = tokens[position];
    if (!token) throw new FormulaError("Формула обрывается. Проверь её на странице курса.");
    if (token.type === "number") { position += 1; return constant(token.value); }
    if (token.type === "(") {
      const values = args();
      if (values.length > 1) throw new FormulaError("Лишняя запятая в формуле.");
      return values[0];
    }
    if (token.type !== "name") throw new FormulaError("Не получилось разобрать формулу. Добавь части вручную.");
    position += 1;
    let name = token.value;
    if (peek() === "(") {
      // «Накопленная оценка равна округлению(…)»: функция — последнее слово.
      const value = call(name.split(" ").at(-1));
      if (value) return value;
      // «О(КОН)» — оценка за КОН, «Hackathon (Exam)» — одно название.
      if (peek(1) === "name" && peek(2) === ")") {
        const inner = tokens[position + 1].value;
        name = /^[оo]$/iu.test(name) ? inner : name + " (" + inner + ")";
        position += 3;
      }
    }
    return { constant: 0, parts: new Map([[key(name), { name, weight: 1 }]]) };
  }

  function product() {
    let value = factor();
    for (;;) {
      const next = peek();
      if (next === "*") { position += 1; value = multiply(value, factor()); }
      else if (next === "/") {
        position += 1;
        const divisor = factor();
        if (!isConstant(divisor) || !divisor.constant) {
          throw new FormulaError("В формуле есть деление на оценку. Добавь части вручную.");
        }
        value = scale(value, 1 / divisor.constant);
      } else if (next === "name" || next === "(" || (next === "number" && !isConstant(value))) {
        value = multiply(value, factor());
      } else return value;
    }
  }

  function sum() {
    let value = product();
    while (peek() === "+" || peek() === "-") {
      const sign = peek() === "+" ? 1 : -1;
      position += 1;
      value = add(value, scale(product(), sign));
    }
    return value;
  }

  const value = sum();
  // После формулы бывает пояснение через запятую или лишняя скобка.
  if (position < tokens.length && peek() !== "," && peek() !== ")") {
    throw new FormulaError("Не получилось разобрать формулу. Добавь части вручную.");
  }
  return value;
}

// Что бывает после «О»: «Одз», «Оэкз». Обычные слова — «Опросы», «Отчёт», «Онлайн» — не трогаем.
const GRADE_PART = /^(?:\p{L}{1,3}$|дз|кр|ср|экз|кол|сем|лаб|нак|ауд|акт|тест|контр|проект|раб|итог|эсс|бон|квиз|сам|зач|доп|дом|инд|ref|exam|test|quiz|hw|lab|mid|sem|proj)/iu;

/** «Одз, Окр, Оэкз» → «дз, кр, экз»: буква О значит «оценка» и только мешает читать. */
function readableNames(parts) {
  const stripped = parts.map((part) => part.name.replace(/^[OОoо]_/u, "").trim());
  const prefixed = parts.length > 2 && parts.every((part) => /^[OО]_?\p{L}/u.test(part.name));
  return parts.map((part, index) => {
    let name = stripped[index];
    const rest = part.name.replace(/^[OО]_?/u, "");
    const word = /^[OО]\p{Ll}/u.test(part.name);
    if (word ? GRADE_PART.test(rest) : prefixed) name = rest;
    name = name.replace(/_/g, " ").trim() || part.name;
    return { ...part, name: name[0].toUpperCase() + name.slice(1) };
  });
}

function parseEquation(line) {
  const pieces = line.split("=").map((part) => part.trim()).filter(Boolean);
  if (!pieces.length || line.length > MAX_LENGTH) return null;
  const left = line.includes("=") && pieces.length > 1 ? pieces[0] : "";
  // «И = Round(0,3*ЭК + 0,7*Н) = Round(…)»: в последней записи всё уже раскрыто.
  const value = parseExpression(tokenize(pieces.at(-1)));
  const parts = [...value.parts.values()];
  if (parts.length < 2 || Math.abs(value.constant) > 1e-9) {
    throw new FormulaError("В строке нет частей с весами. Пример: 0,3*ДЗ + 0,3*КР + 0,4*Экзамен.");
  }
  if (parts.some((part) => part.weight <= 0)) {
    throw new FormulaError("В формуле есть вычитание. Добавь части вручную.");
  }
  return { left: left.replace(/^.*:\s*/u, "").trim(), line, parts };
}

const FINAL = /итог|final|total|result|результ|курс|формула оценки|^[оof]$/iu;
const INTERIM = /накоп|пром|interim|модул|часть|полугод|^[нc]$/iu;

function finish(equation, known) {
  const expand = (parts, factor, seen) => parts.flatMap((part) => {
    const id = key(part.name);
    const inner = seen.has(id) || seen.size > 4 ? null : known.get(id);
    return inner ? expand(inner.parts, factor * part.weight, new Set([...seen, id]))
      : [{ name: part.name, weight: factor * part.weight }];
  });
  const merged = new Map();
  for (const part of expand(equation.parts, 1, new Set([key(equation.left)]))) {
    const same = merged.get(key(part.name));
    if (same) same.weight += part.weight;
    else merged.set(key(part.name), { ...part });
  }
  let components = [...merged.values()];
  if (components.length > MAX_COMPONENTS) return { ok: false, error: "Слишком много частей." };
  const sum = components.reduce((total, part) => total + part.weight, 0);
  // «30*ДЗ + 70*Экз» — те же проценты без знака.
  const divisor = Math.abs(sum - 100) < 0.5 ? 100 : 1;
  components = components.map((part) => ({ name: part.name, weight: round4(part.weight / divisor) }));
  // Бонус прибавляется сверху: без него остальные части уже дают 100%.
  let required = components.reduce((all, part) => all + part.weight, 0);
  for (const looksLikeBonus of [
    (part) => part.weight === 1,
    (part) => /бонус|bonus/iu.test(part.name),
    (part) => EXTRA.test(part.name),
  ]) {
    for (const part of components) {
      if (part.bonus || !looksLikeBonus(part) || required - part.weight < 0.999) continue;
      part.bonus = true;
      required -= part.weight;
    }
  }
  components = readableNames(components);
  const total = round4(components.filter((part) => !part.bonus).reduce((all, part) => all + part.weight, 0));
  return { ok: true, name: equation.left, components, total };
}

/** Все варианты расчёта из строк курса; первым идёт самый похожий на итоговую оценку. */
export function parseVariants(lines) {
  const equations = [];
  let error = null;
  for (const line of lines) {
    try {
      const equation = parseEquation(line);
      if (equation) equations.push(equation);
    } catch (problem) {
      if (!(problem instanceof FormulaError)) throw problem;
      error ||= problem.message;
    }
  }
  const known = new Map();
  for (const item of equations) {
    const id = key(item.left);
    // Две разные формулы с одним именем: подставлять нельзя, неизвестно какую.
    if (id) known.set(id, known.has(id) ? null : item);
  }
  const used = new Set(equations.flatMap((item) => item.parts.map((part) => key(part.name))));
  const rated = equations.map((equation, index) => {
    const result = finish(equation, known);
    const rating = (FINAL.test(equation.left) ? 4 : 0) - (INTERIM.test(equation.left) ? 3 : 0)
      + (equation.left && used.has(key(equation.left)) ? -2 : 0)
      + (result.ok && Math.abs(result.total - 1) < 0.01 ? 1 : 0);
    return { result: { ...result, line: equation.line }, rating, index };
  }).filter((item) => item.result.ok);
  rated.sort((a, b) => b.rating - a.rating || a.index - b.index);
  return { variants: rated.map((item) => item.result), error };
}

/** Одна формула, при желании с расшифровкой: «Накоп = …» отдельной строкой. */
export function parseFormula(text) {
  const lines = String(text ?? "").split(/\n/).map((line) => line.trim()).filter(Boolean);
  if (!lines.length) return { ok: false, error: "Вставь формулу из программы курса." };
  const { variants, error } = parseVariants(lines);
  const best = variants.find((item) => item.components.length > 1) || null;
  if (!best || (error && lines.length === 1)) {
    return { ok: false, error: error || "Не получилось разобрать. Пример: 0,3*ДЗ + 0,3*КР + 0,4*Экзамен." };
  }
  return { ok: true, components: best.components, total: best.total };
}

export const validScore = (value) =>
  typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 10;

/** «8», «8,5», «17/20» → оценка по десятибалльной шкале; непонятное — null. */
export function parseScore(text) {
  const value = String(text ?? "").trim().replace(/,/g, ".");
  if (!value) return null;
  const share = value.match(/^(\d+(?:\.\d+)?)\s*\/\s*(\d+(?:\.\d+)?)$/);
  if (share) {
    const score = Number(share[2]) ? round4((Number(share[1]) / Number(share[2])) * 10) : NaN;
    return validScore(score) ? score : null;
  }
  return /^\d+(\.\d+)?$/.test(value) && validScore(Number(value)) ? Number(value) : null;
}

/** Что уже набрано и что возможно. Пустая оценка — «ещё не выставлена», а не ноль. */
export function courseTotals(components) {
  let earned = 0;
  let extra = 0;
  let gradedWeight = 0;
  let totalWeight = 0;
  for (const { weight, score, bonus } of components) {
    if (bonus) {
      if (validScore(score)) extra += weight * score;
      continue;
    }
    totalWeight += weight;
    if (!validScore(score)) continue;
    earned += weight * score;
    gradedWeight += weight;
  }
  const remaining = Math.max(0, round4(totalWeight - gradedWeight));
  const capped = (value) => Math.min(10, round4(value));
  return {
    earned: capped(earned + extra),
    gradedWeight: round4(gradedWeight),
    totalWeight: round4(totalWeight),
    remaining,
    average: gradedWeight ? round4(earned / gradedWeight) : null,
    worst: capped(earned + extra),
    best: capped(earned + extra + remaining * 10),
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
  return Math.min(10, Math.floor(earned + 0.5 + 1e-9));
}
