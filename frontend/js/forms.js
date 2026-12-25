// What the sign-up, log-in and account forms have in common.
import { $, $$, copyText, el, icon, saveFile } from "./ui.js";

/** The eye buttons that show a password. */
export function wirePasswords(root = document) {
  for (const button of $$(".peek", root)) {
    button.addEventListener("click", () => {
      const input = $("input", button.parentElement), shown = input.type === "password";
      input.type = shown ? "text" : "password";
      button.setAttribute("aria-pressed", String(shown));
      button.setAttribute("aria-label", shown ? "Hide password" : "Show password");
    });
  }
}

export function passwordField(label, { name = "password", autocomplete = "current-password" } = {}) {
  return el("label.field", {}, el("span", {}, label), el("input", { type: "password", name, autocomplete, required: true }));
}

/** Show a message under the field it is about. Returns false if the form has no such field. */
export function markField(form, name, message) {
  const input = form.elements[name], field = input?.closest(".field");
  if (!field) return false;
  clearField(field);
  field.classList.add("wrong");
  const id = `problem-${name}`;
  field.append(el("small.problem", { id }, message));
  input.setAttribute("aria-invalid", "true");
  input.setAttribute("aria-describedby", id);
  input.addEventListener("input", () => clearField(field), { once: true });
  input.focus();
  return true;
}
function clearField(field) {
  field.classList.remove("wrong");
  $(".problem", field)?.remove();
  $("input", field)?.removeAttribute("aria-invalid");
}

const EMPTY = { name: "Enter your name.", email: "Enter your email address.", password: "Enter a password.", current: "Enter your current password.", code: "Enter your recovery code." };

/** Send a form with `submit(values)`. Problems appear next to the field they are about. */
export function onSend(form, submit, showError) {
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    showError?.(null);
    const blank = [...form.elements].find((x) => x.required && !x.value.trim() && !x.closest("[hidden]"));
    if (blank) return markField(form, blank.name, EMPTY[blank.name] || "Fill this in.");
    const button = $("button[type=submit]", form);
    button.disabled = true;
    try {
      await submit(Object.fromEntries(new FormData(form)));
    } catch (error) {
      if (!error.field || !markField(form, error.field, error.message)) showError?.(error.message);
    }
    button.disabled = false;
  });
}

/** The recovery code with ways to keep it. */
export function codeBox(code, email) {
  return el("div.code-box", {}, el("code", {}, code), el("div.chips", {},
    el("button.chip.chip-tool", { type: "button", onclick: (e) => copyText(code, e.currentTarget) }, icon("copy"), "Copy"),
    el("button.chip.chip-tool", { type: "button", onclick: () => saveFile("documind-recovery-code.txt", `DocuMind recovery code\n\nAccount: ${email}\nCode: ${code}\nWebsite: ${location.origin}/reset\n\nThis code sets a new password. Keep it somewhere safe.\n`) }, icon("download"), "Download")));
}

export const remember = (user) => localStorage.setItem("documind-user", user.name);
