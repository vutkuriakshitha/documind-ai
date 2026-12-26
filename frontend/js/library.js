// The library: documents, collections, uploads and what a question should look at.
import { api } from "./api.js";
import { ask, bringUp, showEmpty } from "./chat.js";
import { closeSource, openDocument, setDrawer, viewer } from "./source.js";
import { inProgress, isPhone, isReady, isWide, state } from "./state.js";
import { openTools, runTool } from "./tools.js";
import { $, $$, askText, el, icon, openDialog, openMenu, openPanel, plural, reducedMotion, sizeOf, toast, wait } from "./ui.js";

const STAGES = ["upload", "read", "extract", "index"];
const STAGE_LABELS = { upload: "Upload", read: "Read", extract: "Extract", index: "Index" };
const STAGE_TEXT = { upload: "Uploading", queued: "Waiting to start", read: "Reading pages", extract: "Lifting out tables and figures", index: "Indexing passages" };
const MIN_STAGE_MS = 420; // each stage stays on screen long enough to be read

const extension = (name) => (name.split(".").pop() || "").toUpperCase().slice(0, 4);
const KINDS = { PDF: "pdf", DOCX: "docx", PPTX: "pptx", TXT: "text", MD: "text", CSV: "text", MARK: "text" };
const kindOf = (name) => KINDS[extension(name)] || "image";

function metaOf(doc) {
  if (doc.status === "failed") return doc.error || "This file couldn't be read";
  const pages = doc.num_pages && doc.file_type !== "image" ? plural(doc.num_pages, doc.file_type === "pptx" ? "slide" : "page") : null;
  const parts = [pages, doc.stats?.table && plural(doc.stats.table, "table"), doc.stats?.figure && plural(doc.stats.figure, "figure")].filter(Boolean);
  return (parts.length ? parts : [sizeOf(doc.size_bytes)]).join(", ");
}

/** What a reader should know before trusting the answers, such as pages that were left out. */
const noteOf = (doc) => (doc.status === "ready" ? (doc.warnings || []).filter((w) => /^(Only|No text)/.test(w)).join(". ") : "");

class Row {
  constructor(id, name) {
    this.id = id;
    this.name = name;
    this.stage = -1; // index into STAGES that is on screen
    this.since = 0;
    this.title = el("span.doc-name", { title: name }, name);
    this.meta = el("span.doc-meta");
    this.note = el("span.doc-note", { hidden: true });
    this.main = el("button.doc-main", { type: "button", onclick: () => this.open() },
      el("span.glyph", { data: { kind: kindOf(name) }, "aria-hidden": "true" }, el("em", {}, extension(name))),
      el("span.doc-text", {}, this.title, this.meta, this.note));
    this.more = el("button.icon-btn.row-more", { type: "button", "aria-label": `Actions for ${name}`, "aria-haspopup": "menu", "aria-expanded": "false", onclick: () => this.menu() }, icon("dots"));
    this.node = el("div.doc", {}, this.main, this.more);
  }

  open() {
    if (this.doc?.status !== "ready") return;
    openDocument(this.id);
  }

  menu() {
    const { doc } = this, ready = doc.status === "ready";
    openMenu(this.more, [
      ready && { label: "Ask about this", icon: "chat", run: () => { setScope([this.id]); $("#question").focus(); setDrawer("library", false); } },
      ready && { label: "Make a brief", icon: "brief", run: () => { setDrawer("library", false); runTool("brief", [this.id]); } },
      ready && { label: "More tools", icon: "tools", run: () => { setDrawer("library", false); openTools(null, [this.id]); } },
      doc.status === "failed" && { label: "Try again", icon: "retry", run: () => api.retry(this.id).then(refresh, (e) => toast(e.message)) },
      null,
      !doc.sample && { label: "Move to a collection", icon: "folder", run: () => moveDocument(doc) },
      { label: "Download", icon: "download", run: () => el("a", { href: api.fileUrl(this.id), download: doc.filename }).click() },
      { label: doc.sample ? "Remove sample" : "Delete", icon: "trash", danger: true, run: () => this.confirm() },
    ], { align: "right" });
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
    this.note.textContent = noteOf(this.doc);
    this.note.hidden = !this.note.textContent;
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
      this.asking.replaceWith(this.main, this.more);
      this.asking = null;
      this.more.focus();
    };
    const verb = doc?.sample ? "Remove" : "Delete";
    this.asking = el("div.confirm", { role: "group", "aria-label": `${verb} ${this.name}?` }, el("span", {}, doc?.sample ? "Remove sample?" : "Delete file?"),
      el("button.yes", { type: "button", onclick: () => this.destroy() }, verb),
      el("button", { type: "button", onclick: restore }, "Keep"));
    this.main.remove();
    this.more.replaceWith(this.asking);
    $("button:last-child", this.asking).focus();
  }

  async destroy() {
    try {
      await api.remove(this.id);
    } catch (error) {
      if (error.status !== 404) return toast(error.message);
    }
    if (viewer.doc?.id === this.id) closeSource();
    if (state.scope.includes(this.id)) setScope(state.scope.filter((id) => id !== this.id));
    this.node.classList.add("leave");
    await wait(reducedMotion() ? 0 : 280);
    state.docs = state.docs.filter((d) => d.id !== this.id);
    await refresh();
    if (!$("#messages .you")) showEmpty();
  }
}

// ------------------------------------------------------------------ the list
export function showTab(name) {
  for (const tab of $$(".library [role=tab]")) {
    const on = tab.dataset.tab === name;
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
    $(`#${tab.getAttribute("aria-controls")}`).hidden = !on;
  }
}
for (const tab of $$(".library [role=tab]")) {
  tab.addEventListener("click", () => showTab(tab.dataset.tab));
  tab.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    const other = $$(".library [role=tab]").find((t) => t !== tab);
    showTab(other.dataset.tab);
    other.focus();
  });
}

const headings = new Map(); // kept between renders, so that an open menu stays attached to its button
function heading(key, label, action) {
  let node = headings.get(key);
  if (!node || node.label !== label || Boolean(node.action) !== Boolean(action)) {
    node = el("div.group", {}, el("span", {}, label), action);
    Object.assign(node, { label, action });
    headings.set(key, node);
  }
  return node;
}

export function renderLibrary() {
  const root = $("#docs");
  const needle = $("#find").value.trim().toLowerCase();
  const all = [...state.pending.values(), ...state.docs];
  const live = new Set(all.map((d) => d.id));
  for (const id of [...state.rows.keys()]) if (!live.has(id)) state.rows.delete(id);

  const shown = all.filter((d) => !needle || d.filename.toLowerCase().includes(needle) || d.title?.toLowerCase().includes(needle));
  const nodes = [];
  const section = (key, label, docs, action) => {
    nodes.push(heading(key, label, action));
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
  const own = shown.filter((d) => !d.sample), known = new Set(state.collections.map((c) => c.id));
  const loose = own.filter((d) => !known.has(d.collection_id));
  if (loose.length || (own.length && !needle)) {
    section("own", "Yours", loose, el("button.link", { type: "button", onclick: newCollection }, "New collection"));
  }
  for (const c of state.collections) {
    const docs = own.filter((d) => d.collection_id === c.id);
    if (needle && !docs.length) continue;
    const more = el("button.icon-btn.group-more", { type: "button", "aria-label": `Actions for ${c.name}`, "aria-haspopup": "menu", "aria-expanded": "false", onclick: () => collectionMenu(more, c) }, icon("dots"));
    section(c.id, c.name, docs, more);
    if (!docs.length) nodes.push((c.empty ??= el("p.none", {}, "Empty. Move documents here from their menu.")));
  }
  const samples = shown.filter((d) => d.sample);
  const restore = state.docs.filter((d) => d.sample).length < (state.sampleCount || 0) && !needle;
  if (samples.length || restore) section("samples", "Samples", samples, restore && el("button.link", { type: "button", onclick: restoreSamples }, "Restore"));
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
export async function refresh() {
  clearTimeout(polling);
  try {
    const [docs, collections] = await Promise.all([api.documents(), api.collections()]);
    const before = new Map(state.collections.map((c) => [c.id, c]));
    state.docs = docs;
    state.collections = collections.map((c) => Object.assign(before.get(c.id) || {}, c));
    state.sampleCount = Math.max(state.sampleCount || Number(localStorage.getItem("documind-samples")) || 0, docs.filter((d) => d.sample).length);
    localStorage.setItem("documind-samples", state.sampleCount);
    renderLibrary();
  } catch (error) {
    if (!state.docs.length) toast(error.message);
  }
  if (state.docs.some((d) => d.status === "queued" || d.status === "processing")) polling = setTimeout(refresh, 700);
}
addEventListener("focus", () => { if (!state.pending.size) refresh(); });
$("#find").addEventListener("input", renderLibrary);

// ------------------------------------------------------------------ collections
async function newCollection() {
  const name = await askText({ title: "New collection", label: "Name", action: "Create" });
  if (!name) return null;
  const made = await api.addCollection(name).catch((e) => toast(e.message));
  await refresh();
  return made || null;
}

function collectionMenu(anchor, collection) {
  const ids = state.docs.filter((d) => d.collection_id === collection.id && isReady(d)).map((d) => d.id);
  openMenu(anchor, [
    ids.length > 0 && { label: "Ask about these", icon: "chat", run: () => { setScope(ids); setDrawer("library", false); $("#question").focus(); } },
    ids.length > 1 && { label: "Compare them", icon: "compare", run: () => { setDrawer("library", false); openTools("compare", ids); } },
    { label: "Rename", icon: "edit", run: async () => {
      const name = await askText({ title: "Rename collection", label: "Name", value: collection.name });
      if (name) await api.renameCollection(collection.id, name).then(refresh, (e) => toast(e.message));
    } },
    { label: "Delete collection", icon: "trash", danger: true, run: async () => {
      await api.removeCollection(collection.id).then(refresh, (e) => toast(e.message));
      toast("Collection deleted. Its documents are still in your library.");
    } },
  ], { align: "right" });
}

function moveDocument(doc) {
  const choose = async (id) => {
    dialog.close();
    await api.move(doc.id, id).then(refresh, (e) => toast(e.message));
  };
  const option = (id, name) => el("button.menu-item", { type: "button", "aria-current": String((doc.collection_id || null) === id), onclick: () => choose(id) }, icon((doc.collection_id || null) === id ? "check" : "folder"), name);
  const dialog = openDialog({ title: "Move to a collection", note: doc.filename, body: el("div.choices", {},
    option(null, "No collection"), state.collections.map((c) => option(c.id, c.name)),
    el("button.menu-item", { type: "button", onclick: async () => { dialog.close(); const made = await newCollection(); if (made) await choose(made.id); } }, icon("plus"), "New collection")) });
}

// ------------------------------------------------------------------ choosing documents
/** A list of documents to tick. `chosen` is a Set of ids that is kept up to date. */
export function documentPicker(chosen, { onChange, max = Infinity, name = "Documents" } = {}) {
  const ready = state.docs.filter(isReady);
  const groups = [...state.collections.map((c) => [c.name, ready.filter((d) => d.collection_id === c.id)]),
    ["Yours", ready.filter((d) => !d.sample && !state.collections.some((c) => c.id === d.collection_id))], ["Samples", ready.filter((d) => d.sample)]];
  const boxes = [];
  const sync = () => {
    for (const b of boxes) {
      b.checked = chosen.has(b.value);
      b.disabled = !b.checked && chosen.size >= max;
    }
    onChange?.();
  };
  const node = el("div.picker", { role: "group", "aria-label": name }, groups.filter(([, docs]) => docs.length).map(([label, docs]) => [
    el("p.picker-label", {}, label),
    docs.map((d) => {
      const box = el("input", { type: "checkbox", value: d.id, onchange: () => { chosen[box.checked ? "add" : "delete"](d.id); sync(); } });
      boxes.push(box);
      return el("label.pick", {}, box, el("span", {}, d.filename));
    })]).flat(2));
  node.sync = sync;
  queueMicrotask(sync);
  return node;
}

export function scopeLabel(ids) {
  if (!ids.length) return "All documents";
  if (ids.length === 1) return state.docs.find((d) => d.id === ids[0])?.filename || "1 document";
  const c = state.collections.find((x) => { const own = state.docs.filter((d) => d.collection_id === x.id && isReady(d)); return own.length === ids.length && own.every((d) => ids.includes(d.id)); });
  return c ? c.name : `${ids.length} documents`;
}
function renderScope() {
  const ready = new Set(state.docs.filter(isReady).map((d) => d.id));
  state.scope = state.scope.filter((id) => ready.has(id));
  $("#scope span").textContent = scopeLabel(state.scope);
  $("#scope").classList.toggle("chosen", state.scope.length > 0);
}
export function setScope(ids) {
  state.scope = ids;
  renderScope();
  if (!$("#messages .you")) showEmpty();
}
$("#scope").addEventListener("click", () => {
  const chosen = new Set(state.scope);
  const all = el("button.menu-item", { type: "button", onclick: () => { chosen.clear(); list.sync(); } }, icon("library"), "All documents");
  const list = documentPicker(chosen, { name: "Ask only about", onChange: () => {
    all.classList.toggle("on", chosen.size === 0);
    if ([...chosen].join() !== state.scope.join()) setScope([...chosen]);
  } });
  openPanel($("#scope"), [all, list], { label: "Which documents to ask about" });
});

// ------------------------------------------------------------------ account
export async function loadAccount() {
  const me = await api.me().catch(() => null);
  if (!me) return;
  state.me = me;
  if (me.user) localStorage.setItem("documind-user", me.user.name);
  else localStorage.removeItem("documind-user");
  const { user, usage, limits } = me;
  const actions = $("#account");
  if (user) {
    const button = el("button.avatar", { type: "button", "aria-label": `Account of ${user.name}`, "aria-haspopup": "menu", "aria-expanded": "false", onclick: () => openMenu(button, [
      { label: "Account", icon: "user", href: "/account" },
      { label: "API keys", icon: "key", href: "/account#keys" },
      { label: "Developers", icon: "link", href: "/developers" },
      null,
      { label: "Log out", icon: "logout", run: async () => { await api.logOut().catch(() => {}); localStorage.removeItem("documind-user"); location.href = "/"; } },
    ], { align: "right" }) }, [...user.name][0].toUpperCase());
    actions.replaceChildren(button);
  } else if (me.accounts) {
    actions.replaceChildren(el("a.btn.btn-quiet.btn-sm.log-in", { href: "/login" }, "Log in"), el("a.btn.btn-sm.sign-up", { href: "/signup" }, "Sign up"));
  }
  const foot = $("#library-foot");
  if (user) {
    const share = Math.min(1, Math.max(usage.documents / limits.documents, usage.bytes / limits.bytes));
    foot.replaceChildren(el("a.usage", { href: "/account#usage" }, el("span", {}, `${usage.documents} of ${limits.documents} documents`), el("span", {}, `${sizeOf(usage.bytes)} used`),
      el("i.track", {}, el("i", { style: { width: `${Math.max(usage.documents ? 2 : 0, share * 100)}%` } }))));
  } else if (me.accounts) {
    foot.replaceChildren(el("div.guest", {}, el("p", {}, el("b", {}, "You're using a guest space"), `Files and chats are private to this browser and are deleted after ${Math.round(limits.hours)} hours.`),
      el("a.link", { href: "/signup" }, "Sign up free to keep them")));
  }
  foot.hidden = !foot.childNodes.length;
}

// ------------------------------------------------------------------ uploading
export async function addFiles(files, origin) {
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
  showTab("documents");
  if (isPhone()) setDrawer("library", true);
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
  loadAccount();
  if (!doc || doc.sample || state.asked.has(doc.id)) return; // a question was already waiting for it
  if (isWide()) openDocument(doc.id);
  const questions = await api.suggestions(doc.id, 3).catch(() => []);
  const kinds = [[doc.num_chunks, "passage"], [doc.stats.table, "table"], [doc.stats.figure, "figure"]].filter(([n]) => n).map(([n, w]) => plural(n, w));
  $("#messages .empty")?.remove();
  const card = el("div.ready", {}, el("p", {}, el("b", {}, doc.filename), doc.num_chunks ? ` is ready. ${kinds.join(", ")} indexed.` : " was read, but no text was found in it."),
    doc.num_chunks > 0 && el("div", {}, questions.map((q) => el("button.chip", { type: "button", onclick: () => { setScope([doc.id]); ask(q.question); } }, q.question)),
      el("button.chip.chip-tool", { type: "button", onclick: () => runTool("brief", [doc.id]) }, icon("brief"), "Make a brief")));
  $("#messages").append(card);
  if (!state.busy) bringUp(card);
}

$("#paste").addEventListener("click", () => {
  const title = el("input", { type: "text", maxlength: "100", placeholder: "For example: Meeting notes" });
  const text = el("textarea", { rows: "9", required: true, maxlength: "400000", placeholder: "Paste an article, an email or your notes" });
  const save = el("button.btn", { type: "submit" }, "Add to library");
  const form = el("form.field-form", { onsubmit: async (e) => {
    e.preventDefault();
    save.disabled = true;
    try {
      const doc = await api.addText(title.value, text.value);
      dialog.close();
      state.docs.unshift(doc);
      refresh();
    } catch (error) {
      save.disabled = false;
      toast(error.message);
    }
  } }, el("label.field", {}, el("span", {}, "Title"), title), el("label.field", {}, el("span", {}, "Text"), text), el("div.modal-actions", {}, save));
  const dialog = openDialog({ title: "Add text", body: form });
  text.focus();
});
