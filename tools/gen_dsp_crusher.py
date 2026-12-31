#!/usr/bin/env python3
"""Bit crusher in place of the Trans effect, DSP part -> patches/dsp/003-dsp-crusher.yaml (PRIVATE: contains Denon DSP bytes).

Takes the package of patches/dsp/002 (V26..V29) and overwrites Denon's Trans core (section 2, 0x81B10814, 356 bytes) with tools/dsp_crusher.s. Same entry, same state struct
(0x10019190 + 32 * unit), nothing else moves or grows. The yaml replaces 002 (same flash range), so build with 003 INSTEAD OF 002.

usage: gen_dsp_crusher.py            check + write the yaml
       import: model(), Rig for tools/gen_crusher.py
"""
import math
import pathlib
import re
import struct
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import dsp_pkg as P  # noqa: E402
import gen_dsp_sendlvl as G  # noqa: E402
import c67sim  # noqa: E402

CORE, SIZE, SEC2 = 0x81B10814, 356, 0x81B00000
STATE = 0x10019190
f32 = lambda x: struct.unpack("<f", struct.pack("<f", x))[0]
bits = lambda x: struct.unpack("<I", struct.pack("<f", x))[0]
LP_C = f32(1 - math.exp(-2 * math.pi * 4000 / 48000))
H_GAIN = f32(0.9 / (1 - 8000 / 48000) * (1 - LP_C))      # highs: 0.9 * (x - low-pass) when the rate is down to 8 kHz, 0 at full rate
DECAY = f32(math.exp(-8 / 48000 / 1.0))                  # peak follower: 1 s time constant, once per block of 8 samples


def placed():
    """the core starts 0x14 into a fetch packet: assemble with 5 nops in front so that branches are encoded for the real position"""
    s = (ROOT / "tools/dsp_crusher.s").read_text()
    for n, v in (("H_GAIN", H_GAIN), ("DECAY", DECAY), ("LP_C", LP_C)):
        s = re.sub(rf"\b{n}\b", f"{bits(v):#010x}", s)
    pad = (CORE & 0x1F) // 4
    s = s.replace("cr_entry:\n", "        nop 1\n" * pad + "cr_entry:\n", 1).replace("        zero    .l1     a4\n", "        zero    .l1     a4\ncr_end:\n        .global cr_end\n")
    c, sy = G.assemble(s, CORE & ~0x1F)
    assert sy["cr_entry"] == CORE, hex(sy["cr_entry"])
    return c[4 * pad:sy["cr_end"] - (CORE & ~0x1F)]


class Sim(c67sim.Sim):
    """adds the conversions; SP compares, ABSSP and RCPSP have no delay slot (TI SPRU733; Denon's own core branches on a compare in the next cycle)"""

    def exec1(s, a, text, cyc, writes):
        m = re.match(r"(?:\[(!?[ab]\d+)\]\s+)?(spint|intsp|rcpsp)\s+\S+\s+(\w+),(\w+)", text)
        if not m:
            return super().exec1(a, text, cyc, writes)
        p, mn, src, dst = m.groups()
        if p and not s.pred(p):
            return None
        v = s.r(src)
        if mn == "intsp":
            r = bits(float(v - (1 << 32) if v & 0x80000000 else v))
        else:
            x = struct.unpack("<f", struct.pack("<I", v))[0]
            if mn == "spint":
                r = max(-2 ** 31, min(2 ** 31 - 1, round(x))) & 0xFFFFFFFF
            elif x == 0 or x != x:
                r = 0x7F800000                                                        # runs in a delay slot when step = 0; the result is not used
            else:
                man, e = math.frexp(1 / x)
                r = bits(math.ldexp(math.floor(man * 512) / 512, e))              # 8 significant fraction bits
        writes.append((0 if mn == "rcpsp" else 3, dst, r))
        return None


def listing(c, base):
    c = bytes(c) + b"\0" * (-len(c) % 32)                    # whole fetch packets for objdump
    d = G.disasm(c, base)
    t = tempfile.NamedTemporaryFile("w", suffix=".lst", delete=False)
    for k in range(0, len(c), 4):
        t.write(f"{base + k:08x}:\t{struct.unpack_from('<I', c, k)[0]:08x} \t{d[base + k]}\n")
    t.close()
    return t.name


class Rig:
    IN, OUT = 0x10010000, 0x10011000

    def __init__(s, c):
        for k in ("cmpltsp", "cmpgtsp", "cmpeqsp", "abssp"):
            c67sim.DS[k] = 0
        base = CORE & ~0x1F
        s.sim = Sim([listing(b"\0" * (CORE - base) + c, base)])
        s.cycles = 0

    def state(s, u, vals):
        s.sim.mem.update({STATE + 32 * u + 4 * k: bits(v) for k, v in enumerate(vals)})

    def word(s, u, k):
        return struct.unpack("<f", struct.pack("<I", s.sim.mem[STATE + 32 * u + 4 * k]))[0]

    def block(s, u, x):
        m = s.sim
        for k, v in enumerate(x):
            m.mem[s.IN + 4 * k] = bits(v)
            m.mem.pop(s.OUT + 4 * k, None)
        m.reg = {f"{r}{k}": 0x5A5A0000 + 64 * (r == "b") + k for r in "ab" for k in range(32)}
        keep = dict(m.reg)
        m.reg.update(a4=STATE + 32 * u, b4=s.IN, a6=s.OUT, b6=len(x) // 2, b3=0xDEAD0000)
        m.stores = []
        s.cycles = max(s.cycles, m.run(CORE, maxcyc=4000))
        ok = {f"a{k}" for k in [*range(10), *range(16, 32)]} | {"b0", "b4"}
        assert all(m.reg[r] == keep[r] for r in keep if r not in ok | {"b3", "b6"}) and m.reg["a4"] == 0
        assert {q[2] for q in m.stores} <= {s.OUT + 4 * k for k in range(len(x))} | {STATE + 32 * u + 4 * k for k in (0, 2, 3, 5, 6, 7)}
        return [struct.unpack("<f", struct.pack("<I", m.mem[s.OUT + 4 * k]))[0] for k in range(len(x))]


def model(x, inc, step, st=None):
    """float64 reference; x = list of (L, R)"""
    h = H_GAIN * (1 - inc) if step < 0 else 0.0
    st = st if st is not None else dict(ph=0.0, l=0.0, r=0.0, pk=0.0, a=0.0, b=0.0)
    out = []
    for i, (l, r) in enumerate(x):
        if i % 8 == 0:
            if st["ph"] == 0: st["ph"], st["pk"] = inc, 0.0
            st["pk"] = st["pk"] * DECAY + 2.0 ** -20
        st["ph"] -= inc
        dl, dr = l - st["a"], r - st["b"]
        st["a"] += LP_C * dl; st["b"] += LP_C * dr
        if st["ph"] <= 1e-9:
            st["ph"] += 1; st["pk"] = max(st["pk"], abs(l), abs(r)); st["l"], st["r"] = l, r
            if step:
                q = st["pk"] * abs(step); st["l"], st["r"] = round(l / q) * q, round(r / q) * q
        out.append((st["l"] + h * dl, st["r"] + h * dr))
    return out


def check(c):
    assert len(c) <= SIZE, len(c)
    sig = [(0.5 * math.sin(i * 0.13) + 0.2 * math.sin(i * 1.7), 0.4 * math.cos(i * 0.21)) for i in range(400)]
    for name, inc, step in (("clean", 1.0, 0.0), ("bits", 1.0, 0.3), ("highs kept", 1 / 6, -0.2), ("lo-fi", 0.03125, 0.09), ("rate only", 0.4, 0.0)):
        r = Rig(c); r.state(0, [0, inc, 1000.0, 0, step, 0, 1000.0, 0]); r.state(1, [0.7] * 8)     # junk in the held words, as after Denon's rate setup
        out = []
        for k in range(0, 400, 8):
            y = r.block(0, [v for p in sig[k:k + 8] for v in p]); out += list(zip(y[::2], y[1::2]))
        ref = model(sig, f32(inc), f32(step))
        if name == "clean":
            assert out == [(f32(a), f32(b)) for a, b in sig]                                  # bit exact at the left end
        bad = [i for i, (a, b) in enumerate(zip(out, ref)) if abs(a[0] - b[0]) > 0.006 or abs(a[1] - b[1]) > 0.006]
        assert len(bad) <= 8, (name, len(bad), bad[:5])     # rounding ties and a tick one sample early may differ, everything else must match
        assert all(r.sim.mem[STATE + 32 + 4 * k] == bits(0.7) for k in range(8))
        print(f"  {name:10s} inc {inc:.4f} step {step:+.2f}: {400 - len(bad)}/400 samples match the model, worst block {r.cycles} cycles / 8 samples")
    r = Rig(c); r.state(0, [0, 1.0, 1000.0, 1.0, 0.3, 1.0, 1000.0, float("nan")])             # NaN peak, silence, huge input
    assert all(v == v for v in r.block(0, sig_flat(sig[:8])))
    assert max(map(abs, r.block(0, [0.0] * 16))) < 0.2
    for _ in range(3): z = r.block(0, [0.0] * 16)
    assert z == [0.0] * 16
    assert all(abs(v) < 2e4 for v in r.block(0, [1e4, -1e4] * 8))
    for q in (0.001, 0.05, 0.9):                                                              # quiet audio is not gated
        r = Rig(c); r.state(0, [0, 1.0, 0, 0, 0.25, 0, 0, 0])
        y = [v for k in range(0, 80, 8) for v in r.block(0, [q * w for w in sig_flat(sig[k:k + 8])])]
        assert max(y) > 0.5 * q * 0.5
    print("  junk / NaN start, silence, overload, quiet input, unit separation, registers: OK")


sig_flat = lambda s: [v for p in s for v in p]


def main():
    base = ROOT / "patches/dsp/002-dsp-sendlvl-masterfeed.yaml"
    t = base.read_text()
    off = int(re.search(r"offset: (0x[0-9a-f]+)", t, re.I)[1], 16)
    new = bytes.fromhex(re.search(r'new: "([0-9a-fA-F]+)"', t)[1])
    img = bytearray(P.IMG.read_bytes()); orig = bytes(img); img[off:off + len(new)] = new
    c = placed()
    print(f"crusher core {len(c)} of {SIZE} bytes")
    check(c)
    pk, before = P.Pkg(bytes(img)), P.Pkg(bytes(img))
    o = CORE - SEC2
    assert pk.secs[2][1] == SEC2 and pk.data[2][o:o + SIZE] == P.Pkg(orig).data[2][o:o + SIZE]
    pk.data[2][o:o + SIZE] = c + b"\0" * (SIZE - len(c))
    p2, info = pk.repack(zop=(2,), modified=(2,))
    im2 = bytearray(orig); im2[P.P2_OFF:P.P2_END] = p2
    q = P.Pkg(bytes(im2))
    for k in range(q.count):
        d = [i for i in range(len(q.data[k])) if q.data[k][i] != before.data[k][i]]
        assert len(q.data[k]) == len(before.data[k]) and (not d if k != 2 else o <= d[0] and d[-1] < o + SIZE), k
    print("package slack", info["slack"], "bytes; only section 2 at the Trans core differs from the V29 package")
    a, old, nw = P.diff_patch(P.Pkg(orig).p2, p2)
    out = ROOT / "patches/dsp/003-dsp-crusher.yaml"
    P.write_yaml(out, "dsp-crusher", f"002-dsp-sendlvl-masterfeed + bit crusher over Denon's Trans core at {CORE:#x} ({len(c)} bytes). Replaces 002.", a, old, nw)
    print("wrote", out)


if __name__ == "__main__":
    main()
