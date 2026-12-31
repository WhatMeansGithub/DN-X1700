// dspfilter.js: "baked" Filter Control for the DN-X600 web page (also X1700 / X1600 data, for tests). JavaScript port of tools/dsp_filter.py.
// Runs in the browser and in Node. Nothing is uploaded. Contains only code and formulas: no Denon data.
//
// The Parameters filter is computed by the DSP from its own tables. The DSP program package inside the image (flash 0x1041A8.., nine zlib
// sections stored as byte-swapped 32-bit words) is unpacked from the file the user supplies, edited, re-packed and verified:
//   - section 3 (.cinit): the high-pass cutoff curve (HPF Range) and the HPF resonance fade-in ramp,
//   - section 2 (DSP code): the two 0.46 resonance constants (LPF / HPF) and the three constants of the HPF resonance gate.
// Only sections 2 and 3 are re-compressed (with ZDEFLATE, an optimal-parsing deflate); the other seven keep their original bytes. The repacked
// package must fit in the original length, because the SH copies a fixed length to the DSP loader.
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory(require('./zdeflate.js'));
  else root.DSPFILTER = factory(root.ZDEFLATE);
})(typeof self !== 'undefined' ? self : globalThis, function (Z) {
  'use strict';

  class FilterError extends Error {}

  const P2_OFF = 0x1041A8;
  const P2_ENDS = { X1700: 0x11FFC8, X1600: 0x120C34, X600: 0x11F020 };    // flash 0x100000 + the length the SH copies (boot table word)
  const SHIFT = { X1700: 0, X1600: 0, X600: 0xC0 };                         // DSP code offset of the coefficient routine (X1700 layout + shift)
  const STOCK = 0.46;
  const F0 = 20.0, FEND = 20000.0, XMID = 0.5, SUB60_STEP = 10.0;
  const LP_LO = 0x81B03608, LP_HI = 0x81B0361C, HP_LO = 0x81B0368C, HP_HI = 0x81B03690;
  const GATE_A = 0x81B0366C, GATE_B = 0x81B03670, GATE_RAMP = 0x81B033B8;
  const STOCK_GATE_INDEX = 170;

  // the same lists as the menu on the X1700 (tools/gen_filter_menu.py)
  const RMAX = 0.25 / 0.28;                                                  // resonance at 100 %: 0.893, just below self-oscillation
  const GATE_HZ = [100, 105, 110, 115, 120, 125, 130, 140, 150, 160, 170, 180, 190, 200, 210, 220, 230, 240, 250, 270, 280, 300,
    320, 340, 360, 380, 400, 420, 450, 470, 500, 530, 560, 600, 630, 670, 700, 750, 800, 850, 900, 950, 1000];
  const MIDS = [150, 200, 250, 300, 350, 400, 450, 500, 550, 600, 700, 800, 900, 1000, 1200, 1400, 1600, 1800, 2000, 2500];
  const DEFAULTS = { lpPercent: 28, hpPercent: 22, gate: 400, range: 600 };  // Filter Control defaults
  const STOCK_PERCENT = 52;

  // percent (0..100, even) -> resonance value. 52 % is Denon's own amount, exactly 0.46 (the X1700 menu uses 0.4643 there).
  function resonanceFromPercent(p) {
    if (p === STOCK_PERCENT) return STOCK;
    return Math.round(RMAX * (p / 2) / 50 * 1e6) / 1e6;
  }

  const swap = (b) => { const o = new Uint8Array(b.length); for (let i = 0; i + 3 < b.length; i += 4) { o[i] = b[i + 3]; o[i + 1] = b[i + 2]; o[i + 2] = b[i + 1]; o[i + 3] = b[i]; } return o; };
  const f32bits = (x) => { const d = new DataView(new ArrayBuffer(4)); d.setFloat32(0, x, false); return d.getUint32(0, false); };
  const pyRound = (x) => { const r = Math.round(x); return (Math.abs(x % 1) === 0.5 && r % 2) ? r - 1 : r; };    // Python's round(): half to even
  const round2 = (x) => Number(x.toFixed(2));

  function readPackage(img, model) {
    if (!P2_ENDS[model]) throw new FilterError('Unknown model ' + model);
    if (img.length < P2_ENDS[model]) throw new FilterError('The image is too short to hold the DSP package.');
    const p2 = img.slice(P2_OFF, P2_ENDS[model]);
    const dv = new DataView(p2.buffer, p2.byteOffset, p2.length);
    if (dv.getUint32(0) !== 0x15223759 || dv.getUint32(4) !== 9) throw new FilterError('The DSP package header is not what this firmware should have.');
    const P = { model, p2, magic: dv.getUint32(0), count: dv.getUint32(4), entry: dv.getUint32(8), secs: [], data: [] };
    for (let k = 0; k < P.count; k++) { const o = 12 + 16 * k; P.secs.push([dv.getUint32(o), dv.getUint32(o + 4), dv.getUint32(o + 8), dv.getUint32(o + 12)]); }
    P.stored = (k) => { const [src, , , packed] = P.secs[k], o = src - 0x80000000; return p2.subarray(o, o + ((packed + 3) & ~3)); };
    for (let k = 0; k < P.count; k++) {
      let r;
      try { r = Z.inflate(swap(P.stored(k))); } catch (e) { throw new FilterError('DSP section ' + k + ' does not unpack: ' + e.message); }
      if (r.data.length !== P.secs[k][2]) throw new FilterError('DSP section ' + k + ' has an unexpected size.');
      P.data.push(r.data);
    }
    return P;
  }

  function cinit(P) {                       // records of section 3: {dest: [offset of the data in the section, length]}
    const s = P.data[3], dv = new DataView(s.buffer, s.byteOffset, s.length), rec = {};
    for (let o = 0; o + 8 <= s.length;) {
      const n = dv.getUint32(o, true), a = dv.getUint32(o + 4, true);
      if (n === 0) break;
      rec[a] = [o + 8, n];
      o += 8 + ((n + 3) & ~3);
    }
    return rec;
  }

  // HPF cutoff curve (Hz) for the 128 knob steps right of the detent: 20 Hz at the start, 20 kHz at the end, `fmid` Hz at half travel (quadratic in log2 f).
  // Below 60 Hz in 10 Hz steps; above, snapped to the nearest value of Denon's own table (keeps the section compressible).
  function hpCurve(lpTable, fmid) {
    const o1 = Math.log2(FEND / F0), om = Math.log2(fmid / F0);
    const qb = (om - XMID * o1) / (XMID * XMID - XMID), qa = o1 - qb;
    const out = [];
    for (let i = 0; i < 128; i++) {
      const x = i / 127, f = F0 * Math.pow(2, qa * x + qb * x * x);
      if (f < 59) out.push(Math.max(F0, SUB60_STEP * pyRound(f / SUB60_STEP)));
      else {
        let best = lpTable[0], bd = Math.abs(Math.log(best / f));
        for (let j = 1; j < lpTable.length; j++) { const d = Math.abs(Math.log(lpTable[j] / f)); if (d < bd) { bd = d; best = lpTable[j]; } }
        out.push(best);
      }
    }
    out[127] = FEND;
    for (let i = 1; i < 128; i++) if (out[i] < out[i - 1]) throw new FilterError('Internal error: the cutoff curve is not monotonic.');
    return out;
  }

  // The data edits. opts: { lp, hp (resonance 0..0.89), gate: 'stock' | 'off' | Hz, range: 'stock' | Hz at half travel }.
  // Returns the package edit in P.data (a copy) and info; no compression yet.
  function edit(P, opts) {
    const model = P.model, data = P.data.map((d) => d.slice()), info = {};
    const rec = cinit({ data });
    const need = [0x818F6018, 0x818F6418, 0x818F6818];
    if (need.some((a) => !rec[a])) throw new FilterError('The DSP data does not have the expected layout (cinit records missing).');
    const [lpO] = rec[0x818F6018], [hpO] = rec[0x818F6418], [rpO, rn] = rec[0x818F6818];
    const s3 = data[3], dv3 = new DataView(s3.buffer, s3.byteOffset, s3.length);
    if (rn !== 0x2C) throw new FilterError('Unexpected fade-in ramp record.');
    const LP = []; for (let i = 0; i < 128; i++) LP.push(dv3.getFloat32(lpO + 4 * i, true));
    const o = hpO + 128 * 4;
    if (dv3.getFloat32(o, true) !== 60.0) throw new FilterError('The stock cutoff curve is not where it should be.');
    const stockHp = []; for (let i = 0; i < 128; i++) stockHp.push(dv3.getFloat32(o + 4 * i, true));
    const curve = opts.range === 'stock' ? stockHp : hpCurve(LP, opts.range);
    for (let i = 0; i < 128; i++) dv3.setFloat32(o + 4 * i, curve[i], true);
    const old = []; for (let i = 0; i < 11; i++) old.push(dv3.getFloat32(rpO + 4 * i, true));
    if (Math.abs(old[10] - STOCK) > 1e-6) throw new FilterError('Unexpected fade-in ramp values.');
    const ramp = old.map((v) => round2(v * opts.hp / STOCK));
    ramp[10] = opts.hp;
    for (let i = 0; i < 11; i++) dv3.setFloat32(rpO + 4 * i, ramp[i], true);

    const s2 = data[2], dv2 = new DataView(s2.buffer, s2.byteOffset, s2.length), base2 = P.secs[2][1], sh = SHIFT[model];
    const setcst = (addr, oldV, val) => {
      const off = addr + sh - base2;
      if (off < 0 || off + 4 > s2.length) throw new FilterError('DSP code site out of range.');
      const w = dv2.getUint32(off, true);
      if (((w >>> 7) & 0xFFFF) !== oldV) throw new FilterError('The DSP code is not what this page expects at 0x' + (addr + sh).toString(16) + '.');
      dv2.setUint32(off, ((w & ~(0xFFFF << 7)) | ((val & 0xFFFF) << 7)) >>> 0, true);
    };
    for (const [[lo, hi], res] of [[[LP_LO, LP_HI], opts.lp], [[HP_LO, HP_HI], opts.hp]]) {
      const r = f32bits(res);
      setcst(lo, 0x851F, r & 0xFFFF);
      setcst(hi, 0x3EEB, r >>> 16);
    }
    let g = STOCK_GATE_INDEX;
    if (opts.gate === 'off') g = 128;
    else if (opts.gate !== 'stock') {
      g = -1;
      for (let i = 128; i < 256; i++) if (curve[i - 128] >= opts.gate) { g = i; break; }
      if (g < 0) throw new FilterError('The gate frequency is above the cutoff curve.');
    }
    if (g + 10 > 256) throw new FilterError('The gate is too close to the end of the sweep.');
    if (opts.gate !== 'stock') { setcst(GATE_A, 0xAA, g); setcst(GATE_B, 0xB4, g + 10); setcst(GATE_RAMP, 0x2A8, g * 4); }
    Object.assign(info, { curve, ramp, gateIndex: g, gateHz: curve[g - 128] });
    return { data, info };
  }

  // Container: header {magic, count, entry} + 9 x {src, dst, size, packed}, then the sections back to back. Unchanged sections keep their original bytes.
  function pack(P, data, deflateOpts) {
    const keep = (k) => { const a = data[k], b = P.data[k]; if (a.length !== b.length) return false; for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false; return true; };
    const parts = [], entries = [];
    let src = 0x80000000 + 12 + 16 * P.count, total = 12 + 16 * P.count;
    const recompressed = [];
    for (let k = 0; k < P.count; k++) {
      let blob, packed;
      if (keep(k)) { blob = P.stored(k); packed = P.secs[k][3]; }
      else {
        const z = Z.deflate(data[k], deflateOpts);
        blob = swap(Uint8Array.from([...z, ...new Uint8Array((4 - (z.length % 4)) % 4)])); packed = z.length;
        recompressed.push(k);
      }
      entries.push([src, P.secs[k][1], data[k].length, packed]);
      parts.push(blob); src += blob.length; total += blob.length;
    }
    if (total > P.p2.length) throw new FilterError('The DSP package does not fit: ' + (total - P.p2.length) + ' bytes too long.');
    const out = P.p2.slice();                 // the tail after our content is the original's, as in tools/dsp_filter.py
    if (deflateOpts && deflateOpts.fillTail) out.fill(0xFF, total);   // erased-flash value, as tools/dsp_pkg.py does
    const dv = new DataView(out.buffer, out.byteOffset, out.length);
    dv.setUint32(0, P.magic); dv.setUint32(4, P.count); dv.setUint32(8, P.entry);
    entries.forEach((e, k) => e.forEach((v, j) => dv.setUint32(12 + 16 * k + 4 * j, v)));
    let o = 12 + 16 * P.count;
    for (const b of parts) { out.set(b, o); o += b.length; }
    return { pkg: out, slack: P.p2.length - total, recompressed };
  }

  function verifyPackage(pkg, model, data) {
    const dv = new DataView(pkg.buffer, pkg.byteOffset, pkg.length);
    for (let k = 0; k < 9; k++) {
      const [s, , size, packed] = [0, 1, 2, 3].map((j) => dv.getUint32(12 + 16 * k + 4 * j));
      const o = s - 0x80000000;
      const r = Z.inflate(swap(pkg.subarray(o, o + ((packed + 3) & ~3))));
      if (r.data.length !== size || r.data.length !== data[k].length || r.data.some((v, i) => v !== data[k][i])) throw new FilterError('Internal error: DSP section ' + k + ' does not round-trip.');
    }
  }

  // img: the original (or USB-patched) image. Returns { pkg: Uint8Array (same length as the original package), info }.
  function build(img, model, options) {
    const o = Object.assign({}, options);
    if (o.lp === undefined) o.lp = resonanceFromPercent(DEFAULTS.lpPercent);
    if (o.hp === undefined) o.hp = resonanceFromPercent(DEFAULTS.hpPercent);
    if (o.gate === undefined) o.gate = DEFAULTS.gate;
    if (o.range === undefined) o.range = DEFAULTS.range;
    if (!(o.lp >= 0 && o.lp <= 0.9 && o.hp >= 0 && o.hp <= 0.9)) throw new FilterError('Resonance out of range.');
    const P = readPackage(img, model);
    const { data, info } = edit(P, o);
    const { pkg, slack, recompressed } = pack(P, data);
    verifyPackage(pkg, model, data);
    return { pkg, info: Object.assign(info, { slack, recompressed, origLength: P.p2.length, data, origData: P.data }) };
  }

  // Writes the new package into a copy of img and fixes the updater's CRC-32 (X is the patcher object: X.crc32, X.integrityOk).
  function applyToImage(img, model, options, X, P) {
    const r = build(img, model, options);
    const out = img.slice();
    out.set(r.pkg, P2_OFF);
    new DataView(out.buffer).setUint32(out.length - 4, X.crc32(out.subarray(0, out.length - 4), 4), false);
    if (P && !X.integrityOk(out, P)) throw new FilterError('Internal error: checksum fix failed.');
    return { image: out, info: r.info };
  }

  // The settings a form value set means, as plain numbers and as words for a summary.
  function fromForm(f) {
    return {
      lp: resonanceFromPercent(f.lpPercent), hp: resonanceFromPercent(f.hpPercent),
      gate: f.gate === 'off' ? 'off' : Number(f.gate), range: f.range === 'stock' ? 'stock' : Number(f.range),
    };
  }
  function isStock(f) { return f.lpPercent === STOCK_PERCENT && f.hpPercent === STOCK_PERCENT && f.range === 'stock' && (f.gate === 400 || f.gate === '400'); }

  return { FilterError, P2_OFF, P2_ENDS, RMAX, GATE_HZ, MIDS, DEFAULTS, STOCK_PERCENT, resonanceFromPercent, readPackage, hpCurve, edit, pack, verifyPackage, build, applyToImage, fromForm, isStock, swap };
});
