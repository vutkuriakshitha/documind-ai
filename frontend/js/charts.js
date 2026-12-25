// Turns a table in an answer into a bar chart, and back.
import { $, $$, el, icon } from "./ui.js";

const numberIn = (text) => {
  const m = text.replace(/\u2212/g, "-").match(/-?\d+(?:,\d{3})*(?:\.\d+)?/);
  return m ? Number(m[0].replaceAll(",", "")) : null;
};
/** What is left without the digits, so that dollars are never drawn next to percentages. */
const unitOf = (text) => text.replace(/[\d.,\s\u2212+-]/g, "");

function numericColumns(table) {
  const head = $$("thead th", table).map((c) => c.textContent.trim());
  const rows = $$("tbody tr", table).map((r) => [...r.children].map((c) => c.textContent.trim()));
  const columns = head.map((name, i) => ({ name, i })).slice(1).filter(({ i }) =>
    rows.length >= 2 && rows.every((r) => r[i] && numberIn(r[i]) !== null && r[i].length < 18) && new Set(rows.map((r) => unitOf(r[i]))).size === 1);
  return { rows, columns };
}

function bars(rows, column) {
  const values = rows.map((r) => numberIn(r[column.i]));
  const low = Math.min(0, ...values), high = Math.max(0, ...values), span = high - low || 1;
  return el("div.bars", { role: "img", "aria-label": `${column.name}: ${rows.map((r) => `${r[0]} ${r[column.i]}`).join(", ")}` }, rows.map((r, k) => {
    const v = values[k], from = (Math.min(v, 0) - low) / span, size = Math.abs(v) / span;
    return el("div.bar-row", { title: `${r[0]}: ${r[column.i]}` }, el("span.bar-label", {}, r[0]),
      el("span.bar-track", {}, el(`i${v < 0 ? ".below" : ""}`, { style: { left: `${from * 100}%`, width: `${Math.max(size * 100, 0.6)}%`, "--i": k } })), el("span.bar-value", {}, r[column.i]));
  }));
}

/** Adds "View as chart" under every table in `root` that has a column of comparable numbers. */
export function addChartToggles(root) {
  for (const wrap of $$(".table-wrap", root)) {
    const { rows, columns } = numericColumns($("table", wrap));
    if (!columns.length || rows.length > 24) continue;
    let chart = null;
    const draw = (column) => {
      const next = el("figure.chart-view", {},
        el("figcaption", {}, columns.length > 1 ? el("div.chart-columns", { role: "group", "aria-label": "Column to show" }, columns.map((c) =>
          el("button", { type: "button", "aria-pressed": String(c === column), onclick: () => draw(c) }, c.name))) : column.name), bars(rows, column));
      (chart || wrap).replaceWith(next);
      chart = next;
    };
    const toggle = el("button.quiet.chart-toggle", { type: "button", onclick: () => {
      if (chart) { chart.replaceWith(wrap); chart = null; } else draw(columns[0]);
      toggle.replaceChildren(icon(chart ? "table" : "chart"), chart ? "View as table" : "View as chart");
    } }, icon("chart"), "View as chart");
    wrap.after(toggle);
  }
}
