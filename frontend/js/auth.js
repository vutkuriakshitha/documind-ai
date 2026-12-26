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
  if (user && ["login", "signup"].includes(kind)) location.replace(next());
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
  if (kind === "forgot") return linkSent(values.email.trim(), await api.forgot(values));
  const send = { signup: api.signUp, reset: api.reset, "new-password": (v) => api.newPassword({ ...v, token: location.hash.slice(1) }) }[kind];
  const { user, recovery_code: code } = await send(values);
  remember(user);
  if (code) keepCode(user, code);
  else location.replace(next());
}, showError);
if (kind === "new-password" && !location.hash) {
  box.replaceChildren(el("h1", {}, "Open the link from the email"), el("p.auth-intro", {}, "This page needs the whole link that we sent you. If it doesn't work, ask for a new one."), el("a.btn.btn-lg", { href: "/reset" }, "Get a new link"));
}
if (matchMedia("(hover: hover)").matches) form.elements[0].focus();

/** After asking for a link. The answer is the same for every address, so it can't be used to look for accounts. */
function linkSent(email, { minutes }) {
  box.replaceChildren(el("h1", { tabindex: "-1" }, "Check your email"),
    el("p.auth-intro", {}, "If there is an account for ", el("strong", {}, email), `, a link to choose a new password is on its way. It works once, for ${minutes} minutes.`),
    el("p", {}, "Nothing after a few minutes? Look in your spam folder, and check that this is the address you signed up with."),
    el("p.auth-foot", {}, el("a", { href: "/reset" }, "Try again"), " or ", el("a", { href: "/login" }, "log in")));
  box.classList.add("step");
  $("h1", box).focus({ preventScroll: true });
}

/** On sites without email. The recovery code is only shown once, so it gets the whole page. */
function keepCode(user, code) {
  const go = el("a.btn.btn-lg", { href: next() }, "I've saved it", icon("arrow"));
  box.replaceChildren(el("h1", { tabindex: "-1" }, kind === "signup" ? `Welcome, ${user.name.split(" ")[0]}` : "Your password is set"),
    el("p.auth-intro", {}, `${kind === "signup" ? "Save this recovery code." : "Your old recovery code no longer works. Save this new one."} This site doesn't send email, so the code is the only way back in if you forget your password.`),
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
