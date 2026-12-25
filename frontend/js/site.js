// The navigation bar of the public pages.
import { $, $$ } from "./ui.js";

const nav = $("#nav"), menu = $("#nav-menu");
const setMenu = (open) => {
  nav.classList.toggle("open", open);
  menu.setAttribute("aria-expanded", String(open));
};
menu.addEventListener("click", () => setMenu(!nav.classList.contains("open")));
$("#nav-links").addEventListener("click", () => setMenu(false));
addEventListener("click", (e) => { if (!nav.contains(e.target)) setMenu(false); });
addEventListener("keydown", (e) => {
  if (e.key === "Escape" && nav.classList.contains("open")) {
    setMenu(false);
    menu.focus();
  }
});
const stick = () => nav.classList.toggle("stuck", scrollY > 8);
addEventListener("scroll", stick, { passive: true });
stick();

// Somebody who logged in on this browser is offered the app instead of the login page.
if (localStorage.getItem("documind-user")) {
  for (const link of $$("[data-guest]")) link.hidden = true;
  $(".nav-cta", nav).textContent = "Open DocuMind";
}
