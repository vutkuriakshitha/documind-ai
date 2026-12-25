// Shows what the document tools produce. Used in the workspace and on shared pages.
import { $, copyText, el, icon, plural, reducedMotion, saveFile } from "./ui.js";

/** A numbered button that opens the source of a statement. */
function cite(n, claim, { onCite, label }) {
  return el("button.cite", { type: "button", data: { n }, "aria-label": label?.(n) || `Source ${n}`, title: label?.(n), onclick: () => onCite?.(n, claim) }, String(n));
}

/** Text with its source on the same line as the last word. */
function cited(item, options) {
  const [, start, last] = item.text.match(/^([^]*?)(\S+)$/) || ["", "", item.text];
  return [start, el("span.keep", {}, last, cite(item.n, item.claim, options))];
}

// ------------------------------------------------------------------ brief
function brief(result, options) {
  const facts = [result.facts.pages && plural(result.facts.pages, "page"), result.facts.tables && plural(result.facts.tables, "table"), result.facts.figures && plural(result.facts.figures, "figure")].filter(Boolean);
  return [
    el("header.result-head", {}, el("h3", {}, result.title), facts.length > 0 && el("p", {}, facts.join(", "))),
    result.numbers.length > 0 && el("ul.key-numbers", {}, result.numbers.map((x, i) => el("li", { style: { "--i": i } }, el("b", {}, x.value), el("p", {}, cited(x, options))))),
    el("ol.points", {}, result.points.map((p, i) => el("li", { style: { "--i": i } }, p.lead && el("b", {}, p.lead), el("p", {}, cited(p, options))))),
    result.dates.length > 0 && el("section", {}, el("h4", {}, "Dates"), el("ul.date-list", {}, result.dates.map((d) => el("li", {}, el("b", {}, d.label), el("span", {}, cited(d, options)))))),
    options.onAsk && result.topics.length > 0 && el("section", {}, el("h4", {}, "Ask more about"), el("div.chips", {}, result.topics.slice(0, 6).map((t) =>
      el("button.chip", { type: "button", onclick: () => options.onAsk(`What does it say about ${/^[A-Z][a-z]/.test(t) && !/ [A-Z]/.test(t) ? t[0].toLowerCase() + t.slice(1) : t}?`) }, t)))),
  ];
}

// ------------------------------------------------------------------ compare and extract
const capital = (text) => text[0].toUpperCase() + text.slice(1);
/** A file name that can break after an underscore, dash or dot. */
const breakable = (name) => name.split(/(?<=[_\-.])/).flatMap((part) => [part, el("wbr")]);

/** A table that fills in while the documents are searched. Returns { node, set(document, field, cell), finish() }. */
export function liveGrid({ fields, documents }, tool, options) {
  const compare = tool === "compare"; // one column per document; extract has one row per document
  const docs = documents.map(breakable), names = fields.map(capital);
  const [columns, rows] = compare ? [docs, names] : [names, docs];
  const cells = rows.map(() => columns.map(() => el("td.pending", {}, el("i"))));
  const node = el("div.table-wrap.grid-result", { tabindex: "0", role: "region", "aria-label": compare ? "Comparison" : "Extracted values" }, el("table", {},
    el("thead", {}, el("tr", {}, el("th", { scope: "col" }, compare ? "" : "Document"), columns.map((c) => el("th", { scope: "col" }, c)))),
    el("tbody", {}, rows.map((r, i) => el("tr", {}, el("th", { scope: "row" }, r), cells[i])))));
  return {
    node,
    set(document, field, cell) {
      const td = compare ? cells[field][document] : cells[document][field];
      td.className = !cell ? "missing" : cell.text.length > 60 ? "long" : "";
      td.replaceChildren(...(cell ? cited(cell, options) : ["Not found"]));
    },
  };
}

function grid(result, options) {
  const live = liveGrid({ fields: result.fields, documents: result.documents }, result.tool, options);
  result.cells.forEach((row, i) => row.forEach((cell, j) => live.set(i, j, cell)));
  return [live.node];
}

function gridCsv(result) {
  const compare = result.tool === "compare", text = (cell) => cell?.text || "";
  const rows = compare
    ? [["", ...result.documents], ...result.fields.map((f, j) => [capital(f), ...result.cells.map((row) => text(row[j]))])]
    : [["Document", ...result.fields.map(capital)], ...result.documents.map((d, i) => [d, ...result.cells[i].map(text)])];
  // A leading apostrophe stops a spreadsheet from running text as a formula.
  const safe = (v) => `"${String(v).replace(/^(?=[=@]|[+-](?![\d.]))/, "'").replaceAll('"', '""')}"`;
  return `\ufeff${rows.map((r) => r.map(safe).join(",")).join("\r\n")}\r\n`;
}

// ------------------------------------------------------------------ timeline
function timeline(result, options) {
  if (!result.events.length) return [el("p", {}, "No dates were found in these documents.")];
  return [el("ol.timeline", {}, result.events.map((e, i) => el("li", { style: { "--i": Math.min(i, 14) } }, el("time", { datetime: e.date }, e.label), el("p", {}, cited(e, options)))))];
}

// ------------------------------------------------------------------ quiz
function quiz(result, options) {
  const { questions } = result, given = [];
  const root = el("div.quiz");
  const show = (at) => {
    const q = questions[at];
    if (!q) return finish();
    const after = el("div.quiz-after", { "aria-live": "polite" });
    const buttons = q.options.map((text, i) => el("button.option", { type: "button", onclick: () => answer(i) }, el("i", { "aria-hidden": "true" }, "ABCD"[i]), el("span", {}, text)));
    const answer = (chosen) => {
      given[at] = chosen;
      buttons.forEach((b, i) => {
        b.disabled = true;
        if (i === q.answer) { b.classList.add("right"); b.append(icon("check")); } else if (i === chosen) { b.classList.add("wrong"); b.append(icon("close")); }
      });
      const next = el("button.btn.btn-sm", { type: "button", onclick: () => show(at + 1) }, at + 1 < questions.length ? "Next question" : "See your score");
      after.append(el("p", {}, el("b", {}, chosen === q.answer ? "Correct. " : "Not quite. "), cited({ ...q, text: q.explanation }, options)), next);
      next.focus({ preventScroll: true });
    };
    root.replaceChildren(
      el("div.quiz-top", {}, el("span", {}, `Question ${at + 1} of ${questions.length}`), el("i.pips", { "aria-hidden": "true" }, questions.map((x, i) => el("i", { class: i === at ? "now" : given[i] === undefined ? "" : given[i] === x.answer ? "right" : "wrong" })))),
      el("p.quiz-question", {}, q.question.split("_____").flatMap((part, i) => (i ? [el("span.gap", { "aria-label": "blank" }), part] : [part]))),
      el("div.options", {}, buttons), after);
  };
  const finish = () => {
    const right = questions.filter((q, i) => given[i] === q.answer).length;
    root.replaceChildren(el("div.quiz-end", {}, el("b", {}, `${right} of ${questions.length}`),
      el("p", {}, right === questions.length ? "Every answer was right." : "Go over the ones you missed, then try again."),
      el("div.chips", {}, el("button.chip", { type: "button", onclick: () => { given.length = 0; show(0); } }, "Start over"),
        options.onAgain && el("button.chip", { type: "button", onclick: options.onAgain }, "New questions"))));
  };
  show(0);
  return [root];
}

// ------------------------------------------------------------------ flashcards
function flashcards(result, options) {
  let order = result.cards.map((_, i) => i), at = 0, flipped = false;
  const front = el("div.face.front"), back = el("div.face.back"), count = el("span"), source = el("span.card-source");
  const card = el("button.flip", { type: "button", onclick: () => turn(!flipped) }, el("span.flip-in", {}, front, back));
  const turn = (to) => {
    flipped = to;
    card.classList.toggle("flipped", to);
    front.setAttribute("aria-hidden", String(to));
    back.setAttribute("aria-hidden", String(!to));
  };
  const show = (to, step = 0) => {
    at = (to + order.length) % order.length;
    const c = result.cards[order[at]];
    card.classList.add("still"); // the next card starts face up, without turning
    turn(false);
    front.replaceChildren(el("span", {}, c.front.replaceAll("_____", "……")), el("small", {}, "Press to turn over"));
    back.replaceChildren(el("span", {}, c.back));
    count.textContent = `${at + 1} of ${order.length}`;
    source.replaceChildren("Source ", cite(c.n, c.claim, options));
    if (step && !reducedMotion()) card.animate([{ transform: `translateX(${step * 34}px)`, opacity: 0 }, { transform: "none", opacity: 1 }], { duration: 380, easing: "cubic-bezier(0.22, 1, 0.36, 1)" });
    requestAnimationFrame(() => card.classList.remove("still"));
  };
  const root = el("div.flashcards", { onkeydown: (e) => {
    if (e.key === "ArrowRight") show(at + 1, 1);
    else if (e.key === "ArrowLeft") show(at - 1, -1);
  } }, card, el("div.card-nav", {},
    el("button.icon-btn", { type: "button", "aria-label": "Previous card", onclick: () => show(at - 1, -1) }, icon("left")), count,
    el("button.icon-btn", { type: "button", "aria-label": "Next card", onclick: () => show(at + 1, 1) }, icon("right")), source,
    el("button.quiet", { type: "button", onclick: () => { order = order.map((v) => [Math.random(), v]).sort((a, b) => a[0] - b[0]).map((p) => p[1]); show(0, 1); } }, icon("retry"), "Shuffle")));
  show(0);
  return [root];
}

// ------------------------------------------------------------------ privacy check
function privacy(result, options) {
  const kinds = Map.groupBy ? Map.groupBy(result.found, (f) => f.kind) : result.found.reduce((m, f) => m.set(f.kind, [...(m.get(f.kind) || []), f]), new Map());
  const caveat = el("p.note", {}, "This looks for common formats such as emails, phone, card, bank and ID numbers. Names and addresses aren't covered, so read a document yourself before you share it.");
  if (!result.found.length) return [el("div.all-clear", {}, icon("shield"), el("p", {}, el("b", {}, "No personal details found. "), `${plural(result.passages, "passage")} checked.`)), caveat];
  return [el("p", {}, el("b", {}, `${plural(result.found.length, "personal detail")} found. `), "They are partly hidden here. Press a number to see one in the document."),
    el("dl.found", {}, [...kinds].map(([kind, items]) => el("div", {}, el("dt", {}, kind, el("span", {}, String(items.length))), items.map((f) => el("dd", {}, el("code", {}, f.value), cite(f.n, f.claim, options)))))), caveat];
}

const RENDER = { brief, compare: grid, extract: grid, timeline, quiz, flashcards, privacy };

/** options: onCite(n, claim), label(n), onAsk(question), onAgain() */
export function renderResult(root, result, options) {
  root.className = `result result-${result.tool}`;
  root.replaceChildren(...RENDER[result.tool](result, options).filter(Boolean));
  if (["compare", "extract"].includes(result.tool)) {
    root.append(el("div.chips", {}, el("button.chip.chip-tool", { type: "button", onclick: () => saveFile(`${result.tool}.csv`, gridCsv(result), "text/csv") }, icon("download"), "Download CSV"),
      el("button.chip.chip-tool", { type: "button", onclick: (e) => copyText($("table", root).innerText, e.currentTarget) }, icon("copy"), "Copy table")));
  }
}
