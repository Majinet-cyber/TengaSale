// Run: node --test tests/js/kyc-crop.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const C = require('../../tengasale/static/js/kyc-crop.js');

const near = (a, b, eps = 1e-6) => assert.ok(Math.abs(a - b) <= eps, `${a} != ${b}`);

test('brief formula: portrait phone, 1920x1080 landscape-sensor frame shown cover in a 360x480 box', () => {
  // Android delivers a portrait stream when held upright: 1080x1920.
  const o = { sw: 1080, sh: 1920, vw: 360, vh: 480, gx: 18, gy: 127, gw: 324, gh: 324 / 1.586 };
  const scale = Math.max(360 / 1080, 480 / 1920);
  const offX = (360 - 1080 * scale) / 2, offY = (480 - 1920 * scale) / 2;
  const r = C.guideToSource(o);
  near(r.sx, (18 - offX) / scale);
  near(r.sy, (127 - offY) / scale);
  near(r.sw, 324 / scale);
  near(r.sh, (324 / 1.586) / scale);
  assert.ok(r.sw > r.sh, 'card crop is landscape even from a portrait frame');
});

test('crop stays inside the frame and keeps the guide ratio', () => {
  const r = C.guideToSource({ sw: 640, sh: 480, vw: 400, vh: 300, gx: -50, gy: 0, gw: 500, gh: 500 / 1.586, margin: 0.04 });
  assert.ok(r.sx >= 0 && r.sy >= 0 && r.sx + r.sw <= 640 + 1e-9 && r.sy + r.sh <= 480 + 1e-9);
  near(r.sw / r.sh, 1.586, 1e-9);
});

test('mirrored preview maps the on-screen left edge to the source right edge', () => {
  const base = { sw: 1000, sh: 1000, vw: 500, vh: 500, gx: 50, gy: 100, gw: 100, gh: 200 };
  const plain = C.guideToSource(base);
  const mirrored = C.guideToSource({ ...base, mirrored: true });
  near(mirrored.sx, 1000 - (plain.sx + plain.sw));
  near(mirrored.sy, plain.sy);
});

test('contain fit uses the smaller scale and letterbox offsets', () => {
  const t = C.fitTransform(1920, 1080, 360, 480, 'contain');
  near(t.scale, 360 / 1920);
  near(t.offsetX, 0);
  near(t.offsetY, (480 - 1080 * (360 / 1920)) / 2);
});

test('no decoded frame means no crop (capture stays disabled)', () => {
  assert.equal(C.guideToSource({ sw: 0, sh: 0, vw: 360, vh: 480, gx: 0, gy: 0, gw: 10, gh: 10 }), null);
});

test('output keeps resolution up to the cap and never stretches', () => {
  const s = C.outputSize({ sw: 3000, sh: 3000 / 1.586 }, 2000);
  assert.equal(s.w, 2000);
  near(s.w / s.h, 1.586, 0.01);
  assert.deepEqual(C.outputSize({ sw: 800, sh: 600 }, 2000), { w: 800, h: 600 });
});

test('rotation and shape rules', () => {
  assert.deepEqual(C.rotatedSize(800, 600, 1), { w: 600, h: 800 });
  assert.deepEqual(C.rotatedSize(800, 600, 2), { w: 800, h: 600 });
  assert.deepEqual(C.rotatedSize(800, 600, -1), { w: 600, h: 800 });
  assert.equal(C.shapeOk('card', 800, 500), true);
  assert.equal(C.shapeOk('card', 500, 800), false);
  assert.equal(C.shapeOk('portrait', 600, 800), true);
});
