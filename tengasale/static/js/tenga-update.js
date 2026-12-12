/* Tenga refresh-to-update.
 *
 * The page carries the build it was rendered from (<meta name="tenga-build">).
 * We ask /api/app-version/ which build the server is serving now. A different
 * build, seen twice in a row (rolling deploys settle first), shows one small
 * notice. Nothing ever reloads by itself: the person chooses "Refresh to update",
 * and only when no work is in progress. Independent of the service worker.
 * No customer data is stored: only version numbers in sessionStorage.
 */
(function () {
  "use strict";
  if (window.__tengaUpdate) return; // one checker per page, even after HTMX swaps
  var meta = function (n) { var m = document.querySelector('meta[name="' + n + '"]'); return m ? m.content : ""; };
  var current = { version: meta("tenga-version"), build: meta("tenga-build") };
  if (!current.build) return;

  var ENDPOINT = "/api/app-version/";
  var EVERY = 5 * 60 * 1000, CONFIRM_AFTER = 20 * 1000, DEBOUNCE = 15 * 1000, MAX_BACKOFF = 30 * 60 * 1000;
  var KEY_DISMISSED = "tenga.update.later", KEY_UPDATING = "tenga.update.pending";
  var state = { pending: null, seen: 0, target: null, inflight: false, last: 0, failures: 0, timer: null };
  var api = window.__tengaUpdate = { check: function (force) { return check(force); }, state: state, current: current, isBusy: isBusy };
  var channel = ("BroadcastChannel" in window) ? new BroadcastChannel("tenga-update") : null;

  function ss(get, key, value) {
    try { if (get) return sessionStorage.getItem(key); if (value === null) sessionStorage.removeItem(key); else sessionStorage.setItem(key, value); } catch (e) { return null; }
  }

  function schedule(delay) {
    clearTimeout(state.timer);
    state.timer = setTimeout(function () { check(false); }, delay);
  }

  function check(force) {
    var now = Date.now();
    if (state.inflight) return Promise.resolve();
    if (!force && (document.hidden || now - state.last < DEBOUNCE)) { schedule(EVERY); return Promise.resolve(); }
    if (navigator.onLine === false) { schedule(EVERY); return Promise.resolve(); }
    state.inflight = true; state.last = now;
    return fetch(ENDPOINT, { cache: "no-store", credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("status " + r.status); return r.json(); })
      .then(function (data) { state.failures = 0; handle(data); })
      .catch(function () {
        state.failures += 1; // back off; a failed check is never shown as an update
        schedule(Math.min(MAX_BACKOFF, EVERY * Math.pow(2, state.failures - 1)));
        markCheck("failed");
      })
      .finally(function () { state.inflight = false; });
  }

  function handle(data) {
    if (!data || !data.build) { schedule(EVERY); return; }
    if (data.build === current.build) {
      // Same build (or a rollback back to ours): nothing to offer.
      state.pending = null; state.seen = 0;
      if (state.target) { state.target = null; hide(); }
      markCheck("current"); schedule(EVERY); return;
    }
    if (state.pending && state.pending.build === data.build) state.seen += 1;
    else { state.pending = data; state.seen = 1; }
    if (state.seen < 2) { schedule(CONFIRM_AFTER); markCheck("confirming"); return; }
    offer(data, true);
    schedule(EVERY);
  }

  function offer(data, announce) {
    var changed = !state.target || state.target.build !== data.build;
    state.target = data;
    if (data.version === current.version && data.build !== current.build && window.console) {
      console.warn("Tenga release process: build changed without a version bump (" + current.build + " → " + data.build + ").");
    }
    if (announce && channel && changed) channel.postMessage({ type: "target", data: data });
    markCheck("available");
    showMenuItem(true);
    if (ss(true, KEY_DISMISSED) === data.build) return; // "Later" for this release, this session
    render();
  }

  // ── Work in progress guard ───────────────────────────────────────────────
  var dirty = new WeakSet();
  document.addEventListener("input", markDirty, true);
  document.addEventListener("change", markDirty, true);
  document.addEventListener("submit", function (e) { if (e.target && e.target.method && e.target.method.toLowerCase() === "post") { dirty.delete(e.target); e.target.setAttribute("data-update-submitting", ""); } }, true);
  window.addEventListener("pageshow", function () { document.querySelectorAll("[data-update-submitting]").forEach(function (f) { f.removeAttribute("data-update-submitting"); }); });
  function markDirty(e) {
    var el = e.target, form = el && el.form;
    if (!form || el.type === "search" || (form.method || "get").toLowerCase() !== "post") return;
    if (el.closest && el.closest(".tenga-update")) return;
    dirty.add(form);
  }
  function isBusy() {
    if (document.querySelector("[data-update-guard], [data-update-submitting], button.is-loading, [aria-busy='true']:not(.tenga-update *)")) return true;
    if (window.tengaCaptureActive) return true; // ID / selfie capture sets this while the camera is open
    var videos = document.querySelectorAll("video");
    for (var i = 0; i < videos.length; i++) { var s = videos[i].srcObject; if (s && s.active) return true; }
    var forms = document.forms;
    for (var j = 0; j < forms.length; j++) if (dirty.has(forms[j])) return true;
    return false;
  }

  // ── Notice ───────────────────────────────────────────────────────────────
  var box = null;
  function newer(a, b) { // true when release a is higher than b
    var x = String(a || "").split(".").map(Number), y = String(b || "").split(".").map(Number);
    for (var i = 0; i < 3; i++) { if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) > (y[i] || 0); }
    return false;
  }
  // A rollback is offered as a neutral update, never as an older number "ready".
  function label(t) { return t.version && newer(t.version, current.version) ? "Tenga v" + t.version + " is ready" : "A Tenga update is ready"; }
  function render(message) {
    var t = state.target; if (!t) return;
    if (!box) {
      box = document.createElement("section");
      box.className = "tenga-update";
      box.setAttribute("role", "status");
      box.setAttribute("aria-live", "polite");
      box.setAttribute("aria-labelledby", "tenga-update-title");
      box.setAttribute("data-testid", "update-notice");
      document.body.appendChild(box);
      box.addEventListener("keydown", function (e) { if (e.key === "Escape") later(); });
    }
    box.innerHTML =
      '<div class="tenga-update__text"><strong id="tenga-update-title"></strong><span class="tenga-update__sub"></span></div>' +
      '<div class="tenga-update__actions">' +
      '<button type="button" class="tenga-update__primary" data-update-refresh>Refresh to update</button>' +
      '<button type="button" class="tenga-update__quiet" data-update-later>Later</button>' +
      (t.has_notes ? '<button type="button" class="tenga-update__link" data-update-notes>What’s new</button>' : "") +
      "</div>";
    box.querySelector("#tenga-update-title").textContent = label(t);
    box.querySelector(".tenga-update__sub").textContent = message || "Refresh to get the latest improvements.";
    box.classList.toggle("is-warning", !!message);
    box.querySelector("[data-update-refresh]").addEventListener("click", refresh);
    box.querySelector("[data-update-later]").addEventListener("click", later);
    var notes = box.querySelector("[data-update-notes]");
    if (notes) notes.addEventListener("click", function () { openNotes(t); });
    box.hidden = false;
    place();
  }
  function hide() { if (box) box.hidden = true; showMenuItem(false); }
  function later() {
    if (state.target) ss(false, KEY_DISMISSED, state.target.build);
    if (box) box.hidden = true;
    var opener = document.querySelector("[data-tenga-update-open]"); if (opener) opener.focus({ preventScroll: true });
  }
  function refresh() {
    if (!state.target) return;
    if (isBusy()) { render("Finish or save your work to update."); return; }
    var prev = {}; try { prev = JSON.parse(ss(true, KEY_UPDATING) || "{}"); } catch (e) { prev = {}; }
    var tries = prev.to === state.target.build ? (prev.tries || 0) + 1 : 1;
    if (tries > 2) { render("The update didn’t finish. Check your connection and try again in a minute."); ss(false, KEY_UPDATING, null); return; }
    ss(false, KEY_UPDATING, JSON.stringify({ to: state.target.build, version: state.target.version, from: current.build, tries: tries, at: Date.now() }));
    if (box) { var b = box.querySelector("[data-update-refresh]"); b.disabled = true; b.textContent = "Updating…"; }
    // A plain GET of the page the person is on: keeps the session, never replays a POST.
    window.location.replace(window.location.pathname + window.location.search + window.location.hash);
  }

  // After the reload: confirm the build the new page actually reports.
  (function confirmUpdated() {
    var raw = ss(true, KEY_UPDATING); if (!raw) return;
    var u; try { u = JSON.parse(raw); } catch (e) { ss(false, KEY_UPDATING, null); return; }
    if (!u || Date.now() - (u.at || 0) > 10 * 60 * 1000) { ss(false, KEY_UPDATING, null); return; }
    if (current.build === u.to) {
      ss(false, KEY_UPDATING, null); ss(false, KEY_DISMISSED, null);
      toast("Updated to Tenga v" + current.version);
    } else if (current.build === u.from) {
      // Still the old build (a worker had not switched yet): offer a retry, never loop.
      state.target = { version: u.version, build: u.to, has_notes: false };
      document.addEventListener("DOMContentLoaded", function () { render("The update didn’t load yet. Try again in a moment."); });
      if (document.readyState !== "loading") render("The update didn’t load yet. Try again in a moment.");
    } else {
      ss(false, KEY_UPDATING, null);
    }
  })();

  function toast(text) {
    var go = function () {
      var t = document.createElement("div");
      t.className = "tenga-update tenga-update--done"; t.setAttribute("role", "status"); t.setAttribute("data-testid", "update-done");
      t.innerHTML = '<i class="bi bi-check-circle" aria-hidden="true"></i><span></span>';
      t.querySelector("span").textContent = text;
      document.body.appendChild(t); place(t);
      setTimeout(function () { t.remove(); }, 6000);
    };
    if (document.body) go(); else document.addEventListener("DOMContentLoaded", go);
  }

  // Never cover Save, Submit or Pay: sit above the phone nav; move up if a submit button is underneath.
  function place(el) {
    el = el || box; if (!el || el.hidden) return;
    var nav = document.querySelector(".ts-mobile-role-nav");
    var navH = nav && getComputedStyle(nav).display !== "none" ? nav.getBoundingClientRect().height : 0;
    el.style.setProperty("--tu-bottom", navH + "px");
    el.classList.remove("is-top");
    var r = el.getBoundingClientRect();
    var blockers = document.querySelectorAll("button[type=submit], input[type=submit], [data-update-avoid]");
    for (var i = 0; i < blockers.length; i++) {
      if (el.contains(blockers[i])) continue;
      var b = blockers[i].getBoundingClientRect();
      if (b.width && b.height && b.bottom > r.top && b.top < r.bottom && b.right > r.left && b.left < r.right) { el.classList.add("is-top"); break; }
    }
  }
  var placeQueued = false;
  window.addEventListener("scroll", function () { if (placeQueued) return; placeQueued = true; requestAnimationFrame(function () { placeQueued = false; place(); }); }, { passive: true });
  window.addEventListener("resize", function () { place(); });

  // ── What's new ───────────────────────────────────────────────────────────
  function openNotes(t) {
    var dlg = document.createElement("dialog");
    dlg.className = "tenga-update-notes"; dlg.setAttribute("aria-labelledby", "tenga-notes-title");
    dlg.innerHTML = '<h2 id="tenga-notes-title"></h2><p class="tenga-update-notes__date"></p><ul></ul>' +
      '<div class="tenga-update-notes__actions"><a href="/about/">Release history</a><button type="button" value="close">Close</button></div>';
    dlg.querySelector("h2").textContent = "What’s new in Tenga v" + t.version;
    dlg.querySelector(".tenga-update-notes__date").textContent = t.date ? "Released " + t.date : "";
    (t.notes || []).slice(0, 3).forEach(function (n) { var li = document.createElement("li"); li.textContent = n; dlg.querySelector("ul").appendChild(li); });
    dlg.querySelector("button").addEventListener("click", function () { dlg.close(); });
    dlg.addEventListener("close", function () { dlg.remove(); });
    document.body.appendChild(dlg);
    if (dlg.showModal) dlg.showModal(); else dlg.setAttribute("open", "");
  }

  // Account menu "Update available" reopens a dismissed notice.
  function showMenuItem(on) { document.querySelectorAll("[data-tenga-update-open]").forEach(function (b) { b.hidden = !on; }); }
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-tenga-update-open]");
    if (b && state.target) { ss(false, KEY_DISMISSED, null); render(); var p = box && box.querySelector("[data-update-refresh]"); if (p) p.focus(); }
    var c = e.target.closest && e.target.closest("[data-tenga-update-check]");
    if (c) { c.disabled = true; markCheck("checking"); check(true).then(function () { c.disabled = false; if (state.pending && !state.target) setTimeout(function () { check(true); }, 3000); }); }
  });
  function markCheck(status) {
    document.querySelectorAll("[data-tenga-update-status]").forEach(function (el) {
      el.textContent = { current: "You’re on the latest version.", checking: "Checking…", confirming: "A new version is being released. Checking again shortly…",
        available: "Tenga v" + (state.target && state.target.version) + " is ready. Use Refresh to update.", failed: "Couldn’t check right now. We’ll try again." }[status] || "";
    });
  }

  if (channel) channel.onmessage = function (e) {
    if (e.data && e.data.type === "target" && e.data.data && e.data.data.build !== current.build) offer(e.data.data, false);
  };
  document.addEventListener("visibilitychange", function () { if (!document.hidden) check(false); });
  window.addEventListener("online", function () { check(true); });
  setTimeout(function () { check(true); }, 3000); // launch
})();
