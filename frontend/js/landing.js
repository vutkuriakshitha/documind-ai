// Landing page: scroll effects, and product demos that replay answers recorded from DocuMind itself.
import { startHero } from "./hero.js";
import { AnswerStream } from "./markdown.js";
import { renderResult } from "./results.js";
import "./site.js";
import { $, $$, el, icon, openPanel, placeOf, reducedMotion, wait } from "./ui.js";
import { DocViewer } from "./viewer.js";

document.documentElement.classList.add("js");
startHero($("#hero"), $("#hero-toggle"));

// ------------------------------------------------------------------ reveal on scroll
const revealer = new IntersectionObserver((entries) => {
  entries.filter((e) => e.isIntersecting).forEach((entry, i) => {
    entry.target.style.setProperty("--delay", `${i * 0.08}s`);
    entry.target.classList.add("seen");
    revealer.unobserve(entry.target);
  });
}, { rootMargin: "0px 0px -12% 0px", threshold: 0.08 });
$$("[data-reveal]").forEach((node) => revealer.observe(node));

/** Calls onChange(true) while the node is on screen. */
function whileVisible(node, onChange, threshold = 0.35) {
  new IntersectionObserver(([entry]) => onChange(entry.isIntersecting), { threshold }).observe(node);
}

// ------------------------------------------------------------------ the line that draws itself
{
  const flow = $("#journey"), svg = $(".journey-line", flow), tip = $(".tip", flow);
  const ink = $(".ink", flow), track = $(".track", flow);
  const stops = $$(".stop", flow);
  let marks = [], marksTop = 0, total = 0, vertical = false, drawn = 0, frame = null;

  const layout = () => {
    const base = flow.getBoundingClientRect();
    const points = stops.map((stop) => {
      const box = $(".node", stop).getBoundingClientRect();
      return { x: box.left + box.width / 2 - base.left, y: box.top + box.height / 2 - base.top };
    });
    vertical = Math.abs(points[0].x - points[1].x) < 4;
    marksTop = points[0].y;
    if (vertical) points.push({ x: points.at(-1).x, y: base.height });
    svg.setAttribute("viewBox", `0 0 ${base.width} ${base.height}`);
    let d = `M${points[0].x} ${points[0].y}`;
    marks = [0];
    for (let i = 1; i < points.length; i++) {
      const [a, b] = [points[i - 1], points[i]];
      const half = (b.x - a.x) / 2;
      d += vertical ? `L${b.x} ${b.y}` : `C${a.x + half} ${a.y} ${b.x - half} ${b.y} ${b.x} ${b.y}`;
      track.setAttribute("d", d);
      marks.push(track.getTotalLength());
    }
    ink.setAttribute("d", d);
    total = marks.at(-1);
    ink.style.strokeDasharray = total;
    draw();
  };
  const goal = () => {
    if (reducedMotion()) return 1;
    const box = flow.getBoundingClientRect();
    const p = vertical ? (innerHeight * 0.66 - box.top) / box.height : (innerHeight * 0.96 - box.top - marksTop) / (innerHeight * 0.3);
    return Math.min(1, Math.max(0, p));
  };
  const draw = () => {
    const length = drawn * total;
    ink.style.strokeDashoffset = total - length;
    const at = ink.getPointAtLength(length);
    tip.setAttribute("cx", at.x);
    tip.setAttribute("cy", at.y);
    tip.style.opacity = drawn > 0.004 && drawn < 0.996 ? 1 : 0;
    stops.forEach((stop, i) => stop.classList.toggle("on", drawn > 0.002 && length >= marks[i] - 6));
  };
  const step = () => {
    const to = goal();
    // The pen eases towards the scroll position at a limited speed, so the line is always seen drawing.
    drawn += Math.max(-0.02, Math.min(0.014, (to - drawn) * 0.12));
    if (Math.abs(to - drawn) < 0.001 || reducedMotion()) drawn = to;
    draw();
    frame = drawn === to ? null : requestAnimationFrame(step);
  };
  const wake = () => { frame ??= requestAnimationFrame(step); };
  addEventListener("scroll", wake, { passive: true });
  new ResizeObserver(() => { layout(); wake(); }).observe(flow);
  document.fonts.ready.then(() => { layout(); wake(); });
}

// ------------------------------------------------------------------ live processing
{
  const root = $("#live");
  const FILES = [
    { name: "clinical_trial_report.pdf", type: "PDF", kind: "pdf", meta: "3 pages, 1 table, 1 figure", details: ["Uploading", "Page 1 of 3", "Page 3 of 3 (scan, running OCR)", "Lifting out tables and figures", "Indexing passages"] },
    { name: "quarterly_review.pptx", type: "PPTX", kind: "pptx", meta: "4 slides, 1 table, 1 figure", details: ["Uploading", "Reading pages", "Reading pages", "Lifting out tables and figures", "Indexing passages"] },
  ];
  const STAGE = [0, 1, 1, 2, 3]; // which of the four stages each detail belongs to
  const rows = FILES.map((file) => {
    const meta = el("span.doc-meta", {}, file.meta);
    const steps = ["Upload", "Read", "Extract", "Index"].map((s) => el("li", {}, el("i.dot"), s));
    const bar = el("div.bar", {}, el("i"));
    const panel = el("div.stages", {}, bar, el("ol.steps", {}, steps));
    const node = el("div.doc.busy", {}, el("div.doc-main", {}, el("span.glyph", { data: { kind: file.kind } }, el("em", {}, file.type)), el("span.doc-text", {}, el("span.doc-name", {}, file.name), meta)), panel);
    return { file, node, set(k) {
      const done = k >= STAGE.length;
      node.classList.toggle("busy", !done);
      panel.hidden = done;
      meta.textContent = done ? file.meta : file.details[k];
      bar.style.setProperty("--p", (k + 1) / (STAGE.length + 0.6));
      steps.forEach((s, i) => {
        s.classList.toggle("past", i < STAGE[k]);
        s.classList.toggle("now", i === STAGE[k]);
      });
      node.classList.toggle("done-now", done);
    } };
  });
  root.append(rows[0].node);
  let visible = false, running = false;
  const play = async () => {
    if (running) return;
    running = true;
    for (let n = 0; visible; n++) {
      const row = rows[n % rows.length];
      row.set(0);
      row.node.classList.remove("enter");
      root.prepend(row.node);
      void row.node.offsetWidth;
      row.node.classList.add("enter");
      for (let k = 0; k <= STAGE.length && visible; k++) {
        row.set(k);
        await wait(k === STAGE.length ? 1900 : 850);
      }
      row.set(STAGE.length);
    }
    running = false;
  };
  rows.forEach((r, i) => r.set(i ? STAGE.length : 3));
  if (!reducedMotion()) whileVisible(root, (on) => { visible = on; if (on) play(); });
}

// ------------------------------------------------------------------ recorded product demos
const demo = await (await fetch("/static/demo.json")).json();
/** The viewer from the app, reading recorded documents instead of the API. */
const recorded = {
  view: async (name) => demo.docs[name],
  locate: async (place) => place,
  pageUrl: (name, page) => `/static/img/pages/${demo.docs[name].images[page - 1]}`,
  figureUrl: (file) => `/static/img/pages/${file}`,
};
function framedViewer(frame) {
  const name = $(".frame-name", frame), page = $(".frame-page", frame);
  const viewer = new DocViewer($(".frame-view", frame), recorded, {
    onPage(n, count) {
      name.textContent = viewer.doc.filename;
      page.textContent = viewer.doc.view === "flow" && !viewer.doc.slides ? "" : `${viewer.doc.slides ? "Slide" : "Page"} ${n} of ${count}`;
    },
  });
  return viewer;
}

// Evidence showcase: one claim for each kind of source. It advances by itself until someone takes over.
{
  const root = $("#proof"), list = $(".proof-list", root);
  const viewer = framedViewer($(".proof-frame", root));
  const COPY = {
    text: ["From a sentence", "Glucora 20 mg cut HbA1c by a mean of 1.6 points."],
    table: ["From a table row", "Body weight fell by 3.9 kg at the higher dose."],
    figure: ["From a bar in a chart", "The 20 mg arm shows the largest drop, 1.6%."],
    ocr: ["From a scanned page", "Nausea was reported by 12% of patients."],
  };
  const STAY = 5200;
  let auto = !reducedMotion(), timer = null, current = -1, visible = false;
  const buttons = demo.proof.map((item, i) => {
    const [kind, text] = COPY[item.kind];
    const button = el("button.claim", { type: "button", "aria-pressed": "false", onclick: () => { auto = false; show(i); } },
      el("small", {}, kind), el("b", {}, text), el("span.cite", {}, String(i + 1)), el("i.left", { style: { "--stay": `${STAY}ms` } }));
    list.append(button);
    return button;
  });
  function show(i) {
    clearTimeout(timer);
    current = i;
    buttons.forEach((b, k) => {
      b.classList.toggle("on", k === i);
      b.classList.toggle("auto", auto);
      b.setAttribute("aria-pressed", String(k === i));
    });
    const item = demo.proof[i];
    viewer.show(item.filename, item.place);
    if (auto && visible) timer = setTimeout(() => show((current + 1) % buttons.length), STAY);
  }
  whileVisible(root, (on) => {
    visible = on;
    clearTimeout(timer);
    if (on && (current < 0 || auto)) show(Math.max(0, current));
  }, 0.3);
}

/** Arrow keys, Home and End move between the tabs of one row. */
function tabKeys(tabs, select) {
  tabs.forEach((tab, i) => tab.addEventListener("keydown", (e) => {
    const to = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    select(tabs[(to + tabs.length) % tabs.length], true);
  }));
}
/** Mark one tab as chosen, and bring it into view when the row scrolls. */
function markTab(tabs, chosen, focus) {
  for (const tab of tabs) {
    tab.setAttribute("aria-selected", String(tab === chosen));
    tab.tabIndex = tab === chosen ? 0 : -1;
  }
  if (focus) chosen.focus();
  const strip = chosen.parentElement;
  strip.scrollTo({ left: chosen.offsetLeft - (strip.clientWidth - chosen.offsetWidth) / 2, behavior: "smooth" });
}

// Document tools: results recorded from the real tools, shown with the same code as in the app.
{
  const TEXT = {
    brief: "A page to read before the meeting: key points, main numbers and dates.",
    compare: "Two to four documents side by side, on whatever you name.",
    extract: "Name the details you need and get one row for each file.",
    timeline: "Every date in every file, in order.",
    quiz: "Questions made from the facts in a document. Try it.",
    flashcards: "Cards to learn from. Press one to turn it over.",
    privacy: "Finds emails, phone, card, bank and ID numbers before you share a file.",
  };
  const tabs = $$(".dock [role=tab]"), panel = $("#tool-stage"), root = $("#stage-result");
  const select = (tab, focus = false) => {
    const result = demo.tools[tab.dataset.tool];
    markTab(tabs, tab, focus);
    panel.setAttribute("aria-labelledby", tab.id);
    $("#stage-text").textContent = TEXT[result.tool];
    $("#stage-files").replaceChildren(...result.documents.map((name) => el("span.file", {}, name)));
    renderResult(root, result, { label: (n) => `Source ${n}: ${result.sources[n - 1].filename}`, onAsk: (q) => { location.href = `/app?q=${encodeURIComponent(q)}`; } });
    root.parentElement.scrollTop = 0;
  };
  tabs.forEach((tab) => tab.addEventListener("click", () => select(tab)));
  tabKeys(tabs, select);
  root.addEventListener("click", (e) => { // a source number shows its passage
    const cite = e.target.closest(".cite"), result = demo.tools[tabs.find((t) => t.tabIndex === 0).dataset.tool];
    const s = cite && result.sources[cite.dataset.n - 1];
    if (s) openPanel(cite, el("figure.passage", {}, el("blockquote", {}, s.text), el("figcaption", {}, s.filename, s.page ? `, ${placeOf(s)}` : "")), { label: `Source ${s.n}` });
  });
  tabs.forEach((t) => { t.tabIndex = t === tabs[0] ? 0 : -1; t.setAttribute("aria-selected", String(t === tabs[0])); });
  const starter = new IntersectionObserver(([entry]) => {
    if (!entry.isIntersecting) return;
    starter.disconnect();
    select(tabs[0]);
  }, { threshold: 0.15 });
  starter.observe(panel);
}

// Use cases
{
  const USES = {
    education: { title: "Course material students can question", text: "Handbooks, lecture slides and past papers become a study partner that points back to the right section." },
    healthcare: { title: "Clinical detail without the page hunt", text: "Find outcomes, doses and adverse events in trial reports, including pages that only exist as scans." },
    research: { title: "Findings, methods and limits, sourced", text: "Ask across papers with multi-column layouts, tables and figures, then check each claim in the original." },
    enterprise: { title: "Board decks and policies that answer back", text: "Pull a figure from slide 3 or a rule from the handbook, and share it with its source attached." },
  };
  const tabs = $$('.tabs [role="tab"]'), pill = $(".tab-pill"), copy = $(".use-copy"), chat = $(".use-chat"), panel = $("#use-panel");
  const viewer = framedViewer($(".use-source"));
  let turn = 0, current = null;

  const movePill = () => {
    const tab = tabs.find((t) => t.dataset.use === current);
    if (!tab) return;
    pill.style.width = `${tab.offsetWidth}px`;
    pill.style.transform = `translateX(${tab.offsetLeft}px)`;
  };
  async function ask(item, chips, index) {
    const mine = ++turn;
    chips.forEach((c, i) => c.classList.toggle("on", i === index));
    const answer = el("div.answer");
    chat.replaceChildren(el("div.you", {}, item.question), answer);
    chat.scrollTop = 0;
    const open = (n) => {
      if (mine !== turn) return;
      for (const node of $$(".cite, .src", chat)) node.classList.toggle("on", node.dataset.n === String(n));
      viewer.show(item.filename, item.places[n]);
    };
    const label = (n) => {
      const s = item.sources.find((x) => x.n === n);
      return s ? `Source ${n}: ${s.filename}${s.page ? `, ${placeOf(s)}` : ""}` : `Source ${n}`;
    };
    if (viewer.doc?.id !== item.filename) viewer.open(item.filename);
    if (!reducedMotion()) await wait(520);
    if (mine !== turn) return;
    const stream = new AnswerStream(answer, { instant: reducedMotion(), label, onCite: open });
    stream.text = item.answer;
    await stream.end();
    if (mine !== turn) return;
    chat.append(el("div.srcs", {}, item.sources.map((s) => el("button.src", { type: "button", data: { n: String(s.n) }, onclick: () => open(s.n) },
      el("span.n", {}, String(s.n)), el("span.name", {}, s.filename), s.page && el("span.where", {}, placeOf(s))))));
    open(item.sources[0].n);
  }
  function select(use, focus = false) {
    current = use;
    const chosen = tabs.find((t) => t.dataset.use === use);
    markTab(tabs, chosen, focus);
    panel.setAttribute("aria-labelledby", chosen.id);
    movePill();
    const items = demo.answers[use];
    const more = el("a.more", {}, "Ask it in the app", icon("arrow"));
    const link = (item) => { more.href = `/app?q=${encodeURIComponent(item.question)}`; };
    const chips = items.map((item, i) => el("button.q-chip", { type: "button", onclick: () => { link(item); ask(item, chips, i); } }, item.question));
    copy.classList.remove("swap");
    copy.replaceChildren(el("h3", {}, USES[use].title), el("p", {}, USES[use].text), el("div.chips", {}, chips), more);
    void copy.offsetWidth;
    copy.classList.add("swap");
    link(items[0]);
    ask(items[0], chips, 0);
  }
  tabs.forEach((tab) => tab.addEventListener("click", () => select(tab.dataset.use)));
  tabKeys(tabs, (tab) => select(tab.dataset.use, true));
  new ResizeObserver(movePill).observe($(".tabs"));
  document.fonts.ready.then(movePill);
  tabs[0].setAttribute("aria-selected", "true");
  current = "education";
  movePill();
  const starter = new IntersectionObserver(([entry]) => {
    if (!entry.isIntersecting) return;
    starter.disconnect();
    select(current);
  }, { threshold: 0.2 });
  starter.observe(panel);
}
