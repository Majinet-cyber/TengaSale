/* Tenga public landing. Progressive enhancement only: every section is readable
   without this script. The lock simulator is presentation-only and makes no
   network request of any kind. */
(() => {
  "use strict";
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const money = value => `MWK ${new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 }).format(value)}`;
  const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  const UNIT = { daily: "day", weekly: "week", monthly: "month" };

  /* ---------- Header + mobile menu ---------- */
  const header = $(".site-header");
  const menuButton = $("#menuButton");
  const navLinks = $("#navLinks");
  const onScroll = () => header && header.classList.toggle("scrolled", window.scrollY > 8);
  window.addEventListener("scroll", onScroll, { passive: true });
  onScroll();

  const setMenu = open => {
    if (!navLinks || !menuButton) return;
    navLinks.dataset.open = String(open);
    menuButton.setAttribute("aria-expanded", String(open));
    menuButton.setAttribute("aria-label", open ? "Close menu" : "Open menu");
    document.body.classList.toggle("mobile-menu-open", open);
    if (open) $("a", navLinks)?.focus();
  };
  menuButton?.addEventListener("click", () => setMenu(navLinks.dataset.open !== "true"));
  $$("a", navLinks || document.createElement("div")).forEach(link => link.addEventListener("click", () => setMenu(false)));
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || navLinks?.dataset.open !== "true") return;
    setMenu(false);
    menuButton.focus();
  });
  navLinks?.addEventListener("keydown", event => {
    if (event.key !== "Tab" || navLinks.dataset.open !== "true") return;
    const items = [...$$("a", navLinks), menuButton];
    const index = items.indexOf(document.activeElement);
    if (event.shiftKey && index === 0) { event.preventDefault(); menuButton.focus(); }
    else if (!event.shiftKey && index === items.length - 2) { event.preventDefault(); menuButton.focus(); }
  });
  window.matchMedia("(min-width: 960px)").addEventListener?.("change", event => { if (event.matches) setMenu(false); });

  /* ---------- Support form prefill ---------- */
  const supportCategory = $("#id_category");
  const subjectInput = $("#id_subject");
  const offerInput = $("#id_offer");
  const offerVersionInput = $("#id_offer_version");
  const selectedOffer = $("#selectedOffer");
  const originatingPage = $("#originatingPage");
  if (originatingPage) originatingPage.value = window.location.href;

  const goToSupport = () => {
    $("#support")?.scrollIntoView({ behavior: reduceMotion.matches ? "auto" : "smooth" });
    window.setTimeout(() => (subjectInput || $("#id_full_name"))?.focus({ preventScroll: true }), reduceMotion.matches ? 0 : 450);
  };
  document.addEventListener("click", event => {
    const link = event.target.closest("[data-support-category]");
    if (!link || !supportCategory) return;
    event.preventDefault();
    supportCategory.value = link.dataset.supportCategory;
    if (link.dataset.supportSubject && subjectInput && !subjectInput.value) subjectInput.value = link.dataset.supportSubject;
    goToSupport();
  });

  const selectOfferForEnquiry = phone => {
    if (!offerInput || !selectedOffer) return;
    offerInput.value = phone.id;
    if (offerVersionInput) offerVersionInput.value = phone.version;
    if (supportCategory) supportCategory.value = "new_application";
    if (subjectInput) subjectInput.value = `Phone enquiry: ${phone.name}`;
    $("#selectedOfferName").textContent = phone.name;
    $("#selectedOfferTerms").textContent = termsSummary(phone);
    selectedOffer.hidden = false;
    const url = new URL(window.location.href);
    url.searchParams.set("offer", phone.id);
    url.searchParams.set("v", phone.version);
    url.hash = "support";
    history.replaceState(null, "", url);
    goToSupport();
  };
  $("#selectedOfferClear")?.addEventListener("click", () => {
    if (offerInput) offerInput.value = "";
    if (offerVersionInput) offerVersionInput.value = "";
    selectedOffer.hidden = true;
    const url = new URL(window.location.href);
    url.searchParams.delete("offer");
    url.searchParams.delete("v");
    history.replaceState(null, "", url);
  });

  /* ---------- Catalogue ---------- */
  const phoneGrid = $("#phoneGrid");
  const catalogueError = $("#catalogueError");
  let offers = [];
  let brandFilter = "";
  let query = "";

  function termsSummary(phone) {
    const unit = UNIT[phone.frequency] || phone.frequency;
    return `Deposit ${money(phone.deposit)} · ${money(phone.installment)} per ${unit} · ${phone.installment_count} payments · total ${money(phone.total)}`;
  }

  function cardHtml(phone) {
    // Every card renders the same rows in the same order (photo, brand, name,
    // spec, price, terms, note, action) so side-by-side cards share row lines
    // through CSS subgrid. Values come only from the offer; nothing is padded.
    const unit = UNIT[phone.frequency] || phone.frequency;
    const hasPlan = phone.installment > 0 && phone.installment_count > 0 && Number.isFinite(phone.deposit);
    const visual = phone.image
      ? `<img class="catalogue-phone-photo" src="${escapeHtml(phone.image)}"${phone.image_srcset ? ` srcset="${escapeHtml(phone.image_srcset)}" sizes="(min-width: 1024px) 340px, (min-width: 640px) 45vw, 90vw"` : ""} alt="${escapeHtml(phone.image_alt)}" width="${phone.image_width || ""}" height="${phone.image_height || ""}" loading="lazy" decoding="async">`
      : `<div class="catalogue-phone-photo catalogue-phone-photo--pending" role="img" aria-label="Photo of ${escapeHtml(phone.name)} not yet available"><span>Photo not yet available</span></div>`;
    const final = phone.final_installment ?? phone.installment;
    const lead = hasPlan
      ? `<p class="phone-pricing__lead"><strong>${money(phone.installment)}</strong><span>per ${unit}</span></p>`
      : `<p class="phone-pricing__lead phone-pricing__lead--none"><strong>Pricing during application</strong></p>`;
    const terms = hasPlan ? `
        <dl class="phone-terms" data-testid="phone-pricing">
          <div><dt>Deposit today</dt><dd data-testid="phone-deposit">${money(phone.deposit)}</dd></div>
          <div><dt>Payments</dt><dd>${phone.installment_count} ${escapeHtml(phone.frequency)}</dd></div>
          <div><dt>Each payment</dt><dd data-testid="phone-each">${money(phone.installment)}${final !== phone.installment ? `<small class="phone-terms__last" data-testid="phone-final">last one ${money(final)} (rounding)</small>` : ""}</dd></div>
          <div><dt>Duration</dt><dd>${phone.term_months} months</dd></div>
          <div class="phone-terms__total"><dt>Total payable</dt><dd>${money(phone.total)}</dd></div>
        </dl>` : `<div class="phone-terms phone-terms--none" data-testid="phone-pricing-unavailable">Ask a Tenga merchant for this phone’s plan.</div>`;
    const note = hasPlan ? `${escapeHtml(phone.status)} · Cash price ${money(phone.cash_price)}` : escapeHtml(phone.status || "");
    const brand = phone.logo
      ? `<span class="phone-brand"><span class="brand-plate brand-plate--small"><img src="${escapeHtml(phone.logo)}" alt="${escapeHtml(phone.brand_display || phone.brand)}" height="16"></span></span>`
      : `<span class="phone-brand spec">${escapeHtml(phone.brand_display || phone.brand)}</span>`;
    return `
    <article class="phone-card" id="offer-${phone.id}" data-offer-id="${phone.id}" data-phone-brand="${escapeHtml(phone.brand)}">
      <div class="phone-visual">${visual}</div>
      ${brand}
      <h3 class="phone-name">${escapeHtml(phone.name)}</h3>
      <p class="phone-spec spec">${escapeHtml(phone.spec)}${phone.condition ? ` · ${escapeHtml(phone.condition)}` : ""}</p>
      ${lead}
      ${terms}
      <p class="phone-plan-note">${note}</p>
      <div class="phone-actions"><button class="button button-primary" type="button" data-choose-offer="${phone.id}">Ask about this phone<span class="visually-hidden">: ${escapeHtml(phone.name)}</span></button></div>
    </article>`;
  }

  function renderPhones() {
    if (!phoneGrid) return;
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    const visible = offers.filter(phone => {
      if (brandFilter && phone.brand !== brandFilter) return false;
      const text = `${phone.brand_display} ${phone.name} ${phone.spec}`.toLowerCase();
      return words.every(word => text.includes(word));
    });
    phoneGrid.innerHTML = visible.map(cardHtml).join("");
    const empty = $("#brandEmpty");
    if (empty) {
      const chip = brandFilter ? $(`.brand-chip[data-brand="${CSS.escape(brandFilter)}"]`) : null;
      const none = !!brandFilter && !offers.some(phone => phone.brand === brandFilter);
      empty.hidden = !none;
      if (none) {
        const label = chip ? ($("img", chip)?.alt || chip.textContent.trim()) : brandFilter;
        $("#brandEmptyTitle").textContent = label;
        const ask = $("#brandEmptyAsk");
        ask.textContent = `Ask about ${label}`;
        ask.dataset.supportSubject = `${label} phones`;
      }
    }
    const count = $("#catalogueCount");
    if (count && brandFilter && !visible.length && !query) count.textContent = "";
    else if (count && offers.length) {
      count.textContent = visible.length
        ? `${visible.length} ${visible.length === 1 ? "phone" : "phones"} available`
        : "No phone matches that search. Try another model or storage size.";
    }
    const selected = phoneGrid.dataset.selectedOffer;
    if (selected) $(`#offer-${selected}`)?.classList.add("is-selected");
  }

  function loadOffers() {
    const node = $("#publicPhoneOffers");
    try {
      offers = node ? JSON.parse(node.textContent) || [] : [];
      if (catalogueError) catalogueError.hidden = true;
      renderPhones();
    } catch (error) {
      if (catalogueError) catalogueError.hidden = false;
    }
  }
  $("#catalogueRetry")?.addEventListener("click", () => window.location.reload());

  $("#brandFilter")?.addEventListener("click", event => {
    const chip = event.target.closest(".brand-chip");
    if (!chip) return;
    brandFilter = chip.dataset.brand;
    $$(".brand-chip").forEach(item => {
      item.classList.toggle("is-selected", item === chip);
      item.setAttribute("aria-pressed", String(item === chip));
    });
    renderPhones();
  });
  $("#catalogueSearch")?.addEventListener("input", event => { query = event.target.value; renderPhones(); });
  phoneGrid?.addEventListener("click", event => {
    const button = event.target.closest("[data-choose-offer]");
    if (!button) return;
    const phone = offers.find(item => String(item.id) === button.dataset.chooseOffer);
    if (phone) selectOfferForEnquiry(phone);
  });
  document.addEventListener("click", event => {
    const link = event.target.closest("[data-offer-link]");
    if (!link) return;
    event.preventDefault();
    const card = $(`#offer-${link.dataset.offerLink}`);
    (card || $("#phones"))?.scrollIntoView({ behavior: reduceMotion.matches ? "auto" : "smooth" });
  });
  loadOffers();

  /* ---------- Shared motion timebase (simulator + map) ----------
     Both animations are pure functions of elapsed time, advanced by one
     requestAnimationFrame loop. Each runs only while at least ~45% on screen,
     the tab is visible, motion is allowed and the visitor has not paused it.
     Presentation only: nothing here makes a network request. */
  const clamp01 = x => Math.max(0, Math.min(1, x));
  const smooth = x => { const u = clamp01(x); return u * u * (3 - 2 * u); };
  const ease = (t, a, b) => smooth((t - a) / (b - a));
  const windowAt = (t, a, b, d = 0.38) => ease(t, a, a + d) * (1 - ease(t, b - d, b));
  const PAUSE_KEY = "tenga.landing.paused.";
  const remembered = id => { try { return sessionStorage.getItem(PAUSE_KEY + id) === "1"; } catch (e) { return false; } };
  const remember = (id, on) => { try { on ? sessionStorage.setItem(PAUSE_KEY + id, "1") : sessionStorage.removeItem(PAUSE_KEY + id); } catch (e) { /* private mode */ } };
  const players = [];
  const makePlayer = ({ id, root, button, label, draw, still }) => {
    const player = { id, root, button, label, draw, still, ms: 0, paused: remembered(id), visible: false, frames: 0 };
    player.setPaused = on => {
      player.paused = on;
      remember(id, on);
      button.classList.toggle("is-paused", on);
      button.setAttribute("aria-pressed", String(on));
      button.setAttribute("aria-label", `${on ? "Resume" : "Pause"} ${label}`);
      root.dataset.playing = String(!on);
    };
    button.addEventListener("click", () => player.setPaused(!player.paused));
    player.setPaused(player.paused);
    players.push(player);
    return player;
  };
  const motionAllowed = () => !reduceMotion.matches;
  const renderStill = () => players.forEach(p => p.draw(motionAllowed() ? p.ms / 1000 : p.still));
  let lastFrame = performance.now();
  const tick = now => {
    const dt = Math.max(0, Math.min(90, now - lastFrame));
    lastFrame = now;
    if (motionAllowed() && !document.hidden) {
      players.forEach(p => {
        if (p.paused || !p.visible) return;
        p.ms += dt;
        p.frames += 1;
        p.draw(p.ms / 1000);
      });
    }
    requestAnimationFrame(tick);
  };
  reduceMotion.addEventListener?.("change", () => { document.documentElement.classList.toggle("tl-reduced", reduceMotion.matches); renderStill(); });
  document.documentElement.classList.toggle("tl-reduced", reduceMotion.matches);

  /* ---------- How access works: lock / unlock illustration ---------- */
  (() => {
    const root = $("#lockSim");
    if (!root) return;
    const q = id => document.getElementById(id);
    const glass = $("#lockUi");
    const caption = $("#simCaption");
    const CYCLE = 16;
    const BREAKS = [0, 2.5, 5, 7.5, 10, 12.5, 16];
    const TITLES = ["A school message arrives", "A reminder before the due date", "Later · Payment overdue", "Mobile money payment · Still locked", "Payment confirmed · Unlocking", "Access restored"];
    const STATES = ["use", "reminder", "overdue", "paying", "confirmed", "restored"];
    const move = (el, y = 0, scale = 1) => { if (el) el.style.transform = `translateY(${y}px) scale(${scale})`; };
    const setText = (el, text) => { if (el && el.textContent !== text) el.textContent = text; };
    const steps = $$("#simStep i");
    const icons = $$(".home .ico", glass);
    const drop = (el, t, start, end) => {
      const amount = windowAt(t, start, end, 0.39);
      el.style.opacity = amount;
      move(el, (1 - amount) * -133 + 5 * Math.sin((t - start) * 10) * Math.exp(-Math.max(0, t - start - 0.32) * 5), 0.97 + 0.03 * amount);
    };
    const draw = sec => {
      const t = ((sec % CYCLE) + CYCLE) % CYCLE;
      const stage = Math.max(0, BREAKS.findIndex(v => t < v) - 1);
      root.dataset.state = STATES[stage];
      glass.dataset.state = STATES[stage];
      setText(caption, reduceMotion.matches ? "Reminder → Lock → Payment → Access restored" : (t > 14.9 ? "Back to your revision notes" : TITLES[stage]));
      steps.forEach((el, k) => { el.style.transform = `scaleX(${clamp01((t - BREAKS[k]) / (BREAKS[k + 1] - BREAKS[k]))})`; });
      drop(q("sim-school"), t, -0.35, 2.6);
      drop(q("sim-remind"), t, 2.6, 5.03);
      drop(q("sim-restored"), t, 12.39, 14.92);
      if (t > 14.72) drop(q("sim-school"), t, 14.72, 17);
      const fog = windowAt(t, 4.95, 12.48, 0.58);
      const locked = windowAt(t, 5.09, 12.41, 0.5);
      const open = ease(t, 10.55, 11.25);
      q("sim-shade").style.opacity = fog;
      q("sim-locked").style.opacity = locked;
      move(q("sim-locked"), (1 - locked) * 8, 0.88 + 0.12 * locked);
      const confirmed = t >= 10;
      const ring = q("sim-ring");
      ring.style.stroke = confirmed ? "#66edbb" : "#ff9245";
      ring.setAttribute("stroke-dashoffset", t < 7.5 ? 100 - 100 * ease(t, 5.25, 6.67) : t < 10 ? 100 - 100 * ease(t, 7.5, 10) : 0);
      const swing = (1 - ease(t, 5.4, 6.1)) + open;
      const loop = q("sim-loop");
      loop.setAttribute("transform", `translate(0 ${-5 * swing}) rotate(${-39 * swing} 60 73)`);
      loop.setAttribute("stroke", confirmed ? "#8ef2cd" : "#ffb179");
      q("sim-pad").setAttribute("fill", confirmed ? "#66edbb" : "#ff9245");
      q("sim-key").style.opacity = 1 - ease(t, 9.92, 10.08);
      q("sim-check").setAttribute("stroke-dashoffset", 100 - 100 * ease(t, 10.06, 10.6));
      setText(q("sim-ltitle"), t < 7.5 ? "Payment overdue" : t < 10 ? "Confirming payment" : t < 11.2 ? "Payment confirmed" : "Access restored");
      setText(q("sim-lsub"), t < 7.5 ? "Access is restricted." : t < 10 ? "The phone is still locked." : t < 11.2 ? "Restoring access…" : "Welcome back.");
      const pay = windowAt(t, 7.45, 10.93, 0.37);
      q("sim-pay").style.opacity = pay;
      move(q("sim-pay"), (1 - pay) * 186);
      const bar = $(".payprogress i", glass);
      if (bar) bar.style.transform = `scaleX(${ease(t, 7.75, 9.99)})`;
      setText(q("sim-payment-label"), confirmed ? "Payment confirmed" : "Confirming payment…");
      const sheen = q("sim-sheen");
      sheen.style.opacity = windowAt(t, 11.52, 12.63, 0.18);
      sheen.style.transform = `translateX(${-110 + 220 * ease(t, 11.52, 12.63)}%)`;
      move($(".home", glass), 0, 1 - 0.07 * fog);
      icons.forEach((el, i) => {
        const x = t - 11.79 - i * 0.076;
        const d = t > 11.15 && t < 14.8 ? 1 - ease(x, 0, 0.49) : 0;
        move(el, d * 21, 1 - 0.22 * d);
        el.style.opacity = 1 - d;
      });
    };
    const frame = $(".frame", root);
    const device = $(".device", root);
    const fit = () => { if (frame && device) device.style.transform = `scale(${frame.getBoundingClientRect().width / 278})`; };
    if ("ResizeObserver" in window && frame) new ResizeObserver(fit).observe(frame);
    fit();
    const player = makePlayer({ id: "phone", root, button: $("#simPause"), label: "access animation", draw, still: 13.8 });
    window.tengaLandingMotion = window.tengaLandingMotion || {};
    window.tengaLandingMotion.phone = player;
  })();

  /* ---------- Regional map tour ---------- */
  (() => {
    const root = $("#marketMap");
    const dataNode = $("#marketData");
    if (!root || !dataNode) return;
    let markets = [];
    try { markets = JSON.parse(dataNode.textContent) || []; } catch (e) { return; }
    if (!markets.length) return;
    const STOP = 6.5;
    const shapes = markets.map(m => document.getElementById(`land-${m.code}`));
    const pins = markets.map(m => $(`.market-pin--${m.key}`, root));
    const buttons = markets.map(m => $(`.countrybar [data-market="${m.key}"]`, root));
    const flight = $("#rmFlight");
    const traveller = $("#rmTraveller");
    const out = {
      name: $("#mkName"), state: $("#mkState"), source: $("#mkSource"), year: $("#mkYear"),
      web: $("#mkWeb"), power: $("#mkPower"), webBar: $("#mkWebBar"), powerBar: $("#mkPowerBar"),
      note: $("#mkNote"), copy: $("#mkCopy"), cta: $("#mkCta"),
    };
    let shown = -1;
    const show = i => {
      const m = markets[i];
      shown = i;
      root.dataset.selected = m.key;
      markets.forEach((q, j) => {
        const on = j === i;
        if (shapes[j]) {
          shapes[j].style.fill = on ? (j === 0 ? "#f57630" : "#277eae") : (j === 0 ? "#995034" : "#365778");
          shapes[j].style.stroke = on ? "#ebf2ff" : "#7994ad";
          shapes[j].classList.toggle("is-selected", on);
        }
        pins[j]?.classList.toggle("is-selected", on);
        if (buttons[j]) {
          buttons[j].classList.toggle("is-selected", on);
          buttons[j].setAttribute("aria-pressed", String(on));
          const bar = $(".progress", buttons[j]);
          if (bar) bar.style.transform = "scaleX(0)";
        }
      });
      out.name.textContent = m.name;
      out.state.textContent = m.status;
      out.state.classList.toggle("live", !!m.live);
      out.source.href = m.source;
      out.year.textContent = m.year;
      out.web.textContent = `${m.internet}%`;
      out.power.textContent = `${m.electricity}%`;
      out.note.textContent = m.note;
      out.copy.textContent = m.copy;
      if (m.live) {
        out.cta.textContent = "See available phones";
        out.cta.href = "#phones";
        out.cta.className = "button button-primary";
        delete out.cta.dataset.supportCategory;
      } else {
        out.cta.textContent = `Ask about ${m.name}`;
        out.cta.href = "#support";
        out.cta.className = "button button-ghost";
        out.cta.dataset.supportCategory = "general";
        out.cta.dataset.supportSubject = `Tenga in ${m.name}`;
      }
    };
    const draw = sec => {
      const n = markets.length;
      const i = Math.floor(sec / STOP) % n;
      const t = sec % STOP;
      if (i !== shown) show(i);
      const c = markets[i];
      const next = markets[(i + 1) % n];
      const halo = $(".halo", pins[i]);
      if (halo) {
        const pulse = (t % 1.75) / 1.75;
        halo.setAttribute("r", reduceMotion.matches ? 12 : 8 + pulse * 19);
        halo.style.opacity = reduceMotion.matches ? 0.8 : 1 - pulse;
      }
      const mx = (c.x + next.x) / 2 + (next.y - c.y) * 0.19;
      const my = (c.y + next.y) / 2 - (next.x - c.x) * 0.19;
      const f = ease(t, 5, 6.47);
      const x1 = (1 - f) * c.x + f * mx, y1 = (1 - f) * c.y + f * my;
      const x2 = (1 - f) * x1 + f * ((1 - f) * mx + f * next.x), y2 = (1 - f) * y1 + f * ((1 - f) * my + f * next.y);
      if (flight) { flight.setAttribute("d", `M${c.x} ${c.y} Q${x1} ${y1} ${x2} ${y2}`); flight.style.opacity = reduceMotion.matches ? 0 : windowAt(t, 4.96, 6.49, 0.13); }
      if (traveller) { traveller.setAttribute("cx", x2); traveller.setAttribute("cy", y2); traveller.style.opacity = reduceMotion.matches ? 0 : windowAt(t, 4.96, 6.49, 0.13); }
      const bar = buttons[i] && $(".progress", buttons[i]);
      if (bar) bar.style.transform = `scaleX(${reduceMotion.matches || player?.paused ? 1 : t / STOP})`;
      out.webBar.style.transform = `scaleX(${c.internet / 100 * (reduceMotion.matches ? 1 : ease(t, 0, 0.79))})`;
      out.powerBar.style.transform = `scaleX(${c.electricity / 100 * (reduceMotion.matches ? 1 : ease(t, 0.04, 0.93))})`;
    };
    const player = makePlayer({ id: "map", root, button: $("#mapPause"), label: "country tour", draw, still: 1.2 });
    const select = i => {
      // A chosen country holds (tour paused) until the visitor resumes it.
      player.ms = i * STOP * 1000 + 1600;
      player.setPaused(true);
      draw(player.ms / 1000);
    };
    markets.forEach((m, i) => {
      [shapes[i], pins[i], buttons[i]].forEach(el => el?.addEventListener("click", () => select(i)));
      if (shapes[i]) shapes[i].style.cursor = "pointer";
    });
    window.tengaLandingMotion = window.tengaLandingMotion || {};
    window.tengaLandingMotion.map = player;
  })();

  if (players.length) {
    if ("IntersectionObserver" in window) {
      const observer = new IntersectionObserver(entries => entries.forEach(entry => {
        const p = players.find(item => item.root === entry.target);
        if (p) p.visible = entry.isIntersecting && entry.intersectionRatio >= 0.45;
      }), { threshold: [0, 0.45, 0.5] });
      players.forEach(p => observer.observe(p.root));
    } else {
      players.forEach(p => { p.visible = true; });
    }
    renderStill();
    requestAnimationFrame(tick);
  }

  /* ---------- Solar quote: carry the chosen uses into the enquiry ---------- */
  $("#solarQuote")?.addEventListener("click", () => {
    const uses = $$("#solarUses input:checked").map(box => box.value);
    const message = $("#id_message");
    if (message && uses.length && !message.value.trim()) message.value = `I would like to power: ${uses.join(", ")}.`;
    if (subjectInput) subjectInput.value = "Solar home system quote";
  }, true);

  /* ---------- FAQ + routes ---------- */
  $$(".faq-item").forEach(item => {
    const summary = $("summary", item);
    summary?.setAttribute("aria-expanded", String(item.open));
    item.addEventListener("toggle", () => summary?.setAttribute("aria-expanded", String(item.open)));
  });
  const routeState = $("#landingRouteState");
  const supportForm = $("#supportForm");
  if (routeState?.dataset.section && !window.location.hash) {
    requestAnimationFrame(() => document.getElementById(routeState.dataset.section)?.scrollIntoView({ behavior: "auto" }));
  }
  if (supportForm?.querySelector(".field-error, .form-notice--error")) $("#support")?.scrollIntoView({ behavior: "auto" });
})();
