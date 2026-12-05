/* Prevent duplicate submissions on slow or flaky connections.
 * Any <form data-single-submit> disables its buttons after the first submit,
 * keeps the clicked button's name/value, and recovers if the page is restored
 * from the back/forward cache or nothing happens for 20 seconds. */
(function () {
  if (window.__tengaSafeSubmit) return;
  window.__tengaSafeSubmit = true;
  function reset(form) {
    form.removeAttribute("data-submitting");
    form.querySelectorAll("[data-safe-disabled]").forEach(function (b) {
      b.disabled = false; b.removeAttribute("aria-busy"); b.removeAttribute("data-safe-disabled");
    });
  }
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form.matches || !form.matches("form[data-single-submit]")) return;
    if (form.getAttribute("data-submitting")) { e.preventDefault(); return; }
    if (typeof form.checkValidity === "function" && !form.checkValidity()) return;
    form.setAttribute("data-submitting", "1");
    var clicked = e.submitter;
    if (clicked && clicked.name) {
      var h = document.createElement("input");
      h.type = "hidden"; h.name = clicked.name; h.value = clicked.value;
      form.appendChild(h);
    }
    setTimeout(function () {
      form.querySelectorAll('button[type="submit"], input[type="submit"], button:not([type])').forEach(function (b) {
        if (!b.disabled) { b.disabled = true; b.setAttribute("aria-busy", "true"); b.setAttribute("data-safe-disabled", "1"); }
      });
    }, 0);
    setTimeout(function () { reset(form); }, 20000);
  }, true);
  window.addEventListener("pageshow", function () {
    document.querySelectorAll("form[data-submitting]").forEach(reset);
  });
})();
