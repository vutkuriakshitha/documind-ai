// Source viewer: shows a document and sweeps a highlight across the exact cited evidence.
import { el, reducedMotion, squash } from "./ui.js";

const pct = (v) => `${(v * 100).toFixed(3)}%`;
const boxStyle = ([x0, y0, x1, y1], padX = 0, padY = 0) => ({
  left: pct(x0 - padX), top: pct(y0 - padY), width: pct(x1 - x0 + 2 * padX), height: pct(y1 - y0 + 2 * padY),
});

export class DocViewer {
  /**
   * source: { view(docId), locate(chunkId, claim), pageUrl(docId, page), figureUrl(chunkId) }
   * onPage(page, count) runs when the page in view changes.
   */
  constructor(root, source, { onPage, onState } = {}) {
    this.source = source;
    this.onPage = onPage;
    this.onState = onState;
    this.scroller = el("div.viewer-scroll", { tabindex: "0", role: "region", "aria-label": "Document" });
    root.classList.add("viewer");
    root.append(this.scroller);
    this.scroller.addEventListener("scroll", () => this.reportPage(), { passive: true });
    // After a citation, its page counts as the current one until the reader moves the view.
    for (const type of ["wheel", "touchmove", "keydown", "pointerdown"]) this.scroller.addEventListener(type, () => (this.cited = null), { passive: true });
    this.doc = null;
    this.cited = null;
    this.request = 0;
  }

  /** Open a document at a page, without a highlight. */
  async open(docId, page = 1) {
    const request = ++this.request;
    if (!(await this.load(docId, request))) return null;
    this.clear();
    const sheet = this.sheets[page - 1];
    this.scroller.scrollTo({ top: sheet && page > 1 ? sheet.offsetTop - 18 : 0 });
    this.reportPage();
    return this.doc;
  }

  /** Slide to a cited passage and highlight the evidence for `claim`. Returns where it was found. */
  async show(docId, chunkId, claim = "") {
    const request = ++this.request;
    const found = this.source.locate(chunkId, claim);
    const loaded = await this.load(docId, request);
    if (!loaded) return null;
    const place = await found;
    if (request !== this.request) return null;
    this.clear();
    const target = place.view === "flow" ? this.markFlow(place) : this.markPage(place);
    if (target) {
      const wait = loaded === "new" ? 0.42 : this.scrollTo(target) ? 0.38 : 0.05;
      if (loaded === "new") this.scrollTo(target, "auto");
      this.sheetsRoot.style.setProperty("--wait", `${wait}s`);
      this.cited = this.sheets.findIndex((sheet) => sheet.contains(target)) + 1 || null;
    }
    this.reportPage();
    return place;
  }

  async load(docId, request) {
    if (this.doc?.id === docId) return "same";
    this.onState?.("loading");
    let doc;
    try {
      doc = await this.source.view(docId);
    } catch (error) {
      if (request === this.request) {
        this.doc = null;
        this.sheets = [];
        this.scroller.replaceChildren(el("div.viewer-note", {}, "This document can't be shown. It may have been deleted."));
        this.onState?.("error");
      }
      return false;
    }
    if (request !== this.request) return false;
    this.doc = doc;
    this.sheets = doc.view === "flow" ? this.buildFlow(doc) : this.buildPages(doc);
    this.sheetsRoot = el("div.sheets.enter", {}, this.sheets);
    this.sheetsRoot.style.setProperty("--zoom", this.zoom || 1);
    this.scroller.replaceChildren(this.sheetsRoot);
    this.scroller.scrollTop = 0;
    this.onState?.("ready");
    return "new";
  }

  close() {
    this.request++;
    this.doc = null;
    this.sheets = [];
    this.scroller.replaceChildren();
  }

  setZoom(zoom) {
    this.zoom = Math.min(2.5, Math.max(1, zoom));
    this.sheetsRoot?.style.setProperty("--zoom", this.zoom);
    return this.zoom;
  }

  goTo(page) {
    const sheet = this.sheets?.[page - 1];
    this.cited = null;
    if (sheet) this.scroller.scrollTo({ top: sheet.offsetTop - 18, behavior: reducedMotion() ? "auto" : "smooth" });
  }

  reportPage() {
    if (!this.sheets?.length) return;
    const middle = this.scroller.scrollTop + this.scroller.clientHeight * 0.4;
    let page = this.cited || 1;
    if (!this.cited) this.sheets.forEach((s, i) => { if (s.offsetTop <= middle) page = i + 1; });
    this.onPage?.(page, this.sheets.length);
  }

  // ---------------------------------------------------------------- pages as images
  buildPages(doc) {
    return doc.pages.map((size, i) => {
      const img = el("img", { alt: `Page ${i + 1} of ${doc.filename}`, loading: "lazy", decoding: "async", draggable: false });
      img.addEventListener("load", () => img.classList.add("loaded"));
      img.src = this.source.pageUrl(doc.id, i + 1);
      return el("div.sheet", { style: { "aspect-ratio": `${size.width} / ${size.height}` } }, img, doc.pages.length > 1 && el("span.no", {}, String(i + 1)));
    });
  }

  markPage(place) {
    const sheet = this.sheets[place.page - 1];
    if (!sheet) return null;
    const { width, height } = this.doc.pages[place.page - 1];
    const padX = 0.007, padY = 0.007 * (width / height);
    const areas = place.passage.map((b) => el("i.area", { style: boxStyle(b, padX * 1.8, padY * 1.8) }));
    const hits = place.exact.map((b, i) => el("i.hit", { style: { ...boxStyle(b, padX * 0.5, padY * 0.35), "--i": i } }));
    sheet.append(...areas, ...hits);
    return hits[0] || areas[0] || sheet;
  }

  clear() {
    this.cited = null;
    for (const node of this.scroller.querySelectorAll(".area, .hit")) node.remove();
    for (const node of this.scroller.querySelectorAll(".in-area, .row-hit, .col-hit")) node.classList.remove("in-area", "row-hit", "col-hit");
    for (const mark of this.scroller.querySelectorAll("mark")) {
      const parent = mark.parentNode;
      mark.replaceWith(...mark.childNodes);
      parent.normalize();
    }
  }

  // ---------------------------------------------------------------- flowing documents
  buildFlow(doc) {
    this.blocks = new Map();
    if (!doc.slides) return [el("div.sheet.flow", {}, doc.blocks.map((b) => this.block(b)))];
    const slides = new Map();
    for (let n = 1; n <= doc.num_pages; n++) slides.set(n, []);
    for (const b of doc.blocks) slides.get(b.page)?.push(b);
    return [...slides].map(([n, blocks]) => {
      const notes = blocks.filter((b) => b.kind === "notes");
      return el("div.sheet.flow", { style: { padding: "0" } },
        el("div.slide", {}, el("div.slide-body", {}, blocks.filter((b) => b.kind !== "notes").map((b) => this.block(b)))),
        notes.length && el("div", { style: { padding: "0 8% 24px" } }, notes.map((b) => this.block(b))),
        el("span.no", {}, String(n)));
    });
  }

  block(b) {
    let node;
    if (b.kind === "title") node = el("h3", {}, b.text);
    else if (b.kind === "heading") node = el((b.level || 1) > 1 ? "h5" : "h4", {}, b.text);
    else if (b.kind === "bullet") node = el("div.li", {}, el("span", {}, b.text));
    else if (b.kind === "notes") node = el("div.notes", {}, el("b", {}, "Speaker notes"), el("span", {}, b.text));
    else if (b.kind === "table") {
      node = el("div.table-wrap", {}, el("table", {}, b.rows.map((row, r) =>
        el("tr", {}, row.map((cell, i) => el(r ? "td" : "th", { style: { "--i": i } }, cell))))));
    } else if (b.kind === "figure") node = b.chart ? this.chart(b.chart) : el("figure", {}, b.figure_chunk && el("img", { src: this.source.figureUrl(b.figure_chunk), alt: "Figure from the document" }));
    else node = el("p", {}, b.text);
    this.blocks.set(b.id, node);
    return node;
  }

  chart(chart) {
    const series = chart.series[0] || { name: "", values: [] };
    const top = Math.max(...chart.series.flatMap((s) => s.values.map((v) => v || 0)), 1);
    return el("figure", {}, el("div.chart", {},
      el("div.plot", { role: "img", "aria-label": `${series.name}: ${chart.categories.map((c, i) => `${c} ${series.values[i]}`).join(", ")}` },
        chart.categories.map((c, i) => el("div.col", {}, el("div.bar", { style: { height: `${((series.values[i] || 0) / top) * 100}%` } }, el("span", {}, String(series.values[i] ?? "")))))),
      el("div.cats", {}, chart.categories.map((c) => el("span", {}, c)))));
  }

  markFlow(place) {
    for (const id of place.passage) {
      const node = this.blocks.get(id);
      if (node && !node.matches("figure, .table-wrap")) node.classList.add("in-area");
    }
    const exact = place.exact;
    const node = exact && this.blocks.get(exact.block);
    if (!node) return this.blocks.get(place.passage[0]);
    if (node.matches(".table-wrap")) {
      const row = node.querySelectorAll("tr")[exact.row];
      row?.classList.add("row-hit");
      return row || node;
    }
    if (node.matches("figure")) {
      const column = exact.row != null && node.querySelectorAll(".col")[exact.row];
      if (column) column.classList.add("col-hit");
      else node.append(el("i.hit", { style: boxStyle(exact.box || [0, 0, 1, 1]) }));
      return node;
    }
    const holder = node.querySelector(":scope > span") || node;
    const text = squash(holder.textContent);
    const mark = el("mark", {}, text.slice(exact.start, exact.end));
    holder.replaceChildren(text.slice(0, exact.start), mark, text.slice(exact.end));
    return mark;
  }

  /** Bring a node to the upper middle of the viewer. Returns true if it had to move. */
  scrollTo(node, behavior = reducedMotion() ? "auto" : "smooth") {
    const box = node.getBoundingClientRect(), view = this.scroller.getBoundingClientRect();
    // Layout is read before the slide-in animation ends, so only the vertical position is used.
    const delta = box.top + box.height / 2 - view.top - view.height * 0.4;
    const max = this.scroller.scrollHeight - this.scroller.clientHeight;
    const top = Math.min(max, Math.max(0, this.scroller.scrollTop + delta));
    if (Math.abs(top - this.scroller.scrollTop) < 8) return false;
    this.scroller.scrollTo({ top, behavior });
    return true;
  }
}
