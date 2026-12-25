// A chat that its owner made public. Everything on this page comes with the chat; no document is opened.
import { api } from "./api.js";
import { addChartToggles } from "./charts.js";
import { renderMarkdown } from "./markdown.js";
import { renderResult } from "./results.js";
import { $, el, placeOf } from "./ui.js";

const root = $("#messages");
const chat = await api.shared(location.pathname.split("/").pop()).catch(() => null);
if (!chat) root.append(el("p", {}, "This chat couldn't be loaded. Check your connection and reload the page."));
else show();

function show() {
  $("#shared-meta").textContent = `Shared on ${new Date(chat.shared_at * 1000).toLocaleDateString([], { day: "numeric", month: "long", year: "numeric" })}`;
  for (const { question, reply } of chat.messages) {
    const sources = new Map((reply.sources || []).map((s) => [s.n, s]));
    const node = el("article.reply", { "aria-label": "Answer" }), quotes = el("div.quotes");
    const label = (n) => { const s = sources.get(n); return s ? `Source ${n}: ${s.filename}${s.page ? `, ${placeOf(s)}` : ""}` : `Source ${n}`; };
    /** The passage opens under the answer, and closes when its number is pressed again. */
    const onCite = (n) => {
      const s = sources.get(n), open = quotes.dataset.n === String(n);
      quotes.dataset.n = open ? "" : n;
      for (const c of node.querySelectorAll(".cite")) c.classList.toggle("on", !open && c.dataset.n === String(n));
      quotes.replaceChildren(...(open || !s ? [] : [el("figure.quote", {}, el("blockquote", {}, s.text), el("figcaption", {}, `${s.filename}${s.page ? `, ${placeOf(s)}` : ""}${s.section ? `, ${s.section}` : ""}`))]));
      quotes.firstChild?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    };
    if (reply.tool) {
      const result = el("div");
      node.append(result);
      renderResult(result, reply, { label, onCite });
    } else {
      const answer = el("div.answer");
      node.append(answer);
      renderMarkdown(answer, reply.answer, { label, onCite });
      addChartToggles(answer);
      node.append(el("div.sources", {}, [...sources.values()].map((s) => el("button.src", { type: "button", onclick: () => onCite(s.n) }, el("span.n", {}, String(s.n)), el("span.name", {}, s.filename), s.page && el("span.where", {}, placeOf(s))))));
    }
    node.append(quotes);
    root.append(el("div.you", {}, question), node);
  }
}
