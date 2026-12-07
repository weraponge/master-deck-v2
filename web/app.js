(() => {
'use strict';

// ---------------------------------------------------------------- helpers
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const el = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const lin = d => Math.pow(10, d / 20);
const num = (v, d = 1) => (Math.abs(v) < 0.5 * Math.pow(10, -d) ? 0 : v).toFixed(d).replace('-', '−');
const signed = (v, d = 1) => (v >= 0.5 * Math.pow(10, -d) ? '+' : '') + num(v, d);
const clock = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
const hz = f => f >= 1000 ? `${(f / 1000).toFixed(f >= 10000 ? 0 : 1)} kHz` : `${Math.round(f)} Hz`;
const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

const ICON = {
  play: '<svg viewBox="0 0 24 24"><path d="M7 4.5v15a1 1 0 0 0 1.5.86l12.5-7.5a1 1 0 0 0 0-1.72L8.5 3.64A1 1 0 0 0 7 4.5z" fill="currentColor"/></svg>',
  pause: '<svg viewBox="0 0 24 24"><rect x="5.5" y="4" width="4.5" height="16" rx="1.2" fill="currentColor"/><rect x="14" y="4" width="4.5" height="16" rx="1.2" fill="currentColor"/></svg>',
  power: '<svg viewBox="0 0 24 24"><path d="M12 3v9M6.3 7.2a8 8 0 1 0 11.4 0" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"/></svg>',
};
const C = { amber: '#f6b63e', orig: '#8d9ab0', teal: '#45d4c4', text: '#eceef2', mute: '#6c7686', grid: 'rgba(255,255,255,.055)' };
const FONT = getComputedStyle(document.body).fontFamily;
const CLOUD_API = 'https://ayb2krz2g6cscuiqfolm5maose0flsvh.lambda-url.us-east-2.on.aws';
const API_BASE = (location.hostname.endsWith('.vercel.app') || location.hostname.endsWith('.amplify.app')) ? CLOUD_API : '';

const S = {
  cfg: null, key: localStorage.getItem('md_key') || '',
  track: null, params: null, preset: 'universal', presetParams: null, edited: false,
  result: null, jobId: null, ref: null, shapeO: null, shapeM: null,
  rendering: false, dirty: false, failed: false, timer: 0, gen: 0, live: [], preview: null,
  ab: 'master', match: true,
};

function requestKey() {
  const gate = $('#keyGate'), form = $('#keyForm'), input = $('#keyInput'), error = $('#keyError');
  gate.hidden = false; error.hidden = true; input.focus();
  return new Promise(resolve => {
    form.onsubmit = e => { e.preventDefault(); const key = input.value.trim(); if (!key) return; gate.hidden = true; resolve(key); };
  });
}

// ---------------------------------------------------------------- server
async function api(path, opt = {}) {
  opt.headers = Object.assign({}, opt.headers, S.key ? { 'X-API-Key': S.key } : {});
  const r = await fetch(API_BASE + '/api' + path, opt);
  if (r.status === 401) {
    const k = await requestKey();
    S.key = k; localStorage.setItem('md_key', k);
    return api(path, opt);
  }
  if (!r.ok) {
    let msg = r.statusText || 'The request failed.';
    try { const d = (await r.json()).detail; if (typeof d === 'string') msg = d; } catch {}
    throw new Error(msg);
  }
  return r;
}
const post = body => ({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

function toast(text, kind = '') {
  const t = el('div', 'toast ' + kind); t.textContent = text;
  $('#toasts').append(t); setTimeout(() => t.remove(), kind === 'bad' ? 7000 : 3500);
}
function setStatus(state, text) {
  $('#status').dataset.state = state;
  $('#statusText').textContent = text || { idle: 'Ready', pending: 'Changes pending', done: 'Up to date', error: 'Render failed' }[state];
}
function progress(v) {
  const p = $('#progress'); p.classList.toggle('on', v < 1); $('i', p).style.width = v * 100 + '%';
}

// ---------------------------------------------------------------- player
const Player = {
  ctx: null, buf: {}, peaks: {}, src: {}, gens: [], gain: {}, playing: false, t0: 0, off: 0,
  reset(rate) {
    this.halt();
    if (this.ctx) this.ctx.close();
    try { this.ctx = new AudioContext({ sampleRate: rate, latencyHint: 'playback' }); } catch { this.ctx = new AudioContext(); }
    const c = this.ctx;
    this.out = c.createGain();
    this.an = c.createAnalyser(); this.an.fftSize = 4096; this.an.smoothingTimeConstant = 0.82;
    this.out.connect(this.an); this.out.connect(c.destination);
    const split = c.createChannelSplitter(2); this.out.connect(split);
    this.anL = c.createAnalyser(); this.anR = c.createAnalyser(); this.anL.fftSize = this.anR.fftSize = 1024;
    split.connect(this.anL, 0); split.connect(this.anR, 1);
    for (const k of ['orig', 'master']) {
      const g = c.createGain(); g.channelCount = 2; g.channelCountMode = 'explicit'; g.gain.value = 0; g.connect(this.out);
      this.gain[k] = g;
    }
    this.buf = {}; this.peaks = {}; this.off = 0;
  },
  get dur() { return this.buf.orig ? this.buf.orig.duration : 0; },
  pos() { return this.playing ? Math.min(this.dur, this.off + Math.max(0, this.ctx.currentTime - this.t0)) : this.off; },
  halt() {
    for (const g of this.gens) for (const s of g.srcs) { try { s.onended = null; s.stop(); } catch {} }
    this.gens = []; this.src = {}; this.playing = false;
  },
  // (Re)start both sources in sync. While playing, the outgoing pair fades out under the new
  // pair over 12 ms, so a seek, a new master or a patched preview comes in without a gap or click.
  start(to) {
    const c = this.ctx, now = c.currentTime, t = now + 0.03, X = 0.012;
    const at = clamp(to != null ? to : (this.playing ? this.pos() + 0.03 : this.off), 0, Math.max(0, this.dur - 0.05));
    for (const g of this.gens) {
      g.srcs.forEach((s, i) => {
        const f = g.fades[i];
        f.gain.cancelScheduledValues(0); f.gain.setValueAtTime(f.gain.value, now); f.gain.linearRampToValueAtTime(0, t + X);
        s.onended = () => { try { f.disconnect(); } catch {} };
        try { s.stop(t + X + 0.01); } catch {}
      });
    }
    const gen = { srcs: [], fades: [] };
    this.src = {};
    for (const k of ['orig', 'master']) {
      if (!this.buf[k]) continue;
      const s = c.createBufferSource(), f = c.createGain();
      f.gain.value = 0; f.gain.setValueAtTime(0, t); f.gain.linearRampToValueAtTime(1, t + X);
      s.buffer = this.buf[k]; s.connect(f); f.connect(this.gain[k]);
      s.start(t, Math.min(at, Math.max(0, s.buffer.duration - 0.02)));
      this.src[k] = s; gen.srcs.push(s); gen.fades.push(f);
    }
    this.src.orig.onended = () => { if (this.playing && this.gens[0] === gen && this.pos() >= this.dur - 0.08) { this.halt(); this.off = 0; paintTransport(); drawWave(); } };
    this.gens = [gen]; this.t0 = t; this.off = at; this.playing = true;
    this.applyGains();
  },
  play() { this.ctx.resume(); this.start(); paintTransport(); },
  pause() { this.off = this.pos(); this.halt(); paintTransport(); },
  toggle() { if (!this.buf.orig) return; this.playing ? this.pause() : this.play(); },
  seek(t) {
    const to = clamp(t, 0, Math.max(0, this.dur - 0.05));
    if (this.playing) this.start(to); else this.off = to;
    drawWave(); paintTransport();
  },
  setBuffer(k, buf) {
    this.buf[k] = buf; this.peaks[k] = computePeaks(buf);
    if (this.playing) this.start(); else this.applyGains();
  },
  applyGains() {
    if (!this.ctx || !S.track) return;
    const lo = S.track.analysis.lufs, lm = S.preview ? S.preview.est_lufs : (S.result ? S.result.analysis.lufs : lo), base = Math.min(lo, lm);
    const useM = S.ab === 'master' && !!this.buf.master, t = this.ctx.currentTime;
    this.gain.orig.gain.setTargetAtTime(useM ? 0 : (S.match ? lin(base - lo) : 1), t, 0.006);
    this.gain.master.gain.setTargetAtTime(useM ? (S.match ? lin(base - lm) : 1) : 0, t, 0.006);
  },
};

function computePeaks(buf, n = 2400) {
  const a = buf.getChannelData(0), b = buf.numberOfChannels > 1 ? buf.getChannelData(1) : a;
  const len = a.length, pk = new Float32Array(n), rm = new Float32Array(n), step = len / n;
  for (let i = 0; i < n; i++) {
    let m = 0, s = 0, c = 0;
    const e = Math.min(len, Math.floor((i + 1) * step));
    for (let j = Math.floor(i * step); j < e; j += 3) {
      const v = Math.max(Math.abs(a[j]), Math.abs(b[j]));
      if (v > m) m = v; s += v * v; c++;
    }
    pk[i] = m; rm[i] = c ? Math.sqrt(s / c) : 0;
  }
  return { pk, rm };
}

// ---------------------------------------------------------------- canvas
function fit(c) {
  const r = c.getBoundingClientRect(), d = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(r.width * d)), h = Math.max(1, Math.round(r.height * d));
  if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
  const g = c.getContext('2d'); g.setTransform(d, 0, 0, d, 0, 0);
  return [g, r.width, r.height];
}
function label(g, text, x, y, color = C.mute, align = 'left', size = 10, weight = 600) {
  g.font = `${weight} ${size}px ${FONT}`; g.fillStyle = color; g.textAlign = align; g.textBaseline = 'middle';
  g.fillText(text, x, y);
}

function drawWave() {
  const cv = $('#wave'); if (!cv.offsetParent) return;
  const [g, W, H] = fit(cv);
  g.clearRect(0, 0, W, H);
  const gap = 10, lh = (H - gap) / 2, dur = Player.dur || 1, px = Player.pos() / dur * W;
  const lanes = [['orig', 'ORIGINAL', C.orig, S.track && S.track.analysis], ['master', 'MASTER', C.amber, S.result && S.result.analysis]];
  lanes.forEach(([k, name, color, a], li) => {
    const top = li * (lh + gap), mid = top + lh / 2, p = Player.peaks[k];
    const active = S.ab === k || (k === 'orig' && !Player.buf.master);
    g.fillStyle = active ? 'rgba(255,255,255,.03)' : 'rgba(255,255,255,.014)';
    g.beginPath(); g.roundRect(0, top, W, lh, 9); g.fill();
    const pv = k === 'master' && p ? S.preview : null;
    if (pv) { // the stretch that already plays the new settings while the full render finishes
      const x0 = pv.start / dur * W, x1 = (pv.start + pv.length) / dur * W;
      g.fillStyle = 'rgba(246,182,62,.09)'; g.fillRect(x0, top, x1 - x0, lh);
      g.fillStyle = C.amber; g.fillRect(x0, top + lh - 2, x1 - x0, 2);
      label(g, 'PREVIEW', x0 + 7, top + lh - 11, C.amber, 'left', 9, 700);
    }
    if (p) {
      const bars = Math.floor(W / 3), n = p.pk.length, amp = lh / 2 - 7;
      g.fillStyle = color;
      for (let pass = 0; pass < 2; pass++) {
        const arr = pass ? p.rm : p.pk;
        for (let i = 0; i < bars; i++) {
          const s = Math.floor(i / bars * n), e = Math.max(s + 1, Math.floor((i + 1) / bars * n));
          let v = 0; for (let j = s; j < e; j++) if (arr[j] > v) v = arr[j];
          const h = Math.max(0.75, Math.min(1, v) * amp), x = i * 3;
          g.globalAlpha = (active ? (x < px ? 1 : 0.5) : 0.2) * (pass ? 1 : 0.42);
          g.fillRect(x, mid - h, 2, h * 2);
        }
      }
      g.globalAlpha = 1;
    } else {
      label(g, k === 'master' ? 'Mastering…' : 'Loading…', W / 2, mid, C.mute, 'center', 12, 500);
    }
    g.globalAlpha = active ? 1 : 0.55;
    label(g, name, 12, top + 14, active ? color : C.mute);
    if (pv) label(g, `≈ ${num(pv.est_lufs)} LUFS  ·  full render in progress`, W - 12, top + 14, C.mute, 'right', 10, 500);
    else if (a) label(g, `${num(a.lufs)} LUFS  ·  ${signed(a.true_peak)} dBTP`, W - 12, top + 14, C.mute, 'right', 10, 500);
    g.globalAlpha = 1;
  });
  if (Player.buf.orig) {
    g.fillStyle = '#fff'; g.shadowColor = 'rgba(255,255,255,.7)'; g.shadowBlur = 8;
    g.fillRect(Math.round(px) - 0.5, 0, 1.5, H); g.shadowBlur = 0;
  }
}

// ---- tone graph
const EQ = { L: 40, R: 12, T: 12, B: 24, hover: -1, drag: -1, liveRef: null, bins: null };
const BAND_COLORS = ['#ff7a7a', '#ffa94d', '#ffe066', '#69db7c', '#74c0fc'];
const BAND_RANGE = [[30, 300], [80, 900], [300, 4000], [1500, 10000], [4000, 18000]];
const TILT = 4.5; // dB per octave, so a balanced master draws as a level line

function geom(W, H) {
  const pw = W - EQ.L - EQ.R, ph = H - EQ.T - EQ.B;
  return {
    pw, ph,
    fx: f => EQ.L + Math.log(f / 20) / Math.log(1000) * pw,
    xf: x => 20 * Math.pow(1000, clamp((x - EQ.L) / pw, 0, 1)),
    gy: v => EQ.T + (1 - (v + 12) / 24) * ph,
    yg: y => (1 - (y - EQ.T) / ph) * 24 - 12,
    sy: v => EQ.T + (24 - v) / 60 * ph,
  };
}
function shape(spec) {
  const b = S.cfg.bands; let s = 0, n = 0;
  for (let i = 0; i < b.length; i++) if (b[i] >= 200 && b[i] <= 4000) { s += spec[i]; n++; }
  const m = s / n;
  return spec.map((v, i) => v < -150 ? -999 : v - m + TILT * Math.log2(b[i] / 1000));
}
function biquadDb(type, f0, gain, q, fs, f) {
  const A = Math.pow(10, gain / 40), w0 = 2 * Math.PI * Math.min(f0, fs * 0.45) / fs, cs = Math.cos(w0), al = Math.sin(w0) / (2 * q);
  let b0, b1, b2, a0, a1, a2;
  if (type === 'peak') {
    b0 = 1 + al * A; b1 = -2 * cs; b2 = 1 - al * A; a0 = 1 + al / A; a1 = -2 * cs; a2 = 1 - al / A;
  } else {
    const sq = 2 * Math.sqrt(A) * al;
    if (type === 'lowshelf') {
      b0 = A * ((A + 1) - (A - 1) * cs + sq); b1 = 2 * A * ((A - 1) - (A + 1) * cs); b2 = A * ((A + 1) - (A - 1) * cs - sq);
      a0 = (A + 1) + (A - 1) * cs + sq; a1 = -2 * ((A - 1) + (A + 1) * cs); a2 = (A + 1) + (A - 1) * cs - sq;
    } else {
      b0 = A * ((A + 1) + (A - 1) * cs + sq); b1 = -2 * A * ((A - 1) + (A + 1) * cs); b2 = A * ((A + 1) + (A - 1) * cs - sq);
      a0 = (A + 1) - (A - 1) * cs + sq; a1 = 2 * ((A - 1) - (A + 1) * cs); a2 = (A + 1) - (A - 1) * cs - sq;
    }
  }
  const w = 2 * Math.PI * Math.min(f, fs * 0.499) / fs, c1 = Math.cos(w), c2 = Math.cos(2 * w);
  const n = b0 * b0 + b1 * b1 + b2 * b2 + 2 * (b0 * b1 + b1 * b2) * c1 + 2 * b0 * b2 * c2;
  const d = a0 * a0 + a1 * a1 + a2 * a2 + 2 * (a0 * a1 + a1 * a2) * c1 + 2 * a0 * a2 * c2;
  return 10 * Math.log10(Math.max(n / d, 1e-12));
}
const eqScale = () => S.params.eq_on ? S.params.intensity : 0;
function eqDb(f) {
  const fs = S.result ? S.result.fs : (S.track ? S.track.fs : 48000), k = eqScale();
  let d = 0;
  for (const b of S.params.eq) if (Math.abs(b.g * k) > 0.01) d += biquadDb(b.type, b.f, clamp(b.g * k, -12, 12), b.q, fs, f);
  return d;
}
function tracePath(g, G, arr, map) {
  const n = arr.length; let open = false;
  g.beginPath();
  for (let i = 0; i < n; i++) {
    if (arr[i] < -500) continue;
    const x = EQ.L + i / (n - 1) * G.pw, y = map(arr[i]);
    open ? g.lineTo(x, y) : g.moveTo(x, y); open = true;
  }
}
function fillUnder(g, G, arr, map, bottom, style) {
  const n = arr.length; let first = -1, last = -1;
  g.beginPath();
  for (let i = 0; i < n; i++) {
    if (arr[i] < -500) continue;
    const x = EQ.L + i / (n - 1) * G.pw, y = map(arr[i]);
    if (first < 0) { first = x; g.moveTo(x, bottom); }
    g.lineTo(x, y); last = x;
  }
  if (first < 0) return;
  g.lineTo(last, bottom); g.closePath(); g.fillStyle = style; g.fill();
}

function drawEq() {
  const cv = $('#eq'); if (!cv.offsetParent || !S.params) return;
  const [g, W, H] = fit(cv), G = geom(W, H), bottom = EQ.T + G.ph;
  g.clearRect(0, 0, W, H);

  // grid
  g.lineWidth = 1;
  for (const f of [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]) {
    const x = Math.round(G.fx(f)) + 0.5;
    g.strokeStyle = C.grid; g.beginPath(); g.moveTo(x, EQ.T); g.lineTo(x, bottom); g.stroke();
    label(g, f >= 1000 ? f / 1000 + 'k' : String(f), x, bottom + 12, C.mute, f === 20 ? 'left' : f === 20000 ? 'right' : 'center', 10, 500);
  }
  for (const v of [-9, -6, -3, 0, 3, 6, 9]) {
    const y = Math.round(G.gy(v)) + 0.5;
    g.strokeStyle = v === 0 ? 'rgba(255,255,255,.16)' : C.grid; g.beginPath(); g.moveTo(EQ.L, y); g.lineTo(EQ.L + G.pw, y); g.stroke();
    if (v % 6 === 0) label(g, signed(v, 0), EQ.L - 8, y, C.mute, 'right', 10, 500);
  }
  label(g, 'dB', EQ.L - 8, EQ.T + 4, C.mute, 'right', 9, 500);

  g.save(); g.beginPath(); g.rect(EQ.L, EQ.T, G.pw, G.ph); g.clip();

  // spectra
  if (S.shapeO) {
    const grad = g.createLinearGradient(0, EQ.T, 0, bottom);
    grad.addColorStop(0, 'rgba(141,154,176,.30)'); grad.addColorStop(1, 'rgba(141,154,176,.03)');
    fillUnder(g, G, S.shapeO, G.sy, bottom, grad);
    tracePath(g, G, S.shapeO, G.sy); g.strokeStyle = 'rgba(141,154,176,.75)'; g.lineWidth = 1.2; g.stroke();
  }
  if (S.shapeM) {
    const grad = g.createLinearGradient(0, EQ.T, 0, bottom);
    grad.addColorStop(0, 'rgba(246,182,62,.16)'); grad.addColorStop(1, 'rgba(246,182,62,0)');
    fillUnder(g, G, S.shapeM, G.sy, bottom, grad);
    tracePath(g, G, S.shapeM, G.sy); g.strokeStyle = C.amber; g.lineWidth = 1.8; g.stroke();
  }
  const target = S.params.tone_target === 'reference' ? (S.ref && S.ref.curve) : (S.cfg.targets.find(t => t.id === S.params.tone_target) || {}).curve;
  if (target && S.params.eq_on && S.params.autotone * S.params.intensity > 0.01) {
    tracePath(g, G, shape(target), G.sy);
    g.setLineDash([2, 4]); g.strokeStyle = 'rgba(199,206,219,.6)'; g.lineWidth = 1.4; g.stroke(); g.setLineDash([]);
  }

  // live spectrum of what is playing
  if (Player.playing && Player.an) {
    const an = Player.an, nb = an.frequencyBinCount, nyq = Player.ctx.sampleRate / 2;
    if (!EQ.bins || EQ.bins.length !== nb) EQ.bins = new Float32Array(nb);
    an.getFloatFrequencyData(EQ.bins);
    const pts = 150, out = new Array(pts); let s = 0, c = 0;
    for (let i = 0; i < pts; i++) {
      // third-octave power average, the same smoothing as the measured curves
      const f = 20 * Math.pow(1000, i / (pts - 1)), a = f * 0.891 / nyq * nb, b = f * 1.122 / nyq * nb;
      let v;
      if (a >= nb - 1) v = -999;
      else if (b - a < 2) { const x = f / nyq * nb, i0 = Math.min(nb - 2, Math.floor(x)), t = x - i0; v = EQ.bins[i0] * (1 - t) + EQ.bins[i0 + 1] * t; }
      else { let p = 0, n = 0; for (let j = Math.ceil(a); j <= Math.min(nb - 1, b); j++) { p += Math.pow(10, EQ.bins[j] / 10); n++; } v = 10 * Math.log10(p / n + 1e-30); }
      if (!isFinite(v) || v < -250) v = -999;
      if (v > -500 && f >= 200 && f <= 4000) { s += v; c++; }
      out[i] = v > -500 ? v + TILT * Math.log2(f / 1000) : -999;
    }
    if (c) { const m = s / c, far = EQ.liveRef == null || Math.abs(m - EQ.liveRef) > 6; EQ.liveRef = EQ.liveRef == null ? m : EQ.liveRef + (m - EQ.liveRef) * (far ? 0.4 : 0.05); }
    if (EQ.liveRef != null) {
      tracePath(g, G, out.map(v => v < -500 ? v : v - EQ.liveRef), G.sy);
      g.strokeStyle = 'rgba(255,255,255,.32)'; g.lineWidth = 1; g.stroke();
    }
  } else EQ.liveRef = null;

  // auto-tone correction the engine applied
  const auto = S.preview ? S.preview.autotone : (S.result && S.result.autotone);
  if (auto && S.params.eq_on) {
    tracePath(g, G, auto, G.gy);
    g.setLineDash([6, 5]); g.strokeStyle = C.teal; g.lineWidth = 1.6; g.stroke(); g.setLineDash([]);
  }

  // manual EQ curve
  const pts = 220, curve = new Array(pts);
  for (let i = 0; i < pts; i++) curve[i] = eqDb(20 * Math.pow(1000, i / (pts - 1)));
  const zero = G.gy(0);
  g.beginPath(); g.moveTo(EQ.L, zero);
  for (let i = 0; i < pts; i++) g.lineTo(EQ.L + i / (pts - 1) * G.pw, G.gy(curve[i]));
  g.lineTo(EQ.L + G.pw, zero); g.closePath(); g.fillStyle = 'rgba(255,255,255,.07)'; g.fill();
  tracePath(g, G, curve, G.gy);
  g.strokeStyle = S.params.eq_on ? '#fff' : 'rgba(255,255,255,.35)'; g.lineWidth = 2; g.shadowColor = 'rgba(255,255,255,.45)'; g.shadowBlur = S.params.eq_on ? 8 : 0; g.stroke(); g.shadowBlur = 0;
  g.restore();

  // points
  const k = eqScale();
  S.params.eq.forEach((b, i) => {
    const x = G.fx(b.f), y = G.gy(clamp(b.g * k, -12, 12)), hot = i === EQ.hover || i === EQ.drag;
    g.beginPath(); g.arc(x, y, hot ? 13 : 0, 0, 6.3); g.fillStyle = BAND_COLORS[i] + '33'; g.fill();
    g.beginPath(); g.arc(x, y, 8, 0, 6.3); g.fillStyle = S.params.eq_on ? BAND_COLORS[i] : '#5a6372'; g.fill();
    g.lineWidth = 2; g.strokeStyle = '#0c0f13'; g.stroke();
    label(g, String(i + 1), x, y + 0.5, '#0c0f13', 'center', 9.5, 800);
  });
  const sel = EQ.drag >= 0 ? EQ.drag : EQ.hover;
  if (sel >= 0) {
    const b = S.params.eq[sel], text = `${hz(b.f)}   ${signed(b.g * k)} dB   ${b.type === 'peak' ? 'Q ' + b.q.toFixed(1) : 'shelf'}`;
    g.font = `600 11px ${FONT}`;
    const tw = g.measureText(text).width + 16, x = clamp(G.fx(b.f) - tw / 2, EQ.L + 2, W - EQ.R - tw - 2);
    let y = G.gy(clamp(b.g * k, -12, 12)) - 36; if (y < EQ.T + 2) y += 58;
    g.fillStyle = 'rgba(8,10,13,.92)'; g.strokeStyle = BAND_COLORS[sel]; g.lineWidth = 1;
    g.beginPath(); g.roundRect(x, y, tw, 22, 6); g.fill(); g.stroke();
    label(g, text, x + tw / 2, y + 11.5, C.text, 'center', 11, 600);
  }
}

function eqEvents() {
  const cv = $('#eq');
  const at = e => { const r = cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top, geom(r.width, r.height)]; };
  const pick = (x, y, G) => {
    let best = -1, bd = 18 * 18; const k = eqScale();
    S.params.eq.forEach((b, i) => { const dx = G.fx(b.f) - x, dy = G.gy(clamp(b.g * k, -12, 12)) - y, d = dx * dx + dy * dy; if (d < bd) { bd = d; best = i; } });
    return best;
  };
  cv.addEventListener('pointermove', e => {
    const [x, y, G] = at(e);
    if (EQ.drag >= 0) {
      const b = S.params.eq[EQ.drag], [lo, hi] = BAND_RANGE[EQ.drag], k = Math.max(0.1, S.params.intensity);
      b.f = Math.round(clamp(G.xf(x), lo, hi));
      b.g = Math.round(clamp(G.yg(y) / k, -12, 12) * 10) / 10;
      if (!S.params.eq_on) { S.params.eq_on = true; paintAll(); }
      drawEq();
    } else {
      const h = pick(x, y, G);
      if (h !== EQ.hover) { EQ.hover = h; cv.style.cursor = h >= 0 ? 'grab' : 'default'; drawEq(); }
    }
  });
  cv.addEventListener('pointerdown', e => {
    const [x, y, G] = at(e), h = pick(x, y, G);
    if (h < 0) return;
    EQ.drag = h; cv.setPointerCapture(e.pointerId); cv.style.cursor = 'grabbing'; drawEq();
  });
  const up = () => { if (EQ.drag < 0) return; EQ.drag = -1; cv.style.cursor = EQ.hover >= 0 ? 'grab' : 'default'; edited(); changed(250); };
  cv.addEventListener('pointerup', up); cv.addEventListener('pointercancel', up);
  cv.addEventListener('pointerleave', () => { if (EQ.drag < 0 && EQ.hover >= 0) { EQ.hover = -1; drawEq(); } });
  cv.addEventListener('dblclick', e => {
    const [x, y, G] = at(e), h = pick(x, y, G);
    if (h >= 0) { S.params.eq[h].g = 0; edited(); changed(250); }
  });
  cv.addEventListener('wheel', e => {
    if (EQ.hover < 0) return;
    e.preventDefault();
    const b = S.params.eq[EQ.hover];
    b.q = Math.round(clamp(b.q * (e.deltaY < 0 ? 1.15 : 1 / 1.15), 0.3, 6) * 100) / 100;
    edited(); changed(500);
  }, { passive: false });
}

// ---------------------------------------------------------------- controls
const pct = { min: 0, max: 1, step: 0.01, fmt: v => v < 0.005 ? 'Off' : Math.round(v * 100) + '%' };
const CTL = {
  hp_freq: { label: 'Rumble filter', min: 0, max: 60, step: 1, fmt: v => v < 10 ? 'Off' : v + ' Hz' },
  mono_bass_freq: { label: 'Mono bass below', min: 0, max: 250, step: 5, fmt: v => v < 20 ? 'Off' : v + ' Hz' },
  deharsh: { label: 'De-harsh', ...pct },
  shimmer: { label: 'Shimmer tame', ...pct },
  autotone: { label: 'Auto-tone', ...pct },
  comp_threshold: { label: 'Glue threshold', min: -36, max: -6, step: 0.5, fmt: v => num(v) + ' dB' },
  comp_ratio: { label: 'Glue ratio', min: 1, max: 4, step: 0.05, fmt: v => v < 1.02 ? 'Off' : v.toFixed(2) + ' : 1' },
  comp_attack: { label: 'Attack', min: 1, max: 100, step: 1, fmt: v => v + ' ms' },
  comp_release: { label: 'Release', min: 40, max: 600, step: 10, fmt: v => v + ' ms' },
  mb_low: { label: 'Multiband · low', ...pct },
  mb_mid: { label: 'Multiband · mid', ...pct },
  mb_high: { label: 'Multiband · high', ...pct },
  saturation: { label: 'Saturation', ...pct },
  width: { label: 'Stereo width', min: 0, max: 1.6, step: 0.01, fmt: v => Math.round(v * 100) + '%' },
  target_lufs: { label: 'Target loudness', min: -24, max: -6, step: 0.5, fmt: v => num(v) + ' LUFS' },
  ceiling: { label: 'True-peak ceiling', min: -3, max: -0.1, step: 0.1, fmt: v => num(v) + ' dBTP' },
  lim_release: { label: 'Limiter release', min: 30, max: 500, step: 10, fmt: v => v + ' ms' },
  max_gr: { label: 'Limiting guard', min: 1, max: 12, step: 0.5, fmt: v => num(v) + ' dB' },
  intensity: { label: 'Intensity', min: 0, max: 1.5, step: 0.05, fmt: v => Math.round(v * 100) + '%' },
};
const MODULES = {
  cleanup: { title: 'Cleanup', flag: 'cleanup_on', keys: ['hp_freq', 'mono_bass_freq', 'deharsh', 'shimmer'] },
  colour: { title: 'Colour and stereo', flag: 'color_on', keys: ['saturation', 'width'] },
  dynamics: { title: 'Dynamics', flag: 'dyn_on', keys: ['comp_threshold', 'comp_ratio', 'comp_attack', 'comp_release', '-', 'mb_low', 'mb_mid', 'mb_high'] },
  loudness: { title: 'Loudness', keys: ['#targets', 'target_lufs', 'ceiling', 'lim_release', 'max_gr', '-', '#rate'] },
};
const QUICK = [[-16, 'Audiophile'], [-14, 'Streaming'], [-11, 'Loud'], [-9, 'Club']];

function ctlEl(k) {
  const c = CTL[k], d = el('div', 'ctl');
  d.dataset.k = k;
  d.innerHTML = `<div class="ctl-row"><span class="ctl-name">${c.label}</span><output></output></div><input type="range" min="${c.min}" max="${c.max}" step="${c.step}" aria-label="${c.label}">`;
  const input = $('input', d);
  input.addEventListener('input', () => { S.params[k] = +input.value; paintCtl(d); edited(); changed(); });
  input.addEventListener('dblclick', () => { S.params[k] = S.presetParams[k]; paintCtl(d); changed(); });
  return d;
}
function paintCtl(d) {
  const k = d.dataset.k, c = CTL[k], v = S.params[k], input = $('input', d), text = c.fmt(v);
  input.value = v; input.style.setProperty('--p', (v - c.min) / (c.max - c.min) * 100 + '%');
  $('output', d).textContent = text; d.classList.toggle('zero', text === 'Off');
}
function moduleEl(m) {
  const card = el('div', 'card module');
  card.innerHTML = `<div class="card-head">${m.flag ? `<button class="power" data-flag="${m.flag}" aria-label="${m.title} on or off"></button>` : ''}<h2>${m.title}</h2></div><div class="body"></div>`;
  const body = $('.body', card);
  for (const k of m.keys) {
    if (k === '-') body.append(el('div', 'divider'));
    else if (k === '#targets') body.append(el('div', 'seg small', QUICK.map(([v, t]) => `<button data-lufs="${v}" title="${num(v, 0)} LUFS">${t}</button>`).join('')));
    else if (k === '#rate') body.append(el('label', 'field', '<span>Output sample rate</span><select id="rate"><option value="0">Same as the source</option><option value="44100">44.1 kHz</option><option value="48000">48 kHz</option><option value="96000">96 kHz</option></select>'));
    else body.append(ctlEl(k));
  }
  return card;
}

function buildUi() {
  const mods = $('#modules'), stack = el('div', 'stack');
  stack.append(moduleEl(MODULES.cleanup), moduleEl(MODULES.colour));
  mods.append(stack, moduleEl(MODULES.dynamics), moduleEl(MODULES.loudness));
  $('#autotoneSlot').append(ctlEl('autotone'));
  $('#intensitySlot').append(ctlEl('intensity'));

  for (const p of S.cfg.presets) {
    const b = el('button', 'preset', `<b>${esc(p.name)}</b><span>${esc(p.tag)}</span>`);
    b.dataset.id = p.id; b.onclick = () => applyPreset(p.id);
    $('#presets').append(b);
  }
  $('#fmt').innerHTML = S.cfg.formats.map(f => `<option value="${f.id}">${esc(f.label)}</option>`).join('');
  paintTargets();
  $$('.power').forEach(b => {
    b.innerHTML = ICON.power;
    b.onclick = () => { S.params[b.dataset.flag] = !S.params[b.dataset.flag]; edited(); paintAll(); changed(150); };
  });
  $$('[data-lufs]').forEach(b => b.onclick = () => { S.params.target_lufs = +b.dataset.lufs; edited(); paintAll(); changed(150); });
  $('#rate').onchange = e => { S.params.sample_rate = +e.target.value; changed(150); };
  $('#toneTarget').onchange = e => { S.params.tone_target = e.target.value; edited(); changed(150); };
  $('#btnEqReset').onclick = () => { S.params.eq = structuredClone(S.cfg.defaults.eq); edited(); changed(150); };
  if (S.cfg.mode === 'server') {
    $('#privTitle').textContent = 'Private by default';
    $('#privText').textContent = 'Your audio is processed on this server and removed automatically.';
  }
}
function paintTargets() {
  const opts = S.cfg.targets.map(t => `<option value="${t.id}">${esc(t.name)}</option>`);
  if (S.ref) opts.push(`<option value="reference">Reference: ${esc(S.ref.name)}</option>`);
  $('#toneTarget').innerHTML = opts.join('');
  if (S.params) $('#toneTarget').value = S.params.tone_target;
}
function paintAll() {
  $$('.ctl').forEach(paintCtl);
  $$('.power').forEach(b => { const on = !!S.params[b.dataset.flag]; b.classList.toggle('on', on); b.closest('.module').classList.toggle('off', !on); });
  $$('.preset').forEach(b => b.classList.toggle('on', b.dataset.id === S.preset));
  $$('[data-lufs]').forEach(b => b.classList.toggle('on', +b.dataset.lufs === S.params.target_lufs));
  $('#presetState').textContent = S.edited ? 'Edited' : '';
  $('#rate').value = S.params.sample_rate; $('#toneTarget').value = S.params.tone_target;
  drawEq();
}
function edited() { S.edited = true; }
function changed(delay = 300) {
  $$('[data-lufs]').forEach(b => b.classList.toggle('on', +b.dataset.lufs === S.params.target_lufs));
  $('#presetState').textContent = S.edited ? 'Edited' : '';
  drawEq();
  if (S.track) schedule(delay);
}
function applyPreset(id, render = true) {
  const p = S.cfg.presets.find(p => p.id === id);
  const rate = S.params ? S.params.sample_rate : 0;
  S.params = Object.assign(structuredClone(S.cfg.defaults), structuredClone(p.params), { sample_rate: rate });
  S.presetParams = structuredClone(S.params); S.preset = id; S.edited = false;
  paintAll();
  if (render && S.track) schedule(0);
}

// ---------------------------------------------------------------- render
function schedule(delay = 300) {
  S.dirty = true; if (!S.rendering) setStatus('pending');
  clearTimeout(S.timer); S.timer = setTimeout(render, delay);
}
const PREVIEW_MIN_TRACK = 45; // seconds: shorter tracks render in full faster than a preview helps
async function startJob(tid, body) { return (await (await api(`/tracks/${tid}/master`, post(body))).json()).id; }
async function waitJob(id, stale, onTick, every = 150) {
  for (;;) {
    await sleep(every);
    if (stale()) return null;
    const job = await (await api(`/jobs/${id}`)).json();
    if (job.status === 'cancelled') return null;
    if (job.status === 'error') throw new Error(job.error || 'The render failed.');
    if (job.status === 'done') return job;
    if (onTick) onTick(job);
  }
}
const jobAudio = async id => Player.ctx.decodeAudioData(await (await api(`/jobs/${id}/audio`)).arrayBuffer());

// Write a freshly rendered stretch over the same span of the master that is playing.
function patchMaster(seg, startSec) {
  const m = Player.buf.master, s0 = Math.round(startSec * m.sampleRate), n = Math.min(seg.length, m.length - s0);
  if (n <= 0) return;
  const xf = Math.min(Math.round(0.03 * m.sampleRate), n >> 1);
  for (let c = 0; c < m.numberOfChannels; c++) {
    const src = seg.getChannelData(Math.min(c, seg.numberOfChannels - 1)), dst = m.getChannelData(c);
    for (let i = 0; i < n; i++) {
      const w = i < xf ? i / xf : (i >= n - xf ? (n - 1 - i) / xf : 1);
      dst[s0 + i] = w === 1 ? src[i] : dst[s0 + i] * (1 - w) + src[i] * w;
    }
  }
  Player.peaks.master = computePeaks(m);
  if (Player.playing) Player.start();
}

// Every call supersedes the one before it: older jobs are cancelled and their results ignored.
// On a long track a short stretch at the playhead renders first and is patched in within a
// second or two; the full render follows and replaces the whole master.
async function render() {
  if (!S.track) return;
  clearTimeout(S.timer);
  const my = ++S.gen, tid = S.track.id, stale = () => my !== S.gen || !S.track || S.track.id !== tid;
  for (const id of S.live) api(`/jobs/${id}/cancel`, { method: 'POST' }).catch(() => {});
  S.live = []; S.rendering = true; S.dirty = false; S.failed = false;
  setStatus('busy', 'Mastering…'); progress(0.03);
  const body = { params: S.params, reference: S.ref ? S.ref.id : null };
  let landed = false;
  try {
    if (Player.buf.master && Player.dur > PREVIEW_MIN_TRACK) {
      const length = clamp(Player.dur / 8, 30, 75), start = clamp(Player.pos() - 1, 0, Math.max(0, Player.dur - length));
      startJob(tid, { ...body, window: { start, length } }).then(async pid => {
        S.live.push(pid);
        const job = await waitJob(pid, stale, null, 80);
        if (!job) return;
        const seg = await jobAudio(pid);
        if (stale() || landed) return;
        S.preview = job.result;
        patchMaster(seg, job.result.start);
        Player.applyGains(); paintResult(); drawWave(); drawEq();
      }).catch(() => {}); // a failed preview needs no message: the full render follows
    }
    const full = await startJob(tid, body); S.live.push(full);
    const job = await waitJob(full, stale, j => {
      setStatus('busy', (S.preview ? 'Preview playing · ' : '') + j.stage + '…'); progress(Math.max(0.03, j.progress * 0.92));
    });
    if (!job) return;
    const buf = await jobAudio(full);
    if (stale()) return;
    landed = true;
    S.result = job.result; S.jobId = full; S.preview = null; S.shapeM = shape(job.result.analysis.spectrum);
    Player.setBuffer('master', buf);
    paintResult(); drawWave(); drawEq();
    setStatus(S.dirty ? 'pending' : 'done');
  } catch (e) {
    if (!stale()) { S.failed = true; toast(e.message, 'bad'); setStatus('error'); }
  } finally {
    if (my === S.gen) { progress(1); S.rendering = false; }
  }
}

async function exportMaster() {
  const btn = $('#btnExport'); if (btn.disabled || !S.track) return;
  const text = btn.textContent; btn.disabled = true;
  try {
    if (S.dirty || S.rendering || !S.jobId) {
      btn.textContent = 'Rendering…';
      if (!S.rendering) render();
      while (S.rendering || S.dirty) await sleep(150);
    }
    if (S.failed || !S.jobId) throw new Error('The last render failed, so there is nothing new to export.');
    btn.textContent = 'Preparing…';
    const r = await api(`/jobs/${S.jobId}/download?format=${$('#fmt').value}`);
    const cd = r.headers.get('content-disposition') || '';
    const m = /filename\*=utf-8''([^;]+)/i.exec(cd) || /filename="?([^";]+)"?/i.exec(cd);
    const name = m ? decodeURIComponent(m[1]) : 'master.wav';
    const a = el('a'); a.href = URL.createObjectURL(await r.blob()); a.download = name;
    document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    toast('Exported ' + name);
  } catch (e) { toast(e.message, 'bad'); } finally { btn.disabled = false; btn.textContent = text; }
}

// ---------------------------------------------------------------- opening files
async function openFile(file) {
  if (!file) return;
  const drop = $('#drop'), first = !S.track;
  drop.classList.add('busy'); $('#dropTitle').textContent = 'Analysing ' + file.name; $('#dropHint').textContent = 'Measuring loudness, peaks and tone…';
  if (!first) { setStatus('busy', 'Analysing…'); progress(0.3); }
  try {
    let track;
    if (API_BASE) {
      const ticket = await (await api('/upload-url', post({ name: file.name, content_type: file.type || 'application/octet-stream', kind: 'track' }))).json();
      const put = await fetch(ticket.url, { method: 'PUT', headers: { 'Content-Type': file.type || 'application/octet-stream' }, body: file });
      if (!put.ok) throw new Error(`S3 upload failed (${put.status}).`);
      track = await (await api('/tracks/from-s3', post({ id: ticket.id, name: file.name, key: ticket.key }))).json();
    } else {
      const fd = new FormData(); fd.append('file', file);
      track = await (await api('/tracks', { method: 'POST', body: fd })).json();
    }
    Player.reset(track.fs);
    let buf;
    try { buf = await Player.ctx.decodeAudioData(await file.arrayBuffer()); }
    catch { buf = await Player.ctx.decodeAudioData(await (await api(`/tracks/${track.id}/audio`)).arrayBuffer()); }
    S.track = track; S.result = null; S.preview = null; S.jobId = null; S.shapeM = null; S.shapeO = shape(track.analysis.spectrum);
    Player.setBuffer('orig', buf);
    $('#empty').hidden = true; $('#work').hidden = false; $('#trackChip').hidden = false; $('#topActions').hidden = false;
    const m = track.meta, bits = m.bits ? ` · ${m.bits}-bit` : '';
    $('#trackName').textContent = track.name; $('#trackName').title = track.name;
    $('#trackMeta').textContent = `${m.format === 'WAVEX' ? 'WAV' : m.format}${bits} · ${track.fs / 1000} kHz · ${clock(track.duration)}`;
    if (!S.params) applyPreset(S.preset, false);
    paintAll(); paintResult(); paintTransport(); drawWave();
    schedule(0);
  } catch (e) {
    toast(e.message, 'bad'); if (!first) { setStatus('error', 'Could not open'); progress(1); }
  } finally {
    drop.classList.remove('busy'); $('#dropTitle').textContent = 'Drop your track here';
    $('#dropHint').innerHTML = 'or <u>choose a file</u> &nbsp;·&nbsp; WAV, FLAC, AIFF, MP3';
  }
}
async function openReference(file) {
  if (!file) return;
  const btn = $('#btnRef'), text = btn.textContent; btn.disabled = true; btn.textContent = 'Reading reference…';
  try {
    const fd = new FormData(); fd.append('file', file);
    S.ref = await (await api('/references', { method: 'POST', body: fd })).json();
    S.params.tone_target = 'reference'; paintTargets(); edited(); changed(0);
    toast('Tone now follows ' + S.ref.name);
  } catch (e) { toast(e.message, 'bad'); } finally { btn.disabled = false; btn.textContent = text; }
}

// ---------------------------------------------------------------- readouts
function paintTransport() {
  $('#btnPlay').innerHTML = Player.playing ? ICON.pause : ICON.play;
  $('#btnPlay').setAttribute('aria-label', Player.playing ? 'Pause' : 'Play');
  $('#tNow').textContent = clock(Player.pos()); $('#tDur').textContent = '/ ' + clock(Player.dur);
  $$('#ab button').forEach(b => b.classList.toggle('on', b.dataset.ab === S.ab));
  if (!Player.playing) { $('#mL').style.width = $('#mR').style.width = '0'; meter[0] = meter[1] = 0; }
}
const meter = [0, 0], mbuf = new Float32Array(1024);
function drawMeters() {
  [Player.anL, Player.anR].forEach((an, i) => {
    an.getFloatTimeDomainData(mbuf);
    let p = 0; for (let j = 0; j < mbuf.length; j++) { const v = Math.abs(mbuf[j]); if (v > p) p = v; }
    meter[i] = Math.max(clamp((20 * Math.log10(p + 1e-6) + 48) / 48, 0, 1), meter[i] - 0.018);
    $(i ? '#mR' : '#mL').style.width = meter[i] * 100 + '%';
  });
}
function setAb(k) { S.ab = k; Player.applyGains(); paintTransport(); drawWave(); }

function paintResult() {
  if (!S.track) return;
  const o = S.track.analysis, res = S.result, r = res && res.analysis;
  const scale = v => clamp((v + 24) / 18, 0, 1) * 100 + '%';
  const pv = S.preview;
  $('#rLufs').textContent = pv ? '≈ ' + num(pv.est_lufs) : (r ? num(r.lufs) : '–');
  $('#mkO').style.left = scale(o.lufs); $('#mkT').style.left = scale(S.params.target_lufs);
  $('#mkM').style.left = scale(pv ? pv.est_lufs : (r ? r.lufs : o.lufs)); $('#mkM').style.opacity = r ? 1 : 0;
  $('#stats').classList.toggle('stale', !!pv); $('#plat').classList.toggle('stale', !!pv);
  const badge = $('#badge');
  if (pv) { badge.className = 'badge warn'; badge.textContent = 'Preview'; }
  else if (!r) { badge.className = 'badge'; badge.textContent = 'Rendering'; }
  else {
    const miss = res.target_lufs - r.lufs;
    if (Math.abs(miss) <= 0.3) { badge.className = 'badge ok'; badge.textContent = 'On target'; }
    else { badge.className = 'badge warn'; badge.textContent = res.limiter.capped ? `Guard held: ${num(miss)} dB short` : `${signed(-miss)} dB from target`; }
  }
  const rows = [
    ['Loudness', a => num(a.lufs) + ' LUFS'], ['True peak', a => signed(a.true_peak) + ' dBTP'],
    ['Loudness range', a => num(a.lra) + ' LU'], ['Peak to loudness', a => num(a.plr) + ' dB'],
    ['Stereo correlation', a => num(a.corr, 2)],
  ];
  $('#stats').innerHTML = '<tr><th></th><th>Original</th><th>Master</th></tr>' +
    rows.map(([n, f]) => `<tr><td>${n}</td><td>${f(o)}</td><td>${r ? f(r) : '–'}</td></tr>`).join('') +
    `<tr><td>Limiting</td><td>–</td><td>${res ? num(res.limiter.depth) + ' dB' : '–'}</td></tr>`;

  $('#plat').innerHTML = S.cfg.platforms.map(p => {
    if (!r) return `<li><i></i><span><b>${p.name}</b><small>${num(p.lufs, 0)} LUFS</small></span><em>–</em></li>`;
    const d = p.lufs - r.lufs; let text = 'Plays as mastered', cls = 'ok';
    if (d < -0.25) { text = `Turned down ${num(-d)} dB`; if (-d > 4.5) cls = 'warn'; }
    else if (d > 0.25) {
      const up = p.up ? Math.min(d, Math.max(0, -1 - r.true_peak)) : 0, left = d - up;
      text = left > 0.25 ? `${num(left)} dB quieter than most` : `Turned up ${num(up)} dB`;
      if (left > 2) cls = 'warn';
    }
    return `<li class="${cls}"><i></i><span><b>${p.name}</b><small>${num(p.lufs, 0)} LUFS</small></span><em>${text}</em></li>`;
  }).join('');

  const notes = [...(res ? res.notes : []), ...S.track.notes];
  if (r && r.true_peak > -0.95) notes.unshift({ level: 'warn', text: `True peak is ${signed(r.true_peak)} dBTP. Leave at least 1 dB of headroom, or lossy encoding on the services can clip.` });
  $('#notes').innerHTML = notes.map(n => `<li class="${n.level}">${esc(n.text)}</li>`).join('');
}

// ---------------------------------------------------------------- events
function events() {
  const file = $('#file'), refFile = $('#refFile');
  $('#drop').onclick = () => file.click();
  $('#drop').onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); file.click(); } };
  $('#btnOpen').onclick = () => file.click();
  file.onchange = () => { openFile(file.files[0]); file.value = ''; };
  $('#btnRef').onclick = () => refFile.click();
  refFile.onchange = () => { openReference(refFile.files[0]); refFile.value = ''; };
  $('#btnExport').onclick = exportMaster;
  $('#btnPlay').onclick = () => Player.toggle();
  $$('#ab button').forEach(b => b.onclick = () => setAb(b.dataset.ab));
  $('#match').onchange = e => { S.match = e.target.checked; Player.applyGains(); };

  let depth = 0;
  const hasFiles = e => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
  window.addEventListener('dragenter', e => { if (hasFiles(e)) { depth++; document.body.classList.add('dragging'); } });
  window.addEventListener('dragleave', () => { if (--depth <= 0) { depth = 0; document.body.classList.remove('dragging'); } });
  window.addEventListener('dragover', e => { if (hasFiles(e)) e.preventDefault(); });
  window.addEventListener('drop', e => {
    if (!hasFiles(e)) return;
    e.preventDefault(); depth = 0; document.body.classList.remove('dragging');
    openFile(e.dataTransfer.files[0]);
  });

  const wrap = $('#waveWrap'), tip = $('#waveTip'); let down = false, last = 0;
  const tAt = e => { const r = wrap.getBoundingClientRect(); return clamp((e.clientX - r.left) / r.width, 0, 1) * Player.dur; };
  wrap.addEventListener('pointerdown', e => { if (!Player.buf.orig) return; down = true; wrap.setPointerCapture(e.pointerId); Player.seek(tAt(e)); });
  wrap.addEventListener('pointermove', e => {
    if (!Player.buf.orig) return;
    const r = wrap.getBoundingClientRect();
    tip.hidden = false; tip.textContent = clock(tAt(e)); tip.style.left = clamp(e.clientX - r.left, 22, r.width - 22) + 'px';
    if (down && performance.now() - last > 70) { last = performance.now(); Player.seek(tAt(e)); }
  });
  wrap.addEventListener('pointerup', e => { if (down) { down = false; Player.seek(tAt(e)); } });
  wrap.addEventListener('pointerleave', () => { tip.hidden = true; });

  window.addEventListener('keydown', e => {
    if (!S.track || e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = e.target.tagName;
    if (tag === 'SELECT' || (tag === 'INPUT' && e.target.type !== 'range' && e.target.type !== 'checkbox')) return;
    if (e.code === 'Space') { if (tag === 'BUTTON') e.target.blur(); e.preventDefault(); Player.toggle(); }
    else if (e.key === 'a' || e.key === 'A') setAb('orig');
    else if (e.key === 'b' || e.key === 'B') setAb('master');
    else if (e.key === 'ArrowLeft' && tag !== 'INPUT') Player.seek(Player.pos() - 5);
    else if (e.key === 'ArrowRight' && tag !== 'INPUT') Player.seek(Player.pos() + 5);
  });

  new ResizeObserver(() => { drawWave(); drawEq(); }).observe($('#work'));
  eqEvents();
}

function tick() {
  if (Player.playing) { $('#tNow').textContent = clock(Player.pos()); drawWave(); drawEq(); drawMeters(); }
  requestAnimationFrame(tick);
}

async function init() {
  try {
    S.cfg = await (await api('/config')).json();
  } catch (e) { toast('Master Deck could not reach its engine: ' + e.message, 'bad'); return; }
  buildUi(); applyPreset('universal', false); events(); paintTransport(); tick();
}
window.MD = { S, Player, openFile, render };
init();
})();
