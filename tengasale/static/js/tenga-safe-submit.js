/* Loading state + duplicate-submit protection for every Tenga form.
 * Applies to all POST forms and to any form marked data-single-submit.
 * Opt out with data-no-loading. The clicked button shows a spinner and its
 * data-loading-text (default "Please wait…"); all submit buttons are disabled
 * so a double tap cannot post twice. The clicked button's name/value is kept.
 * Recovers when the page is restored from the back/forward cache, or after
 * 25 seconds if nothing happened (slow network), so a form never stays stuck. */
(function () {
  if (window.__tengaSafeSubmit) return;
  window.__tengaSafeSubmit = true;
  var SUBMITS = 'button[type="submit"], input[type="submit"], button:not([type])';

  function applies(form) {
    if (!form.matches || form.hasAttribute("data-no-loading")) return false;
    return form.matches("form[data-single-submit]") || (form.method || "").toLowerCase() === "post";
  }
  function reset(form) {
    form.removeAttribute("data-submitting");
    form.querySelectorAll("[data-safe-disabled]").forEach(function (b) {
      b.disabled = false;
      b.removeAttribute("aria-busy");
      b.removeAttribute("data-safe-disabled");
      b.classList.remove("is-loading");
      if (b.hasAttribute("data-label")) {
        var label = b.querySelector(".ts-btn-label");
        if (label) label.textContent = b.getAttribute("data-label");
        b.removeAttribute("data-label");
      }
    });
  }
  function showLoading(button) {
    if (!button || button.tagName !== "BUTTON") return;
    var text = button.getAttribute("data-loading-text") || "Please wait…";
    var label = button.querySelector(".ts-btn-label");
    if (!label) {
      label = document.createElement("span");
      label.className = "ts-btn-label";
      while (button.firstChild) label.appendChild(button.firstChild);
      button.appendChild(label);
    }
    if (!button.querySelector(".ts-spinner")) {
      var spin = document.createElement("span");
      spin.className = "ts-spinner";
      spin.setAttribute("aria-hidden", "true");
      button.insertBefore(spin, label);
    }
    button.setAttribute("data-label", label.textContent);
    label.textContent = text;
    button.classList.add("is-loading");
  }
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!applies(form)) return;
    if (form.getAttribute("data-submitting")) { e.preventDefault(); return; }
    if (typeof form.checkValidity === "function" && !form.noValidate && !form.checkValidity()) return;
    form.setAttribute("data-submitting", "1");
    var clicked = e.submitter || form.querySelector(SUBMITS);
    if (clicked && clicked.name) {
      var h = document.createElement("input");
      h.type = "hidden"; h.name = clicked.name; h.value = clicked.value;
      form.appendChild(h);
    }
    setTimeout(function () {
      if (e.defaultPrevented) { form.removeAttribute("data-submitting"); return; }
      showLoading(clicked);
      form.querySelectorAll(SUBMITS).forEach(function (b) {
        if (!b.disabled) { b.disabled = true; b.setAttribute("aria-busy", "true"); b.setAttribute("data-safe-disabled", "1"); }
      });
      if (clicked) clicked.setAttribute("data-safe-disabled", "1");
    }, 0);
    setTimeout(function () { reset(form); }, 25000);
  }, true);
  window.addEventListener("pageshow", function () {
    document.querySelectorAll("form[data-submitting]").forEach(reset);
  });
})();
