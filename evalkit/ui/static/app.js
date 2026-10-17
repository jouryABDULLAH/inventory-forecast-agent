// Theme: follows the system until the toggle picks one (remembered in this browser).
(function () {
  var saved = null;
  try { saved = localStorage.getItem("evalkit-theme"); } catch (e) {}
  if (saved) document.documentElement.setAttribute("data-theme", saved);
})();

function toggleTheme() {
  var root = document.documentElement;
  var dark = root.getAttribute("data-theme") === "dark" ||
    (!root.getAttribute("data-theme") && matchMedia("(prefers-color-scheme: dark)").matches);
  var next = dark ? "light" : "dark";
  root.setAttribute("data-theme", next);
  try { localStorage.setItem("evalkit-theme", next); } catch (e) {}
}

// Confirm dialogs: an element with data-confirm asks first (title in data-confirm-title).
document.addEventListener("htmx:confirm", function (event) {
  var element = event.detail.elt;
  if (!element.dataset || !element.dataset.confirm) return;
  event.preventDefault();
  var dialog = document.getElementById("confirm");
  dialog.querySelector("h2").textContent = element.dataset.confirmTitle || "Are you sure?";
  dialog.querySelector("p").textContent = element.dataset.confirm;
  dialog.querySelector("[data-ok]").textContent = element.dataset.confirmOk || "Continue";
  dialog.returnValue = "";
  dialog.showModal();
  dialog.addEventListener("close", function done() {
    dialog.removeEventListener("close", done);
    if (dialog.returnValue === "ok") event.detail.issueRequest(true);
  });
});

// Run detail: highlight the case that is open.
document.addEventListener("click", function (event) {
  var link = event.target.closest(".case-link");
  if (!link) return;
  document.querySelectorAll(".case-link.on").forEach(function (other) { other.classList.remove("on"); });
  link.classList.add("on");
});
