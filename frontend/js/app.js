// DocuMind workspace: document library, chat and source viewer.
import { api } from "./api.js";
import { ask, loadChats, offerWrittenAnswers, openChat, setBusy, showEmpty } from "./chat.js";
import { loadAccount, refresh, showTab } from "./library.js";
import { openDocument } from "./source.js";
import { isReady, isWide, state } from "./state.js";
import "./tools.js";
import { $ } from "./ui.js";

setBusy(false);
const [health] = await Promise.all([api.health().catch(() => null), refresh(), loadAccount()]);
state.health = health;
$("#file").accept = (health?.supported_extensions || []).join(",");
if (health) {
  $("#drop small").textContent = `Up to ${health.max_upload_mb} MB and ${health.max_pages} pages each`;
  $("#dropping small").textContent += `. Up to ${health.max_pages} pages, or ${health.max_scanned_pages} scanned ones`;
}
offerWrittenAnswers();
loadChats();

const params = new URLSearchParams(location.search);
const first = state.docs.find((d) => d.filename === params.get("doc")) || state.docs.find(isReady);
if (params.get("chat") && await openChat(params.get("chat"))) {
  showTab("chats");
} else if (params.get("q")) {
  history.replaceState(null, "", "/app");
  ask(params.get("q"));
} else {
  showEmpty();
  if (first && isWide()) openDocument(first.id, { quiet: true });
}
if (matchMedia("(hover: hover)").matches) $("#question").focus({ preventScroll: true });
