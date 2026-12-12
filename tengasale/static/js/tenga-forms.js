/* Live server-side quote preview for the HQ price editor.
 * The browser never calculates prices: it posts the draft values to the same
 * quote service the server uses (deals.quote) and shows the returned breakdown. */
(function () {
  document.documentElement.classList.add("tg-js");
  var form = document.querySelector("form[data-quote-url]");
  if (!form) return;
  var target = form.querySelector("[data-quote-target]");
  var timer = null, seq = 0;
  function refresh() {
    var body = new FormData(form);
    body.delete("action");
    var mine = ++seq;
    target.setAttribute("aria-busy", "true");
    fetch(form.getAttribute("data-quote-url"), {
      method: "POST", body: body, credentials: "same-origin",
      headers: { "X-Requested-With": "XMLHttpRequest" }
    }).then(function (r) { return r.ok ? r.text() : Promise.reject(r.status); })
      .then(function (html) { if (mine === seq) target.innerHTML = html; })
      .catch(function () {
        if (mine === seq) target.insertAdjacentHTML("afterbegin", '<p class="tg-quote__invalid">Could not refresh the quote. Use “Update quote” or save to check.</p>');
      })
      .finally(function () { if (mine === seq) target.removeAttribute("aria-busy"); });
  }
  form.addEventListener("input", function (e) {
    if (!e.target.name || e.target.name === "pricing_version") return;
    clearTimeout(timer); timer = setTimeout(refresh, 350);
  });
  form.addEventListener("change", function () { clearTimeout(timer); timer = setTimeout(refresh, 100); });
})();
