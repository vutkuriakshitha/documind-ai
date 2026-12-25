// Sign up, log in and password reset.
import { api } from "./api.js";
import { codeBox, onSend, remember, wirePasswords } from "./forms.js";
import { $, el, icon, reducedMotion } from "./ui.js";

const form = $("#auth-form"), box = $("#auth-box"), kind = form.dataset.kind;
wirePasswords();

/** Where to go afterwards: a page of this site that was asked for, or the app. */
function next() {
  const wanted = new URLSearchParams(location.search).get("next") || "";
  return /^\/(?![/\\])[\w/?=&#-]*$/.test(wanted) ? wanted : "/app";
}

api.me().then(({ user, accounts }) => {
  if (user && kind !== "reset") location.replace(next());
  else if (!accounts) box.replaceChildren(el("h1", {}, "No account needed here"), el("p.auth-intro", {}, "This is a personal installation of DocuMind. Everything in it is yours."), el("a.btn.btn-lg", { href: "/app" }, "Open DocuMind"));
}).catch(() => {});

const showError = (message) => {
  $("#auth-error").hidden = !message;
  $("#auth-error").textContent = message || "";
};
onSend(form, async (values) => {
  if (kind === "login") {
    remember((await api.logIn(values)).user);
    return location.replace(next());
  }
  const { user, recovery_code: code } = await (kind === "signup" ? api.signUp(values) : api.reset(values));
  remember(user);
  keepCode(user, code);
}, showError);
if (matchMedia("(hover: hover)").matches) form.elements[0].focus();

/** The second step: the recovery code is only shown once, so it gets the whole page. */
function keepCode(user, code) {
  const go = el("a.btn.btn-lg", { href: next() }, "I've saved it", icon("arrow"));
  box.replaceChildren(el("h1", { tabindex: "-1" }, kind === "signup" ? `Welcome, ${user.name.split(" ")[0]}` : "Your password is set"),
    el("p.auth-intro", {}, `${kind === "signup" ? "Save this recovery code." : "Your old recovery code no longer works. Save this new one."} DocuMind doesn't send email, so the code is the only way back in if you forget your password.`),
    codeBox(code, user.email), go);
  box.classList.add("step");
  $("h1", box).focus({ preventScroll: true });
}

// The pages lean gently towards the pointer.
const art = $(".auth-art");
if (art && !reducedMotion() && matchMedia("(hover: hover)").matches) {
  addEventListener("pointermove", (e) => {
    art.style.setProperty("--mx", (e.clientX / innerWidth - 0.5).toFixed(3));
    art.style.setProperty("--my", (e.clientY / innerHeight - 0.5).toFixed(3));
  }, { passive: true });
}
