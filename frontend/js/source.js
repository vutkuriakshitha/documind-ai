// Drawers for small screens, and the source viewer with its evidence panel.
import { api } from "./api.js";
import { isWide, state } from "./state.js";
import { $, el, placeOf, toast } from "./ui.js";
import { DocViewer } from "./viewer.js";

// ------------------------------------------------------------------ drawers
export function setDrawer(name, open) {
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
addEventListener("keydown", (e) => e.key === "Escape" && !document.querySelector("dialog[open]") && closeDrawers());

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

// ------------------------------------------------------------------ source viewer
export const viewer = new DocViewer($("#viewer"), api, {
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

export function openDocument(id, { quiet = false } = {}) {
  showEvidence(null);
  if (!quiet) setDrawer("source", true);
  return viewer.open(id);
}
export function closeSource() {
  viewer.close();
  showEvidence(null);
  $("#source-name").textContent = "Source";
  $("#source-meta").textContent = "Nothing open yet";
  setDrawer("source", false);
}

/** Open the page a citation points to and highlight what supports `claim`. */
export async function openCitation(reply, n, claim) {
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

export function showEvidence(current) {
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
