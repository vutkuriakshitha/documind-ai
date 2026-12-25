// Small DOM helpers shared by every page.
export const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
export const $ = (selector, root = document) => root.querySelector(selector);
export const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `/static/img/icons.svg#${name}`);
  svg.append(use);
  return svg;
}

/** el("button.btn", {type: "button", onclick}, "Label", child) */
export function el(spec, props = {}, ...children) {
  const [tag, ...classes] = spec.split(".");
  const node = document.createElement(tag || "div");
  if (classes.length) node.className = classes.join(" ");
  for (const [key, value] of Object.entries(props || {})) {
    if (value == null || value === false) continue;
    if (key === "style" && typeof value === "object") {
      for (const [k, v] of Object.entries(value)) node.style.setProperty(k, v);
    } else if (key === "class") node.classList.add(...value.split(" ").filter(Boolean));
    else if (key === "data") Object.assign(node.dataset, value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node && key !== "list" && typeof value !== "string") node[key] = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter(Boolean));
  return node;
}

export const squash = (text) => text.split(/\s+/).filter(Boolean).join(" ");
export const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** "page 3", "slide 2" or "" for a cited source. */
export function placeOf(source) {
  if (!source.page) return "";
  return `${/\.pptx$/i.test(source.filename) ? "slide" : "page"} ${source.page}`;
}

export const plural = (n, word) => `${n.toLocaleString("en")} ${word}${n === 1 ? "" : "s"}`;
export const sizeOf = (bytes) => (bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1048576).toFixed(1)} MB`);

/** "just now", "12 min ago", "yesterday", "3 Mar" */
export function timeAgo(seconds) {
  const minutes = (Date.now() / 1000 - seconds) / 60;
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${Math.floor(minutes)} min ago`;
  const date = new Date(seconds * 1000), today = new Date();
  const days = Math.round((new Date(today.toDateString()) - new Date(date.toDateString())) / 86400000);
  if (days === 0) return date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  if (days === 1) return "yesterday";
  return date.toLocaleDateString([], { day: "numeric", month: "short", ...(date.getFullYear() !== today.getFullYear() && { year: "numeric" }) });
}

export function toast(message) {
  const home = $("dialog[open]") || document.body; // a modal window covers everything outside it
  let root = $(":scope > .toasts", home);
  if (!root) home.append((root = el("div.toasts", { role: "status", "aria-live": "polite" })));
  const node = el("div.toast", {}, el("span", {}, message), el("button.icon-btn", { type: "button", "aria-label": "Dismiss", onclick: () => node.remove() }, icon("close")));
  root.replaceChildren(node);
  setTimeout(() => node.remove(), 7000);
}

export async function copyText(text, button) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    return toast("Your browser blocked copying. Select the text instead.");
  }
  if (!button) return;
  const before = [...button.childNodes];
  button.replaceChildren(icon("check"), "Copied");
  setTimeout(() => button.replaceChildren(...before), 1800);
}

export function saveFile(name, text, type = "text/plain") {
  const url = URL.createObjectURL(new Blob([text], { type }));
  el("a", { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

let ids = 0;
/** A modal window. Returns the <dialog>; call close() on it when finished. */
export function openDialog({ title, note, body, wide = false }) {
  const id = `dialog-${++ids}`;
  const dialog = el(`dialog.modal${wide ? ".wide" : ""}`, { "aria-labelledby": id },
    el("div.modal-head", {}, el("div", {}, el("h2", { id }, title), note && el("p", {}, note)),
      el("button.icon-btn", { type: "button", "aria-label": "Close", onclick: () => dialog.close() }, icon("close"))),
    el("div.modal-body", {}, body));
  dialog.addEventListener("close", () => dialog.remove());
  dialog.addEventListener("pointerdown", (e) => { if (e.target === dialog) dialog.close(); }); // outside the window
  document.body.append(dialog);
  dialog.showModal();
  return dialog;
}

/** Ask for one line of text, such as a new name. Resolves to the text, or null. */
export function askText({ title, label, value = "", action = "Save", maxlength = 60 }) {
  return new Promise((resolve) => {
    let result = null;
    const input = el("input", { type: "text", value, maxlength: String(maxlength), required: true, "aria-label": label });
    const form = el("form.field-form", { onsubmit: (e) => { e.preventDefault(); result = squash(input.value); if (result) dialog.close(); } },
      el("label.field", {}, el("span", {}, label), input), el("div.modal-actions", {}, el("button.btn", { type: "submit" }, action)));
    const dialog = openDialog({ title, body: form });
    dialog.addEventListener("close", () => resolve(result));
    input.select();
  });
}

let closeMenu = null;
/** A small panel that opens next to `anchor` and closes when you press elsewhere. */
export function openPanel(anchor, content, { align = "left", label, menu = false } = {}) {
  const wasOpen = closeMenu?.anchor === anchor;
  closeMenu?.();
  if (wasOpen) return null;
  const panel = el(`div.panel${menu ? ".menu" : ""}`, { role: menu ? "menu" : "dialog", "aria-label": label }, content);
  document.body.append(panel);
  const place = () => {
    const a = anchor.getBoundingClientRect(), w = panel.offsetWidth, h = panel.offsetHeight;
    const left = Math.min(Math.max(8, align === "right" ? a.right - w : a.left), innerWidth - w - 8);
    const below = a.bottom + 6 + h < innerHeight - 8 || a.top - h - 6 < 8;
    panel.style.left = `${left}px`;
    panel.style.top = `${below ? Math.min(a.bottom + 6, innerHeight - h - 8) : a.top - h - 6}px`;
    panel.style.transformOrigin = `${a.left + a.width / 2 - left}px ${below ? "top" : "bottom"}`;
  };
  place();
  anchor.setAttribute("aria-expanded", "true");
  const outside = (e) => { if (!panel.contains(e.target) && !anchor.contains(e.target)) closeMenu?.(); };
  const keys = (e) => {
    if (e.key === "Escape") { e.stopPropagation(); closeMenu?.(); anchor.focus({ preventScroll: true }); }
    if (menu && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      const items = $$("[role=menuitem]", panel), at = items.indexOf(document.activeElement);
      items[(at + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length]?.focus();
    }
  };
  const scrolled = (e) => { if (!panel.contains(e.target) || e.target === document) closeMenu?.(); }; // its button moved away
  addEventListener("pointerdown", outside, true);
  addEventListener("keydown", keys, true);
  addEventListener("scroll", scrolled, true);
  addEventListener("resize", place);
  closeMenu = () => {
    removeEventListener("pointerdown", outside, true);
    removeEventListener("keydown", keys, true);
    removeEventListener("scroll", scrolled, true);
    removeEventListener("resize", place);
    anchor.setAttribute("aria-expanded", "false");
    panel.remove();
    closeMenu = null;
  };
  closeMenu.anchor = anchor;
  const first = $("[role=menuitem], input, button", panel);
  if (first && matchMedia("(hover: hover)").matches) first.focus({ preventScroll: true });
  return { panel, place, close: () => closeMenu?.() };
}

/** items: { label, icon, run, danger, href } or null for a line between groups */
export function openMenu(anchor, items, options = {}) {
  openPanel(anchor, items.filter((i) => i !== undefined && i !== false).map((item) => item === null ? el("hr") : el(item.href ? "a.menu-item" : "button.menu-item", {
    type: item.href ? null : "button", role: "menuitem", href: item.href, class: item.danger ? "danger" : "", onclick: () => { closeMenu?.(); item.run?.(); },
  }, icon(item.icon), item.label)), { menu: true, label: "Actions", ...options });
}
