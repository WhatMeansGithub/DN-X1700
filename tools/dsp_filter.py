#!/usr/bin/env python3
"""Rebuild the DSP package of an X1700 / X1600 / X600 image with fixed filter settings ("baked" Filter Control).

The audible Parameters filter is computed by the DSP from its own tables (docs/filter-private.md). This module changes only DSP data:
  - section 3 (.cinit): the high-pass cutoff curve (HPF Range) and the HPF resonance fade-in ramp,
  - section 2 (DSP code): the two 0.46 resonance constants (LPF / HPF) and the three constants of the HPF resonance gate.
No SH code runs, so there is no boot hook and no menu. All sites are located and checked in the image before they are changed.

Container (same on all three models [C]): part 2 at flash 0x1041A8, big-endian header {magic 0x15223759, count 9, entry} + 9 x {src, dst, size, packed},
each section a zlib stream stored as byte-swapped 32-bit words. The SH copies a fixed length (boot table word: X1700 0x1FFC8, X1600 0x20C34, X600 0x1F020 from flash 0x100000), so part 2 must end by flash 0x100000 + that.

CLI: dsp_filter.py MODEL [--identity] [--lp 0.25] [--hp 0.20] [--gate 400] [--range 600] [--yaml OUT]
"""
import argparse
import math
import struct
import sys
import zlib

import models

P2_OFF = 0x1041A8
P2_ENDS = {"X1700": 0x11FFC8, "X1600": 0x120C34, "X600": 0x11F020}   # flash 0x100000 + the length the SH copies (boot table word) [C]
STOCK = 0.46
DEFAULTS = dict(lp=0.25, hp=0.20, gate=400.0, rng=600.0)     # Filter Control defaults (range = cutoff at half travel, Hz; None = stock curve)
F0, FEND, XMID, SUB60_STEP = 20.0, 20000.0, 0.5, 10.0

# DSP code addresses of the filter-coefficient routine, X1700 layout. The X1600 code is at the same addresses, the X600's is shifted by +0xC0 [C].
SHIFT = {"X1700": 0, "X1600": 0, "X600": 0xC0}
LP_LO, LP_HI, HP_LO, HP_HI = 0x81B03608, 0x81B0361C, 0x81B0368C, 0x81B03690
GATE_A, GATE_B, GATE_RAMP = 0x81B0366C, 0x81B03670, 0x81B033B8

swap = lambda b: b"".join(b[i:i + 4][::-1] for i in range(0, len(b), 4))
fbits = lambda x: struct.unpack(">I", struct.pack(">f", x))[0]


class Pkg:
    def __init__(self, model):
        self.model = model
        img = models.get(model)["image"].read_bytes()
        self.p2 = img[P2_OFF:P2_ENDS[model]]
        self.magic, self.count, self.entry = struct.unpack(">3I", self.p2[:12])
        assert self.magic == 0x15223759 and self.count == 9
        self.secs = [list(struct.unpack(">4I", self.p2[12 + 16 * k:28 + 16 * k])) for k in range(self.count)]
        self.data = {k: bytearray(self.unpack(k)) for k in range(self.count)}

    def stored(self, k):
        src, _, _, packed = self.secs[k]
        o = src - 0x80000000
        return self.p2[o:o + ((packed + 3) & ~3)]

    def unpack(self, k):
        # the stored length is padded; a zlib stream ends by itself
        d = zlib.decompressobj()
        out = d.decompress(swap(self.stored(k)))
        assert d.eof and len(out) == self.secs[k][2], (self.model, k)
        return out

    def cinit(self):
        """records of section 3: {dest: (offset of data in section, length)}"""
        s, o, rec = self.data[3], 0, {}
        while o + 8 <= len(s):
            n, a = struct.unpack("<2I", s[o:o + 8])
            if n == 0:
                break
            rec[a] = (o + 8, n)
            o += 8 + ((n + 3) & ~3)
        return rec


def best_zlib(data, zop=False):
    best = None
    for mem in range(1, 10):
        for st in (zlib.Z_DEFAULT_STRATEGY, zlib.Z_FILTERED):
            c = zlib.compressobj(9, zlib.DEFLATED, 15, mem, st)
            z = c.compress(bytes(data)) + c.flush()
            if best is None or len(z) < len(best):
                best = z
    if not zop:
        assert zlib.decompress(best) == bytes(data)
        return best
    try:                                  # optional: zopfli gives a valid (smaller) zlib stream when zlib level 9 is not enough
        import zopfli.zlib
        z = zopfli.zlib.compress(bytes(data), numiterations=60)
        if len(z) < len(best):
            best = z
    except ImportError:
        pass
    assert zlib.decompress(best) == bytes(data)
    return best


def hp_curve(lp_table, fmid):
    o1, om = math.log2(FEND / F0), math.log2(fmid / F0)
    qb = (om - XMID * o1) / (XMID * XMID - XMID)
    qa = o1 - qb
    ideal = [F0 * 2 ** (qa * (i / 127) + qb * (i / 127) ** 2) for i in range(128)]

    def snap(f):     # below 60 Hz: 10 Hz staircase; above: nearest value of Denon's own table (keeps the section compressible)
        if f < 59:
            return float(max(F0, SUB60_STEP * round(f / SUB60_STEP)))
        return min(lp_table, key=lambda v: abs(math.log(v / f)))

    hp = [snap(f) for f in ideal]
    hp[-1] = FEND
    assert all(y >= x for x, y in zip(hp, hp[1:]))
    return hp


def build(model, lp=None, hp=None, gate=None, rng="default", identity=False, zop=False):
    """-> (new part 2 bytes, info dict). lp/hp = resonance 0..0.89, gate = Hz or None for stock (index 170), rng = Hz at half travel or None = stock curve."""
    lp = DEFAULTS["lp"] if lp is None else lp
    hp = DEFAULTS["hp"] if hp is None else hp
    if rng == "stock":                    # "stock" and None both mean Denon's curve (the CLI passes "stock")
        rng = None
    elif rng == "default":
        rng = DEFAULTS["rng"]
    gate = DEFAULTS["gate"] if gate is None and rng is not None else gate
    P = Pkg(model)
    data, secs = P.data, P.secs
    info = {}
    new_streams = {}
    if not identity:
        rec = P.cinit()
        (lp_o, _), (hp_o, _), (rp_o, rn) = rec[0x818F6018], rec[0x818F6418], rec[0x818F6818]
        s3 = data[3]
        assert rn == 0x2C
        LP = struct.unpack("<128f", s3[lp_o:lp_o + 512])
        o = hp_o + 128 * 4
        assert struct.unpack("<f", s3[o:o + 4])[0] == 60.0
        stock_hp = list(struct.unpack("<128f", s3[o:o + 512]))
        curve = stock_hp if rng is None else hp_curve(LP, rng)
        s3[o:o + 512] = struct.pack("<128f", *curve)
        old = struct.unpack("<11f", s3[rp_o:rp_o + 44])
        assert abs(old[10] - STOCK) < 1e-6
        ramp = [round(v * hp / STOCK, 2) for v in old]
        ramp[10] = hp
        s3[rp_o:rp_o + 44] = struct.pack("<11f", *ramp)

        s2, base2, sh = data[2], secs[2][1], SHIFT[model]

        def setcst(addr, old_v, val):
            off = addr + sh - base2
            w = struct.unpack("<I", s2[off:off + 4])[0]
            assert (w >> 7) & 0xFFFF == old_v, (model, hex(addr + sh))
            s2[off:off + 4] = struct.pack("<I", (w & ~(0xFFFF << 7)) | ((val & 0xFFFF) << 7))

        for (lo_a, hi_a), res in (((LP_LO, LP_HI), lp), ((HP_LO, HP_HI), hp)):
            r = fbits(res)
            setcst(lo_a, 0x851F, r & 0xFFFF)
            setcst(hi_a, 0x3EEB, r >> 16)
        g = 170 if gate is None else next(i for i in range(128, 256) if curve[i - 128] >= gate)
        if gate is not None:
            setcst(GATE_A, 0xAA, g)
            setcst(GATE_B, 0xB4, g + 10)
            setcst(GATE_RAMP, 0x2A8, g * 4)
        info.update(curve=curve, ramp=ramp, gate_index=g, gate_hz=curve[g - 128] if g < 256 else None)
        for k in range(9):
            new_streams[k] = best_zlib(data[k], zop)

    body = b""
    hdr = struct.pack(">3I", P.magic, P.count, P.entry)
    src = 0x80000000 + 12 + 16 * P.count
    entries = []
    for k in range(P.count):
        if k in new_streams:
            z = new_streams[k]
            blob, packed = swap(z + b"\0" * ((-len(z)) % 4)), len(z)
        else:
            blob, packed = P.stored(k), secs[k][3]
        entries.append((src, secs[k][1], secs[k][2], packed))
        body += blob
        src += len(blob)
    for e in entries:
        hdr += struct.pack(">4I", *e)
    new_p2 = hdr + body
    if len(new_p2) > len(P.p2):
        if not zop and not identity:       # plain zlib level 9 does not fit: fall back to the smaller zopfli streams (still standard zlib)
            return build(model, lp, hp, gate, rng, identity, zop=True)
        raise AssertionError(f"{model}: DSP package does not fit, {len(new_p2) - len(P.p2)} bytes too long")
    info["zopfli"] = zop
    info["slack"] = len(P.p2) - len(new_p2)
    new_p2 += P.p2[len(new_p2):]
    for k in range(P.count):                                  # verify: every section unpacks to what we meant
        s, _, size, packed = struct.unpack(">4I", new_p2[12 + 16 * k:28 + 16 * k])
        o = s - 0x80000000
        d = zlib.decompressobj()
        out = d.decompress(swap(new_p2[o:o + ((packed + 3) & ~3)]))
        assert d.eof and out == bytes(data[k]), f"section {k} does not round-trip"
    info["orig_p2"] = P.p2
    return new_p2, info


def diff_patch(model, new_p2, orig_p2):
    d = [i for i in range(len(orig_p2)) if orig_p2[i] != new_p2[i]]
    lo, hi = d[0], d[-1] + 1
    return P2_OFF + lo, orig_p2[lo:hi], new_p2[lo:hi]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("--identity", action="store_true")
    ap.add_argument("--lp", type=float)
    ap.add_argument("--hp", type=float)
    ap.add_argument("--gate", type=float)
    ap.add_argument("--yaml", help="write a patch file (patches/*.yaml format) with the change")
    ap.add_argument("--range", dest="rng", default="default", help="Hz at half travel, or 'stock'")
    a = ap.parse_args()
    rng = a.rng if a.rng in ("default", "stock") else float(a.rng)
    new, info = build(a.model, a.lp, a.hp, a.gate, "stock" if rng == "stock" else rng, a.identity)
    if a.identity:
        print(a.model, "identity rebuild equals original:", new == info["orig_p2"], "slack", info["slack"])
        sys.exit(0 if new == info["orig_p2"] else 1)
    off, old, nw = diff_patch(a.model, new, info["orig_p2"])
    print(a.model, f"slack {info['slack']} bytes; changed flash {off:#x}..{off + len(old):#x}; gate index {info['gate_index']} ({info['gate_hz']} Hz)")
    print("ramp", info["ramp"])
    if a.yaml:
        lp, hp = (DEFAULTS["lp"] if a.lp is None else a.lp), (DEFAULTS["hp"] if a.hp is None else a.hp)
        open(a.yaml, "w").write(f"""name: dsp-filter-baked
description: >
  Baked Filter Control for the {a.model}: DSP package part 2 rebuilt (high-pass cutoff curve with the cutoff {rng if rng != 'default' else DEFAULTS['rng']} Hz at half travel,
  resonance LPF {lp} / HPF {hp}, HPF resonance gate index {info['gate_index']}). Only DSP data and four constants change; no SH code. Every section is verified by unpacking.
  Generated by tools/dsp_filter.py ({'zopfli' if info.get('zopfli') else 'zlib level 9'} streams).
status: untested on this model
patches:
  - offset: {off:#x}
    expect: "{old.hex()}"
    new: "{nw.hex()}"
    reason: DSP package part 2 rebuilt with the filter settings; see description.
""")
        print("wrote", a.yaml)
