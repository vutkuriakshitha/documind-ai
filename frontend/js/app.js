// DocuMind workspace: document library, chat and source viewer.
import { api } from "./api.js";
import { AnswerStream } from "./markdown.js";
import { $, el, icon, placeOf, reducedMotion, wait } from "./ui.js";
import { DocViewer } from "./viewer.js";

const STAGES = ["upload", "read", "extract", "index"];
const STAGE_LABELS = { upload: "Upload", read: "Read", extract: "Extract", index: "Index" };
const STAGE_TEXT = { upload: "Uploading", queued: "Waiting to start", read: "Reading pages", extract: "Lifting out tables and figures", index: "Indexing passages" };
const MIN_STAGE_MS = 420; // each stage stays on screen long enough to be read

const state = {
  docs: [], // server list
  pending: new Map(), // temporary id -> upload that the server hasn't confirmed yet
  rows: new Map(), // id -> library row
  scope: "",
  history: [],
  busy: null, // the answer being written
  asked: new Set(), // files that a question waited for
  cited: null, // { sources, citations, active } shown in the viewer
  health: null,
};
const inProgress = (doc) => ["uploading", "queued", "processing"].includes(doc.status);
const isWide = () => matchMedia("(min-width: 1180px)").matches;

// ------------------------------------------------------------------ messages at the bottom of the screen
function toast(message) {
  const node = el("div.toast", {}, el("span", {}, message), el("button.icon-btn", { type: "button", "aria-label": "Dismiss", onclick: () => node.remove() }, icon("close")));
  $("#toasts").replaceChildren(node);
  setTimeout(() => node.remove(), 7000);
}

// ------------------------------------------------------------------ drawers
function setDrawer(name, open) {
  document.body.classList.toggle(`${name}-open`, open);
  $(`#open-${name}`).setAttribute("aria-expanded", String(open));
  if (open) {
    document.body.classList.remove(name === "source" ? "library-open" : "source-open");
    if (!isWide()) $(`#close-${name}`).focus({ preventScroll: true });
  }
}
for (const name of ["library", "source"]) {
  $(`#open-${name}`).addEventListener("click", () => setDrawer(name, true));
  $(`#close-${name}`).addEventListener("click", () => {
    setDrawer(name, false);
    $(`#open-${name}`).focus({ preventScroll: true });
  });
}
const closeDrawers = () => ["library", "source"].forEach((n) => setDrawer(n, false));
$("#scrim").addEventListener("click", closeDrawers);
addEventListener("keydown", (e) => e.key === "Escape" && closeDrawers());

// The phone sheet can be pulled down to close.
{
  const sheet = $("#source");
  let from = null;
  sheet.addEventListener("touchstart", (e) => { from = e.target.closest(".source-grip, .source-title") ? e.touches[0].clientY : null; }, { passive: true });
  sheet.addEventListener("touchmove", (e) => {
    if (from === null || matchMedia("(min-width: 800px)").matches) return;
    sheet.style.transition = "none";
    sheet.style.transform = `translateY(${Math.max(0, e.touches[0].clientY - from)}px)`;
  }, { passive: true });
  sheet.addEventListener("touchend", (e) => {
    if (from === null) return;
    sheet.style.transition = sheet.style.transform = "";
    if (e.changedTouches[0].clientY - from > 90) setDrawer("source", false);
    from = null;
  });
}

// ------------------------------------------------------------------ library
const extension = (name) => (name.split(".").pop() || "").toUpperCase().slice(0, 4);
const KINDS = { PDF: "pdf", DOCX: "docx", PPTX: "pptx", TXT: "text", MD: "text", CSV: "text", MARK: "text" };
const kindOf = (name) => KINDS[extension(name)] || "image";
const sizeOf = (bytes) => (bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1048576).toFixed(1)} MB`);
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function metaOf(doc) {
  if (doc.status === "failed") return doc.error || "This file couldn't be read";
  const pages = doc.num_pages && doc.file_type !== "image" ? plural(doc.num_pages, doc.file_type === "pptx" ? "slide" : "page") : null;
  const parts = [pages, doc.stats?.table && plural(doc.stats.table, "table"), doc.stats?.figure && plural(doc.stats.figure, "figure")].filter(Boolean);
  return (parts.length ? parts : [sizeOf(doc.size_bytes)]).join(", ");
}

class Row {
  constructor(id, name) {
    this.id = id;
    this.name = name;
    this.stage = -1; // index into STAGES that is on screen
    this.since = 0;
    this.title = el("span.doc-name", { title: name }, name);
    this.meta = el("span.doc-meta");
    this.main = el("button.doc-main", { type: "button", onclick: () => this.open() },
      el("span.glyph", { data: { kind: kindOf(name) }, "aria-hidden": "true" }, el("em", {}, extension(name))),
      el("span.doc-text", {}, this.title, this.meta));
    this.remove = el("button.icon-btn.doc-del", { type: "button", "aria-label": `Delete ${name}`, title: "Delete", onclick: () => this.confirm() }, icon("trash"));
    this.node = el("div.doc", {}, this.main, this.remove);
  }

  open() {
    if (this.doc?.status !== "ready") return;
    openDocument(this.id);
  }

  /** Move the display one stage at a time towards what the server reports. */
  update(doc) {
    this.doc = doc;
    if (inProgress(doc) && !this.panel) this.buildStages();
    if (!this.panel) return this.settle();
    this.target = doc.status === "uploading" ? 0 : doc.status === "ready" ? STAGES.length : doc.status === "failed" ? Infinity : Math.max(1, STAGES.indexOf(doc.stage));
    this.advance();
  }

  buildStages() {
    this.node.classList.add("busy");
    this.bar = el("div.bar", { role: "progressbar", "aria-label": `Processing ${this.name}`, "aria-valuemin": "0", "aria-valuemax": "100" }, el("i"));
    this.steps = STAGES.map((s) => el("li", {}, el("i.dot"), STAGE_LABELS[s]));
    this.panel = el("div.stages", {}, this.bar, el("ol.steps", {}, this.steps));
    this.node.append(this.panel);
  }

  advance() {
    clearTimeout(this.timer);
    if (this.target === Infinity) return this.settle();
    const now = performance.now();
    if (this.stage < this.target) {
      const left = this.stage < 0 ? 0 : MIN_STAGE_MS - (now - this.since);
      if (left > 0) {
        this.timer = setTimeout(() => this.advance(), left);
      } else {
        this.stage += 1;
        this.since = now;
        if (this.stage >= STAGES.length) return this.settle(true);
        this.timer = setTimeout(() => this.advance(), MIN_STAGE_MS);
      }
    }
    this.paint();
  }

  paint() {
    const { doc, stage } = this;
    const live = STAGES[stage] === (doc.status === "uploading" ? "upload" : doc.stage);
    // Upload fills the first tenth of the bar, then the server's own progress takes over.
    const floor = [0, 0.1, 0.62, 0.8][stage] ?? 0;
    const progress = doc.status === "uploading" ? 0.1 * (doc.progress || 0) : live ? Math.max(floor, 0.1 + 0.9 * doc.progress) : floor + 0.1;
    this.bar.style.setProperty("--p", progress.toFixed(3));
    this.bar.setAttribute("aria-valuenow", Math.round(progress * 100));
    this.steps.forEach((s, i) => {
      s.classList.toggle("past", i < stage);
      s.classList.toggle("now", i === stage);
    });
    const waiting = doc.status === "queued" && stage >= 1;
    this.meta.textContent = waiting ? STAGE_TEXT.queued : (live && doc.detail) || STAGE_TEXT[STAGES[stage]] || "";
  }

  settle(finished = false) {
    if (this.panel) {
      this.panel.remove();
      this.panel = null;
      this.node.classList.remove("busy");
    }
    this.node.classList.toggle("failed", this.doc.status === "failed");
    this.meta.textContent = metaOf(this.doc);
    if (finished) {
      this.node.classList.add("done-now");
      this.node.addEventListener("animationend", () => this.node.classList.remove("done-now"), { once: true });
      onReady(this.doc);
    }
  }

  confirm() {
    if (this.asking) return;
    const { doc } = this;
    const restore = () => {
      this.asking.replaceWith(this.main, this.remove);
      this.asking = null;
      this.remove.focus();
    };
    const verb = doc?.sample ? "Remove" : "Delete";
    this.asking = el("div.confirm", { role: "group", "aria-label": `${verb} ${this.name}?` }, el("span", {}, doc?.sample ? "Remove sample?" : "Delete file?"),
      el("button.yes", { type: "button", onclick: () => this.destroy() }, verb),
      el("button", { type: "button", onclick: restore }, "Keep"));
    this.main.remove();
    this.remove.replaceWith(this.asking);
    $("button:last-child", this.asking).focus();
  }

  async destroy() {
    try {
      await api.remove(this.id);
    } catch (error) {
      if (error.status !== 404) return toast(error.message);
    }
    if (viewer.doc?.id === this.id) closeSource();
    if (state.scope === this.id) setScope("");
    this.node.classList.add("leave");
    await wait(reducedMotion() ? 0 : 280);
    state.docs = state.docs.filter((d) => d.id !== this.id);
    await refresh();
    if (!$("#messages .you")) showEmpty();
  }
}

function renderLibrary() {
  const root = $("#docs");
  const needle = $("#find").value.trim().toLowerCase();
  const uploads = [...state.pending.values()];
  const all = [...uploads, ...state.docs];
  const live = new Set(all.map((d) => d.id));
  for (const id of [...state.rows.keys()]) if (!live.has(id)) state.rows.delete(id);

  const shown = all.filter((d) => !needle || d.filename.toLowerCase().includes(needle) || d.title?.toLowerCase().includes(needle));
  const nodes = [];
  const section = (label, docs, action) => {
    if (!docs.length && !action) return;
    nodes.push(el("div.group", {}, el("span", {}, label), action));
    for (const doc of docs) {
      let row = state.rows.get(doc.id);
      if (!row) {
        row = new Row(doc.id, doc.filename);
        state.rows.set(doc.id, row);
        row.node.classList.add("enter");
      }
      row.update(doc);
      row.node.classList.toggle("open", viewer.doc?.id === doc.id);
      nodes.push(row.node);
    }
  };
  section("Yours", shown.filter((d) => !d.sample));
  const samples = shown.filter((d) => d.sample);
  const restore = state.docs.filter((d) => d.sample).length < (state.sampleCount || 0) && !needle;
  section("Samples", samples, restore && el("button.link", { type: "button", onclick: restoreSamples }, "Restore"));
  if (!shown.length) nodes.push(el("p.none", {}, needle ? `No document matches "${needle}".` : "Your library is empty. Upload a document to begin."));

  // Only touch the page where something moved, so that running animations aren't restarted.
  nodes.forEach((node, i) => { if (root.childNodes[i] !== node) root.insertBefore(node, root.childNodes[i] || null); });
  while (root.childNodes.length > nodes.length) root.lastChild.remove();
  renderScope();
}

async function restoreSamples() {
  await api.restoreSamples().catch((e) => toast(e.message));
  await refresh();
  if (!$("#messages .you")) showEmpty();
}

let polling = null;
async function refresh() {
  clearTimeout(polling);
  try {
    state.docs = await api.documents();
    state.sampleCount = Math.max(state.sampleCount || Number(localStorage.getItem("documind-samples")) || 0, state.docs.filter((d) => d.sample).length);
    localStorage.setItem("documind-samples", state.sampleCount);
    renderLibrary();
  } catch (error) {
    if (!state.docs.length) toast(error.message);
  }
  if (state.docs.some((d) => d.status === "queued" || d.status === "processing")) polling = setTimeout(refresh, 450);
}
addEventListener("focus", () => { if (!state.pending.size) refresh(); });
$("#find").addEventListener("input", renderLibrary);

function renderScope() {
  const select = $("#scope");
  const ready = state.docs.filter((d) => d.status === "ready");
  if (state.scope && !ready.some((d) => d.id === state.scope)) state.scope = "";
  const signature = ready.map((d) => d.id).join();
  if (select.dataset.docs !== signature) {
    select.replaceChildren(el("option", { value: "" }, "All documents"), ...ready.map((d) => el("option", { value: d.id }, d.filename)));
    select.dataset.docs = signature;
  }
  select.value = state.scope;
}
function setScope(id) {
  state.scope = id;
  renderScope();
}
$("#scope").addEventListener("change", (e) => {
  state.scope = e.target.value;
  if (!$("#messages .you")) showEmpty();
});

// ------------------------------------------------------------------ uploading
async function addFiles(files, origin) {
  files = [...files];
  if (!files.length) return;
  const known = new Set(state.health?.supported_extensions || []);
  const limit = (state.health?.max_upload_mb || 50) * 1048576;
  const good = [];
  for (const file of files) {
    if (known.size && !known.has(`.${file.name.split(".").pop().toLowerCase()}`)) toast(`${file.name} isn't a supported type. Try PDF, Word, PowerPoint, images, text or CSV.`);
    else if (file.size > limit) toast(`${file.name} is larger than the ${state.health.max_upload_mb} MB limit.`);
    else good.push(file);
  }
  if (!good.length) return;
  if (matchMedia("(max-width: 799px)").matches) setDrawer("library", true);
  $("#find").value = "";
  const uploads = good.map((file) => {
    const id = `new-${crypto.randomUUID?.() || Math.random()}`;
    const upload = { id, filename: file.name, size_bytes: file.size, status: "uploading", stage: "upload", progress: 0 };
    state.pending.set(id, upload);
    return { file, upload };
  });
  renderLibrary();
  if (origin && !reducedMotion()) uploads.slice(0, 6).forEach(({ upload }, i) => fly(upload, origin, i));

  await Promise.all(uploads.map(async ({ file, upload }) => {
    try {
      const { accepted, rejected } = await api.upload([file], (share) => {
        upload.progress = share;
        state.rows.get(upload.id)?.update(upload);
      });
      state.pending.delete(upload.id);
      if (accepted[0]) {
        // The row carries over to the stored document, so its animation continues.
        const row = state.rows.get(upload.id);
        state.rows.delete(upload.id);
        if (row) {
          row.id = accepted[0].id;
          state.rows.set(row.id, row);
        }
        state.docs.unshift(accepted[0]);
      } else {
        toast(rejected[0]?.error ? `${rejected[0].error}.`.replace("..", ".") : `${file.name} couldn't be added.`);
        const existing = rejected[0]?.existing_id;
        if (existing) openDocument(existing);
      }
    } catch (error) {
      state.pending.delete(upload.id);
      toast(error.message);
    }
  }));
  refresh();
}

/** A dropped file flies from the pointer into its row in the library. */
function fly(upload, { x, y }, i) {
  const target = state.rows.get(upload.id)?.node;
  if (!target) return;
  const box = target.getBoundingClientRect();
  const card = el("div.fly", {}, extension(upload.filename));
  document.body.append(card);
  const start = { x: x - 36 + i * 14, y: y - 44 - i * 6 };
  const end = { x: box.left - 6, y: box.top - 14 };
  const lift = Math.min(start.y, end.y) - 70;
  const at = (t) => { // quadratic arc
    const px = (1 - t) ** 2 * start.x + 2 * (1 - t) * t * ((start.x + end.x) / 2) + t * t * end.x;
    const py = (1 - t) ** 2 * start.y + 2 * (1 - t) * t * lift + t * t * end.y;
    return `translate(${px}px, ${py}px) rotate(${(1 - t) * (i % 2 ? 9 : -7)}deg) scale(${1.08 - 0.62 * t})`;
  };
  target.style.opacity = "0";
  const frames = Array.from({ length: 13 }, (_, k) => ({ transform: at(k / 12), opacity: k === 12 ? 0.2 : 1 }));
  card.animate(frames, { duration: 720, delay: i * 80, easing: "cubic-bezier(0.5, 0, 0.2, 1)", fill: "both" }).finished.finally(() => {
    card.remove();
    target.style.opacity = "";
    target.classList.remove("enter");
    void target.offsetWidth;
    target.classList.add("enter");
  });
}

$("#drop").addEventListener("click", () => $("#file").click());
$("#file").addEventListener("change", (e) => {
  const box = $("#drop").getBoundingClientRect();
  addFiles(e.target.files, { x: box.left + 40, y: box.top + 40 });
  e.target.value = "";
});
{
  let depth = 0;
  const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
  const show = (on) => $("#dropping").classList.toggle("on", on);
  addEventListener("dragenter", (e) => { if (hasFiles(e)) { e.preventDefault(); depth++; show(true); } });
  addEventListener("dragover", (e) => { if (hasFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } });
  addEventListener("dragleave", (e) => { if (hasFiles(e) && --depth <= 0) { depth = 0; show(false); } });
  addEventListener("drop", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    depth = 0;
    show(false);
    addFiles(e.dataTransfer.files, { x: e.clientX, y: e.clientY });
  });
}
addEventListener("paste", (e) => { if (e.clipboardData?.files.length) addFiles(e.clipboardData.files); });

/** A finished upload introduces itself in the chat with questions it can answer. */
async function onReady(doc) {
  if (!doc || doc.sample || state.asked.has(doc.id)) return; // a question was already waiting for it
  if (isWide()) openDocument(doc.id);
  const questions = await api.suggestions(doc.id, 3).catch(() => []);
  const kinds = [[doc.num_chunks, "passage"], [doc.stats.table, "table"], [doc.stats.figure, "figure"]].filter(([n]) => n).map(([n, w]) => plural(n, w));
  $("#messages .empty")?.remove();
  const card = el("div.ready", {}, el("p", {}, el("b", {}, doc.filename), doc.num_chunks ? ` is ready. ${kinds.join(", ")} indexed.` : " was read, but no text was found in it."),
    questions.length && el("div", {}, questions.map((q) => el("button.chip", { type: "button", onclick: () => { setScope(doc.id); ask(q.question); } }, q.question))));
  $("#messages").append(card);
  if (!state.busy) bringUp(card);
}

// ------------------------------------------------------------------ source viewer
const viewer = new DocViewer($("#viewer"), api, {
  onPage(page, count) {
    const { doc } = viewer;
    const word = doc.slides ? "Slide" : "Page";
    $("#source-meta").textContent = doc.view === "flow" && !doc.slides ? (doc.title && doc.title !== doc.filename ? doc.title : "Document") : `${word} ${page} of ${count}`;
    $("#page-prev").disabled = page <= 1;
    $("#page-next").disabled = page >= count;
    viewer.page = page;
  },
  onState(status) {
    if (status !== "ready") return;
    const { doc } = viewer;
    $("#source-name").textContent = doc.filename;
    $("#download").href = api.fileUrl(doc.id);
    for (const [id, row] of state.rows) row.node.classList.toggle("open", id === doc.id);
  },
});
$("#page-prev").addEventListener("click", () => viewer.goTo(viewer.page - 1));
$("#page-next").addEventListener("click", () => viewer.goTo(viewer.page + 1));
const zoom = (step) => {
  const z = viewer.setZoom((viewer.zoom || 1) + step);
  $("#zoom-out").disabled = z <= 1;
  $("#zoom-in").disabled = z >= 2.5;
};
$("#zoom-in").addEventListener("click", () => zoom(0.25));
$("#zoom-out").addEventListener("click", () => zoom(-0.25));
zoom(0);

function openDocument(id, { quiet = false } = {}) {
  showEvidence(null);
  if (!quiet) setDrawer("source", true);
  return viewer.open(id);
}
function closeSource() {
  viewer.close();
  showEvidence(null);
  $("#source-name").textContent = "Source";
  $("#source-meta").textContent = "Nothing open yet";
  setDrawer("source", false);
}

/** Open the page a citation points to and highlight what supports `claim`. */
async function openCitation(reply, n, claim) {
  const source = reply.sources[n - 1];
  if (!source) return;
  setDrawer("source", true);
  reply.claims[n] = claim || reply.claims[n] || "";
  for (const node of document.querySelectorAll(".cite.on, .src.on")) node.classList.remove("on");
  for (const node of reply.node.querySelectorAll(`[data-n="${n}"]`)) node.classList.add("on");
  try {
    const place = await viewer.show(source.doc_id, source.chunk_id, reply.claims[n]);
    if (place) showEvidence({ reply, n, place });
  } catch (error) {
    toast(error.status === 404 ? "That document is no longer in your library." : error.message);
  }
}

function showEvidence(current) {
  const root = $("#evidence");
  root.hidden = !current;
  if (!current) return;
  const { reply, n, place } = current;
  const source = reply.sources[n - 1];
  const kind = { table: "Table", figure: "Figure", ocr: "Scanned text" }[source.type] || "Text";
  const quote = place.quote || (source.type === "figure" ? "The answer draws on this figure." : "");
  const where = [placeOf(source), source.section].filter(Boolean).join(", ");
  root.replaceChildren(
    quote && el(place.quote ? "q" : "p", {}, quote),
    el("div.evidence-row", {}, el("span", {}, `${kind}${where ? ` on ${where}` : ""}`.replace(" on ,", ",")),
      reply.citations.length > 1 && el("div", { role: "group", "aria-label": "Sources in this answer" }, reply.citations.map((c) =>
        el(`button.cite${c === n ? ".on" : ""}`, { type: "button", "aria-label": `Source ${c}`, "aria-pressed": String(c === n), onclick: () => openCitation(reply, c) }, String(c))))));
  root.style.animation = "none";
  void root.offsetWidth;
  root.style.animation = "";
}

// ------------------------------------------------------------------ chat
const thread = $("#thread");
/** Put the newest question at the top of the chat, so its answer reads downwards from there. */
function bringUp(node) {
  const holder = $("#messages");
  const top = node.offsetTop; // unlike a bounding box, not affected by the entrance animation
  holder.style.minHeight = `${top + thread.clientHeight - 20}px`;
  thread.scrollTo({ top: top - 20, behavior: reducedMotion() ? "auto" : "smooth" });
}

async function showEmpty() {
  const scoped = state.docs.find((d) => d.id === state.scope);
  const suggestions = await api.suggestions(state.scope, 4).catch(() => []);
  if ($("#messages .you, #messages .ready")) return;
  const anyDocs = state.docs.length > 0;
  $("#messages").replaceChildren(el("div.empty", {},
    el("h2", {}, scoped ? `Ask about ${scoped.title || scoped.filename}` : anyDocs ? "What do you want to know?" : "Start with a document"),
    el("p", {}, anyDocs ? "Ask in plain language. Each answer shows the exact sentence, table row or chart it came from." : "Upload a PDF, scan, image, Word file, slide deck or spreadsheet, then ask about it."),
    suggestions.length && el("div.asks", {}, suggestions.map((s, i) => el("button.ask", { type: "button", style: { "--i": i }, onclick: () => ask(s.question, s.doc_id) },
      el("b", {}, s.question), el("small", {}, icon("library"), el("span", {}, s.filename)))))));
}

const MATCH = { high: "Strong match", medium: "Partial match", low: "Weak match" };

/** Ask about the chosen scope, or about one document for a question that was suggested for it. */
/** Files that a question should wait for, so that it isn't answered from half a library. */
const stillReading = (docId) => [...state.pending.values(), ...state.docs].filter((d) => inProgress(d) && (!docId || d.id === docId));

async function ask(question, docId = state.scope) {
  question = question.trim();
  if (!question || state.busy) return;
  $("#messages .empty")?.remove();
  const controller = new AbortController();
  const answer = el("div.answer");
  const status = el("span", {}, "Searching your documents");
  const thinking = el("div.thinking", {}, el("i.mini"), status);
  const node = el("article.reply", { "aria-label": "Answer" }, thinking);
  const reply = { node, sources: [], citations: [], claims: {} };
  const asked = el("div.you", {}, question);
  $("#messages").append(asked, node);
  bringUp(asked);

  const label = (n) => {
    const s = reply.sources[n - 1];
    return s ? `Source ${n}: ${s.filename}${s.page ? `, ${placeOf(s)}` : ""}` : `Source ${n}`;
  };
  const stream = new AnswerStream(answer, { instant: reducedMotion(), label, onCite: (n, claim) => openCitation(reply, n, claim) });
  state.busy = { stop() { controller.abort(); stream.finished = true; stream.finish(); } };
  setBusy(true);
  let done = null, failed = null;
  for (let files; !controller.signal.aborted && (files = stillReading(docId)).length; await wait(250)) {
    for (const f of files) state.asked.add(f.id);
    status.textContent = files.length === 1 ? `Reading ${files[0].filename} first` : `Reading ${files.length} files first`;
  }
  status.textContent = "Searching your documents";
  const started = performance.now();
  const reveal = async () => { // let the search animation register before the answer starts
    const left = reducedMotion() ? 0 : 520 - (performance.now() - started);
    if (left > 0) await wait(left);
    if (thinking.isConnected) thinking.replaceWith(answer);
  };
  let revealed = null;
  try {
    await api.ask({ question, docIds: docId ? [docId] : null, history: state.history.slice(-6) }, (event) => {
      if (event.type === "sources") reply.sources = event.sources;
      else if (event.type === "token") {
        stream.text += event.text;
        revealed ??= reveal().then(() => stream.start());
      } else if (event.type === "reset") stream.reset();
      else if (event.type === "error") failed = event.message;
      else if (event.type === "done") done = event;
    }, controller.signal);
    await revealed;
    if (done) {
      stream.text = done.answer;
      await stream.end();
    }
  } catch (error) {
    if (error.name !== "AbortError") failed = error.message;
  }
  thinking.remove();
  state.busy = null;
  setBusy(false);
  if (failed || (!done && !stream.text)) {
    node.replaceChildren(el("div.error", { role: "alert" }, failed || "Stopped before an answer was written.",
      el("button.quiet", { type: "button", onclick: () => { node.previousElementSibling.remove(); node.remove(); ask(question, docId); } }, icon("retry"), "Try again")));
    return;
  }
  if (done) {
    reply.citations = done.citations;
    finishReply(reply, done);
    state.history.push({ role: "user", content: question }, { role: "assistant", content: done.answer });
    // On a wide screen the first source opens by itself, so the evidence is always in view.
    if (isWide() && done.citations.length) $(".cite", answer)?.click();
  }
}

function finishReply(reply, done) {
  const cited = done.citations.map((n) => reply.sources[n - 1]);
  if (cited.length) {
    reply.node.append(el("div.sources", {}, cited.map((s, i) => el("button.src", { type: "button", data: { n: s.n }, style: { "--i": i }, onclick: () => openCitation(reply, s.n, claimFor(reply, s.n)) },
      el("span.n", {}, String(s.n)), el("span.name", {}, s.filename), s.page && el("span.where", {}, placeOf(s))))));
  }
  const foot = el("div.reply-foot");
  if (cited.length) {
    foot.append(el("span.match", { data: { level: done.confidence_label }, title: "How closely the cited passages match your question" }, el("i", {}, el("b")), MATCH[done.confidence_label]));
    const why = el("div.why", {}, el("div", {}, el("ul", {}, cited.map(explain))));
    const toggle = el("button.quiet", { type: "button", "aria-expanded": "false", onclick: () => {
      const open = why.classList.toggle("show");
      toggle.setAttribute("aria-expanded", String(open));
      setTimeout(() => open && why.scrollIntoView({ block: "nearest", behavior: reducedMotion() ? "auto" : "smooth" }), 300);
    } }, "Why these sources", icon("down"));
    const copy = el("button.quiet", { type: "button", onclick: async () => {
      const refs = cited.map((s) => `[${s.n}] ${s.filename}${s.page ? `, ${placeOf(s)}` : ""}`).join("\n");
      try {
        await navigator.clipboard.writeText(`${done.answer.replaceAll("**", "")}\n\n${refs}`);
        copy.replaceChildren(icon("check"), "Copied");
      } catch {
        toast("Your browser blocked copying. Select the text instead.");
      }
      setTimeout(() => copy.replaceChildren(icon("copy"), "Copy"), 1800);
    } }, icon("copy"), "Copy");
    foot.append(toggle, copy);
    reply.node.append(foot, why);
  }
  for (const note of done.notes || []) reply.node.append(el("p.note", {}, note));
}

/** The text of the answer that a source supports, taken from its first citation. */
function claimFor(reply, n) {
  const cite = reply.node.querySelector(`.answer .cite[data-n="${n}"]`);
  return cite?.closest("p, li, td, tr")?.textContent.replace(/\s*\d+\s*$/, "") || "";
}

function explain(source) {
  const x = source.explanation;
  const meter = (name, value) => [el("span", {}, name), el("span.track", {}, el("i", { style: { width: `${Math.round(Math.min(1, Math.max(0, value)) * 100)}%` } })), el("span", {}, `${Math.round(Math.max(0, value) * 100)}%`)];
  return el("li", {}, el("span.n", {}, String(source.n)), el("span.t", {}, `${source.filename}${source.page ? `, ${placeOf(source)}` : ""}${source.section ? `, ${source.section}` : ""}`),
    el("div.meters", {}, meter("Meaning", x.semantic_similarity), meter("Keywords", x.keyword_score)),
    x.matched_terms?.length ? el("span.terms", {}, `Shared words: ${x.matched_terms.join(", ")}`) : null);
}

// ------------------------------------------------------------------ composer
const box = $("#question");
const grow = () => { box.style.height = "auto"; box.style.height = `${Math.min(box.scrollHeight, 180)}px`; };
function setBusy(busy) {
  const send = $("#send");
  send.setAttribute("aria-label", busy ? "Stop" : "Ask");
  send.replaceChildren(icon(busy ? "stop" : "send"));
  send.disabled = !busy && !box.value.trim();
}
box.addEventListener("input", () => { grow(); if (!state.busy) setBusy(false); });
box.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (!state.busy) $("#composer").requestSubmit();
  }
});
$("#composer").addEventListener("submit", (e) => {
  e.preventDefault();
  if (state.busy) return state.busy.stop();
  const question = box.value;
  box.value = "";
  grow();
  ask(question);
});
$("#new-chat").addEventListener("click", () => {
  state.busy?.stop();
  state.history = [];
  $("#messages").replaceChildren();
  $("#messages").style.minHeight = "";
  showEvidence(null);
  viewer.clear();
  showEmpty();
  box.focus({ preventScroll: true });
});

// ------------------------------------------------------------------ start
setBusy(false);
const [health] = await Promise.all([api.health().catch(() => null), refresh()]);
state.health = health;
$("#file").accept = (health?.supported_extensions || []).join(",");
if (health?.public_mode) {
  $("#privacy").hidden = false;
  $("#privacy span").textContent = `Uploads are private to this browser and are deleted within ${Math.round(health.upload_ttl_hours)} hours.`;
}
const params = new URLSearchParams(location.search);
const first = state.docs.find((d) => d.filename === params.get("doc")) || state.docs.find((d) => d.status === "ready");
if (params.get("q")) {
  history.replaceState(null, "", location.pathname);
  ask(params.get("q"));
} else {
  showEmpty();
  if (first && isWide()) openDocument(first.id, { quiet: true });
}
if (matchMedia("(hover: hover)").matches) box.focus({ preventScroll: true });
