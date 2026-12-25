// API guide: a language switch and copy button for every code sample.
import "./site.js";
import { $, $$, copyText, el, icon } from "./ui.js";

const LANGS = ["curl", "Python", "JavaScript"];
const TOKENS = { // in this order: comments, strings, keywords
  curl: /(^#.*$)|("[^"]*"|'[^']*')|\b(curl|export)\b/gm,
  Python: /(#.*$)|(f?"[^"\n]*")|\b(import|with|open|as|while|for|in|if|else|None|print|zip)\b/gm,
  JavaScript: /(\/\/.*$)|(`[^`]*`|"[^"\n]*")|\b(import|from|const|let|await|new|for|of|while|if|null)\b/gm,
};

function colour(code, lang) {
  const text = code.textContent, parts = [];
  let last = 0;
  for (const m of text.matchAll(TOKENS[lang])) {
    parts.push(text.slice(last, m.index), el(`span.${m[1] ? "t-c" : m[2] ? "t-s" : "t-k"}`, {}, m[0]));
    last = m.index + m[0].length;
  }
  code.replaceChildren(...parts, text.slice(last));
}

const samples = $$(".sample").map((root) => {
  const blocks = $$("pre", root);
  for (const pre of blocks) {
    colour($("code", pre), pre.dataset.lang);
    pre.tabIndex = 0; // long lines scroll sideways
  }
  const tabs = LANGS.map((lang) => el("button", { type: "button", "aria-pressed": "false", onclick: () => choose(lang) }, lang));
  root.prepend(el("div.sample-bar", {}, el("div.segmented", { role: "group", "aria-label": "Language" }, tabs),
    el("button.quiet", { type: "button", onclick: (e) => copyText($("pre:not([hidden])", root).textContent, e.currentTarget) }, icon("copy"), "Copy")));
  return { blocks, tabs };
});

/** All samples switch together, and the choice is remembered. */
function choose(lang) {
  for (const { blocks, tabs } of samples) {
    blocks.forEach((b) => { b.hidden = b.dataset.lang !== lang; });
    tabs.forEach((t) => t.setAttribute("aria-pressed", String(t.textContent === lang)));
  }
  localStorage.setItem("documind-language", lang);
}
const remembered = localStorage.getItem("documind-language");
choose(LANGS.includes(remembered) ? remembered : "curl");
