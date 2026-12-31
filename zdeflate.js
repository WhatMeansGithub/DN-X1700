// zdeflate.js: a small, dependency-free zlib inflate and a "zopfli-class" zlib deflate (optimal parsing + block splitting). Runs in the
// browser and in Node, synchronous, no WebAssembly. Written for this project (GPL-3.0-or-later); contains no third-party code.
//
// Why: the DSP package in the DN-X600 image must be re-packed into the original number of bytes, and plain zlib level 9 is 8 bytes too long.
// The output is a plain, valid zlib stream (RFC 1950/1951), so any inflater reads it.
//
//   ZDEFLATE.inflate(zlibBytes)  -> { data, used }   (checks the Adler-32; used = bytes consumed)
//   ZDEFLATE.deflate(bytes, { iterations })  -> Uint8Array zlib stream
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.ZDEFLATE = factory();
})(typeof self !== 'undefined' ? self : globalThis, function () {
  'use strict';

  const LEN_BASE = [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258];
  const LEN_EXTRA = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0];
  const DIST_BASE = [1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577];
  const DIST_EXTRA = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13];
  const CL_ORDER = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15];

  // symbol lookup tables
  const LEN_SYM = new Uint8Array(259);          // length 3..258 -> index 0..28 (symbol 257 + index)
  for (let s = 0; s < 29; s++) for (let l = LEN_BASE[s]; l < (s < 28 ? LEN_BASE[s + 1] : 259); l++) LEN_SYM[l] = s;
  LEN_SYM[258] = 28;
  const DIST_SYM = new Uint8Array(32769);
  for (let s = 0; s < 30; s++) for (let d = DIST_BASE[s]; d < (s < 29 ? DIST_BASE[s + 1] : 32769); d++) DIST_SYM[d] = s;

  function adler32(b) {
    let a = 1, c = 0;
    for (let i = 0; i < b.length;) {
      const end = Math.min(b.length, i + 3800);
      for (; i < end; i++) { a += b[i]; c += a; }
      a %= 65521; c %= 65521;
    }
    return ((c << 16) | a) >>> 0;
  }

  // ---------------------------------------------------------------- inflate
  function buildDecode(lens) {              // canonical decode table: counts per length + sorted symbols
    const count = new Uint16Array(16), offs = new Uint16Array(16), symbol = new Uint16Array(lens.length);
    for (let i = 0; i < lens.length; i++) count[lens[i]]++;
    count[0] = 0;
    for (let l = 1; l < 15; l++) offs[l + 1] = offs[l] + count[l];
    for (let i = 0; i < lens.length; i++) if (lens[i]) symbol[offs[lens[i]]++] = i;
    return { count, symbol };
  }

  function inflate(src) {
    if (src.length < 6 || (src[0] & 15) !== 8 || ((src[0] << 8) | src[1]) % 31 || (src[1] & 0x20)) throw new Error('not a zlib stream');
    let pos = 2, bitBuf = 0, bitCnt = 0;
    let out = new Uint8Array(Math.max(1024, src.length * 4)), op = 0;
    const need = (n) => { if (op + n > out.length) { const o = new Uint8Array(Math.max(out.length * 2, op + n)); o.set(out); out = o; } };
    const bits = (n) => {
      while (bitCnt < n) { if (pos >= src.length) throw new Error('inflate: out of data'); bitBuf |= src[pos++] << bitCnt; bitCnt += 8; }
      const v = bitBuf & ((1 << n) - 1); bitBuf >>>= n; bitCnt -= n; return v;
    };
    const decode = (h) => {
      let code = 0, first = 0, index = 0;
      for (let l = 1; l <= 15; l++) {
        code |= bits(1);
        const c = h.count[l];
        if (code - c < first) return h.symbol[index + (code - first)];
        index += c; first += c; first <<= 1; code <<= 1;
      }
      throw new Error('inflate: bad code');
    };
    const fixedLit = new Uint8Array(288).fill(8, 0, 144).fill(9, 144, 256).fill(7, 256, 280).fill(8, 280, 288);
    let fixedL = null, fixedD = null;
    for (let last = 0; !last;) {
      last = bits(1);
      const type = bits(2);
      if (type === 0) {
        bitBuf = 0; bitCnt = 0;
        if (pos + 4 > src.length) throw new Error('inflate: truncated');
        const len = src[pos] | (src[pos + 1] << 8);
        if (((len ^ 0xFFFF) & 0xFFFF) !== (src[pos + 2] | (src[pos + 3] << 8))) throw new Error('inflate: bad stored block');
        pos += 4; need(len);
        if (pos + len > src.length) throw new Error('inflate: truncated');
        out.set(src.subarray(pos, pos + len), op); op += len; pos += len;
        continue;
      }
      if (type === 3) throw new Error('inflate: bad block type');
      let hl, hd;
      if (type === 1) {
        hl = fixedL || (fixedL = buildDecode(fixedLit)); hd = fixedD || (fixedD = buildDecode(new Uint8Array(30).fill(5)));
      } else {
        const nlen = bits(5) + 257, ndist = bits(5) + 1, ncode = bits(4) + 4;
        const cl = new Uint8Array(19);
        for (let i = 0; i < ncode; i++) cl[CL_ORDER[i]] = bits(3);
        const hc = buildDecode(cl), lens = new Uint8Array(nlen + ndist);
        for (let i = 0; i < lens.length;) {
          const s = decode(hc);
          if (s < 16) lens[i++] = s;
          else {
            let rep, v = 0;
            if (s === 16) { if (!i) throw new Error('inflate: bad repeat'); v = lens[i - 1]; rep = 3 + bits(2); }
            else if (s === 17) rep = 3 + bits(3); else rep = 11 + bits(7);
            if (i + rep > lens.length) throw new Error('inflate: bad repeat');
            while (rep--) lens[i++] = v;
          }
        }
        hl = buildDecode(lens.subarray(0, nlen)); hd = buildDecode(lens.subarray(nlen));
      }
      for (;;) {
        const s = decode(hl);
        if (s < 256) { need(1); out[op++] = s; }
        else if (s === 256) break;
        else {
          const li = s - 257; if (li >= 29) throw new Error('inflate: bad length');
          const len = LEN_BASE[li] + bits(LEN_EXTRA[li]);
          const di = decode(hd); if (di >= 30) throw new Error('inflate: bad distance');
          const dist = DIST_BASE[di] + bits(DIST_EXTRA[di]);
          if (dist > op) throw new Error('inflate: distance too far back');
          need(len);
          for (let k = 0; k < len; k++, op++) out[op] = out[op - dist];
        }
      }
    }
    // after the last block: the unused bits of the current byte are dropped (bitCnt < 8 here), then the big-endian Adler-32
    if (pos + 4 > src.length) throw new Error('inflate: missing checksum');
    const data = out.slice(0, op);
    const ad = ((src[pos] << 24) | (src[pos + 1] << 16) | (src[pos + 2] << 8) | src[pos + 3]) >>> 0;
    if (ad !== adler32(data)) throw new Error('inflate: Adler-32 mismatch');
    return { data, used: pos + 4 };
  }

  // ---------------------------------------------------------------- deflate: Huffman helpers
  function huffLens(freq, maxbits) {         // length-limited code lengths (halves the counts until the tree is shallow enough)
    const n = freq.length;
    let f = Array.from(freq);
    for (;;) {
      const lens = new Uint8Array(n);
      const syms = [];
      for (let i = 0; i < n; i++) if (f[i] > 0) syms.push(i);
      if (syms.length === 0) return lens;
      if (syms.length === 1) { lens[syms[0]] = 1; return lens; }
      syms.sort((a, b) => f[a] - f[b] || a - b);
      const m = syms.length, w = new Array(2 * m - 1), par = new Int32Array(2 * m - 1);
      for (let i = 0; i < m; i++) w[i] = f[syms[i]];
      let li = 0, ni = m, nn = m;           // leaf queue index, internal queue index/next free
      const take = () => (li < m && (ni >= nn || w[li] <= w[ni])) ? li++ : ni++;
      while (nn < 2 * m - 1) { const a = take(), b = take(); w[nn] = w[a] + w[b]; par[a] = par[b] = nn; nn++; }
      const depth = new Uint8Array(2 * m - 1);
      let max = 0;
      for (let i = 2 * m - 3; i >= 0; i--) depth[i] = depth[par[i]] + 1;
      for (let i = 0; i < m; i++) { lens[syms[i]] = depth[i]; if (depth[i] > max) max = depth[i]; }
      if (max <= maxbits) return lens;
      f = f.map((x) => (x ? (x + 1) >> 1 : 0));
    }
  }
  function twoCodes(lens) {                  // a lone code is made a complete 2-code tree so every inflater accepts it
    let c = 0, s = -1;
    for (let i = 0; i < lens.length; i++) if (lens[i]) { c++; s = i; }
    if (c === 1) { lens[s] = 1; lens[s === 0 ? 1 : 0] = 1; }
    else if (c === 0) { lens[0] = 1; lens[1] = 1; }
    return lens;
  }
  function canon(lens) {                     // -> codes, bit-reversed for an LSB-first writer
    const bl = new Uint16Array(16), next = new Uint16Array(16), codes = new Uint16Array(lens.length);
    for (const l of lens) bl[l]++;
    bl[0] = 0;
    for (let b = 1, c = 0; b < 16; b++) { c = (c + bl[b - 1]) << 1; next[b] = c; }
    for (let i = 0; i < lens.length; i++) {
      const l = lens[i]; if (!l) continue;
      let c = next[l]++, r = 0;
      for (let k = 0; k < l; k++) { r = (r << 1) | (c & 1); c >>= 1; }
      codes[i] = r;
    }
    return codes;
  }

  const FIXED_LIT = new Uint8Array(288).fill(8, 0, 144).fill(9, 144, 256).fill(7, 256, 280).fill(8, 280, 288);
  const FIXED_DIST = new Uint8Array(30).fill(5);

  function clTokens(all, use16, use17, use18) {         // run-length coded code lengths: [symbol, extraBitsValue] pairs
    const t = [];
    for (let i = 0, n = all.length; i < n; i++) {
      const v = all[i];
      let count = 1;
      if (use16 || (v === 0 && (use17 || use18))) while (i + count < n && all[i + count] === v) count++;
      i += count - 1;
      if (v === 0 && count >= 3) {
        if (use18) while (count >= 11) { const j = Math.min(count, 138); t.push([18, j - 11]); count -= j; }
        if (use17) while (count >= 3) { const j = Math.min(count, 10); t.push([17, j - 3]); count -= j; }
      }
      if (use16 && count >= 4) {
        count--; t.push([v, 0]);
        while (count >= 3) { const j = Math.min(count, 6); t.push([16, j - 3]); count -= j; }
      }
      while (count-- > 0) t.push([v, 0]);
    }
    return t;
  }
  const CL_EXTRA_BITS = { 16: 2, 17: 3, 18: 7 };

  function bestHeader(litLens, distLens) {   // smallest dynamic header over the 8 run-length variants
    let hlit = 286; while (hlit > 257 && !litLens[hlit - 1]) hlit--;
    let hdist = 30; while (hdist > 1 && !distLens[hdist - 1]) hdist--;
    const all = new Uint8Array(hlit + hdist);
    all.set(litLens.subarray(0, hlit)); all.set(distLens.subarray(0, hdist), hlit);
    let best = null;
    for (let v = 0; v < 8; v++) {
      const toks = clTokens(all, v & 1, v & 2, v & 4);
      const freq = new Array(19).fill(0);
      for (const [s] of toks) freq[s]++;
      const lens = twoCodes(huffLens(freq, 7));
      let hclen = 19; while (hclen > 4 && !lens[CL_ORDER[hclen - 1]]) hclen--;
      let bits = 14 + 3 * hclen;
      for (const [s] of toks) bits += lens[s] + (CL_EXTRA_BITS[s] || 0);
      if (!best || bits < best.bits) best = { bits, toks, lens, hclen, hlit, hdist };
    }
    return best;
  }

  // ---------------------------------------------------------------- deflate: token streams
  // A parse is {n, lit: Uint16Array (0 = match, else byte+1... see below)}. Tokens: tl[i] = match length (0 = literal), td[i] = distance or literal byte.
  function freqs(T, a, b) {
    const lf = new Uint32Array(286), df = new Uint32Array(30);
    for (let i = a; i < b; i++) {
      if (T.tl[i] === 0) lf[T.td[i]]++;
      else { lf[257 + LEN_SYM[T.tl[i]]]++; df[DIST_SYM[T.td[i]]]++; }
    }
    lf[256] = 1;
    return { lf, df };
  }
  function extraBitsTotal(lf, df) {
    let b = 0;
    for (let s = 0; s < 29; s++) b += lf[257 + s] * LEN_EXTRA[s];
    for (let s = 0; s < 30; s++) b += df[s] * DIST_EXTRA[s];
    return b;
  }
  function blockPlan(T, a, b) {              // cheaper of dynamic / fixed Huffman for tokens a..b
    const { lf, df } = freqs(T, a, b);
    const ex = extraBitsTotal(lf, df);
    const litLens = twoCodes(huffLens(lf, 15)), distLens = twoCodes(huffLens(df, 15));
    const hd = bestHeader(litLens, distLens);
    let dyn = 3 + hd.bits + ex, fix = 3 + ex;
    for (let i = 0; i < 286; i++) { dyn += lf[i] * litLens[i]; fix += lf[i] * FIXED_LIT[i]; }
    for (let i = 0; i < 30; i++) { dyn += df[i] * distLens[i]; fix += df[i] * 5; }
    return fix <= dyn ? { bits: fix, fixed: true } : { bits: dyn, fixed: false, litLens, distLens, hd };
  }

  function BitWriter() {
    let buf = new Uint8Array(1 << 16), pos = 0, acc = 0, n = 0;
    return {
      put(v, len) {
        acc |= v << n; n += len;
        while (n >= 8) { if (pos >= buf.length) { const nb = new Uint8Array(buf.length * 2); nb.set(buf); buf = nb; } buf[pos++] = acc & 255; acc >>>= 8; n -= 8; }
      },
      finish() { if (n > 0) this.put(0, 8 - n); return buf.slice(0, pos); },
    };
  }

  function writeBlock(w, T, a, b, plan, final) {
    w.put(final ? 1 : 0, 1);
    let litLens, distLens;
    if (plan.fixed) { w.put(1, 2); litLens = FIXED_LIT; distLens = FIXED_DIST; }
    else {
      w.put(2, 2);
      litLens = plan.litLens; distLens = plan.distLens;
      const h = plan.hd, clCodes = canon(h.lens);
      w.put(h.hlit - 257, 5); w.put(h.hdist - 1, 5); w.put(h.hclen - 4, 4);
      for (let i = 0; i < h.hclen; i++) w.put(h.lens[CL_ORDER[i]], 3);
      for (const [s, e] of h.toks) { w.put(clCodes[s], h.lens[s]); if (CL_EXTRA_BITS[s]) w.put(e, CL_EXTRA_BITS[s]); }
    }
    const lc = canon(litLens), dc = canon(distLens);
    for (let i = a; i < b; i++) {
      if (T.tl[i] === 0) { const s = T.td[i]; w.put(lc[s], litLens[s]); }
      else {
        const len = T.tl[i], d = T.td[i], ls = LEN_SYM[len], ds = DIST_SYM[d];
        w.put(lc[257 + ls], litLens[257 + ls]);
        if (LEN_EXTRA[ls]) w.put(len - LEN_BASE[ls], LEN_EXTRA[ls]);
        w.put(dc[ds], distLens[ds]);
        if (DIST_EXTRA[ds]) w.put(d - DIST_BASE[ds], DIST_EXTRA[ds]);
      }
    }
    w.put(lc[256], litLens[256]);
  }

  // ---------------------------------------------------------------- deflate: match finding and optimal parse
  const MAXLEN = 258, WINDOW = 32768;

  function findMatches(d, depthLimit) {     // for every position: the shortest distance for each reachable length, as (length, distance) steps
    const n = d.length;
    const head = new Int32Array(1 << 16).fill(-1), prev = new Int32Array(n);
    const start = new Int32Array(n + 1), ml = [], md = [];
    for (let i = 0; i < n; i++) {
      start[i] = ml.length;
      if (i + 3 <= n) {
        const h = Math.imul(d[i] | (d[i + 1] << 8) | (d[i + 2] << 16), 0x9E3779B1) >>> 16;
        const maxl = Math.min(MAXLEN, n - i);
        let best = 2, j = head[h], depth = depthLimit;
        while (j >= 0 && i - j <= WINDOW && depth-- > 0) {
          if (d[j + best] === d[i + best] && d[j] === d[i]) {
            let l = 0; while (l < maxl && d[j + l] === d[i + l]) l++;
            if (l > best) { best = l; ml.push(l); md.push(i - j); if (l === maxl) break; }
          }
          j = prev[j];
        }
        prev[i] = head[h]; head[h] = i;
      }
    }
    start[n] = ml.length;
    return { start, ml: Int32Array.from(ml), md: Int32Array.from(md) };
  }

  function costsFromParse(T) {                 // entropy-based bit costs from a parse's statistics
    const { lf, df } = freqs(T, 0, T.n);
    const lt = Array.from(lf).reduce((x, y) => x + y, 0), dt = Math.max(1, Array.from(df).reduce((x, y) => x + y, 0));
    const lit = new Float64Array(286), dist = new Float64Array(30);
    for (let i = 0; i < 286; i++) lit[i] = Math.log2(lt / Math.max(1, lf[i]));
    for (let i = 0; i < 30; i++) dist[i] = Math.log2(dt / Math.max(1, df[i]));
    return { lit, dist };
  }
  function initialCosts() {
    const lit = new Float64Array(286).fill(8), dist = new Float64Array(30).fill(5);
    for (let i = 256; i < 286; i++) lit[i] = 7;
    return { lit, dist };
  }

  function optimalParse(d, M, C) {
    const n = d.length;
    const lenCost = new Float64Array(MAXLEN + 1), distCost = new Float64Array(30);
    for (let l = 3; l <= MAXLEN; l++) lenCost[l] = C.lit[257 + LEN_SYM[l]] + LEN_EXTRA[LEN_SYM[l]];
    for (let s = 0; s < 30; s++) distCost[s] = C.dist[s] + DIST_EXTRA[s];
    const cost = new Float64Array(n + 1).fill(Infinity), bl = new Uint16Array(n + 1), bd = new Uint16Array(n + 1);
    cost[0] = 0;
    for (let i = 0; i < n; i++) {
      const c = cost[i];
      const lc = c + C.lit[d[i]];
      if (lc < cost[i + 1]) { cost[i + 1] = lc; bl[i + 1] = 1; bd[i + 1] = d[i]; }
      let prevL = 2;
      for (let k = M.start[i]; k < M.start[i + 1]; k++) {
        const L = M.ml[k], D = M.md[k], dc = c + distCost[DIST_SYM[D]];
        for (let l = prevL + 1; l <= L; l++) {
          const t = dc + lenCost[l];
          if (t < cost[i + l]) { cost[i + l] = t; bl[i + l] = l; bd[i + l] = D; }
        }
        prevL = L;
      }
    }
    const tl = [], td = [];
    for (let p = n; p > 0;) {
      const l = bl[p];
      if (l === 1) { tl.push(0); td.push(bd[p]); p--; } else { tl.push(l); td.push(bd[p]); p -= l; }
    }
    tl.reverse(); td.reverse();
    return { n: tl.length, tl: Uint16Array.from(tl), td: Uint16Array.from(td) };
  }

  function splitBlocks(T, maxBlocks) {        // recursive best-split search on the token stream (like zopfli's block splitting, coarser)
    const size = (a, b) => blockPlan(T, a, b).bits;
    const splits = [];
    const rec = (a, b, whole, depth) => {
      if (b - a < 600 || depth > 6 || splits.length + 1 >= maxBlocks) return;
      let lo = a + 300, hi = b - 300, bestM = -1, bestC = whole;
      for (let round = 0; round < 3 && hi > lo; round++) {
        const step = Math.max(1, Math.floor((hi - lo) / 12));
        let rm = -1, rc = Infinity;
        for (let m = lo; m <= hi; m += step) { const c = size(a, m) + size(m, b); if (c < rc) { rc = c; rm = m; } }
        if (rc < bestC) { bestC = rc; bestM = rm; }
        if (rm < 0) break;
        lo = Math.max(a + 300, rm - step); hi = Math.min(b - 300, rm + step);
        if (step === 1) break;
      }
      if (bestM < 0 || bestC > whole - 40) return;      // a split must pay for the extra header
      splits.push(bestM);
      rec(a, bestM, size(a, bestM), depth + 1); rec(bestM, b, size(bestM, b), depth + 1);
    };
    rec(0, T.n, size(0, T.n), 0);
    splits.sort((x, y) => x - y);
    return splits;
  }

  function encodeBlocks(T, cuts) {
    const w = BitWriter();
    const edges = [0].concat(cuts, [T.n]);
    let bits = 0;
    for (let k = 0; k + 1 < edges.length; k++) {
      const plan = blockPlan(T, edges[k], edges[k + 1]);
      bits += plan.bits;
      writeBlock(w, T, edges[k], edges[k + 1], plan, k + 2 === edges.length);
    }
    return { bytes: w.finish(), bits };
  }

  function deflate(data, opts) {
    opts = opts || {};
    const iterations = opts.iterations || 15, depth = opts.depth || 2000;
    const d = data instanceof Uint8Array ? data : Uint8Array.from(data);
    let best = null;
    if (d.length === 0) best = encodeBlocks({ n: 0, tl: new Uint16Array(0), td: new Uint16Array(0) }, []);
    else {
      const M = findMatches(d, depth);
      let C = initialCosts(), bestT = null, bestBits = Infinity, stale = 0;
      for (let it = 0; it < iterations; it++) {
        const T = optimalParse(d, M, C);
        const bits = blockPlan(T, 0, T.n).bits;
        if (bits < bestBits) { bestBits = bits; bestT = T; stale = 0; } else if (++stale >= 3) break;
        C = costsFromParse(T);
      }
      best = encodeBlocks(bestT, splitBlocks(bestT, opts.maxBlocks || 24));
    }
    const out = new Uint8Array(2 + best.bytes.length + 4);
    out[0] = 0x78; out[1] = 0xDA; out.set(best.bytes, 2);
    const ad = adler32(d), o = out.length - 4;
    out[o] = ad >>> 24; out[o + 1] = (ad >>> 16) & 255; out[o + 2] = (ad >>> 8) & 255; out[o + 3] = ad & 255;
    return out;
  }

  return { inflate, deflate, adler32 };
});
