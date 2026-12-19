/* Tenga Beam: fetch the cached snapshot every minute, show when it stops being live,
   rotate screens in TV mode. It sends one thing only: that this person has seen "While you were away". */
(function () {
  "use strict";
  var cfg = JSON.parse(document.getElementById("beamConfig").textContent);
  var root = document.documentElement;
  var live = document.getElementById("beamLive");
  var lastGood = null;      // Date of the last successful fetch
  var data = null;
  var STALE_AFTER = 3 * 60 * 1000;

  // ── Theme ──────────────────────────────────────────────────────────────
  var themeBtn = document.getElementById("beamTheme");
  function setTheme(t) {
    root.setAttribute("data-theme", t);
    themeBtn.textContent = t === "dark" ? "Light" : "Dark";
    try { localStorage.setItem("beamTheme", t); } catch (e) {}
  }
  var saved = null;
  try { saved = localStorage.getItem("beamTheme"); } catch (e) {}
  setTheme(saved === "light" ? "light" : "dark");
  themeBtn.addEventListener("click", function () { setTheme(root.getAttribute("data-theme") === "dark" ? "light" : "dark"); });

  // ── Date ───────────────────────────────────────────────────────────────
  function showDate() {
    document.getElementById("beamDate").textContent = new Date().toLocaleDateString("en-GB",
      { weekday: "long", day: "numeric", month: "long", year: "numeric" });
  }
  showDate();

  // ── Formatting ─────────────────────────────────────────────────────────
  function num(n) { return Math.round(n).toLocaleString("en-GB"); }
  function money(n) {
    if (Math.abs(n) >= 10000000) return (n / 1000000).toFixed(1).replace(/\.0$/, "") + "M";
    return num(n);
  }
  function clock(d) { return d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }); }
  function get(path) {
    return path.split(".").reduce(function (o, k) { return o ? o[k] : undefined; }, data);
  }
  function esc(s) { var d = document.createElement("div"); d.textContent = s; return d.innerHTML; }

  function renderTile(el) {
    var m = get(el.getAttribute("data-metric"));
    var label = el.getAttribute("data-label");
    var bad = el.getAttribute("data-bad");
    var value = m && m.value;
    var html = '<span class="tile__label">' + esc(label) + "</span>";
    el.classList.remove("tile--bad", "tile--none");
    if (value === null || value === undefined) {
      el.classList.add("tile--none");
      html += '<span class="tile__value">No data yet</span>';
    } else {
      var shown;
      if (m.unit === "mwk") shown = '<span class="tile__unit">MWK</span>' + money(value);
      else if (m.unit === "percent") shown = value.toFixed(1) + '<span class="tile__unit">%</span>';
      else if (m.unit === "hours") shown = value + '<span class="tile__unit">h</span>';
      else if (m.unit === "minutes") shown = value >= 120 ? Math.floor(value / 60) + '<span class="tile__unit">h</span>' + (value % 60) + '<span class="tile__unit">min</span>' : value + '<span class="tile__unit">min</span>';
      else shown = num(value);
      if (bad !== null && Number(value) >= Number(bad)) el.classList.add("tile--bad");
      html += '<span class="tile__value">' + shown + "</span>";
    }
    if (m && m.kind && m.kind !== "actual") html += '<span class="tile__kind" data-kind="' + m.kind + '">' + (m.kind === "expected" ? "Expected" : "Projected") + "</span>";
    el.innerHTML = html;
    if (m && m.how) el.title = m.how;
  }

  // One measure, one colour. Each bar has its own tooltip and the same numbers sit in a table below.
  function renderChart(el) {
    var rows = data.collections && data.collections[el.getAttribute("data-chart")];
    var title = el.getAttribute("data-title");
    if (!rows) { el.innerHTML = "<h3>" + esc(title) + '</h3><p class="beam-note">No data yet</p>'; return; }
    var max = Math.max.apply(null, rows.map(function (r) { return r.total; }));
    var sum = rows.reduce(function (t, r) { return t + r.total; }, 0);
    if (!rows.some(function (r) { return r.total; })) { el.innerHTML = "<h3>" + esc(title) + "<span>MWK 0</span></h3>" + '<p class="beam-note">No payments yet.</p>'; return; }
    var step = Math.ceil(rows.length / 12);
    var open = el.querySelector("details") && el.querySelector("details").open;
    el.innerHTML = "<h3>" + esc(title) + "<span>MWK " + num(sum) + '</span></h3><div class="bars" role="img" aria-label="' + esc(title) + ", MWK " + num(sum) + ' in total">' +
      rows.map(function (r, i) {
        return '<div class="bars__slot" tabindex="0"><span class="bars__tip">' + esc(r.label) + "<b>MWK " + num(r.total) + '</b></span><i style="height:calc((100% - 22px) * ' + (max > 0 && r.total > 0 ? Math.max(0.015, r.total / max) : 0).toFixed(3) + ')"></i><em>' + (i % step === 0 ? esc(r.label) : "") + "</em></div>";
      }).join("") + "</div>" + (cfg.tv ? "" : '<details' + (open ? " open" : "") + '><summary>Show numbers</summary><table class="beam-table"><tbody>' +
      rows.map(function (r) { return '<tr><th scope="row">' + esc(r.label) + "</th><td>MWK " + num(r.total) + "</td></tr>"; }).join("") + "</tbody></table></details>");
  }

  function renderPhones() {
    var rows = data.risk.phones;
    document.querySelector("#beamPhones tbody").innerHTML = rows.length ? rows.map(function (r) {
      return '<tr><th scope="row">' + esc(r.name) + "</th><td>" + num(r.contracts) + "</td><td>MWK " + num(r.outstanding) + "</td><td>" + (r.par_30 === null ? "Not known" : r.par_30.toFixed(1) + "%") + "</td></tr>";
    }).join("") : '<tr><td colspan="4">Nothing to show yet.</td></tr>';
  }

  var lastValue = null;
  var calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  function renderPulse() {
    var el = document.getElementById("pulseValue"), value = data.finance.outstanding.value, c = data.finance.change;
    el.innerHTML = value === null ? "No data yet" : "<small>MWK</small>" + num(value);
    if (lastValue !== null && value !== null && value !== lastValue && !calm) {  // moves only when the figure really changed
      el.classList.remove("is-changed"); void el.offsetWidth; el.classList.add("is-changed");
    }
    lastValue = value;
    document.getElementById("pulseChange").textContent = !c || value === null ? "" :
      (c.amount === 0 ? "No change" : (c.amount > 0 ? "Up" : "Down") + " MWK " + num(Math.abs(c.amount)) + (c.percent === null ? "" : " (" + Math.abs(c.percent).toFixed(1) + "%)")) + " since " + day(c.since);
  }
  function day(iso) { return new Date(iso.length === 10 ? iso + "T12:00:00" : iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }); }
  function stamp(iso) { return new Date(iso).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }); }

  function renderStones() {
    var m = data.milestones;
    document.getElementById("beamNext").innerHTML = !m.known ? '<p class="beam-note">Not enough verified data yet</p>' : m.next.map(function (n) {
      var pre = n.money ? "MWK " : "";
      return '<div class="stone"><span>Next: ' + esc(n.label) + "</span><span>" + pre + num(n.value) + " of " + pre + num(n.threshold) + '</span><div class="stone__bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + n.percent + '" aria-label="' + esc(n.label) + '"><i style="width:' + Math.min(100, Math.max(0, n.percent)) + '%"></i></div></div>';
    }).join("");
    document.getElementById("beamReached").innerHTML = m.reached.map(function (r) {
      return "<li><strong>" + esc(r.label) + "</strong><span>" + (r.proven ? "" : "First seen ") + day(r.date) + "</span></li>";
    }).join("");
  }

  function renderFeed() {
    var el = document.getElementById("beamFeed");
    if (!el) return;
    el.innerHTML = data.operations.payments.map(function (p) {
      return "<li><span>" + stamp(p.at) + (p.deposit ? " · deposit" : "") + "</span><strong class=\"is-in\">+" + num(p.amount) + "</strong></li>";
    }).join("") || "<li>No payments yet.</li>";
  }

  function renderAlert() {
    var el = document.getElementById("beamAlert"), s = data.source, text = "";
    if (!s.last_sync) text = "Nothing has been copied from Upya yet.";
    else if (!s.real) text = "No figures yet: HQ has not marked which Upya contracts are real.";
    else if (s.stale) text = "Upya has not been read since " + stamp(s.last_sync) + ". These figures may be old.";
    else if (s.waiting) text = "Partial: " + num(s.waiting) + " Upya contract" + (s.waiting === 1 ? " is" : "s are") + " not reviewed and not counted.";
    else if (s.differences) text = num(s.differences) + " contract" + (s.differences === 1 ? "'s" : "s'") + " payments do not add up to Upya's own total. HQ should check them.";
    el.hidden = !text; el.textContent = text;
  }

  function renderAway() {
    var box = document.getElementById("beamAway"), a = data.away;
    if (!box) return;
    if (!a) { box.hidden = true; return; }
    var form = document.getElementById("awayForm");
    form.until.value = a.until;
    if (a.first) { if (!form.dataset.sent) { form.dataset.sent = "1"; sendSeen(form); } return; }  // a first visit has no history to show
    document.getElementById("awayWhen").textContent = stamp(a.since) + " to " + stamp(a.until);
    var rows = [["Cash received", "MWK " + num(a.cash)], ["Payments", num(a.payments)], ["Contracts signed", num(a.signed)], ["Paid off", num(a.completed)]];
    if (a.earlier) rows.push(["Earlier records added or corrected", "MWK " + num(a.earlier)]);
    if (a.milestones.length) rows.push(["Milestones", a.milestones.join(", ")]);
    document.getElementById("awayFigures").innerHTML = rows.map(function (r) { return "<div><dt>" + esc(r[0]) + "</dt><dd>" + esc(r[1]) + "</dd></div>"; }).join("");
    box.hidden = false;
  }
  function sendSeen(form) {
    return fetch(form.action, { method: "POST", body: new FormData(form), credentials: "same-origin" });
  }
  var awayForm = document.getElementById("awayForm");
  if (awayForm) awayForm.addEventListener("submit", function (e) {
    e.preventDefault();
    sendSeen(awayForm).then(function (r) { if (r.ok) document.getElementById("beamAway").hidden = true; });
  });

  function render() {
    renderAlert(); renderPulse(); renderStones(); renderPhones(); renderFeed(); renderAway();
    document.querySelectorAll(".tile[data-metric]").forEach(renderTile);
    document.querySelectorAll("[data-chart]").forEach(renderChart);
  }

  // ── Live / stale ───────────────────────────────────────────────────────
  function showState() {
    if (!lastGood) { live.setAttribute("data-state", "wait"); live.textContent = "Connecting"; return; }
    var age = Date.now() - lastGood.getTime();
    if (age > STALE_AFTER) {
      live.setAttribute("data-state", "stale");
      live.textContent = "Not live · last update " + clock(lastGood);
    } else {
      var sync = data.source.last_sync;
      live.setAttribute("data-state", sync && !data.source.stale ? "live" : "stale");
      live.textContent = sync ? "Upya read " + stamp(sync) : "Nothing from Upya yet";
    }
  }

  function load() {
    fetch(cfg.dataUrl, { credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store" })
      .then(function (r) {
        if (r.redirected || !r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (d) { data = d; lastGood = new Date(); render(); showState(); })
      .catch(function () { showState(); });
  }
  load();
  setInterval(load, 60 * 1000);
  setInterval(function () { showState(); showDate(); }, 15 * 1000);
  window.addEventListener("online", load);

  // ── Full screen ───────────────────────────────────────────────────────
  var full = document.getElementById("beamFull");
  if (!root.requestFullscreen) full.hidden = true;
  full.addEventListener("click", function () { document.fullscreenElement ? document.exitFullscreen() : root.requestFullscreen(); });
  document.addEventListener("fullscreenchange", function () { full.textContent = document.fullscreenElement ? "Exit full screen" : "Full screen"; });

  // ── Screens and TV rotation ────────────────────────────────────────────
  var screens = Array.prototype.slice.call(document.querySelectorAll(".beam-screen"));
  var tabs = Array.prototype.slice.call(document.querySelectorAll(".beam-tabs button"));
  var current = 0, paused = false, timer = null, started = 0;
  var bar = document.querySelector("#beamRotation span");
  var pauseBtn = document.getElementById("beamPause");

  function show(i) {
    current = (i + screens.length) % screens.length;
    var key = screens[current].getAttribute("data-screen");
    screens.forEach(function (s, n) { s.classList.toggle("is-shown", n === current); });
    tabs.forEach(function (t) { t.setAttribute("aria-selected", t.getAttribute("data-screen") === key ? "true" : "false"); });
    started = Date.now();
    if (!cfg.tv) screens[current].scrollIntoView({ behavior: "smooth", block: "start" });
  }
  tabs.forEach(function (t, n) {
    t.addEventListener("click", function () { show(n); });
  });

  if (cfg.tv) {
    document.getElementById("beamRotation").hidden = false;
    pauseBtn.hidden = false;
    pauseBtn.addEventListener("click", function () {
      paused = !paused;
      pauseBtn.textContent = paused ? "Resume" : "Pause";
      started = Date.now();
    });
    show(0);
    timer = setInterval(function () {
      if (paused) { bar.style.width = "0"; return; }
      var p = (Date.now() - started) / (cfg.rotateSeconds * 1000);
      if (p >= 1) { show(current + 1); p = 0; }
      bar.style.width = Math.min(100, p * 100) + "%";
    }, 250);
    document.addEventListener("keydown", function (e) {
      if (e.key === "ArrowRight") show(current + 1);
      if (e.key === "ArrowLeft") show(current - 1);
      if (e.key === " ") { e.preventDefault(); pauseBtn.click(); }
    });
  } else {
    tabs[0] && tabs[0].setAttribute("aria-selected", "true");
  }
})();
