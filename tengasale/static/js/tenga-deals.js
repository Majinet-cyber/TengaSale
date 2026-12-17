/* Merchant deals catalogue. Every amount on screen comes from the server quote
   engine (deals.quote); this file only arranges it. */
(function () {
  "use strict";
  var root = document.querySelector("[data-deals]"), data = document.getElementById("all-deals-data");
  var grid = root && root.querySelector("[data-deal-grid]");
  if (!grid || !data) return;

  var offers = JSON.parse(data.textContent);
  var PAYMENT_LABEL = { day: "Daily payment", week: "Weekly payment", month: "Monthly payment" };
  var fmt = new Intl.NumberFormat("en-MW", { maximumFractionDigits: 0 });
  var sheet = root.querySelector("[data-deal-sheet]"), compareSheet = root.querySelector("[data-compare-sheet]");
  var state = { brand: "", query: "", sort: "name", offer: null, term: 0, plans: [], compare: [], seq: 0, timer: null };

  function money(v) { return "MWK " + fmt.format(Math.round(Number(v))); }
  function el(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
  function slot(name) { return sheet.querySelector('[data-s="' + name + '"]'); }
  function put(name, text) { slot(name).textContent = text; }
  function standard(offer) { return offer.plans[offer.plans.length - 1]; }
  function paymentLabel(plan) { return PAYMENT_LABEL[plan.per] || "Payment"; }

  // One card per model, with every published RAM/storage variant inside it.
  var models = [];
  offers.forEach(function (o) {
    if (!o.plans.length) return;
    var found = models.find(function (m) { return m.brand === o.brand && m.name === o.model_name; });
    if (found) found.offers.push(o); else models.push({ key: o.brand + "|" + o.model_name, brand: o.brand, name: o.model_name, title: o.display_name, offers: [o] });
  });
  models.forEach(function (m) {
    m.offers.sort(function (a, b) { return Number(standard(a).per_day) - Number(standard(b).per_day); });
    m.text = (m.title + " " + m.offers.map(function (o) { return o.specs + " " + o.spec_label; }).join(" ")).toLowerCase();
  });

  function photo(frame, offer, sizes) {
    frame.replaceChildren();
    if (!offer.photo_url) {
      frame.appendChild(el("span", "tf-photo__none", "Photo not available yet"));
      return frame;
    }
    var img = el("img");
    img.alt = offer.photo_alt; img.loading = "lazy"; img.decoding = "async"; img.sizes = sizes;
    img.width = offer.photo_width; img.height = offer.photo_height;
    img.dataset.skipImgFallback = "1";
    img.addEventListener("error", function () { frame.replaceChildren(el("span", "tf-photo__none", "Photo not available yet")); });
    if (offer.photo_srcset) img.srcset = offer.photo_srcset;
    img.src = offer.photo_url;
    frame.appendChild(img);
    return frame;
  }

  function card(model) {
    var offer = model.offers[0], plan = standard(offer), li = el("li", "tf-phone");
    var open = el("button", "tf-phone__open"); open.type = "button"; open.dataset.model = model.key;
    open.appendChild(photo(el("span", "tf-photo"), offer, "(max-width:640px) 40vw, 240px"));
    var body = el("span", "tf-phone__body");
    body.appendChild(el("strong", "", model.title));
    body.appendChild(el("small", "", model.offers.length > 1 ? model.offers.length + " storage options" : offer.spec_label || offer.specs));
    var price = el("span", "tf-phone__price");
    price.append(el("small", "", paymentLabel(plan)), el("br"), (model.offers.length > 1 ? "From " : "") + money(plan.installment));
    body.appendChild(price);
    body.appendChild(el("small", "", money(plan.deposit) + " deposit · " + offer.stock_status));
    open.appendChild(body);
    open.addEventListener("click", function () { openSheet(model, offer); });
    li.appendChild(open);
    var label = el("label", "tf-phone__compare"), box = el("input"); box.type = "checkbox"; box.checked = state.compare.indexOf(model) > -1;
    box.addEventListener("change", function () {
      if (box.checked && state.compare.length >= 3) { box.checked = false; if (window.tsToast) window.tsToast("Compare up to 3 phones at a time.", "info"); return; }
      state.compare = box.checked ? state.compare.concat(model) : state.compare.filter(function (m) { return m !== model; });
      compareBar();
    });
    label.append(box, "Compare"); label.appendChild(el("span", "tf-sr", " " + model.title)); li.appendChild(label);
    return li;
  }

  function render() {
    var words = state.query.toLowerCase().split(/\s+/).filter(Boolean);
    var list = models.filter(function (m) { return (!state.brand || m.brand === state.brand) && words.every(function (w) { return m.text.indexOf(w) > -1; }); });
    var by = { day: "per_day", deposit: "deposit" }[state.sort];
    list.sort(function (a, b) { return by ? Number(standard(a.offers[0])[by]) - Number(standard(b.offers[0])[by]) : a.title.localeCompare(b.title); });
    grid.replaceChildren.apply(grid, list.map(card));
    root.querySelector("[data-deal-count]").textContent = list.length ? list.length + (list.length === 1 ? " phone" : " phones") : "No phone matches. Try another brand or a shorter search.";
  }

  function choices(box, items, isOn, pick) {
    box.replaceChildren.apply(box, items.map(function (item) {
      var b = el("button", "tf-option"); b.type = "button"; b.setAttribute("aria-pressed", String(isOn(item.value)));
      b.appendChild(el("strong", "", item.label));
      (item.lines || []).forEach(function (line) { b.appendChild(el("small", "", line)); });
      b.addEventListener("click", function () { pick(item.value); });
      return b;
    }));
  }

  function openSheet(model, offer) {
    state.model = model; selectOffer(offer);
    if (!sheet.open) { if (sheet.showModal) sheet.showModal(); else sheet.setAttribute("open", ""); }
    slot("name").focus();
  }

  function selectOffer(offer) {
    state.offer = offer; state.plans = offer.plans; ++state.seq; clearTimeout(state.timer);
    if (!offer.plans.some(function (p) { return p.term === state.term; })) state.term = standard(offer).term;
    put("name", offer.display_name); put("condition", offer.condition); put("stock", offer.stock_status);
    photo(slot("photo"), offer, "(max-width:760px) 90vw, 360px");
    var logo = slot("logo"); logo.hidden = !offer.brand_logo_url; if (offer.brand_logo_url) { logo.src = offer.brand_logo_url; logo.alt = offer.brand_display; }
    choices(slot("variants"), state.model.offers.map(function (o) { return { value: o, label: o.spec_label || o.specs, lines: ["Cash " + money(o.default_cash_price)] }; }),
      function (o) { return o === offer; }, selectOffer);
    var slider = document.getElementById("deal-price"), lo = Number(offer.min_cash_price), hi = Number(offer.max_cash_price);
    slot("range").hidden = !(hi > lo);
    slider.max = hi; slider.min = lo; slider.value = Number(offer.default_cash_price);
    put("range-value", money(offer.default_cash_price)); put("range-text", "HQ allows " + money(lo) + " to " + money(hi));
    slot("start").href = root.dataset.startUrl + "?deal=" + encodeURIComponent(offer.id) + "&term=" + state.term;
    renderPlans();
  }

  function renderPlans() {
    choices(slot("plans"), state.plans.map(function (p) {
      return { value: p.term, label: p.term + " months", lines: [money(p.total) + " total", Number(p.saving) > 0 ? "Save " + money(p.saving) : ""].filter(Boolean) };
    }), function (t) { return t === state.term; }, function (t) { state.term = t; renderPlans(); });
    var p = state.plans.find(function (x) { return x.term === state.term; }) || state.plans[state.plans.length - 1];
    put("payment-label", paymentLabel(p));
    put("installment", money(p.installment)); put("deposit", money(p.deposit));
    put("count", p.count + " " + state.offer.quote.frequency);
    put("week", money(p.per_day * 7)); put("month", money(p.per_day * 30));
    put("total", money(p.total)); put("cash", money(p.cash));
    put("saving", Number(p.saving) > 0 ? "Saves " + money(p.saving) + " compared with 12 months." : "");
    slot("start").href = root.dataset.startUrl + "?deal=" + encodeURIComponent(state.offer.id) + "&term=" + state.term;
  }

  // Inside an HQ price range the server recalculates; the browser never prices.
  document.getElementById("deal-price").addEventListener("input", function (e) {
    var mine = ++state.seq, offer = state.offer, price = e.target.value;
    put("range-value", money(price)); slot("quote").setAttribute("aria-busy", "true"); slot("error").hidden = true;
    clearTimeout(state.timer);
    state.timer = setTimeout(function () {
      fetch(root.dataset.quoteUrl.replace("/0/", "/" + offer.id + "/") + "?price=" + encodeURIComponent(price), { credentials: "same-origin" })
        .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error); return j; }); })
        .then(function (j) { if (mine === state.seq) { state.plans = j.plans; renderPlans(); } })
        .catch(function (err) { if (mine === state.seq) { put("error", (err.message && err.message !== "Failed to fetch" ? err.message : "The price could not be worked out. Check your connection.") + " Move the slider to try again."); slot("error").hidden = false; } })
        .finally(function () { if (mine === state.seq) slot("quote").removeAttribute("aria-busy"); });
    }, 250);
  });

  function compareBar() {
    var n = state.compare.length, bar = root.querySelector("[data-compare-bar]");
    bar.hidden = !n;
    bar.querySelector("[data-compare-text]").textContent = n === 1 ? "1 phone chosen. Pick one more." : n + " phones chosen";
    bar.querySelector("[data-compare-open]").disabled = n < 2;
  }
  root.querySelector("[data-compare-clear]").addEventListener("click", function () { state.compare = []; compareBar(); render(); });
  root.querySelector("[data-compare-open]").addEventListener("click", function () {
    var table = root.querySelector("[data-compare-table]"), picked = state.compare.map(function (m) { return m.offers[0]; });
    var head = el("tr"); head.appendChild(el("td"));
    picked.forEach(function (o) { var th = el("th", "", o.display_name); th.scope = "col"; head.appendChild(th); });
    var sameFrequency = picked.every(function (o) { return standard(o).per === standard(picked[0]).per; });
    var paymentHeading = sameFrequency ? paymentLabel(standard(picked[0])) : "Payment";
    var rows = [["RAM and storage", function (o) { return o.spec_label || o.specs; }], ["Plan", function (o) { return standard(o).term + " months"; }],
      ["Deposit", function (o) { return money(standard(o).deposit); }],
      [paymentHeading, function (o) {
        var plan = standard(o);
        return (sameFrequency ? "" : paymentLabel(plan) + " · ") + money(plan.installment);
      }],
      ["Total to pay", function (o) { return money(standard(o).total); }], ["Cash price", function (o) { return money(o.default_cash_price); }],
      ["Shortest plan", function (o) { return o.plans[0].term + " months, " + money(o.plans[0].total); }], ["Availability", function (o) { return o.stock_status; }]];
    table.replaceChildren.apply(table, [head].concat(rows.map(function (row) {
      var tr = el("tr"), th = el("th", "", row[0]); th.scope = "row"; tr.appendChild(th);
      picked.forEach(function (o) { tr.appendChild(el("td", "", row[1](o))); }); return tr;
    })));
    if (compareSheet.showModal) compareSheet.showModal(); else compareSheet.setAttribute("open", "");
  });

  root.querySelectorAll("dialog").forEach(function (d) {
    d.addEventListener("click", function (e) { if (e.target === d || e.target.closest("[data-close]")) { if (d.close) d.close(); else d.removeAttribute("open"); } });
  });
  sheet.addEventListener("close", function () {
    var opener = state.model && Array.from(grid.querySelectorAll("[data-model]")).find(function (b) { return b.dataset.model === state.model.key; });
    if (opener) opener.focus();
  });
  root.querySelectorAll("[data-brand]").forEach(function (b) {
    b.addEventListener("click", function () {
      state.brand = b.dataset.brand;
      root.querySelectorAll("[data-brand]").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
      render();
    });
  });
  root.querySelector("[data-deal-search]").addEventListener("input", function (e) { state.query = e.target.value; render(); });
  root.querySelector("[data-deal-sort]").addEventListener("change", function (e) { state.sort = e.target.value; render(); });
  render();
})();
