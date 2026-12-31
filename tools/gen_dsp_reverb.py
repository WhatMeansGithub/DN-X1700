#!/usr/bin/env python3
"""New reverb with Freeze, DSP part (V32, placement fixed in V33, 2026-12-31).
The C672x has no data cache, and its 32 KB program cache is shared by everything the DSP runs. V31 ran 11.7 KB of loops from SDRAM and starved the rest (crackling, late messages) [H: fits all symptoms, not
measured on the unit]. Now:
  1. tools/dsp_reverb.c (own code). The two big sample loops go into the DSP package, into internal RAM: over Denon's reverb core (0x1002BC60..0x1002C03F) and Denon's Pitch core (0x1002C040..0x1002C3FF),
     with the state of both units behind them. Pitch itself becomes a bypass (dry signal), its slot is reserved for the Dub Echo.
  2. The set-up part is linked to 0x81A02800 in the DSP's SDRAM; the SH chip uploads it before it starts the reverb (gen_reverb.py). The entry at 0x1002BC60 returns silence while the magic word is missing.
  3. Parameters: per unit 11 words in the old Pitch state (0x10019080), per sample rate 13 words in internal RAM; the SH chip writes them, no constants are read from SDRAM.
The test adds the cost of the external memory: LINE cycles per 32-byte code line in SDRAM (all missed in every block) and READ cycles per data read [H: estimates; TI's forum gives about 100 ns per read].

usage: gen_dsp_reverb.py           compile, test in the simulator against the same C code on the PC, write patches/ext/dsp_reverb.json (own code) and patches/dsp/004-dsp-reverb.yaml (private)
needs TIC6X_BIN (binutils tic6x-elf) and TIC6X_GCC (directory with xgcc + cc1, GCC 13)
"""
import ctypes
import json
import math
import os
import pathlib
import random
import re
import struct
import subprocess
import sys
import tempfile
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from c67fast import Fast  # noqa: E402
import rv_loops  # noqa: E402

BIN = os.environ.get("TIC6X_BIN", "/opt/tic6x/bin") + "/tic6x-elf-"
GCC = os.environ.get("TIC6X_GCC", "/tmp/gccb/o/gcc")
BASE, PARAM, ENTRY, APBUF = 0x81A02800, 0x10019080, 0x81A02840, 0x81A08000
CORE, PITCH, CORE_END = 0x1002BC60, 0x1002C040, 0x1002C400
LINE, READ = 75, 35
STRUCT, LIST = 0x10018ED0, 0x10014480
ST_SIZE = 152
D = [1487, 1777, 2081, 2411, 2777, 3163, 3547, 3943]
RATE = [.37, .53, .41, .59]                                               # speeds of the four modulated lines (Hz, as in the demo)
FS = [44100, 48000, 96000]
HPF = 150
DECAY = [.5, .8, 1.2, 1.8, 2.4, 3.5, 5, 8, 12, 20]                      # seconds to -60 dB, chosen with the BEAT buttons; 2.4 s = the approved demo


def rate_block(k):
    """the 14 shared words for sample rate index k (struct Rate)"""
    fs = FS[k]

    def hp(q):
        w = 2 * math.pi * HPF / fs; c = math.cos(w); a = math.sin(w) / (2 * q); n = 1 + a
        return (1 + c) / 2 / n, -2 * c / n, (1 - a) / n
    h, j = hp(.541), hp(1.307)
    return struct.pack("<13fI", *h[1:], *j[1:], 1 - .28 ** (48000 / fs), .75, .625, 0, h[0] * j[0], *(1.6 * 36 * r / fs * (-1) ** i for i, r in enumerate(RATE)), int(k == 2))


def decay_block(k, dec):
    """d, lev, g[8]: words 2..11 of a unit's parameters (struct Par)"""
    fs, rt = (44100 if k == 0 else 48000), DECAY[dec]                     # (96 kHz: twice the delay, so the same as 48 kHz)
    return struct.pack("<10f", 1 - .45 ** (48000 / FS[k]), .5 * min(1, (2.4 / rt) ** .35), *(8 ** -.5 * 10 ** (-3 * d / (fs * rt)) for d in D))


TMP = pathlib.Path(tempfile.mkdtemp())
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
 ||     mvk     .S2     ENTRYOFF,b7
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


BYPASS = """
        .text
        .nocmp
y:      lddw    .D2T2   *b4++,b7:b6
 ||     sub     .L1     a1,1,a1
        [a1] b  .S1     y
        nop     3
        stw     .D1T2   b6,*a6++
        stw     .D1T2   b7,*a6++
        b       .S2     b3
        nop     5
        .space  GAP
        b       .S1     y
        mvk     .S1     8,a1
        nop     4
"""


def build():
    # The assembler fixes local branches itself and counts them from a 32-byte boundary, so a piece that starts between two boundaries is assembled with the bytes before it, which are cut off again
    pad = lambda at: f"        .space {at & 31}\n" if at & 31 else ""

    def asm(name, text, at):
        (TMP / f"{name}.s").write_text("        .text\n" + pad(at) + text)
        run(BIN + "as", "-march=c67x+", "-mlittle-endian", "-o", TMP / f"{name}.o", TMP / f"{name}.s")
        run(BIN + "ld", "-Ttext", f"{at & ~31:#x}", "-o", TMP / f"{name}.elf", TMP / f"{name}.o")
        run(BIN + "objcopy", "-O", "binary", "-j", ".text", TMP / f"{name}.elf", TMP / f"{name}.bin")
        (TMP / f"{name}.lst").write_text(run(BIN + "objdump", "-d", "-z", TMP / f"{name}.elf"))
        return (TMP / f"{name}.bin").read_bytes()[at & 31:]
    cflags = ["-march=c67x+", "-mlong-calls", "-ffast-math", "-fno-finite-math-only", "-ffreestanding", "-msdata=none", "-fno-tree-loop-distribute-patterns", "-mlittle-endian",
              *os.environ.get("RV_OPT", "-O2").split()]
    loops = "".join(rv_loops.emit(n) for n in rv_loops.PLAN).replace(".hot.mod_loop,", ".text.mod_loop,")
    h1, h2 = CORE + 72, PITCH + 16
    st, rate = None, None
    n1 = n2 = 0
    for _ in (0, 1):                                                       # first pass: sizes; second pass: final addresses
        st, st2 = h1 + n1, h2 + n2
        rate = st + ST_SIZE
        run(GCC + "/xgcc", "-B" + GCC + "/", *cflags, f"-DIRAM={st:#x}", f"-DIRAM2={st2 - st:#x}", f"-DRATEP={rate:#x}", f"-DAPBUF={APBUF:#x}", f"-DPARAM={PARAM:#x}", "-S", "-o", TMP / "r.s", SRC)
        (TMP / "r.s").write_text(re.sub(r"\.align\s+(5|32)\b", ".align 3", (TMP / "r.s").read_text()))
        run(BIN + "as", "-march=c67x+", "-mlittle-endian", "-o", TMP / "r.o", TMP / "r.s")
        lo = loops
        for n, h in (("tank", h1), ("in_loop", h2)):
            head = f"        .align  3\n        .global {n}\n"; assert lo.count(head) == 1
            lo = lo.replace(head, pad(h) + f"        .global {n}\n")
        (TMP / "l.s").write_text(lo)
        run(BIN + "as", "-march=c67x+", "-mlittle-endian", "-o", TMP / "l.o", TMP / "l.s")
        (TMP / "ld.x").write_text(f"SECTIONS {{ .tank {h1 & ~31:#x} : SUBALIGN(32) {{ *(.hot.tank) }} .inl {h2 & ~31:#x} : SUBALIGN(32) {{ *(.hot.in_loop) }} .text {ENTRY:#x} : {{ *(.text .text.*) . = ALIGN(32); "
                                  "*(.rodata .rodata.* .const .const.*) . = ALIGN(32); } /DISCARD/ : { *(.c6xabi.*) *(.comment) *(.note.*) *(.data) *(.bss) } }")
        run(BIN + "ld", "-T", TMP / "ld.x", "-e", "rev", "-o", TMP / "r.elf", TMP / "r.o", TMP / "l.o")
        sec = {}
        for n in ("tank", "inl", "text"):
            run(BIN + "objcopy", "-O", "binary", "-j", "." + n, TMP / "r.elf", TMP / "r.bin"); sec[n] = (TMP / "r.bin").read_bytes()[{"tank": h1 & 31, "inl": h2 & 31}.get(n, 0):]
        n1, n2 = len(sec["tank"]) + 7 & ~7, len(sec["inl"]) + 7 & ~7
    print("internal RAM:", len(sec["tank"]), "+", len(sec["inl"]), "bytes of loops; SDRAM", len(sec["text"]))
    assert rate + 56 + 32 <= PITCH and st2 + ST_SIZE <= CORE_END, (hex(rate + 56), hex(st2 + ST_SIZE))
    sym = {x.split()[2]: int(x.split()[0], 16) for x in run(BIN + "nm", TMP / "r.elf").splitlines()}
    # V32 froze the mixer because the linker moved both loops up to a 32-byte boundary while the image had them at h1 / h2
    assert (sym["tank"], sym["in_loop"]) == (h1, h2), {k: hex(v) for k, v in sym.items()}
    entry = sym["rev"]
    (TMP / "r.lst").write_text(run(BIN + "objdump", "-d", "-z", TMP / "r.elf"))
    img = sec["text"]; img += b"\0" * (-len(img) % 128)
    hot = sec["tank"].ljust(n1, b"\0"), sec["inl"].ljust(n2, b"\0")
    magic = zlib.crc32(img + hot[0] + hot[1]) | 1                        # the build's own number: old code left in the memory by another version is never started
    tr = asm("t", TRAMP.replace("MAGLO", str(struct.unpack(">h", struct.pack(">H", magic & 0xFFFF))[0])).replace("MAGHI", f"{magic:#x}").replace("ENTRYOFF", str(entry - BASE)), CORE)[:72]
    yat = rate + 56
    byp = asm("y", BYPASS.replace("GAP", str(PITCH - yat - 32)), yat)[:PITCH - yat + 12]
    core = tr + hot[0] + bytes(ST_SIZE + 56) + byp; assert len(core) == PITCH - CORE + 12; core += bytes(4) + hot[1]; core = core.ljust(CORE_END - CORE, b"\0")
    assert len(core) == CORE_END - CORE
    # the tests run these listings, made from the finished bytes: V32 passed them because they were made from the linker's files, which had the loops at other addresses than the image
    for name, data, at in (("core", core, CORE), ("img", img, ENTRY)):
        (TMP / f"{name}.bin").write_bytes(data)
        (TMP / f"{name}.lst").write_text(run(BIN + "objdump", "-D", "-z", "-b", "binary", "-m", "tic6x", "-EL", f"--adjust-vma={at:#x}", TMP / f"{name}.bin"))
    return img, magic, core, (st, st2), rate, entry


IMG, MAGIC, TR, ST, RATEP, START = build()
assert ENTRY + len(IMG) <= APBUF and PARAM + 2 * 56 <= 0x100190F0
bits = lambda f: struct.unpack("<I", struct.pack("<f", f))[0]
flt = lambda i: struct.unpack("<f", struct.pack("<I", i & 0xFFFFFFFF))[0]


class Host:
    """the same C file compiled for the PC"""
    def __init__(s):
        (TMP / "h.c").write_text(f'#define HOST\n#include "{SRC}"\nSt*h_st(void){{return g_st;}}float*h_ap(void){{return &g_ap[0][0][0];}}u32*h_list(void){{return g_list;}}u32*h_par(void){{return(u32*)g_par;}}u32*h_rate(void){{return(u32*)&g_rate;}}\n'
                                 f'int h_size(void){{return sizeof(St);}}void h_rev(int u,float*i,float*o,float*w,float*t){{rev((void*)(unsigned long)({STRUCT:#x}u+64*u),i,o,w,t);}}\n')
        run("gcc", "-O2", "-shared", "-fPIC", "-I", TMP, "-o", TMP / "h.so", TMP / "h.c")
        s.l = ctypes.CDLL(str(TMP / "h.so"))
        assert s.l.h_size() == ST_SIZE
        for n in ("ap", "list", "par", "rate"): getattr(s.l, "h_" + n).restype = ctypes.POINTER(ctypes.c_float if n == "ap" else ctypes.c_uint32)
        s.list, s.p, s.rate = s.l.h_list(), s.l.h_par(), s.l.h_rate()
        s.i, s.o, s.w, s.t = ((ctypes.c_float * n)() for n in (16, 16, 96, 256))

    def par(s, u, k, w):
        for i, v in enumerate(w): s.p[14 * u + k + i] = v

    def block(s, u, x, tap):
        s.i[:], s.t[:] = x, tap
        s.l.h_rev(u, s.i, s.o, s.w, s.t)
        return list(s.o), list(s.w)


class Dsp:
    IN, OUT, WR, TAP, SP = 0x10010000, 0x10011000, 0x10012000, 0x10013000, 0x10038000

    def __init__(s, magic=MAGIC, irq=0.0):
        s.m, s.irq = Fast([TMP / "core.lst", TMP / "img.lst"]), irq
        s.m.put(ENTRY, struct.unpack(f"<{len(IMG) // 4}I", IMG))
        for a, n in ((ST[0], ST_SIZE // 4), (ST[1], ST_SIZE // 4), (APBUF, 0x1000)): s.m.put(a, [0x7FC00000 + k for k in range(n)])          # old contents: garbage (NaN)
        s.m.put(BASE, [magic])

    def par(s, u, k, w): s.m.put(PARAM + 56 * u + 4 * k, w)

    def block(s, u, x, tap):
        m, f = s.m, lambda v: struct.unpack(f"<{len(v)}I", struct.pack(f"<{len(v)}f", *v))
        m.put(s.IN, f(x)); m.put(s.TAP, f(tap)); m.put(s.OUT, [0x7FC00000] * 16); m.put(s.WR, [0x7FC00000] * 96)
        keep = [0x5A5A0000 + k for k in range(64)]; keep[47] = s.SP
        r = list(keep); r[4], r[36], r[6], r[38], r[8], r[35] = STRUCT + 64 * u, s.IN, s.OUT, s.WR, s.TAP, 0xDEAD0000
        m.R[:] = r
        s.cyc = m.run(CORE, 0xDEAD0000, irq=s.irq); s.lines, s.reads = m.lines(), m.reads.value
        assert all(m.R[k] == keep[k] for b in (0, 32) for k in range(b + 10, b + 16)), "saved registers"
        w = m.written(); lo = min([a for a in w if s.SP - 0x2000 < a <= s.SP], default=s.SP); s.stack = s.SP - lo
        ok = lambda a: (s.OUT <= a < s.OUT + 64 or s.WR <= a < s.WR + 384 or lo <= a <= s.SP or ST[u] <= a < ST[u] + ST_SIZE
                        or APBUF + 0x2000 * u <= a < APBUF + 0x2000 * (u + 1) or LIST + 64 * u <= a < LIST + 64 * u + 64 or a == PARAM + 56 * u)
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
    rb, db = struct.unpack("<14I", rate_block(fs)), struct.unpack("<10I", decay_block(fs, dec))
    for k, v in enumerate(rb): h.rate[k] = v
    d.m.put(RATEP, rb); a.f[:] = b.f[:] = [float("nan")] * len(a.f)       # the delay memory starts with garbage
    for z in (h, d): z.par(u, 0, (1, 0)); z.par(u, 2, db)
    ta = tb = [0.0] * 256
    err = top = worst = 0
    for n in range(blocks):
        frz = int(blocks * .6 < n < blocks * .8)
        for z in (h, d): z.par(u, 1, (frz,))
        x = [r.uniform(-.5, .5) if n % 100 < 60 else 0.0 for _ in range(16)]
        oa, wa = h.block(u, x, ta); ob, wb = d.block(u, x, tb)
        lst = list(d.m.get(LIST + 64 * u, 16))
        assert n < 16 or lst == [h.list[16 * u + k] for k in range(16)]
        ta, tb = a.go(u, wa, lst), b.go(u, wb, lst)
        assert n < 400 or all(map(math.isfinite, oa + wa + ob + wb)); err = max(err, *(abs(p - q) for p, q in zip(oa + wa, ob + wb))); top = max(top, *map(abs, ob)); worst = max(worst, d.cyc + LINE * d.lines + READ * d.reads)
    assert (top > .05 or blocks < 1200) and err < 2e-4 * max(top, 1), (err, top)
    return dict(fs=FS[fs], unit=u + 1, irq=irq, blocks=blocks, err=err, peak=round(top, 3), cycles=d.cyc, lines=d.lines, reads=d.reads, with_memory=worst, stack=d.stack)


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
    k, core = 7, CORE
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
    print("package slack", info["slack"], "bytes; only the", len(TR), "bytes at the reverb and Pitch cores differ from the V30 package")
    a, old, nw = P.diff_patch(P.Pkg(orig).p2, p2)
    out = ROOT / "patches/dsp/004-dsp-reverb.yaml"
    P.write_yaml(out, "dsp-reverb", f"003-dsp-crusher + the new reverb's loops over Denon's reverb and Pitch cores {core:#x} ({len(TR)} bytes). Replaces 003.", a, old, nw)
    print("wrote", out)


if __name__ == "__main__":
    (ROOT / "patches/ext/dsp_reverb.json").write_text(json.dumps(dict(note="own code: tools/dsp_reverb.c compiled by tools/gen_dsp_reverb.py", base=BASE, entry=ENTRY, param=PARAM, magic=MAGIC,
                                                                      decay=DECAY, rate_at=RATEP, start=START, rates=[rate_block(k).hex() for k in range(3)], decays=[[decay_block(k, d).hex() for d in range(10)] for k in range(3)], code=IMG.hex())) + "\n")
    print("code", len(IMG), "bytes, internal RAM part", len(TR), "bytes")
    if len(sys.argv) > 1 and sys.argv[1] == "t":
        print(check(*[eval(x) for x in sys.argv[2:]])); sys.exit()
    if len(sys.argv) > 1 and sys.argv[1] == "pkg":
        package(); sys.exit()
