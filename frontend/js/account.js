// The account page.
import { api } from "./api.js";
import { codeBox, onSend, passwordField, remember, wirePasswords } from "./forms.js";
import { $, $$, copyText, el, icon, openDialog, plural, sizeOf, timeAgo, toast } from "./ui.js";

const { user, accounts, email: hasEmail, usage, limits } = await api.me().catch((e) => (toast(e.message), {}));
if (!user) location.replace(accounts === false ? "/app" : `/login?next=/account${location.hash}`);
else start();

function start() {
  $("#settings").hidden = false;
  wirePasswords();
  profile();
  showUsage();
  password();
  showSessions();
  showKeys();
  $("#delete-account").addEventListener("click", askToDelete);
  if (location.hash) $(location.hash)?.scrollIntoView();
  const links = $$(".settings-nav a");
  const spy = new IntersectionObserver((entries) => {
    for (const e of entries) if (e.isIntersecting) links.forEach((a) => a.classList.toggle("on", a.hash === `#${e.target.id}`));
  }, { rootMargin: "-20% 0px -70% 0px" });
  $$(".settings-body section").forEach((s) => spy.observe(s));
}

function profile() {
  const form = $("#profile-form"), confirm = $("#profile-password");
  form.elements.name.value = user.name;
  form.elements.email.value = user.email;
  form.elements.email.addEventListener("input", () => { confirm.hidden = form.elements.email.value.trim().toLowerCase() === user.email; });
  onSend(form, async (values) => {
    try {
      await api.updateProfile(values);
    } catch (error) {
      if (error.field === "current") error.field = "password";
      throw error;
    }
    user.email = values.email.trim().toLowerCase();
    remember({ name: values.name });
    confirm.hidden = true;
    form.elements.password.value = "";
    toast("Profile saved.");
  }, (message) => message && toast(message));
}

function showUsage() {
  const meter = (name, used, limit, text) => el("div.meter", {}, el("span", {}, name), el("b", {}, text), el("i.track", {}, el("i", { style: { width: `${Math.max(used ? 1.5 : 0, Math.min(100, (used / limit) * 100))}%` } })));
  $("#usage-grid").append(meter("Documents", usage.documents, limits.documents, `${usage.documents} of ${limits.documents}`),
    meter("Storage", usage.bytes, limits.bytes, `${usage.bytes ? sizeOf(usage.bytes) : "0 MB"} of ${sizeOf(limits.bytes).replace(".0", "")}`));
}

function password() {
  const form = $("#password-form");
  onSend(form, async (values) => {
    await api.changePassword(values);
    form.reset();
    toast("Password changed. Your other devices are logged out.");
    showSessions();
  }, (message) => message && toast(message));
  $("#recovery").hidden = hasEmail;
  $("#new-code").addEventListener("click", () => {
    const body = el("form.field-form", { novalidate: true }, passwordField("Password", { name: "current" }), el("div.modal-actions", {}, el("button.btn", { type: "submit" }, "Create code")));
    const dialog = openDialog({ title: "New recovery code", note: "Your old code stops working.", body });
    onSend(body, async (values) => {
      const { recovery_code: code } = await api.newRecoveryCode(values.current);
      body.replaceWith(el("div", {}, codeBox(code, user.email), el("div.modal-actions", {}, el("button.btn", { type: "button", onclick: () => dialog.close() }, "I've saved it"))));
    }, (message) => message && toast(message));
    $("input", body).focus();
  });
}

async function showSessions() {
  const sessions = await api.sessions().catch((e) => (toast(e.message), []));
  const others = sessions.filter((s) => !s.current);
  $("#session-list").replaceChildren(...sessions.map((s) => el("li", {}, icon("device"), el("div", {}, el("b", {}, s.device), el("small", {}, s.current ? "This device" : `Last used ${timeAgo(s.seen_at)}`)),
    !s.current && el("button.quiet", { type: "button", onclick: () => api.endSession(s.id).then(showSessions, (e) => toast(e.message)) }, "Log out"))));
  $("#end-others").hidden = others.length < 2;
}
$("#end-others").addEventListener("click", async () => {
  const { ended } = await api.endSession().catch((e) => (toast(e.message), {}));
  if (ended) toast(`${plural(ended, "device")} logged out.`);
  showSessions();
});

async function showKeys() {
  const keys = await api.keys().catch((e) => (toast(e.message), []));
  $("#key-list").replaceChildren(...keys.map((k) => el("li", {}, icon("key"), el("div", {}, el("b", {}, k.name), el("small", {}, el("code", {}, k.hint), k.used_at ? `, last used ${timeAgo(k.used_at)}` : ", never used")),
    el("button.quiet.danger", { type: "button", onclick: () => askToDeleteKey(k) }, "Delete"))));
}
function askToDeleteKey(key) {
  const dialog = openDialog({ title: `Delete "${key.name}"?`, note: "Programs that use this key stop working.", body: el("div.modal-actions", {}, el("button.btn.btn-quiet", { type: "button", onclick: () => dialog.close() }, "Keep it"),
    el("button.btn.btn-danger", { type: "button", onclick: async () => { await api.removeKey(key.id).catch((e) => toast(e.message)); dialog.close(); showKeys(); } }, "Delete key")) });
}
$("#new-key").addEventListener("click", () => {
  const input = el("input", { type: "text", name: "name", maxlength: "60", placeholder: "For example: Weekly report script", autocomplete: "off" });
  const form = el("form.field-form", {}, el("label.field", {}, el("span", {}, "Name"), input), el("div.modal-actions", {}, el("button.btn", { type: "submit" }, "Create key")));
  const dialog = openDialog({ title: "Create an API key", body: form });
  onSend(form, async (values) => {
    const { key } = await api.addKey(values.name);
    showKeys();
    form.replaceWith(el("div", {}, el("p", {}, "Copy the key now. It isn't shown again."), el("div.link-row.key-row", {}, el("input", { type: "text", readonly: true, value: key, "aria-label": "API key", onfocus: (e) => e.target.select() }),
      el("button.btn", { type: "button", onclick: (e) => copyText(key, e.currentTarget) }, icon("copy"), "Copy")), el("div.modal-actions", {}, el("a.btn.btn-quiet", { href: "/developers" }, "See examples"), el("button.btn", { type: "button", onclick: () => dialog.close() }, "Done"))));
  }, (message) => message && toast(message));
  input.focus();
});

function askToDelete() {
  const form = el("form.field-form", { novalidate: true }, el("p", {}, "Your documents, chats, shared links and API keys are removed straight away. Download your data first if you want to keep it."),
    passwordField("Type your password to confirm", { name: "current" }), el("div.modal-actions", {}, el("button.btn.btn-quiet", { type: "button", onclick: () => dialog.close() }, "Keep my account"), el("button.btn.btn-danger", { type: "submit" }, "Delete everything")));
  const dialog = openDialog({ title: "Delete your account?", note: user.email, body: form });
  onSend(form, async (values) => {
    await api.deleteAccount(values.current);
    localStorage.removeItem("documind-user");
    location.replace("/");
  }, (message) => message && toast(message));
  $("input", form).focus();
}
