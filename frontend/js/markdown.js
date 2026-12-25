// Renders the small Markdown subset that answers use, with [n] citations as buttons.
// Everything is built as DOM nodes, so document text can never inject markup.
import { el } from "./ui.js";

const TOKEN = /(\*\*.+?\*\*|`[^`]+`|\[\d+(?:\s*[,;]\s*\d+)*\])/g;

function parseBlocks(text) {
  const blocks = [];
  const lines = text.split("\n");
  let paragraph = [];
  const flush = () => {
    if (paragraph.length) blocks.push({ type: "p", text: paragraph.join("\n") });
    paragraph = [];
  };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (/^\s*\|/.test(line)) {
      const rows = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(lines[i++]);
      i--;
      flush();
      const cells = rows.map((r) => r.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map((c) => c.trim().replaceAll("\\|", "|")));
      // While an answer is streaming, a table is held back until its header is complete.
      if (rows.length >= 2 && cells[1].every((c) => /^:?-+:?$/.test(c))) blocks.push({ type: "table", head: cells[0], rows: cells.slice(2) });
      continue;
    }
    const heading = line.match(/^#{1,4}\s+(.*)/);
    const bullet = line.match(/^\s*(?:[-*•]|\d+[.)])\s+(.*)/);
    if (heading) {
      flush();
      blocks.push({ type: "h", text: heading[1] });
    } else if (bullet) {
      flush();
      const last = blocks.at(-1);
      if (last?.type === "ul") last.items.push(bullet[1]);
      else blocks.push({ type: "ul", items: [bullet[1]] });
    } else if (!line.trim()) flush();
    else paragraph.push(line);
  }
  flush();
  return blocks;
}

/** Put a citation on the same line as the word before it, so that it never starts a line alone. */
function tie(nodes, button) {
  const last = nodes.at(-1);
  if (last?.classList?.contains("keep")) return last.append(button);
  const kept = [];
  if (last?.nodeType === Node.TEXT_NODE && last.data.trim()) {
    const [, before, word] = last.data.match(/^([^]*?)(\S+\s*)$/);
    last.data = before;
    kept.push(word);
  } else if (last) {
    if (last.nodeType === Node.TEXT_NODE) kept.push(nodes.pop());
    const word = nodes.at(-1);
    if (word?.textContent && word.textContent.length < 24) kept.unshift(nodes.pop());
  }
  nodes.push(el("span.keep", {}, ...kept, button));
}

/**
 * Render `text` into `root`.
 * onCite(n, claim) runs when a citation is pressed; claim is the text the citation supports.
 * wrapWord(node, index), if given, receives every word so that it can be animated in.
 */
export function renderMarkdown(root, text, { onCite, wrapWord, label } = {}) {
  let index = 0;
  const words = (value) => {
    if (!wrapWord) return [document.createTextNode(value)];
    return value.split(/(\s+)/).filter(Boolean).map((part) => {
      if (/^\s+$/.test(part)) return document.createTextNode(part);
      const span = el("span", {}, part);
      wrapWord(span, index++);
      return span;
    });
  };
  const inline = (value) => {
    const out = [];
    let claim = "";
    for (const part of value.split(TOKEN)) {
      if (!part) continue;
      if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
        claim += part.slice(2, -2);
        out.push(el("strong", {}, words(part.slice(2, -2))));
      } else if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
        claim += part.slice(1, -1);
        out.push(el("code", {}, part.slice(1, -1)));
      } else if (/^\[\d/.test(part)) {
        for (const n of part.match(/\d+/g).map(Number)) {
          const supported = claim.trim();
          const button = el("button.cite", { type: "button", data: { n }, "aria-label": label ? label(n) : `Source ${n}`, title: label ? label(n) : null }, String(n));
          if (onCite) button.addEventListener("click", () => onCite(n, supported, button));
          if (wrapWord) wrapWord(button, index++, true);
          tie(out, button);
        }
      } else {
        // A new sentence starts a new claim, unless a citation follows straight after it.
        if (/^\s*\S/.test(part) && out.at(-1)?.classList?.contains("keep")) claim = "";
        claim += part;
        part.split(/\s{2,}\n|\n(?=\S)/).forEach((piece, i) => {
          if (i) out.push(el("br"));
          out.push(...words(piece));
        });
      }
    }
    return out;
  };
  const nodes = parseBlocks(text).map((block) => {
    if (block.type === "ul") return el("ul", {}, block.items.map((item) => el("li", {}, inline(item))));
    if (block.type === "h") return el("h4", {}, inline(block.text));
    if (block.type === "table") {
      return el("div.table-wrap", { tabindex: "0", role: "region", "aria-label": "Table" }, el("table", {},
        el("thead", {}, el("tr", {}, block.head.map((c) => el("th", { scope: "col" }, inline(c))))),
        el("tbody", {}, block.rows.map((r) => el("tr", {}, r.map((c) => el("td", {}, inline(c))))))));
    }
    return el("p", {}, inline(block.text));
  });
  root.replaceChildren(...nodes);
  return index;
}

/** Reveals an answer word by word as it arrives, and keeps up when text arrives in bursts. */
export class AnswerStream {
  constructor(root, options = {}) {
    this.root = root;
    this.options = options;
    this.text = "";
    this.shown = 0;
    this.born = [];
    this.finished = false;
    this.done = new Promise((resolve) => (this.resolve = resolve));
  }

  push(text) {
    this.text += text;
    this.start();
  }

  reset() {
    this.text = "";
    this.shown = 0;
    this.born = [];
  }

  end() {
    this.finished = true;
    this.start();
    return this.done;
  }

  /** Show everything at once, for example when the reader stops the animation. */
  finish() {
    cancelAnimationFrame(this.frame);
    this.frame = null;
    renderMarkdown(this.root, this.text, this.options);
    this.resolve();
  }

  start() {
    if (this.frame) return;
    if (this.options.instant) {
      renderMarkdown(this.root, this.text, this.options);
      if (this.finished) this.resolve();
      return;
    }
    let last = performance.now();
    let credit = 1;
    const tick = (now) => {
      const parts = this.text.match(/\S+\s*/g) || [];
      const behind = parts.length - this.shown;
      const perSecond = Math.min(95, 26 + behind * 0.75);
      credit += ((now - last) / 1000) * perSecond;
      last = now;
      const add = Math.min(behind, Math.floor(credit));
      if (add > 0) {
        credit -= add;
        this.shown += add;
        this.draw(parts.slice(0, this.shown).join(""), now);
      } else if (behind === 0) credit = Math.min(credit, 1);
      if (this.finished && this.shown >= parts.length) {
        this.frame = null;
        setTimeout(() => this.finish(), 450);
        return;
      }
      this.frame = requestAnimationFrame(tick);
    };
    this.frame = requestAnimationFrame(tick);
  }

  draw(text, now) {
    renderMarkdown(this.root, text, {
      ...this.options,
      wrapWord: (node, i, isCite) => {
        const born = (this.born[i] ??= now);
        const age = now - born;
        if (age > 420) return;
        node.classList.add("w");
        node.style.animationDelay = `${-age}ms`;
        if (isCite) node.style.display = "inline-grid";
      },
    });
    this.options.onDraw?.();
  }
}
