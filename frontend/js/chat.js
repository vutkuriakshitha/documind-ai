// The conversation: questions, answers with their evidence, and saved chats.
import { api } from "./api.js";
import { addChartToggles } from "./charts.js";
import { AnswerStream, renderMarkdown } from "./markdown.js";
import { renderResult } from "./results.js";
import { openCitation, setDrawer, showEvidence, viewer } from "./source.js";
import { inProgress, isPhone, isWide, state } from "./state.js";
import { $, askText, copyText, el, icon, openDialog, openMenu, placeOf, reducedMotion, timeAgo, toast, wait } from "./ui.js";

const thread = $("#thread"), messages = $("#messages");
const MATCH = { high: "Strong match", medium: "Partial match", low: "Weak match" };

/** Put the newest question at the top of the chat, so its answer reads downwards from there. */
export function bringUp(node) {
  const top = node.offsetTop - thread.offsetTop; // unlike a bounding box, not affected by the entrance animation
  messages.style.minHeight = `${top + thread.clientHeight - 20}px`;
  thread.scrollTo({ top: top - 20, behavior: reducedMotion() ? "auto" : "smooth" });
}

export async function showEmpty() {
  const scoped = state.scope.length === 1 && state.docs.find((d) => d.id === state.scope[0]);
  const suggestions = await api.suggestions(scoped?.id, 4).catch(() => []);
  if ($(".you, .ready", messages)) return;
  const anyDocs = state.docs.length > 0;
  messages.replaceChildren(el("div.empty", {},
    el("h2", {}, scoped ? `Ask about ${scoped.title || scoped.filename}` : anyDocs ? "What do you want to know?" : "Start with a document"),
    el("p", {}, anyDocs ? "Ask in plain language. Each answer shows the exact sentence, table row or chart it came from." : "Upload a PDF, scan, image, Word file, slide deck or spreadsheet, then ask about it."),
    suggestions.length > 0 && el("div.asks", {}, suggestions.map((s, i) => el("button.ask", { type: "button", style: { "--i": i }, onclick: () => ask(s.question, [s.doc_id]) },
      el("b", {}, s.question), el("small", {}, icon("library"), el("span", {}, s.filename)))))));
}

// ------------------------------------------------------------------ one question and its answer
/** Add a question to the chat, with a place for the answer. Used by questions and by the tools. */
export function begin(question, doing) {
  $(".empty", messages)?.remove();
  const status = el("span", {}, doing), thinking = el("div.thinking", {}, el("i.mini"), status);
  const node = el("article.reply", { "aria-label": "Answer" }, thinking), asked = el("div.you", {}, question);
  const controller = new AbortController();
  messages.append(asked, node);
  if (!state.chat) renderChatBar(question);
  bringUp(asked);
  if (isPhone()) setDrawer("library", false);
  state.busy = { stop: () => controller.abort() };
  setBusy(true);
  return { asked, node, status, thinking, controller, reply: { node, sources: [], citations: [], claims: {} } };
}
export function finishExchange({ thinking }) {
  thinking.remove();
  state.busy = null;
  setBusy(false);
}
export function showProblem({ node, asked }, message, again) {
  node.replaceChildren(el("div.error", { role: "alert" }, message,
    el("button.quiet", { type: "button", onclick: () => { asked.remove(); node.remove(); again(); } }, icon("retry"), "Try again")));
}
const labels = (reply) => (n) => {
  const s = reply.sources[n - 1];
  return s ? `Source ${n}: ${s.filename}${s.page ? `, ${placeOf(s)}` : ""}` : `Source ${n}`;
};

/** Files that a question should wait for, so that it isn't answered from half a library. */
const stillReading = (docIds) => [...state.pending.values(), ...state.docs].filter((d) => inProgress(d) && (!docIds.length || docIds.includes(d.id)));

/** Ask about the chosen documents, or about particular ones for a question that was suggested for them. */
export async function ask(question, docIds = state.scope) {
  question = question.trim();
  if (!question || state.busy) return;
  const exchange = begin(question, "Searching your documents");
  const { node, status, thinking, controller, reply } = exchange;
  const answer = el("div.answer");
  const stream = new AnswerStream(answer, { instant: reducedMotion(), label: labels(reply), onCite: (n, claim) => openCitation(reply, n, claim) });
  state.busy.stop = () => { controller.abort(); stream.finished = true; stream.finish(); };
  let done = null, failed = null;
  for (let files; !controller.signal.aborted && (files = stillReading(docIds)).length; await wait(250)) {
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
    await api.ask({ question, docIds, chatId: state.chat?.id, written: state.written }, (event) => {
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
  finishExchange(exchange);
  if (failed || (!done && !stream.text)) return showProblem(exchange, failed || "Stopped before an answer was written.", () => ask(question, docIds));
  if (!done) return;
  finishReply(reply, done);
  saved(done.chat_id, question);
  // On a wide screen the first source opens by itself, so the evidence is always in view.
  if (isWide() && done.citations.length) $(".cite", answer)?.click();
}

/** Everything under an answer: sources, how well they match, actions and what to ask next. */
function finishReply(reply, done, { rating = 0, live = true } = {}) {
  reply.sources = done.sources;
  reply.citations = done.citations;
  const cited = done.citations.map((n) => reply.sources[n - 1]).filter(Boolean);
  addChartToggles($(".answer", reply.node));
  if (cited.length) {
    reply.node.append(el("div.sources", {}, cited.map((s, i) => el("button.src", { type: "button", data: { n: s.n }, style: { "--i": i }, onclick: () => openCitation(reply, s.n, claimFor(reply, s.n)) },
      el("span.n", {}, String(s.n)), el("span.name", {}, s.filename), s.page && el("span.where", {}, placeOf(s))))));
    const why = el("div.why", {}, el("div", {}, el("ul", {}, cited.filter((s) => s.explanation).map(explain))));
    const toggle = el("button.quiet", { type: "button", "aria-expanded": "false", onclick: () => {
      const open = why.classList.toggle("show");
      toggle.setAttribute("aria-expanded", String(open));
      setTimeout(() => open && why.scrollIntoView({ block: "nearest", behavior: reducedMotion() ? "auto" : "smooth" }), 300);
    } }, "Why these", icon("down"));
    const refs = cited.map((s) => `[${s.n}] ${s.filename}${s.page ? `, ${placeOf(s)}` : ""}`).join("\n");
    reply.node.append(el("div.reply-foot", {},
      el("span.match", { data: { level: done.confidence_label }, title: "How closely the cited passages match your question" }, el("i", {}, el("b")), MATCH[done.confidence_label]), toggle,
      el("button.quiet", { type: "button", onclick: (e) => copyText(`${done.answer.replaceAll("**", "")}\n\n${refs}`, e.currentTarget) }, icon("copy"), "Copy"),
      readAloud(done.answer), rate(done.message_id, rating)), why);
  }
  for (const note of [...(done.notes || []), ...(done.mode === "llm" ? ["Written by a language model from the passages above. Check the numbers before you rely on them."] : [])]) reply.node.append(el("p.note", {}, note));
  if (live && done.follow_ups?.length) {
    $(".follow-ups", messages)?.remove(); // only the newest answer offers them
    reply.node.append(el("div.follow-ups", {}, el("span", {}, "Ask next"), done.follow_ups.map((q) => el("button.chip", { type: "button", onclick: () => ask(q) }, q))));
  }
}

function readAloud(text) {
  if (!("speechSynthesis" in window)) return null;
  const button = el("button.quiet.icon-only", { type: "button", "aria-label": "Read aloud", title: "Read aloud", onclick: () => {
    if (speechSynthesis.speaking) {
      speechSynthesis.cancel();
      if (button.classList.contains("on")) return;
    }
    const speech = new SpeechSynthesisUtterance(text.replace(/\[\d+\]|\*\*|^\s*\|[\s|:-]+\|\s*$/gm, "").replace(/\s*\|\s*/g, ", "));
    speech.onend = speech.onerror = () => { button.classList.remove("on"); button.replaceChildren(icon("speaker")); };
    button.classList.add("on");
    button.replaceChildren(icon("stop"));
    speechSynthesis.speak(speech);
  } }, icon("speaker"));
  return button;
}

function rate(messageId, rating) {
  if (!messageId) return null;
  const buttons = [["thumbup", 1, "Good answer"], ["thumbdown", -1, "Bad answer"]].map(([name, value, label]) =>
    el("button.quiet.icon-only", { type: "button", "aria-label": label, title: label, "aria-pressed": String(rating === value), onclick: async () => {
      rating = rating === value ? 0 : value;
      buttons.forEach((b, i) => b.setAttribute("aria-pressed", String(rating === [1, -1][i])));
      await api.rate(messageId, rating).catch((e) => toast(e.message));
    } }, icon(name)));
  return buttons;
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

/** A tool's result in the chat. */
export function showResult(reply, result, { chatId, title, onAgain } = {}) {
  reply.sources = result.sources;
  reply.citations = result.sources.map((s) => s.n);
  const root = el("div");
  reply.node.append(root);
  renderResult(root, result, { label: labels(reply), onCite: (n, claim) => openCitation(reply, n, claim), onAgain, onAsk: (q) => {
    const ids = state.docs.filter((d) => result.documents.includes(d.filename)).map((d) => d.id);
    ask(q, ids);
  } });
  if (chatId) saved(chatId, title);
}

// ------------------------------------------------------------------ saved chats
function saved(chatId, question) {
  if (!chatId) return;
  if (state.chat?.id !== chatId) state.chat = { id: chatId, title: question, share: null };
  history.replaceState(null, "", `/app?chat=${chatId}`);
  renderChatBar();
  loadChats();
}

/** The bar appears with the first question; its actions follow once the chat is saved. */
function renderChatBar(title = state.chat?.title) {
  $("#chat-bar").hidden = !title;
  $("#chat-title").textContent = title || "";
  $("#chat-share").hidden = $("#chat-more").hidden = !state.chat;
}

export async function loadChats() {
  state.chats = await api.chats().catch(() => state.chats);
  const open = state.chats.find((c) => c.id === state.chat?.id);
  if (open) {
    state.chat = open;
    renderChatBar();
  }
  renderChats();
}

export function renderChats() {
  const needle = $("#find-chat").value.trim().toLowerCase();
  const shown = state.chats.filter((c) => !needle || c.title.toLowerCase().includes(needle));
  const midnight = new Date().setHours(0, 0, 0, 0) / 1000;
  const groups = [["Today", shown.filter((c) => c.updated_at >= midnight)], ["Earlier", shown.filter((c) => c.updated_at < midnight)]];
  $("#chats").replaceChildren(...(shown.length ? groups.filter(([, c]) => c.length).flatMap(([label, chats]) => [el("div.group", {}, el("span", {}, label)), ...chats.map((c) => {
    const more = el("button.icon-btn.row-more", { type: "button", "aria-label": `Actions for ${c.title}`, "aria-haspopup": "menu", "aria-expanded": "false", onclick: () => openMenu(more, chatActions(c), { align: "right" }) }, icon("dots"));
    return el("div.chat-row", { class: c.id === state.chat?.id ? "open" : "" }, el("button.chat-main", { type: "button", onclick: () => openChat(c.id) },
      el("span.doc-name", {}, c.title), el("span.doc-meta", {}, timeAgo(c.updated_at), c.share && ", shared")), more);
  })]) : [el("p.none", {}, needle ? `No chat matches "${needle}".` : "Your questions and answers are saved here.")]));
}
$("#find-chat").addEventListener("input", renderChats);

const chatActions = (chat) => [
  { label: "Rename", icon: "edit", run: async () => {
    const title = await askText({ title: "Rename chat", label: "Title", value: chat.title, maxlength: 70 });
    if (title) await api.renameChat(chat.id, title).then(loadChats, (e) => toast(e.message));
  } },
  { label: "Share", icon: "share", run: () => shareChat(chat) },
  { label: "Download", icon: "download", href: api.exportUrl(chat.id) },
  null,
  { label: "Delete", icon: "trash", danger: true, run: () => {
    const dialog = openDialog({ title: "Delete this chat?", note: chat.title, body: el("div", {}, chat.share && el("p", {}, "Its public link stops working too."),
      el("div.modal-actions", {}, el("button.btn.btn-quiet", { type: "button", onclick: () => dialog.close() }, "Keep it"), el("button.btn.btn-danger", { type: "button", onclick: async () => {
        dialog.close();
        await api.removeChat(chat.id).catch((e) => toast(e.message));
        if (state.chat?.id === chat.id) newChat();
        loadChats();
      } }, "Delete"))) });
  } },
];
$("#chat-more").addEventListener("click", () => openMenu($("#chat-more"), chatActions(state.chat), { align: "right" }));
$("#chat-share").addEventListener("click", () => shareChat(state.chat));

function shareChat(chat) {
  if (state.me.accounts && !state.me.user) {
    return openDialog({ title: "Share this chat", body: el("div", {}, el("p", {}, "Public links belong to an account, so that you can always turn them off again. Signing up is free and keeps this chat."),
      el("div.modal-actions", {}, el("a.btn.btn-quiet", { href: "/login" }, "Log in"), el("a.btn", { href: "/signup" }, "Sign up"))) });
  }
  const body = el("div");
  const dialog = openDialog({ title: "Share this chat", note: chat.title, body });
  const create = async () => {
    try {
      chat.share = (await api.shareChat(chat.id)).token;
      loadChats();
      draw(true);
    } catch (error) {
      toast(error.message);
    }
  };
  const draw = (fresh) => {
    if (!chat.share) {
      return body.replaceChildren(el("p", {}, "Anyone with the link can read the questions, the answers and the passages they quote. They can't open your documents. Messages you add later stay private."),
        el("div.modal-actions", {}, el("button.btn", { type: "button", onclick: create }, "Create link")));
    }
    const link = `${location.origin}/s/${chat.share}`;
    const input = el("input", { type: "text", readonly: true, value: link, "aria-label": "Public link", onfocus: () => input.select() });
    body.replaceChildren(el("div.link-row", {}, input, el("button.btn", { type: "button", onclick: (e) => copyText(link, e.currentTarget) }, icon("copy"), "Copy")),
      el("p.note", {}, fresh ? "The link is ready. It shows this chat as it is now." : "The link shows the chat as it was when you last shared it."),
      el("div.modal-actions", {}, el("button.quiet.danger", { type: "button", onclick: async () => { await api.unshareChat(chat.id).catch(() => {}); chat.share = null; loadChats(); dialog.close(); toast("The link no longer works."); } }, "Stop sharing"),
        !fresh && el("button.btn.btn-quiet", { type: "button", onclick: create }, "Update link"), el("a.btn.btn-quiet", { href: link, target: "_blank", rel: "noopener" }, "Open")));
  };
  draw(false);
}

export async function openChat(id) {
  let chat;
  try {
    chat = await api.chat(id);
  } catch (error) {
    history.replaceState(null, "", "/app");
    toast(error.status === 404 ? "That chat no longer exists." : error.message);
    return false;
  }
  state.busy?.stop();
  state.chat = chat;
  history.replaceState(null, "", `/app?chat=${id}`);
  messages.replaceChildren();
  messages.style.minHeight = "";
  showEvidence(null);
  for (const m of chat.messages) {
    const node = el("article.reply", { "aria-label": "Answer" }), reply = { node, sources: m.reply.sources || [], citations: [], claims: {} };
    messages.append(el("div.you", {}, m.question), node);
    if (m.reply.tool) {
      showResult(reply, m.reply);
      continue;
    }
    const answer = el("div.answer");
    node.append(answer);
    renderMarkdown(answer, m.reply.answer, { label: labels(reply), onCite: (n, claim) => openCitation(reply, n, claim) });
    finishReply(reply, { ...m.reply, message_id: m.id }, { rating: m.rating, live: m === chat.messages.at(-1) });
  }
  thread.scrollTop = thread.scrollHeight;
  renderChatBar();
  renderChats();
  if (isPhone()) setDrawer("library", false);
  return true;
}

export function newChat() {
  state.busy?.stop();
  speechSynthesis?.cancel();
  state.chat = null;
  history.replaceState(null, "", "/app");
  messages.replaceChildren();
  messages.style.minHeight = "";
  showEvidence(null);
  viewer.clear();
  renderChatBar();
  renderChats();
  showEmpty();
  box.focus({ preventScroll: true });
}
$("#new-chat").addEventListener("click", () => { newChat(); setDrawer("library", false); });

// ------------------------------------------------------------------ composer
const box = $("#question");
const grow = () => { box.style.height = "auto"; box.style.height = `${Math.min(box.scrollHeight, 180)}px`; };
export function setBusy(busy) {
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
addEventListener("keydown", (e) => { // "/" goes to the question box
  if (e.key !== "/" || e.ctrlKey || e.metaKey || e.target.closest?.("input, textarea, select, dialog")) return;
  e.preventDefault();
  box.focus();
});

// Speaking a question, in browsers that can listen.
const Listener = window.SpeechRecognition || window.webkitSpeechRecognition;
if (Listener) {
  const mic = $("#mic");
  mic.hidden = false;
  let listening = null;
  mic.addEventListener("click", () => {
    if (listening) return listening.stop();
    const before = box.value ? `${box.value.trimEnd()} ` : "";
    listening = new Listener();
    listening.lang = navigator.language || "en";
    listening.interimResults = true;
    listening.onresult = (e) => {
      box.value = before + [...e.results].map((r) => r[0].transcript).join("");
      grow();
      setBusy(false);
    };
    listening.onerror = (e) => { if (e.error !== "aborted" && e.error !== "no-speech") toast(e.error === "not-allowed" ? "Allow the microphone for this site to speak a question." : "Your browser couldn't listen just now."); };
    listening.onend = () => { listening = null; mic.classList.remove("on"); mic.setAttribute("aria-pressed", "false"); box.focus(); };
    listening.start();
    mic.classList.add("on");
    mic.setAttribute("aria-pressed", "true");
  });
}

/** Choosing between quoted and written answers, when the server has a language model. */
export function offerWrittenAnswers() {
  const button = $("#written");
  button.hidden = !state.health?.written_answers;
  const draw = () => {
    button.setAttribute("aria-pressed", String(state.written));
    button.title = state.written ? "A language model writes the answer from your passages" : "Answers quote your documents word for word";
    $("span", button).textContent = state.written ? "Written" : "Quoted";
  };
  button.addEventListener("click", () => { state.written = !state.written; localStorage.setItem("documind-written", state.written ? "yes" : "no"); draw(); });
  draw();
}
