/* Tenga Beam: fetch the cached snapshot every minute, show when it stops being live,
   rotate screens in TV mode. Read-only: this script never sends anything but GET. */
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

  function renderChart(el) {
    var h = data.hourly;
    var max = Math.max(1, Math.max.apply(null, h.applications.concat(h.activations)));
    var W = 960, H = 180, pad = 22, slot = (W - pad) / 24, bw = Math.max(3, slot / 2 - 3);
    var bars = "";
    for (var i = 0; i < 24; i++) {
      var x = pad + i * slot;
      var a = h.applications[i] / max * (H - 30), b = h.activations[i] / max * (H - 30);
      var dim = i > h.current_hour ? ' opacity="0.25"' : "";
      bars += '<rect x="' + x + '" y="' + (H - 20 - a) + '" width="' + bw + '" height="' + a + '" rx="2" fill="#ff6a13"' + dim + '><title>' + i + ':00 applications ' + h.applications[i] + '</title></rect>';
      bars += '<rect x="' + (x + bw + 2) + '" y="' + (H - 20 - b) + '" width="' + bw + '" height="' + b + '" rx="2" fill="#34c77b"' + dim + '><title>' + i + ':00 activations ' + h.activations[i] + '</title></rect>';
      if (i % 3 === 0) bars += '<text x="' + x + '" y="' + (H - 4) + '" font-size="11" fill="currentColor" opacity="0.6">' + (i < 10 ? "0" : "") + i + ':00</text>';
    }
    el.innerHTML = '<div class="beam-chart__legend"><span><i style="background:#ff6a13"></i>Applications</span><span><i style="background:#34c77b"></i>Activations (deposit confirmed)</span><span>By hour, today · max ' + max + '</span></div>' +
      '<svg viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="none" role="img" aria-label="Applications and activations by hour today">' + bars + "</svg>";
  }

  function renderDistricts() {
    var body = document.querySelector("#beamDistricts tbody");
    var rows = data.risk.districts;
    if (!rows.length) { body.innerHTML = '<tr><td colspan="4">No open contracts.</td></tr>'; return; }
    body.innerHTML = rows.map(function (r) {
      return "<tr><td>" + esc(r.district) + "</td><td>" + num(r.contracts) + "</td><td>MWK " + num(r.outstanding) + "</td><td>" + (r.par_30 === null ? "—" : r.par_30.toFixed(1) + "%") + "</td></tr>";
    }).join("");
  }

  function render() {
    document.querySelectorAll(".tile[data-metric]").forEach(renderTile);
    document.querySelectorAll('[data-chart="hourly"]').forEach(renderChart);
    renderDistricts();
    var lp = document.querySelector("#beamLastPayment .tile__value");
    lp.textContent = data.operations.last_payment_at ? new Date(data.operations.last_payment_at).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "None yet";
  }

  // ── Live / stale ───────────────────────────────────────────────────────
  function showState() {
    if (!lastGood) { live.setAttribute("data-state", "wait"); live.textContent = "Connecting…"; return; }
    var age = Date.now() - lastGood.getTime();
    if (age > STALE_AFTER) {
      live.setAttribute("data-state", "stale");
      live.textContent = "Not live · last update " + clock(lastGood);
    } else {
      live.setAttribute("data-state", "live");
      live.textContent = "Live · figures from " + clock(new Date(data.computed_at));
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
