/*
 * Tenga KYC capture (master brief §8).
 *
 * Named slots in one ordered list: ID front → ID back → customer photo → review.
 * The camera crop is computed from the on-screen guide (kyc-crop.js), every
 * candidate is checked by the merchant before it is saved, and a save only
 * counts as "Captured" after the server stored and re-read the file.
 * No image ever goes to localStorage, sessionStorage or a cache.
 */
(function () {
  'use strict';

  var form = document.querySelector('[data-kyc-form]');
  if (!form || !window.KycCrop) return;
  var Crop = window.KycCrop;

  var SLOTS = [
    { key: 'id_front', field: 'id_front_image', kind: 'card', label: 'ID front', facing: 'environment',
      title: 'Check the ID photo', next: 'Use photo · capture back' },
    { key: 'id_back', field: 'id_back_image', kind: 'card', label: 'ID back', facing: 'environment',
      title: 'Check the ID photo', next: 'Use photo · take customer photo' },
    { key: 'customer_face', field: 'customer_face_image', kind: 'portrait', label: 'Customer photo', facing: 'user',
      title: 'Check customer photo', next: 'Use photo · review' }
  ];
  var CARD_RATIO = 1.586, FACE_RATIO = 3 / 4, MAX_LONG = 2000;
  var saveUrl = form.dataset.saveUrl;
  var csrf = (form.querySelector('[name=csrfmiddlewaretoken]') || {}).value || '';

  var state = {};
  SLOTS.forEach(function (s) {
    var section = form.querySelector('[data-slot="' + s.key + '"]');
    state[s.key] = { saved: section && section.dataset.existing === 'true', seq: 0, saving: false };
  });

  // ── Step navigation ─────────────────────────────────────────────────────
  var steps = Array.prototype.slice.call(form.querySelectorAll('[data-slot]'));
  var dots = Array.prototype.slice.call(document.querySelectorAll('[data-step-dot]'));

  function firstMissing() {
    for (var i = 0; i < SLOTS.length; i++) if (!state[SLOTS[i].key].saved) return SLOTS[i].key;
    return 'review';
  }
  function show(key) {
    steps.forEach(function (s) {
      var on = s.dataset.slot === key;
      s.classList.toggle('active', on);
      s.hidden = !on;
    });
    dots.forEach(function (d) {
      var k = d.dataset.stepDot;
      d.classList.toggle('current', k === key);
      var slotDone = state[k] && state[k].saved;
      d.classList.toggle('done', !!slotDone || (k === 'review' && firstMissing() === 'review'));
      if (k === key) d.setAttribute('aria-current', 'step'); else d.removeAttribute('aria-current');
    });
    refreshReview();
    var exit = form.querySelector('[data-exit-photos]');
    if (exit) {
      exit.hidden = key === 'review';
      exit.textContent = SLOTS.some(function (s) { return state[s.key].saved; }) ? 'Photos saved · Exit to Home' : 'Exit to Home';
    }
    var heading = form.querySelector('[data-slot="' + key + '"] h2');
    if (heading) { heading.setAttribute('tabindex', '-1'); heading.focus({ preventScroll: true }); }
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }
  form.addEventListener('click', function (e) {
    var go = e.target.closest('[data-goto]');
    if (go) { e.preventDefault(); show(go.dataset.goto); }
  });

  dots.forEach(function (dot) {
    dot.querySelector('button').addEventListener('click', function () { show(dot.dataset.stepDot); });
  });

  function refreshReview() {
    var missing = SLOTS.filter(function (s) { return !state[s.key].saved; });
    var submit = document.getElementById('kyc-submit-btn');
    var note = form.querySelector('[data-disabled-note]');
    if (submit) submit.disabled = missing.length > 0;
    if (note) {
      note.hidden = missing.length === 0;
      note.textContent = missing.length ? 'Missing: ' + missing.map(function (s) { return s.label; }).join(', ') : '';
    }
    form.dataset.kycComplete = missing.length ? 'false' : 'true';
  }

  // ── Camera ──────────────────────────────────────────────────────────────
  var cam = document.getElementById('kyc-camera');
  var video = cam && cam.querySelector('video');
  var guide = cam && cam.querySelector('[data-guide]');
  var shutter = cam && cam.querySelector('[data-shutter]');
  var camMsg = cam && cam.querySelector('[data-camera-msg]');
  var torchBtn = cam && cam.querySelector('[data-torch]');
  var switchBtn = cam && cam.querySelector('[data-switch]');
  var stream = null, active = null, facing = 'environment', torchOn = false, startToken = 0;

  function stopStream() {
    if (stream) stream.getTracks().forEach(function (t) { t.stop(); });
    stream = null;
    if (video) video.srcObject = null;
    if (shutter) shutter.disabled = true;
  }
  function msg(text) { if (camMsg) camMsg.textContent = text || ''; }

  function slotFacing(slot) {
    if (slot.kind !== 'portrait') return 'environment';
    var agent = form.querySelector('[data-agent-mode]');
    return agent && agent.checked ? 'environment' : 'user';
  }

  function openCamera(slot) {
    active = slot;
    facing = slotFacing(slot);
    cam.dataset.kind = slot.kind;
    cam.querySelector('[data-camera-title]').textContent = slot.kind === 'card' ? 'Capture ' + slot.label : 'Customer photo';
    cam.querySelector('[data-camera-hint]').textContent = slot.kind === 'card'
      ? 'Keep all four corners inside the frame.'
      : 'Centre the face inside the circle.';
    openSurface(cam);
    startStream();
  }

  function startStream() {
    stopStream();
    msg('Starting camera…');
    var token = ++startToken;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      msg('This browser cannot open the camera here. Use Upload photo instead.');
      return;
    }
    var ideal = active.kind === 'card' ? { width: { ideal: 1920 }, height: { ideal: 1080 } } : { width: { ideal: 1280 }, height: { ideal: 1280 } };
    var constraints = { audio: false, video: Object.assign({ facingMode: { ideal: facing } }, ideal) };
    var slow = setTimeout(function () { if (token === startToken) msg('The camera is slow to start. Wait a moment or use Upload photo.'); }, 4000);
    navigator.mediaDevices.getUserMedia(constraints).catch(function () {
      return navigator.mediaDevices.getUserMedia({ audio: false, video: true });
    }).then(function (s) {
      clearTimeout(slow);
      if (token !== startToken || cam.hidden) { s.getTracks().forEach(function (t) { t.stop(); }); return; }
      stream = s;
      video.srcObject = s;
      var settings = s.getVideoTracks()[0].getSettings ? s.getVideoTracks()[0].getSettings() : {};
      var userFacing = (settings.facingMode || facing) === 'user';
      cam.classList.toggle('is-mirrored', userFacing);
      setupTorch(s.getVideoTracks()[0]);
      video.play().catch(function () {});
      waitForFrame(token);
    }).catch(function (err) {
      clearTimeout(slow);
      if (token !== startToken) return;
      var denied = err && (err.name === 'NotAllowedError' || err.name === 'SecurityError');
      msg(denied
        ? 'Camera permission is off. Allow the camera in the browser settings, then tap Try again — or use Upload photo.'
        : 'No camera is available. Use Upload photo instead.');
      cam.querySelector('[data-retry-camera]').hidden = false;
    });
    if (navigator.mediaDevices.enumerateDevices && switchBtn) {
      navigator.mediaDevices.enumerateDevices().then(function (list) {
        switchBtn.hidden = list.filter(function (d) { return d.kind === 'videoinput'; }).length < 2;
      }).catch(function () {});
    }
  }

  function waitForFrame(token) {
    // Enable the shutter only once real, decoded pixels exist.
    function check() {
      if (token !== startToken) return;
      if (video.readyState >= 2 && video.videoWidth > 0 && video.videoHeight > 0) {
        shutter.disabled = false;
        msg('');
        cam.querySelector('[data-retry-camera]').hidden = true;
      } else {
        requestAnimationFrame(check);
      }
    }
    check();
  }

  function setupTorch(track) {
    if (!torchBtn) return;
    var caps = track && track.getCapabilities ? track.getCapabilities() : {};
    torchBtn.hidden = !caps.torch;
    torchOn = false;
    torchBtn.setAttribute('aria-pressed', 'false');
  }
  if (torchBtn) torchBtn.addEventListener('click', function () {
    var track = stream && stream.getVideoTracks()[0];
    if (!track) return;
    torchOn = !torchOn;
    track.applyConstraints({ advanced: [{ torch: torchOn }] }).then(function () {
      torchBtn.setAttribute('aria-pressed', String(torchOn));
    }).catch(function () { torchBtn.hidden = true; msg('The light is not available on this camera.'); });
  });
  if (switchBtn) switchBtn.addEventListener('click', function () {
    facing = facing === 'user' ? 'environment' : 'user';
    startStream();
  });
  cam && cam.querySelector('[data-retry-camera]').addEventListener('click', startStream);

  function closeCamera() {
    startToken++;
    stopStream();
    if (cam) closeSurface(cam);
  }
  cam && cam.querySelector('[data-camera-close]').addEventListener('click', closeCamera);
  document.addEventListener('visibilitychange', function () { if (document.hidden && cam && !cam.hidden) closeCamera(); });
  window.addEventListener('pagehide', function () { if (cam && !cam.hidden) closeCamera(); });

  if (shutter) shutter.addEventListener('click', function () {
    if (shutter.disabled || !active || video.readyState < 2) return;
    var sw = video.videoWidth, sh = video.videoHeight;
    var vr = video.getBoundingClientRect(), gr = guide.getBoundingClientRect();
    // A round viewport previews the central square of an upright portrait.
    // Retain the full head/shoulder margin in private storage.
    var gh = active.kind === 'portrait' ? gr.width / FACE_RATIO : gr.height;
    var fit = getComputedStyle(video).objectFit === 'contain' ? 'contain' : 'cover';
    var crop = Crop.guideToSource({
      sw: sw, sh: sh, vw: vr.width, vh: vr.height,
      gx: gr.left - vr.left, gy: gr.top - vr.top + (gr.height - gh) / 2, gw: gr.width, gh: gh,
      fit: fit, mirrored: cam.classList.contains('is-mirrored'), margin: active.kind === 'portrait' ? 0 : 0.03
    });
    if (!crop) { msg('The camera has not delivered a picture yet. Hold still and try again.'); return; }
    var out = Crop.outputSize(crop, MAX_LONG);
    var canvas = document.createElement('canvas');
    canvas.width = out.w; canvas.height = out.h;
    // Drawn unmirrored: the saved customer photo is never a mirror image.
    canvas.getContext('2d').drawImage(video, crop.sx, crop.sy, crop.sw, crop.sh, 0, 0, out.w, out.h);
    var slot = active;
    closeCamera();
    openCheck(slot, canvas, 'camera');
  });

  // ── Upload photo (gallery) ──────────────────────────────────────────────
  var picker = document.createElement('input');
  picker.type = 'file';
  picker.accept = 'image/jpeg,image/png,image/webp,image/*';
  picker.hidden = true;
  document.body.appendChild(picker);
  var pickerSlot = null;

  function pickFile(slot) { pickerSlot = slot; picker.value = ''; picker.click(); }
  picker.addEventListener('change', function () {
    var file = picker.files && picker.files[0];
    if (!file || !pickerSlot) return; // cancelled selection: nothing changes
    decodeUpright(file).then(function (canvas) {
      openCheck(pickerSlot, canvas, 'upload');
    }).catch(function () {
      alertSlot(pickerSlot, 'This file could not be opened. Choose a JPEG, PNG or WebP photo, or use the camera.');
    });
  });

  // Decode once with the file's EXIF orientation applied by the browser, then
  // re-draw to a canvas. The canvas export has no orientation tag, so the
  // server's exif_transpose is a no-op: orientation is applied exactly once.
  function decodeUpright(file) {
    function toCanvas(src, w, h) {
      var long = Math.max(w, h), k = long > 3000 ? 3000 / long : 1;
      var c = document.createElement('canvas');
      c.width = Math.round(w * k); c.height = Math.round(h * k);
      c.getContext('2d').drawImage(src, 0, 0, c.width, c.height);
      return c;
    }
    if (window.createImageBitmap) {
      return createImageBitmap(file, { imageOrientation: 'from-image' }).then(function (bmp) {
        var c = toCanvas(bmp, bmp.width, bmp.height);
        if (bmp.close) bmp.close();
        return c;
      });
    }
    return new Promise(function (resolve, reject) {
      var url = URL.createObjectURL(file), img = new Image();
      img.onload = function () { URL.revokeObjectURL(url); resolve(toCanvas(img, img.naturalWidth, img.naturalHeight)); };
      img.onerror = function () { URL.revokeObjectURL(url); reject(new Error('decode')); };
      img.src = url;
    });
  }

  // ── Check the photo ─────────────────────────────────────────────────────
  var check = document.getElementById('kyc-check');
  var checkCanvas = check && check.querySelector('[data-check-canvas]');
  var useBtn = check && check.querySelector('[data-use]');
  var checkMsg = check && check.querySelector('[data-check-msg]');
  var cropLayer = check && check.querySelector('[data-crop-layer]');
  var candidate = null; // { slot, source canvas, turns, crop {x,y,w,h} in 0..1 }

  // The animated application shell can establish its own fixed-position
  // containing block. Put both capture surfaces directly on the viewport.
  var page = document.querySelector('.app-shell');
  var opener = null;
  function openSurface(panel) {
    opener = document.activeElement;
    document.body.appendChild(panel);
    panel.hidden = false;
    document.documentElement.classList.add('kyc-camera-open');
    document.body.classList.add('kyc-camera-open');
    if (page) page.inert = true;
    panel.querySelector('button').focus({preventScroll:true});
  }
  function closeSurface(panel) {
    panel.hidden = true;
    document.documentElement.classList.remove('kyc-camera-open');
    document.body.classList.remove('kyc-camera-open');
    if (page) page.inert = false;
    if (opener && opener.isConnected) opener.focus({preventScroll:true});
  }
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape') return;
    if (!cam.hidden) closeCamera();
    else if (!check.hidden) closeCheck(false);
  });

  function renderCandidate() {
    var src = candidate.source;
    var cropPx = {
      x: Math.round(candidate.crop.x * src.width), y: Math.round(candidate.crop.y * src.height),
      w: Math.round(candidate.crop.w * src.width), h: Math.round(candidate.crop.h * src.height)
    };
    var size = Crop.rotatedSize(cropPx.w, cropPx.h, candidate.turns);
    checkCanvas.width = size.w; checkCanvas.height = size.h;
    var ctx = checkCanvas.getContext('2d');
    ctx.save();
    ctx.translate(size.w / 2, size.h / 2);
    ctx.rotate((candidate.turns % 4) * Math.PI / 2);
    ctx.drawImage(src, cropPx.x, cropPx.y, cropPx.w, cropPx.h, -cropPx.w / 2, -cropPx.h / 2, cropPx.w, cropPx.h);
    ctx.restore();
    validateCandidate();
  }

  function validateCandidate() {
    var shape = Crop.shapeOk(candidate.slot.kind, checkCanvas.width, checkCanvas.height);
    var boxes = Array.prototype.slice.call(check.querySelectorAll('[data-confirm-item]:not([hidden]) input'));
    var confirmed = boxes.every(function (b) { return b.checked; });
    var text = '';
    if (!shape) {
      text = candidate.slot.kind === 'card'
        ? 'The card is upright or sideways. Tap Rotate 90° until the text reads left to right.'
        : 'The customer photo must be upright. Tap Rotate 90° or retake it.';
    } else if (!confirmed) {
      text = 'Tick each check after looking at the photo.';
    }
    checkMsg.textContent = text;
    useBtn.disabled = !shape || !confirmed || candidate.saving || !cropLayer.hidden;
  }

  function openCheck(slot, sourceCanvas, origin) {
    check.querySelectorAll('button, input').forEach(function (el) { el.disabled = false; });
    candidate = { slot: slot, source: sourceCanvas, turns: 0, crop: { x: 0, y: 0, w: 1, h: 1 }, origin: origin, saving: false };
    check.querySelector('[data-check-title]').textContent = slot.title;
    useBtn.querySelector('[data-use-label]').textContent = slot.next;
    check.querySelectorAll('[data-confirm-item]').forEach(function (li) {
      li.hidden = li.dataset.confirmItem !== slot.kind;
      var box = li.querySelector('input'); if (box) box.checked = false; // never preselected
    });
    check.querySelector('[data-retry-save]').hidden = true;
    check.dataset.kind = slot.kind;
    openSurface(check);
    endCropEdit();
    renderCandidate();
    check.querySelector('.kyc-check__options').scrollTop = 0;
  }

  function closeCheck(force) {
    if (!force && candidate && candidate.saving) return false;
    if (!force && candidate && !candidate.saved && !window.confirm('Discard this photo? The saved photo stays as it is.')) return false;
    closeSurface(check);
    candidate = null;
    return true;
  }

  if (check) {
    check.addEventListener('change', function (e) { if (e.target.matches('[data-confirm-item] input')) validateCandidate(); });
    check.querySelector('[data-rotate]').addEventListener('click', function () {
      candidate.turns = (candidate.turns + 1) % 4;
      endCropEdit();
      renderCandidate();
    });
    check.querySelector('[data-retake]').addEventListener('click', function () {
      var slot = candidate.slot, origin = candidate.origin;
      if (closeCheck(true)) { if (origin === 'upload') pickFile(slot); else openCamera(slot); }
    });
    check.querySelector('[data-check-close]').addEventListener('click', function () { closeCheck(false); });
    check.querySelector('[data-adjust-crop]').addEventListener('click', function () {
      if (cropLayer.hidden) startCropEdit(); else endCropEdit(true);
    });
    useBtn.addEventListener('click', function () { if (!useBtn.disabled) saveCandidate(); });
    check.querySelector('[data-retry-save]').addEventListener('click', saveCandidate);
  }

  // Adjust crop: drag the four corner handles over the fitted preview. The
  // crop applies to the unrotated source, so it is edited at 0° and kept
  // through later rotations.
  var editTurns = 0;
  function startCropEdit() {
    editTurns = candidate.turns;
    candidate.turns = 0;
    candidate.crop = { x: 0, y: 0, w: 1, h: 1 };
    renderCandidate();
    cropLayer.hidden = false;
    check.classList.add('is-cropping');
    validateCandidate();
    placeBox({ x: 0.04, y: 0.04, w: 0.92, h: 0.92 });
    check.querySelector('[data-adjust-crop]').textContent = 'Apply crop';
  }
  function endCropEdit(apply) {
    if (!cropLayer || cropLayer.hidden) return;
    if (apply) {
      candidate.crop = readBox();
      candidate.turns = editTurns;
      renderCandidate();
    }
    cropLayer.hidden = true;
    check.classList.remove('is-cropping');
    validateCandidate();
    check.querySelector('[data-adjust-crop]').textContent = 'Adjust crop';
  }
  var box = cropLayer && cropLayer.querySelector('[data-crop-box]');
  var boxState = { x: 0, y: 0, w: 1, h: 1 };
  function placeBox(b) {
    boxState = b;
    box.style.left = (b.x * 100) + '%'; box.style.top = (b.y * 100) + '%';
    box.style.width = (b.w * 100) + '%'; box.style.height = (b.h * 100) + '%';
  }
  function readBox() { return { x: boxState.x, y: boxState.y, w: boxState.w, h: boxState.h }; }
  if (cropLayer) cropLayer.addEventListener('pointerdown', function (e) {
    var handle = e.target.closest('[data-handle]');
    if (!handle) return;
    e.preventDefault();
    var rect = cropLayer.getBoundingClientRect(), corner = handle.dataset.handle;
    handle.setPointerCapture(e.pointerId);
    function move(ev) {
      var px = Math.min(Math.max((ev.clientX - rect.left) / rect.width, 0), 1);
      var py = Math.min(Math.max((ev.clientY - rect.top) / rect.height, 0), 1);
      var b = readBox(), right = b.x + b.w, bottom = b.y + b.h, min = 0.15;
      if (corner.indexOf('l') > -1) b.x = Math.min(px, right - min);
      if (corner.indexOf('r') > -1) right = Math.max(px, b.x + min);
      if (corner.indexOf('t') > -1) b.y = Math.min(py, bottom - min);
      if (corner.indexOf('b') > -1) bottom = Math.max(py, b.y + min);
      b.w = right - b.x; b.h = bottom - b.y;
      placeBox(b);
    }
    function up() { handle.removeEventListener('pointermove', move); handle.removeEventListener('pointerup', up); }
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', up);
  });

  // ── Save ────────────────────────────────────────────────────────────────
  function setStatus(slot, text, tone) {
    var el = form.querySelector('[data-slot="' + slot.key + '"] [data-status]');
    if (!el) return;
    el.textContent = text;
    el.dataset.tone = tone || '';
    el.classList.toggle('captured', tone === 'ok');
  }
  function alertSlot(slot, text) {
    var el = form.querySelector('[data-slot="' + slot.key + '"] [data-slot-error]');
    if (el) { el.textContent = text; el.hidden = !text; }
  }

  function saveCandidate() {
    var c = candidate;
    if (!c || c.saving || !saveUrl || !cropLayer.hidden) return;
    var slot = c.slot, st = state[slot.key];
    var seq = ++st.seq;
    c.saving = true;
    check.querySelectorAll('button, input').forEach(function (el) { el.disabled = true; });
    useBtn.disabled = true;
    useBtn.querySelector('[data-use-label]').textContent = 'Saving…';
    check.querySelector('[data-retry-save]').hidden = true;
    setStatus(slot, 'Saving…');
    checkCanvas.toBlob(function (blob) {
      if (!blob) { failed('The photo could not be prepared. Retake it.'); return; }
      var body = new FormData();
      body.append('field', slot.field);
      body.append('image', blob, slot.key + '.jpg');
      body.append('capture_seq', String(Date.now() * 10 + (seq % 10)));
      body.append('csrfmiddlewaretoken', csrf);
      var controller = new AbortController();
      var timeout = setTimeout(function () { controller.abort(); }, 30000);
      fetch(saveUrl, { method: 'POST', signal: controller.signal, body: body, credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest' } })
        .then(function (r) { return r.json().then(function (d) { return { status: r.status, data: d }; }); })
        .then(function (res) {
          if (seq !== st.seq) return; // a newer retake owns this slot now
          if (!res.data || !res.data.ok) {
            if (res.data && res.data.stale) { failed('A more recent photo was saved. Check it before retrying.'); return; }
            failed((res.data && res.data.error) || 'The photo did not save. Tap Retry.');
            return;
          }
          st.saved = true;
          c.saved = true;
          updatePreviews(slot, res.data.preview_url || res.data.url, seq);
          setStatus(slot, 'Captured', 'ok');
          alertSlot(slot, '');
          closeCheck(true);
          var idx = SLOTS.indexOf(slot);
          show(idx < SLOTS.length - 1 && !state[SLOTS[idx + 1].key].saved ? SLOTS[idx + 1].key : firstMissing());
        })
        .catch(function () {
          if (seq !== st.seq) return;
          failed('Could not confirm the save. Check your connection and try again.');
        }).finally(function () { clearTimeout(timeout); });
    }, 'image/jpeg', 0.92);

    function failed(text) {
      c.saving = false;
      check.querySelectorAll('button, input').forEach(function (el) { el.disabled = false; });
      check.querySelector('[data-retry-save]').hidden = false;
      useBtn.querySelector('[data-use-label]').textContent = slot.next;
      validateCandidate();
      checkMsg.textContent = text;
      setStatus(slot, st.saved ? 'Captured' : 'Not saved', st.saved ? 'ok' : 'warn');
    }
  }

  // Review card ids use the card type: the face slot is "selfie" there.
  var REVIEW_KEY = { id_front: 'id_front', id_back: 'id_back', customer_face: 'selfie' };
  var shownSeq = {};

  // Show a saved photo only after it has really downloaded and decoded; the old
  // photo stays visible meanwhile, and a slower older response never wins.
  function updatePreviews(slot, url, seq) {
    if (!url) { previewFailed(slot); return; }
    var probe = new Image();
    var frame = document.querySelector('[data-kyc-frame="' + REVIEW_KEY[slot.key] + '"]');
    if (frame) frame.dataset.retryUrl = url;
    probe.decoding = 'async';
    var done = function () {
      if (state[slot.key].seq !== seq) return;
      if (seq && shownSeq[slot.key] && seq < shownSeq[slot.key]) return;
      if (!probe.naturalWidth || !probe.naturalHeight) { previewFailed(slot); return; }
      shownSeq[slot.key] = seq || Date.now();
      applyPreview(slot, url);
    };
    probe.onload = function () { (probe.decode ? probe.decode() : Promise.resolve()).then(done, probe.onerror); };
    probe.onerror = function () { if (state[slot.key].seq === seq) previewFailed(slot); };
    probe.src = url;
  }

  function applyPreview(slot, url) {
    alertSlot(slot, '');
    form.querySelectorAll('[data-preview-for="' + slot.key + '"]').forEach(function (img) {
      img.src = url; img.hidden = false; img.style.display = '';
      var empty = document.getElementById(img.id + '-empty');
      if (empty) { empty.hidden = true; empty.style.display = 'none'; }
    });
    var section = form.querySelector('[data-slot="' + slot.key + '"]');
    if (section) {
      section.dataset.existing = 'true';
      section.querySelectorAll('[data-goto]').forEach(function (el) { el.hidden = false; });
      section.querySelector('[data-open-camera] .btn-label').textContent = 'Retake';
      var card = section.querySelector('[data-preview-card]');
      if (card) card.classList.add('is-visible');
    }
    var ct = REVIEW_KEY[slot.key];
    var frame = document.querySelector('[data-kyc-frame="' + ct + '"]');
    var img = document.getElementById('kyc-img-' + ct);
    if (frame && !img) { // defensive: older markup without a stable target
      img = document.createElement('img');
      img.id = 'kyc-img-' + ct; img.alt = slot.label; img.className = 'kyc-smart-card__img kyc-preview-img';
      frame.insertBefore(img, frame.firstChild);
    }
    if (img) {
      img.src = url; img.hidden = false; img.style.display = '';
      img.style.transform = ''; img.setAttribute('data-rotate-deg', '0');
      img.setAttribute('data-lightbox-img', url);
    }
    if (frame) {
      frame.dataset.state = 'ready';
      delete frame.dataset.retryUrl;
      frame.closest('[data-kyc-card]').classList.remove('kyc-smart-card--missing');
      frame.querySelectorAll('[data-photo-empty], [data-photo-fallback]').forEach(function (n) { n.hidden = true; n.style.display = ''; });
    }
    document.querySelectorAll('[data-kyc-full="' + ct + '"]').forEach(function (a) { a.href = url; a.hidden = false; });
  }

  function previewFailed(slot) {
    var ct = REVIEW_KEY[slot.key];
    var frame = document.querySelector('[data-kyc-frame="' + ct + '"]');
    var img = document.getElementById('kyc-img-' + ct);
    // Keep a previous valid image; never leave an empty frame.
    if (img && img.getAttribute('src') && !img.hidden) {
      alertSlot(slot, 'Showing the previous photo while the new one is unavailable.');
      var old = frame.querySelector('[data-photo-fallback]');
      if (old) { old.hidden = false; old.style.display = ''; }
      return;
    }
    if (frame) {
      frame.dataset.state = 'broken';
      var fb = frame.querySelector('[data-photo-fallback]'); if (fb) { fb.hidden = false; fb.style.display = ''; }
      var em = frame.querySelector('[data-photo-empty]'); if (em) { em.hidden = true; em.style.display = 'none'; }
    }
    alertSlot(slot, 'The photo saved but its preview did not load. Tap Try again on the review screen, or retake it.');
  }

  form.addEventListener('kyc-preview-recovered', function (e) {
    var slot = SLOTS.find(function (s) { return REVIEW_KEY[s.key] === e.target.dataset.kycFrame; });
    if (slot) applyPreview(slot, e.detail.url);
  });

  // ── Wire slot buttons ───────────────────────────────────────────────────
  SLOTS.forEach(function (slot) {
    var section = form.querySelector('[data-slot="' + slot.key + '"]');
    if (!section) return;
    section.querySelectorAll('[data-open-camera]').forEach(function (b) {
      b.addEventListener('click', function () { alertSlot(slot, ''); openCamera(slot); });
    });
    section.querySelectorAll('[data-upload-photo]').forEach(function (b) {
      b.addEventListener('click', function () { alertSlot(slot, ''); pickFile(slot); });
    });
    // The multipart file input stays for no-JS; with JS the guided flow owns capture.
    var native = section.querySelector('.kyc-file-field');
    if (native) native.hidden = true;
  });

  // Customer / agent mode for the customer photo (front vs rear camera).
  var modeCustomer = form.querySelector('[data-mode-customer]');
  var modeAgent = form.querySelector('[data-mode-agent]');
  var agentToggle = form.querySelector('[data-agent-mode]');
  var modeDesc = form.querySelector('.kyc-mode-desc');
  function setMode(agent) {
    if (agentToggle) agentToggle.checked = agent;
    if (modeCustomer) { modeCustomer.classList.toggle('kyc-mode-btn--active', !agent); modeCustomer.setAttribute('aria-pressed', String(!agent)); }
    if (modeAgent) { modeAgent.classList.toggle('kyc-mode-btn--active', agent); modeAgent.setAttribute('aria-pressed', String(agent)); }
    if (modeDesc) modeDesc.textContent = agent ? 'You take the photo — rear camera' : 'Customer takes the photo — front camera';
  }
  if (modeCustomer) modeCustomer.addEventListener('click', function () { setMode(false); });
  if (modeAgent) modeAgent.addEventListener('click', function () { setMode(true); });

  // Review-card retake buttons from the shared include use data-goto-step.
  form.addEventListener('click', function (e) {
    var legacy = e.target.closest('[data-goto-step]');
    if (!legacy) return;
    e.preventDefault();
    var map = { '0': 'customer_face', '1': 'id_front', '2': 'id_back' };
    show(map[legacy.dataset.gotoStep] || firstMissing());
  });

  // Resume at the first missing item; nothing already saved is redone.
  show(firstMissing());
  form.classList.add('is-enhanced');
}());
