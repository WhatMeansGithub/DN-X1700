// dspsendlvl.js: the DSP half of "Extra fixes & features" (per-unit EFX send level), applied in the browser to the user's own firmware.
// JavaScript counterpart of tools/gen_dsp_sendlvl.py. Contains only our own code (the assembled routine, a 24-byte trampoline and one
// redirected call, all in site/patches-extras.js): no Denon data. It unpacks the DSP package of the file the user supplies, appends the routine
// to section 2 (SDRAM code), the trampoline to section 5 (IRAM) and redirects one call in section 8, then re-packs (sections 2, 5, 8 re-compressed
// with ZDEFLATE) into the original length and checks every section.
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory(require('./dspfilter.js'), require('./zdeflate.js'));
  else root.DSPSEND = factory(root.DSPFILTER, root.ZDEFLATE);
})(typeof self !== 'undefined' ? self : globalThis, function (D, Z) {
  'use strict';
  const fromHex = (s) => Uint8Array.from(s.match(/../g) || [], (x) => parseInt(x, 16));

  // cfg = X1700_EXTRAS_PATCHES.dsp: { routine, tramp (hex), sec2End, trampAddr, callSite, callOld, callNew, sectionSha256[9] }
  function build(img, cfg, sha256, opts) {
    const P = D.readPackage(img, 'X1700');
    const routine = fromHex(cfg.routine), tramp = fromHex(cfg.tramp);
    const data = P.data.map((d) => d.slice());
    const s2 = P.secs[2], s5 = P.secs[5], s8 = P.secs[8];
    if (s2[1] + data[2].length !== cfg.sec2End) throw new D.FilterError('The DSP code section does not end where this page expects.');
    if (s5[1] + data[5].length !== cfg.trampAddr) throw new D.FilterError('The DSP IRAM section does not end where this page expects.');
    const o = cfg.callSite - s8[1];
    if (o < 0 || o + 4 > data[8].length) throw new D.FilterError('DSP call site out of range.');
    const dv8 = new DataView(data[8].buffer, data[8].byteOffset, data[8].length);
    if (dv8.getUint32(o, true) !== cfg.callOld) throw new D.FilterError('The DSP code is not what this page expects at the call site.');
    dv8.setUint32(o, cfg.callNew, true);
    const cat = (a, b) => { const r = new Uint8Array(a.length + b.length); r.set(a); r.set(b, a.length); return r; };
    data[2] = cat(data[2], routine);
    data[5] = cat(data[5], tramp);
    const { pkg, slack, recompressed } = D.pack(P, data, Object.assign({ iterations: 60, fillTail: true }, opts));
    D.verifyPackage(pkg, 'X1700', data);
    const shas = data.map((d) => sha256(d));
    if (cfg.sectionSha256 && shas.some((h, k) => h !== cfg.sectionSha256[k])) throw new D.FilterError('Internal error: a DSP section does not match the reference build.');
    return { pkg, slack, recompressed };
  }

  // img: the image with the SH-side patches already applied. Writes the package and fixes the updater checksum (X = the patcher object).
  function applyToImage(img, cfg, X, P) {
    const r = build(img, cfg, X.sha256);
    const out = img.slice();
    out.set(r.pkg, D.P2_OFF);
    const dv = new DataView(out.buffer);
    dv.setUint32(out.length - 4, 0, true);
    dv.setUint32(out.length - 4, (0xFFFFFFFF - X.wordSum(out)) >>> 0, true);
    if (!X.integrityOk(out, P)) throw new D.FilterError('Internal error: checksum fix failed.');
    return { image: out, slack: r.slack, recompressed: r.recompressed };
  }

  return { build, applyToImage };
});
