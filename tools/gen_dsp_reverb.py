#!/usr/bin/env python3
"""New reverb with Freeze, DSP part (V31, 2026-12-31).
  1. tools/dsp_reverb.c (own code) is compiled for the C672x and linked to 0x81A02800 in the DSP's SDRAM: nothing in Denon's DSP code or data refers to 0x818F7018..0x81AFFFFF. It is NOT in the
     DSP package (no room, and code above 0x81B19840 once failed): the SH chip uploads it from free SH flash through Denon's host port write before it starts the reverb (gen_reverb.py).
  2. The stock reverb core (0x1002BC60..0x1002C03F, internal RAM, one caller) becomes a jump: if the magic word is there, go to the new code, otherwise return silence.
     The rest of the old core is the new reverb's fast memory (2 * 456 bytes).
Memory: 0x81A02800 magic, +0x20 / +0x30 parameters of unit 1 / 2 {start, sample rate index, freeze, 0}, +0x40 code, 0x81A08000 + 0x2000 * unit short allpass rings.

usage: gen_dsp_reverb.py           compile, test in the simulator against the same C code on the PC, write patches/ext/dsp_reverb.json (own code) and patches/dsp/004-dsp-reverb.yaml (private)
needs TIC6X_BIN (binutils tic6x-elf) and TIC6X_GCC (directory with xgcc + cc1, GCC 13)
"""
import ctypes
import json
import math
import os
import pathlib
import random
import struct
import subprocess
import sys
import tempfile
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from c67fast import Fast  # noqa: E402

BIN = os.environ.get("TIC6X_BIN", "/opt/tic6x/bin") + "/tic6x-elf-"
GCC = os.environ.get("TIC6X_GCC", "/tmp/gccb/o/gcc")
BASE, PARAM, ENTRY, APBUF = 0x81A02800, 0x81A02820, 0x81A02840, 0x81A08000        # code position in the 32 KB program cache: clear of the other effect cores that run from SDRAM
CORE, CORE_END, IRAM = 0x1002BC60, 0x1002C040, 0x1002BCB0
STRUCT, LIST = 0x10018ED0, 0x10014480
ST_SIZE = 456
D = [1487, 1777, 2081, 2411, 2777, 3163, 3547, 3943]
RATE = [.37, .53, .41, .59]
FS = [44100, 48000, 96000]
HPF = 150
DECAY = [.5, .8, 1.2, 1.8, 2.4, 3.5, 5, 8, 12, 20]                      # seconds to -60 dB, chosen with the BEAT buttons; 2.4 s = the approved demo


def tables():
    f = lambda x: "%.9ef" % x
    row = lambda v: "{" + ", ".join(v) + "}"

    def hp(q, fs):
        w = 2 * math.pi * HPF / fs; c = math.cos(w); a = math.sin(w) / (2 * q); n = 1 + a
        return (1 + c) / 2 / n, -2 * c / n, (1 - a) / n
    return "\n".join([
        "static const Hp HP[3][2] = " + row(row(row(map(f, hp(q, fs))) for q in (.541, 1.307)) for fs in FS) + ";",
        "static const float DAMP[3] = " + row(f(1 - .45 ** (48000 / fs)) for fs in FS) + ";",
        "static const float ILP[3] = " + row(f(1 - .28 ** (48000 / fs)) for fs in FS) + ";",
        "static const float LFO[3][4] = " + row(row(f(2 * 8 * r / fs) for r in RATE) for fs in FS) + ";",
        "static const float GAIN[2][10][8] = " + row(row(row(f(10 ** (-3 * d / (fs * rt))) for d in D) for rt in DECAY) for fs in (48000, 44100)) + ";",
        "static const float LEV[10] = " + row(f(.5 * min(1, (2.4 / rt) ** .35)) for rt in DECAY) + ";"]) + "\n"


TMP = pathlib.Path(tempfile.mkdtemp())
(TMP / "dsp_reverb_tab.h").write_text(tables())
SRC = ROOT / "tools/dsp_reverb.c"
TRAMP = f"""
        .text
        .nocmp
        mvk     .S2     {BASE & 0xFFFF:#x},b5
 ||     mvk     .S1     MAGLO,a3
        mvkh    .S2     {BASE:#x},b5
 ||     mvkh    .S1     MAGHI,a3
        ldw     .D2T2   *b5,b0
        nop     4
        cmpeq   .L2X    b0,a3,b0
 ||     mvk     .S2     {ENTRY - BASE},b7
        [b0] add .L2    b5,b7,b5
 ||     [!b0] mvk .S1   16,a1
        [b0] b  .S2     b5
        zero    .L1     a5
        nop     4
z:      sub     .L1     a1,1,a1
        [a1] b  .S1     z
        stw     .D1T1   a5,*a6++
        nop     4
        b       .S2     b3
        nop     5
"""


def run(*a): return subprocess.run([str(x) for x in a], check=True, capture_output=True, text=True).stdout


def build():
    cflags = ["-march=c67x+", "-mlong-calls", "-ffast-math", "-fno-finite-math-only", "-ffreestanding", "-msdata=none", "-fno-tree-loop-distribute-patterns", "-mlittle-endian",
              *os.environ.get("RV_OPT", "-O2 -funroll-loops").split()]
    run(GCC + "/xgcc", "-B" + GCC + "/", *cflags, f"-DIRAM={IRAM:#x}", f"-DAPBUF={APBUF:#x}", f"-DPARAM={PARAM:#x}", "-I", TMP, "-S", "-o", TMP / "r.s", SRC)
    run(BIN + "as", "-march=c67x+", "-mlittle-endian", "-o", TMP / "r.o", TMP / "r.s")
    assert not run(BIN + "nm", "-u", TMP / "r.o").strip()
    (TMP / "ld.x").write_text(f"SECTIONS {{ . = {ENTRY:#x}; .text : {{ *(.text .text.*) . = ALIGN(32); *(.rodata .rodata.* .const .const.*) . = ALIGN(32); }} "
                              "/DISCARD/ : { *(.c6xabi.*) *(.comment) *(.note.*) *(.data) *(.bss) } }")
    run(BIN + "ld", "-T", TMP / "ld.x", "-e", "rev", "-o", TMP / "r.elf", TMP / "r.o")
    assert int([x for x in run(BIN + "nm", TMP / "r.elf").splitlines() if x.endswith(" rev")][0].split()[0], 16) == ENTRY
    run(BIN + "objcopy", "-O", "binary", TMP / "r.elf", TMP / "r.bin")
    img = (TMP / "r.bin").read_bytes()
    img += b"\0" * (-len(img) % 128)
    magic = zlib.crc32(img) | 1                                          # the build's own number: old code left in the memory by another version is never started
    (TMP / "t.s").write_text(TRAMP.replace("MAGLO", str(struct.unpack(">h", struct.pack(">H", magic & 0xFFFF))[0])).replace("MAGHI", f"{magic:#x}"))
    run(BIN + "as", "-march=c67x+", "-mlittle-endian", "-o", TMP / "t.o", TMP / "t.s")
    run(BIN + "ld", "-Ttext", f"{CORE:#x}", "-o", TMP / "t.elf", TMP / "t.o")
    run(BIN + "objcopy", "-O", "binary", "-j", ".text", TMP / "t.elf", TMP / "t.bin")
    for n in "rt": (TMP / f"{n}.lst").write_text(run(BIN + "objdump", "-d", "-z", TMP / f"{n}.elf"))
    return img, magic, (TMP / "t.bin").read_bytes()[:72]                  # without the padding


IMG, MAGIC, TR = build()
assert len(TR) <= IRAM - CORE and IRAM + 2 * ST_SIZE <= CORE_END and ENTRY + len(IMG) <= APBUF, (len(TR), len(IMG))
bits = lambda f: struct.unpack("<I", struct.pack("<f", f))[0]
flt = lambda i: struct.unpack("<f", struct.pack("<I", i & 0xFFFFFFFF))[0]


class Host:
    """the same C file compiled for the PC"""
    def __init__(s):
        (TMP / "h.c").write_text(f'#define HOST\n#include "{SRC}"\nSt*h_st(void){{return g_st;}}float*h_ap(void){{return &g_ap[0][0][0];}}u32*h_list(void){{return g_list;}}u32*h_par(void){{return g_par[0];}}\n'
                                 f'int h_size(void){{return sizeof(St);}}void h_rev(int u,float*i,float*o,float*w,float*t){{rev((void*)(unsigned long)({STRUCT:#x}u+64*u),i,o,w,t);}}\n')
        run("gcc", "-O2", "-shared", "-fPIC", "-I", TMP, "-o", TMP / "h.so", TMP / "h.c")
        s.l = ctypes.CDLL(str(TMP / "h.so"))
        assert s.l.h_size() == ST_SIZE
        for n in ("ap", "list", "par"): getattr(s.l, "h_" + n).restype = ctypes.POINTER(ctypes.c_float if n == "ap" else ctypes.c_uint32)
        s.list, s.par = s.l.h_list(), s.l.h_par()
        s.i, s.o, s.w, s.t = ((ctypes.c_float * n)() for n in (16, 16, 96, 256))

    def block(s, u, x, tap):
        s.i[:], s.t[:] = x, tap
        s.l.h_rev(u, s.i, s.o, s.w, s.t)
        return list(s.o), list(s.w)


class Dsp:
    IN, OUT, WR, TAP, SP = 0x10010000, 0x10011000, 0x10012000, 0x10013000, 0x10038000

    def __init__(s, magic=MAGIC, irq=0.0):
        s.m, s.irq = Fast([TMP / "r.lst", TMP / "t.lst"]), irq
        s.m.put(ENTRY, struct.unpack(f"<{len(IMG) // 4}I", IMG))
        for a, n in ((IRAM, (CORE_END - IRAM) // 4), (APBUF, 0x1000)): s.m.put(a, [0x7FC00000 + k for k in range(n)])          # old contents: garbage (NaN)
        s.m.put(BASE, [magic])

    def par(s, u, *v): s.m.put(PARAM + 16 * u, v)

    def block(s, u, x, tap):
        m, f = s.m, lambda v: struct.unpack(f"<{len(v)}I", struct.pack(f"<{len(v)}f", *v))
        m.put(s.IN, f(x)); m.put(s.TAP, f(tap)); m.put(s.OUT, [0x7FC00000] * 16); m.put(s.WR, [0x7FC00000] * 96)
        keep = [0x5A5A0000 + k for k in range(64)]; keep[47] = s.SP
        r = list(keep); r[4], r[36], r[6], r[38], r[8], r[35] = STRUCT + 64 * u, s.IN, s.OUT, s.WR, s.TAP, 0xDEAD0000
        m.R[:] = r
        s.cyc = m.run(CORE, 0xDEAD0000, irq=s.irq)
        assert all(m.R[k] == keep[k] for b in (0, 32) for k in range(b + 10, b + 16)), "saved registers"
        w = m.written(); lo = min([a for a in w if s.SP - 0x2000 < a <= s.SP], default=s.SP); s.stack = s.SP - lo
        ok = lambda a: (s.OUT <= a < s.OUT + 64 or s.WR <= a < s.WR + 384 or lo <= a <= s.SP or IRAM + ST_SIZE * u <= a < IRAM + ST_SIZE * (u + 1)
                        or APBUF + 0x2000 * u <= a < APBUF + 0x2000 * (u + 1) or LIST + 64 * u <= a < LIST + 64 * u + 64 or a == PARAM + 16 * u)
        assert all(map(ok, w)), "store outside the reverb's memory"
        g = lambda a, n: list(struct.unpack(f"<{n}f", struct.pack(f"<{n}I", *m.get(a, n))))
        return g(s.OUT, 16), g(s.WR, 96)


class Dma:
    """Denon's delay memory: lane k of unit u is written 32768 * (6 * u + k) words behind the write pointer; a tap returns 16 words from its list value behind it"""
    def __init__(s): s.f, s.p = [0.0] * (1 << 19), 0

    def go(s, u, wr, lst):
        M = (1 << 19) - 1
        for k in range(6):
            for i in range(16): s.f[(s.p + i - 32768 * (6 * u + k)) & M] = wr[16 * k + i]
        s.p += 16
        return [s.f[(s.p + i - (l - 16)) & M] for l in lst for i in range(16)]


def check(blocks=3000, irq=0.0, fs=1, u=0, dec=4):
    """same input to the C67x code and to the PC build"""
    h, d, a, b = Host(), Dsp(irq=irq), Dma(), Dma()
    r = random.Random(3 + fs)
    h.l.h_st.restype = ctypes.POINTER(ctypes.c_uint32)
    hs = h.l.h_st()
    for k in range(4): h.par[4 * u + k] = (1, fs, 0, dec)[k]
    d.par(u, 1, fs, 0, dec)
    ta = tb = [0.0] * 256
    err = top = worst = 0
    for n in range(blocks):
        frz = int(blocks * .6 < n < blocks * .8)
        h.par[4 * u + 2] = frz; d.m.put(PARAM + 16 * u + 8, [frz])
        x = [r.uniform(-.5, .5) if n % 100 < 60 else 0.0 for _ in range(16)]
        oa, wa = h.block(u, x, ta); ob, wb = d.block(u, x, tb)
        lst = list(d.m.get(LIST + 64 * u, 16))
        assert lst == [h.list[16 * u + k] for k in range(16)]
        ta, tb = a.go(u, wa, lst), b.go(u, wb, lst)
        err = max(err, *(abs(p - q) for p, q in zip(oa + wa, ob + wb))); top = max(top, *map(abs, ob)); worst = max(worst, d.cyc)
    assert (top > .05 or blocks < 1200) and err < 2e-4 * max(top, 1), (err, top)
    return dict(fs=FS[fs], unit=u + 1, irq=irq, blocks=blocks, err=err, peak=round(top, 3), cycles=worst, stack=d.stack)


def package():
    """patches/dsp/004-dsp-reverb.yaml (private) = 003 (send level + crusher) + the jump over Denon's reverb core."""
    import re
    import gen_dsp_crusher as C
    P = C.P
    t = (ROOT / "patches/dsp/003-dsp-crusher.yaml").read_text()
    off = int(re.search(r"offset: (0x[0-9a-f]+)", t, re.I)[1], 16)
    new = bytes.fromhex(re.search(r'new: "([0-9a-fA-F]+)"', t)[1])
    orig = P.IMG.read_bytes(); img = bytearray(orig); img[off:off + len(new)] = new
    pk, before = P.Pkg(bytes(img)), P.Pkg(bytes(img))
    k, core = 7, 0x1002BC60
    o = core - pk.secs[k][1]
    assert 0 <= o and o + len(TR) <= len(pk.data[k]) and pk.data[k][o:o + len(TR)] == P.Pkg(orig).data[k][o:o + len(TR)]
    pk.data[k][o:o + len(TR)] = TR
    p2, info = pk.repack(zop=(k,), modified=(k,))
    im2 = bytearray(orig); im2[P.P2_OFF:P.P2_END] = p2
    q = P.Pkg(bytes(im2))
    for j in range(q.count):
        want = bytearray(before.data[j])
        if j == k: want[o:o + len(TR)] = TR
        assert bytes(q.data[j]) == bytes(want), j
    print("package slack", info["slack"], "bytes; only the", len(TR), "bytes at the reverb core differ from the V30 package")
    a, old, nw = P.diff_patch(P.Pkg(orig).p2, p2)
    out = ROOT / "patches/dsp/004-dsp-reverb.yaml"
    P.write_yaml(out, "dsp-reverb", f"003-dsp-crusher + a jump at Denon's reverb core {core:#x} to the reverb in SDRAM ({len(TR)} bytes). Replaces 003.", a, old, nw)
    print("wrote", out)


if __name__ == "__main__":
    (ROOT / "patches/ext/dsp_reverb.json").write_text(json.dumps(dict(note="own code: tools/dsp_reverb.c compiled by tools/gen_dsp_reverb.py", base=BASE, entry=ENTRY, param=PARAM, magic=MAGIC,
                                                                      decay=DECAY, code=IMG.hex())) + "\n")
    print("code", len(IMG), "bytes, jump", len(TR), "bytes")
    if len(sys.argv) > 1 and sys.argv[1] == "t":
        print(check(*[eval(x) for x in sys.argv[2:]])); sys.exit()
    if len(sys.argv) > 1 and sys.argv[1] == "pkg":
        package(); sys.exit()
