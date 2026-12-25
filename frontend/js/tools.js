// The document tools: choosing one, its options, and running it.
import { api } from "./api.js";
import { begin, finishExchange, showResult, showProblem } from "./chat.js";
import { documentPicker, scopeLabel } from "./library.js";
import { liveGrid } from "./results.js";
import { viewer } from "./source.js";
import { isReady, state } from "./state.js";
import { $, el, icon, openDialog, openPanel, plural } from "./ui.js";

const TOOLS = [
  { id: "brief", name: "Brief", icon: "brief", text: "Key points, numbers and dates", action: "Make a brief", max: 8 },
  { id: "compare", name: "Compare", icon: "compare", text: "Two to four documents side by side", action: "Compare", min: 2, max: 4, fields: "What to compare", hint: "Leave empty to compare what they have in common", placeholder: "cost, duration, main finding" },
  { id: "extract", name: "Extract to table", icon: "table", text: "The same details from every file", action: "Extract", max: 12, fields: "What to look for", required: true, placeholder: "total amount, due date",
    presets: { Invoices: "vendor, invoice number, total amount, due date", Contracts: "parties, effective date, end date, penalty", Studies: "sample size, duration, main finding, limitations", Courses: "instructor, duration, final exam weight, late penalty" } },
  { id: "timeline", name: "Timeline", icon: "timeline", text: "Every date, in order", action: "Build the timeline", max: 12 },
  { id: "quiz", name: "Quiz", icon: "quiz", text: "Test yourself on the facts", action: "Make a quiz", max: 6, count: [5, 8, 10] },
  { id: "flashcards", name: "Flashcards", icon: "cards", text: "Cards to learn from", action: "Make flashcards", max: 6 },
  { id: "privacy", name: "Privacy check", icon: "shield", text: "Find personal details before sharing", action: "Check", max: 12 },
];

$("#tools").addEventListener("click", () => {
  const list = openPanel($("#tools"), [el("p.panel-title", {}, "Tools"), el("div.tool-list", {}, TOOLS.map((tool) =>
    el("button.tool", { type: "button", onclick: () => { list.close(); setUp(tool); } }, el("i.tool-icon", {}, icon(tool.icon)), el("span", {}, el("b", {}, tool.name), el("small", {}, tool.text)))))], { label: "Tools" });
});

/** Open one tool, or the list of tools, for some documents. */
export function openTools(id, docIds) {
  if (id) return setUp(TOOLS.find((t) => t.id === id), docIds);
  const dialog = openDialog({ title: "Tools", note: scopeLabel(docIds), body: el("div.tool-list", {}, TOOLS.map((tool) =>
    el("button.tool", { type: "button", onclick: () => { dialog.close(); setUp(tool, docIds); } }, el("i.tool-icon", {}, icon(tool.icon)), el("span", {}, el("b", {}, tool.name), el("small", {}, tool.text))))) });
}

function setUp(tool, docIds) {
  const min = tool.min || 1;
  const usual = state.scope.length ? state.scope : viewer.doc ? [viewer.doc.id] : [];
  const chosen = new Set((docIds || usual).filter((id) => state.docs.some((d) => d.id === id && isReady(d))).slice(0, tool.max));
  const count = el("span.picked");
  const run = el("button.btn", { type: "submit" }, tool.action);
  const fields = tool.fields && el("input", { type: "text", maxlength: "400", placeholder: tool.placeholder, autocomplete: "off", oninput: () => check() });
  const howMany = tool.count && el("select", {}, tool.count.map((n) => el("option", { value: String(n) }, `${n} questions`)));
  const check = () => {
    run.disabled = chosen.size < min || (tool.required && !fields.value.trim());
    count.textContent = chosen.size < min ? (min > 1 ? "Choose at least two" : "Choose a document") : `${plural(chosen.size, "document")} chosen`;
  };
  const form = el("form.field-form", { onsubmit: (e) => {
    e.preventDefault();
    dialog.close();
    const options = {};
    if (fields?.value.trim()) options.fields = fields.value.split(/[,;\n]/).map((f) => f.trim()).filter(Boolean);
    if (howMany) options.count = Number(howMany.value);
    runTool(tool.id, [...chosen], options);
  } },
    fields && el("label.field", {}, el("span", {}, tool.fields), fields, tool.hint && el("small", {}, tool.hint)),
    tool.presets && el("div.chips", {}, Object.entries(tool.presets).map(([name, value]) => el("button.chip", { type: "button", onclick: () => { fields.value = value; check(); } }, name))),
    howMany && el("label.field", {}, el("span", {}, "Length"), howMany),
    el("div.field", {}, el("span", {}, tool.max > 1 ? `Documents, up to ${tool.max}` : "Document"), documentPicker(chosen, { max: tool.max, onChange: check })),
    el("div.modal-actions", {}, count, run));
  const dialog = openDialog({ title: tool.name, note: tool.text, body: form });
  check();
  if (fields && matchMedia("(hover: hover)").matches) fields.focus();
}

export async function runTool(id, docIds, options = {}) {
  if (state.busy || !docIds.length) return;
  const tool = TOOLS.find((t) => t.id === id);
  const names = docIds.map((d) => state.docs.find((x) => x.id === d)?.filename).filter(Boolean);
  const exchange = begin(`${tool.name}: ${names.slice(0, 3).join(", ")}${names.length > 3 ? ` and ${names.length - 3} more` : ""}`, "Reading the passages");
  const { node, reply, thinking, status, controller } = exchange;
  let grid = null, result = null, failed = null;
  try {
    await api.tool({ tool: id, docIds, options, chatId: state.chat?.id }, (event) => {
      if (event.type === "status") status.textContent = event.text;
      else if (event.type === "grid") {
        grid = liveGrid(event, id, {});
        thinking.replaceWith(el("div.result", {}, grid.node));
      } else if (event.type === "cell") grid.set(event.document, event.field, event.cell);
      else if (event.type === "result") result = event;
      else if (event.type === "error") failed = event.message;
    }, controller.signal);
  } catch (error) {
    if (error.name !== "AbortError") failed = error.message;
  }
  finishExchange(exchange);
  if (!result) return showProblem(exchange, failed || "Stopped.", () => runTool(id, docIds, options));
  node.replaceChildren();
  showResult(reply, result.result, { chatId: result.chat_id, messageId: result.message_id, title: result.question,
    onAgain: () => runTool(id, docIds, { ...options, round: (options.round || 0) + 1 }) });
}
