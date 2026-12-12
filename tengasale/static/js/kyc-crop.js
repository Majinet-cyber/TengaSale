/*
 * Tenga KYC crop math (master brief §8). Pure functions, no DOM.
 *
 * Maps the on-screen capture guide back to source-pixel coordinates of the
 * camera frame, so the saved file contains exactly what was inside the guide,
 * at the camera's full resolution, never stretched and never sideways.
 *
 * Inputs are CSS pixels relative to the video element's content box.
 *   sw, sh  decoded frame size (video.videoWidth / videoHeight at shutter time)
 *   vw, vh  displayed video box size
 *   gx, gy, gw, gh  guide rectangle inside that box
 *   fit     'cover' (default) or 'contain'
 *   mirrored  true when the preview is drawn with scaleX(-1) (front camera)
 *   margin  extra fraction kept around the guide (0.04 = 4 % each side)
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.KycCrop = factory();
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  function fitTransform(sw, sh, vw, vh, fit) {
    var scale = fit === 'contain' ? Math.min(vw / sw, vh / sh) : Math.max(vw / sw, vh / sh);
    return { scale: scale, offsetX: (vw - sw * scale) / 2, offsetY: (vh - sh * scale) / 2 };
  }

  function guideToSource(o) {
    if (!(o.sw > 0 && o.sh > 0 && o.vw > 0 && o.vh > 0 && o.gw > 0 && o.gh > 0)) {
      return null; // no decoded frame yet, or a collapsed guide: capture must stay disabled
    }
    var gx = o.gx, gy = o.gy, gw = o.gw, gh = o.gh;
    // Undo the preview mirror first: the guide's left edge on screen is the
    // source's right edge.
    if (o.mirrored) gx = o.vw - (gx + gw);

    var margin = Math.max(0, Math.min(o.margin || 0, 0.2));
    gx -= gw * margin; gy -= gh * margin; gw *= 1 + 2 * margin; gh *= 1 + 2 * margin;

    var t = fitTransform(o.sw, o.sh, o.vw, o.vh, o.fit);
    var sx = (gx - t.offsetX) / t.scale;
    var sy = (gy - t.offsetY) / t.scale;
    var sW = gw / t.scale;
    var sH = gh / t.scale;

    // Keep the guide's aspect ratio while clamping to the frame: shrink around
    // the centre rather than clipping one side (which would cut a corner).
    var ratio = sW / sH;
    if (sW > o.sw) { sW = o.sw; sH = sW / ratio; }
    if (sH > o.sh) { sH = o.sh; sW = sH * ratio; }
    var cx = sx + (gw / t.scale) / 2, cy = sy + (gh / t.scale) / 2;
    sx = Math.min(Math.max(cx - sW / 2, 0), o.sw - sW);
    sy = Math.min(Math.max(cy - sH / 2, 0), o.sh - sH);

    return { sx: sx, sy: sy, sw: sW, sh: sH, scale: t.scale };
  }

  // Output size: keep source resolution (readable text), cap the long side.
  function outputSize(crop, maxLong) {
    var long = Math.max(crop.sw, crop.sh);
    var k = long > maxLong ? maxLong / long : 1;
    return { w: Math.max(1, Math.round(crop.sw * k)), h: Math.max(1, Math.round(crop.sh * k)) };
  }

  // Rotated canvas size for n quarter turns.
  function rotatedSize(w, h, quarterTurns) {
    return (((quarterTurns % 4) + 4) % 4) % 2 ? { w: h, h: w } : { w: w, h: h };
  }

  function shapeOk(kind, w, h) {
    return kind === 'card' ? w > h : h > w;
  }

  return { fitTransform: fitTransform, guideToSource: guideToSource, outputSize: outputSize, rotatedSize: rotatedSize, shapeOk: shapeOk };
}));
