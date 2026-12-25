// Small DOM helpers shared by both pages.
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
