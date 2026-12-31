#!/usr/bin/env python3
"""Bit crusher in place of the Trans effect, SH part -> patches/ext/205-crusher.yaml  (V30, 2026-12-31). DSP part: gen_dsp_crusher.py.

FACTS [C = read in the code]
  - Trans is effect type 2; builder 0x0C004B30 case 0x23 sends message core 6 through the copier literal 0x0C0055D8. Init (variant 1, 4 floats) lands in the DSP state words
    +4, +20, +12, +16 and clears +0; the time message (variant 0, 2 floats) lands in +4 and, if the second float is not 0, clears +0.
  - The selected beat is the byte 0x0C51AE54 + 68 * unit (index, one step per BEAT press); every change sends the time message, which reads our copier.

WHAT IT DOES
  Type = beat index modulo 3, so each BEAT press gives the next type: 0 "highs kept" (rate down to 8 kHz + fewer bits, original highs mixed back), 1 "bits only", 2 "lo-fi" (rate down
  to 1.5 kHz + fewer bits). Amount = PARAMETER knob while the Parameter button is ON (left clean, right maximum); button OFF: the knob is the filter, the amount stays.
  Same pick-up rules as the Echo feedback: the amount changes only after the knob moved by 4 steps, and afterwards the filter stays open until the knob passes its centre.
  Amount per unit, remembered until power off, start value 50 %.
  The menu text "3.Trans" becomes "3.Crusher" (same length field, RAM copy only).
Install: blob at flash 0xE2000 -> RAM, called from the mixer-ext installer after the Echo feedback (normal mode only). Its filter wrapper sits in front of ef_flt.

usage: gen_crusher.py     build + check + write the yaml  (needs SH_ELF_BIN like gen_mixer_ext.py)
"""
import json
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import gen_echofb as B  # noqa: E402

E, M, F, ORIG = B.E, B.M, B.F, B.ORIG
CR_FLASH = 0xE2000
CR_RAM = F.RES_RAM + (CR_FLASH - F.BLOB_FLASH)
TYPE, FLAG, BEAT = M.TYPE, M.FLAG, 0x0C51AE54
COPY_SLOT, MSG_COPY = 0x0C0055D8, M.MSG_COPY
EF_FLT = B.SYM("ef_flt")
FS_IDX = 0x0C021C3A                              # 0 = 44.1, 1 = 48, 2 = 96 kHz
DSP = 0x10019190                                 # + 32 * unit: +4 rate, +16 step
HI, LO, MOVE, START = 131, 124, 4, 128
NAME_A, NAME_OLD, NAME_NEW = 0x0C0BD7B0, b" 3.Trans   \0", b" 3.Crusher \0"
N = 128                                          # table steps, index = knob / 2
HIGHS, BITS, LOFI = 0, 1, 2


def amount(i): return i / (N - 1)


def par(ty, i):
    """(rate / fs at 48 kHz, step relative to the peak; negative = keep the highs)"""
    k = amount(i)
    if k == 0: return 1.0, 0.0
    b = {HIGHS: 16 - 12.5 * k ** .5, BITS: 16 - 13 * k ** .5, LOFI: 16 - 12 * k ** .6}[ty]
    rate = {HIGHS: (8 / 48) ** k, BITS: 1.0, LOFI: (1.5 / 48) ** k}[ty]
    s = 2 ** (1 - b) / 0.7                       # the demo's loop peaked at 0.7 of full scale
    return rate, -s if ty == HIGHS else s


be = lambda x: struct.unpack(">I", struct.pack(">f", x))[0]
TAB = [be(v) for ty in range(3) for i in range(N) for v in par(ty, i)]
ASM = f"""
        .text
cr_start:
        sts.l   pr,@-r15                ! installer; keeps r8..r15 and pr
        mov.l   r8,@-r15
        mov.l   r9,@-r15
        mov.l   r10,@-r15
        mov.l   L_src,r1
        mov.l   L_dstc,r2
        mov.l   L_dstu,r3
        mov.l   L_nw,r8
cp:     mov.l   @r1+,r0
        mov.l   r0,@r2
        mov.l   r0,@r3
        add     #4,r2
        add     #4,r3
        dt      r8
        bf      cp
        mova    slots,r0
        mov     r0,r9
        mov     #{len(F.FILTER_SLOTS) + 4},r8
ps:     mov.l   @r9+,r3
        mov.l   @r9+,r10
        mov.l   @r9+,r2
        mov.l   @r3,r0
        cmp/eq  r10,r0
        bf      nx
        mov.l   L_unc,r1
        or      r3,r1
        mov.l   r2,@r1
        mov.l   r2,@r3
nx:     dt      r8
        bf      ps
        mov.l   L_icf,r1
        jsr     @r1
        nop
        mov.l   @r15+,r10
        mov.l   @r15+,r9
        mov.l   @r15+,r8
        lds.l   @r15+,pr
        rts
        nop
icf:                                    ! CCR1 |= ICF, OCF kept 0 (same routine as the other installers, run from the uncached flash mirror)
        mov.l   C_ccr1,r1
        mov.l   @r1,r0
        mov     #{M.CCR1_OCF},r2
        tst     r2,r0
        bf      icf_x
        mov.l   C_icf,r2
        or      r2,r0
        mov.l   r0,@r1
        nop
        mov.l   @r1,r0
icf_x:  rts
        nop
        .align  2
C_ccr1: .long   {M.CCR1:#x}
C_icf:  .long   {M.CCR1_ICF:#x}
L_icf:  .long   {0x20000000 + CR_FLASH:#x} + icf - cr_start
L_src:  .long   {CR_FLASH:#x}
L_dstc: .long   {CR_RAM:#x}
L_dstu: .long   {CR_RAM + 0x20000000:#x}
L_nw:   .long   (blob_end - cr_start) / 4
L_unc:  .long   0x20000000
slots:  .long   {COPY_SLOT:#x}, {MSG_COPY:#x}, {CR_RAM:#x} + cr_copy - cr_start
{chr(10).join(f"        .long   {a:#x}, {EF_FLT:#x}, {CR_RAM:#x} + cr_flt - cr_start" for a in F.FILTER_SLOTS)}
{chr(10).join(f"        .long   {NAME_A + k:#x}, {F.be32(NAME_OLD, k):#x}, {F.be32(NAME_NEW, k):#x}" for k in (0, 4, 8))}

cr_par:                                 ! r4 = unit -> r0 = rate word, r1 = step word (for the knob amount, the beat index and the sample rate); uses r0..r3
        sts.l   pr,@-r15
        mov.l   r4,@-r15
        mov.l   r5,@-r15
        mov.l   r6,@-r15
        mov.l   r7,@-r15
        mov.l   r8,@-r15
        mov.l   r9,@-r15
        mov.l   K_beat,r1
        mov     r4,r0
        tst     r0,r0
        bt      p_u
        add     #68,r1
p_u:    mov.b   @r1,r2
        extu.b  r2,r2
        mov     #3,r3
p_m:    cmp/hs  r3,r2                   ! r2 = beat index modulo 3
        bf      p_t
        add     #-3,r2
        bra     p_m
        nop
p_t:    shll8   r2                      ! type * {N} * 8 bytes = type * 1024
        shll2   r2
        mov.l   K_amt,r1
        add     r4,r1
        mov.b   @r1,r0
        extu.b  r0,r0
        and     #0xFE,r0                ! (knob / 2) * 8
        shll2   r0
        add     r0,r2
        mov.l   K_tab,r8
        add     r2,r8
        mov.l   @r8,r9
        mov.l   K_fs,r1
        jsr     @r1
        nop
        extu.b  r0,r0
        cmp/eq  #2,r0
        bf      p_x
        mov.l   K_one,r1
        cmp/eq  r1,r9
        bt      p_x
        mov.l   K_exp,r1                ! 96 kHz: half the ratio (exponent - 1)
        sub     r1,r9
p_x:    mov     r9,r0
        add     #4,r8
        mov.l   @r8,r1
        mov.l   @r15+,r9
        mov.l   @r15+,r8
        mov.l   @r15+,r7
        mov.l   @r15+,r6
        mov.l   @r15+,r5
        mov.l   @r15+,r4
        lds.l   @r15+,pr
        rts
        nop

cr_wr:                                  ! write r1 to the DSP word r2 (interrupts masked, like Denon's own callers); keeps r4..r14
        sts.l   pr,@-r15
        mov.l   r4,@-r15
        mov.l   r5,@-r15
        mov.l   r6,@-r15
        mov.l   r7,@-r15
        mov.l   r11,@-r15
        mov.l   r1,@-r15
        mov     r2,r4
        mov     r15,r5
        mov     #4,r6
        stc     sr,r11
        mov     r11,r0
        or      #0xF0,r0
        ldc     r0,sr
        mov.l   K_wr,r1
        jsr     @r1
        nop
        ldc     r11,sr
        add     #4,r15
        mov.l   @r15+,r11
        mov.l   @r15+,r7
        mov.l   @r15+,r6
        mov.l   @r15+,r5
        mov.l   @r15+,r4
        lds.l   @r15+,pr
        rts
        nop

cr_copy:                                ! message copier: r4 = data after the header {{unit, core, variant, 0}}, r5 = floats, r6 = count
        mov     r4,r1
        add     #-3,r1
        mov.b   @r1,r0                  ! core
        cmp/eq  #6,r0
        bf      c_go
        add     #-1,r1
        mov.b   @r1,r2                  ! unit
        extu.b  r2,r2
        mov     #1,r0
        cmp/hi  r0,r2
        bt      c_go
        add     #2,r1
        mov.b   @r1,r3                  ! variant
        sts.l   pr,@-r15
        mov.l   r4,@-r15
        mov.l   r8,@-r15
        mov.l   r9,@-r15
        mov     r3,r9
        mov     r2,r8
        mov     r2,r4
        bsr     cr_par
        nop
        mov.l   r0,@r5                  ! +4 rate
        tst     r9,r9
        bt      c_live
        mov     #0,r0
        mov     r5,r2
        add     #4,r2
        mov.l   r0,@r2                  ! +20 low-pass L
        add     #4,r2
        mov.l   r0,@r2                  ! +12 low-pass R
        add     #4,r2
        mov.l   r1,@r2                  ! +16 step
        bra     c_end
        nop
c_live: mov     r8,r0                   ! time message: the step is not in it, write it directly
        shll2   r0
        shll2   r0
        shll    r0
        mov.l   K_dsp,r2
        add     r0,r2
        add     #16,r2
        bsr     cr_wr
        nop
c_end:  mov.l   @r15+,r9
        mov.l   @r15+,r8
        mov.l   @r15+,r4
        lds.l   @r15+,pr
c_go:   mov.l   K_copy,r1
        jmp     @r1
        nop

cr_flt:                                 ! r4 unit, r5 knob: in front of ef_flt
        mov     #1,r0
        cmp/hi  r0,r4
        bt      f_go
        extu.b  r5,r6                   ! r6 = knob
        mov     #0,r7                   ! r7 = side: 1 left, 2 right, 0 centre
        mov     #{LO},r0
        cmp/hs  r0,r6
        bt      f_s1
        mov     #1,r7
f_s1:   mov.l   K_hi,r0
        cmp/hi  r0,r6
        bf      f_s2
        mov     #2,r7
f_s2:   mov     #0,r0
        tst     r4,r4
        bt      f_u
        mov     #26,r0
f_u:    mov.l   K_flag,r1
        mov.b   @(r0,r1),r3             ! r3 = Parameter button
        mov.l   K_type,r1
        mov     r4,r0
        mov.b   @(r0,r1),r0
        cmp/eq  #1,r0
        bf      f_t2
        tst     r3,r3                   ! Echo with the button on needs the real knob (feedback)
        bf      f_go
        bra     f_flt
        nop
f_t2:   cmp/eq  #2,r0
        bf      f_flt
        tst     r3,r3
        bt      f_flt
        mov.l   K_hold,r1               ! ---- amount mode
        add     r4,r1
        mov.b   r7,@r1
        mov.l   K_ref,r1
        mov     r4,r0
        shll2   r0
        add     r0,r1
        mov.l   @r1,r2
        mov     #-1,r0
        cmp/eq  r0,r2
        bf      f_m
        mov.l   r6,@r1                  ! just entered: remember the position
        bra     f_open
        nop
f_m:    mov.l   K_256,r0
        cmp/eq  r0,r2
        bt      f_set
        mov     r6,r3
        sub     r2,r3
        add     #{MOVE - 1},r3
        mov     #{2 * MOVE - 2},r0
        cmp/hi  r0,r3
        bf      f_open
        mov.l   K_256,r0
        mov.l   r0,@r1
f_set:  mov.l   K_amt,r1
        add     r4,r1
        mov.b   @r1,r0
        extu.b  r0,r0
        cmp/eq  r0,r6
        bt      f_open
        mov.b   r6,@r1
        sts.l   pr,@-r15
        mov.l   r8,@-r15
        mov.l   r9,@-r15
        mov.l   K_dsp,r8
        tst     r4,r4
        bt      f_w
        add     #32,r8
f_w:    bsr     cr_par
        nop
        mov     r1,r9
        mov     r0,r1
        mov     r8,r2
        add     #4,r2
        bsr     cr_wr
        nop
        mov     r9,r1
        mov     r8,r2
        add     #16,r2
        bsr     cr_wr
        nop
        mov.l   @r15+,r9
        mov.l   @r15+,r8
        lds.l   @r15+,pr
f_open: mov     #127,r5
f_go:   mov.l   K_next,r1
        jmp     @r1
        nop
f_flt:  mov.l   K_ref,r1                ! ---- filter mode
        mov     r4,r0
        shll2   r0
        add     r0,r1
        mov     #-1,r0
        mov.l   r0,@r1
        mov.l   K_hold,r1
        add     r4,r1
        mov.b   @r1,r0
        tst     r0,r0
        bt      f_go
        cmp/eq  r0,r7
        bt      f_open
        mov     #0,r0
        mov.b   r0,@r1
        bra     f_go
        nop
        .align  2
K_beat: .long   {BEAT:#x}
K_amt:  .long   {CR_RAM:#x} + amt - cr_start
K_tab:  .long   {CR_RAM:#x} + tab - cr_start
K_ref:  .long   {CR_RAM:#x} + ref - cr_start
K_hold: .long   {CR_RAM:#x} + hold - cr_start
K_fs:   .long   {FS_IDX:#x}
K_one:  .long   0x3F800000
K_exp:  .long   0x00800000
K_wr:   .long   {F.UHPI_WRITE:#x}
K_dsp:  .long   {DSP:#x}
K_copy: .long   {MSG_COPY:#x}
K_next: .long   {EF_FLT:#x}
K_type: .long   {TYPE:#x}
K_flag: .long   {FLAG:#x}
K_hi:   .long   {HI}
K_256:  .long   256
ref:    .long   -1, -1
hold:   .byte   0, 0, 0, 0
amt:    .byte   {START}, {START}, 0, 0
tab:
{chr(10).join("        .long   " + ", ".join(f"{v:#x}" for v in TAB[i:i + 8]) for i in range(0, len(TAB), 8))}
        .align  4
blob_end:
"""
CODE, SYMS = F.assemble(ASM)
SYM = lambda n: CR_RAM + SYMS[n] - SYMS["cr_start"]
SLOTS = [(COPY_SLOT, MSG_COPY, SYM("cr_copy"))] + [(a, EF_FLT, SYM("cr_flt")) for a in F.FILTER_SLOTS] + [(NAME_A + k, F.be32(NAME_OLD, k), F.be32(NAME_NEW, k)) for k in (0, 4, 8)]
assert len(CODE) % 16 == 0 and SYMS["blob_end"] == len(CODE)
assert set(ORIG[CR_FLASH:CR_FLASH + len(CODE)]) == {0xFF} and B.EF_FLASH + len(B.CODE) <= CR_FLASH and CR_FLASH + len(CODE) <= 0x100000
assert F.STAGE_LO <= CR_RAM and CR_RAM + len(CODE) <= F.STAGE_HI and B.EF_RAM + len(B.CODE) <= CR_RAM
assert F.delay_slots_are_nops(CODE[:SYMS["C_ccr1"]], CR_RAM) is None
assert F.delay_slots_are_nops(CODE[SYMS["cr_par"]:SYMS["K_beat"]], SYM("cr_par")) is None
assert F.be32(ORIG, F.fl(COPY_SLOT)) == MSG_COPY and ORIG[F.fl(NAME_A):F.fl(NAME_A) + 12] == NAME_OLD
assert not {a for a, *_ in SLOTS} & ({a for a, *_ in M.CODE_SLOTS} | {a for a, *_ in M.DATA_SL} | {a for a, *_ in E.SLOTS} | {B.COPY_SLOT})
fl = lambda w: struct.unpack(">f", struct.pack(">I", w))[0]


class Rig:
    """installer chain Echo feedback -> crusher, then the wrappers on top of each other; Denon's copier, UHPI write, sample-rate getter and res_entry are recorded / stubbed"""

    def __init__(s):
        img = bytearray(M.image()); img[CR_FLASH:CR_FLASH + len(CODE)] = CODE
        s.mem = F.mem_of(img); s.fs, s.log = 1, []
        s.mem.update({0x20000000 + a: img[a] for f, c in ((B.EF_FLASH, B.CODE), (CR_FLASH, CODE)) for a in range(f, f + len(c))})
        s.mem.update({M.CCR1 + k: b for k, b in enumerate(struct.pack(">I", 0x101))})
        for a in F.FILTER_SLOTS:
            E.put(s.mem, a, struct.pack(">I", B.RES_ENTRY))
        for u in (0, 1): s.set(u, 0, 0, 0)
        s.go(B.EF_FLASH); s.go(CR_FLASH)

    def go(s, pc, **regs):
        def rec(name):
            def f(e):
                s.log.append((name, e.r[4], [e.rd(e.r[5] + 4 * k, 4) for k in range(e.r[6] if name == "copy" else e.r[6] // 4)] if name != "filter" else e.r[5], (e.sr >> 4) & 15))
                e.clob()
            return f

        def fs(e):
            e.clob(); e.r[0] = s.fs
        e = E.EmuG(s.mem, None, {MSG_COPY: rec("copy"), F.UHPI_WRITE: rec("uhpi"), B.RES_ENTRY: rec("filter"), FS_IDX: fs})
        e.r = [0x22220000 + k for k in range(16)]
        e.r[15], e.pr = B.STK, B.RETA
        for k, v in regs.items(): e.r[int(k[1:])] = v
        keep = list(e.r)
        assert e.run(pc, {B.RETA}) == B.RETA and e.r[8:16] == keep[8:16] and (e.sr >> 4) & 15 == 0
        s.mem = e.m

    def w(s, a): return F.be32(bytes(s.mem[a + j] for j in range(4)), 0)

    def set(s, u, ty=None, on=None, beat=None):
        if ty is not None: s.mem[TYPE + u] = ty
        if on is not None: s.mem[FLAG + 26 * u] = on
        if beat is not None: s.mem[BEAT + 68 * u] = beat

    def knob(s, u, k):
        """-> (what the filter gets, {DSP address: value})"""
        s.log.clear(); s.go(s.w(F.FILTER_SLOTS[1]), r4=u, r5=k)
        assert s.log[-1][:2] == ("filter", u) and all(x[0] == "uhpi" and x[3] == 15 and len(x[2]) == 1 for x in s.log[:-1])
        return s.log[-1][2], {x[1]: fl(x[2][0]) for x in s.log[:-1]}

    def msg(s, u, core, variant, data=(0.002, 1.0, 0.4, 0.6)):
        d, f, n = 0x0C701004, 0x0C702000, 4 if variant else 2
        E.put(s.mem, d - 4, bytes([u, core, variant, 0])); E.put(s.mem, f, struct.pack(">4f", *data))
        s.log.clear(); s.go(s.w(COPY_SLOT), r4=d, r5=f, r6=n)
        assert s.log[-1][:2] == ("copy", d) and len(s.log[-1][2]) == n
        return [fl(v) for v in s.log[-1][2]], {x[1]: fl(x[2][0]) for x in s.log[:-1]}


def check():
    near = lambda a, b: abs(a - b) <= 1e-6 * max(1, abs(b))
    for ty in range(3):                                                # tables: monotonic, clean on the left, never faster than the sample rate
        p = [par(ty, i) for i in range(N)]
        assert p[0] == (1.0, 0.0) and all(a[0] >= b[0] and abs(a[1]) <= abs(b[1]) and 0 < b[0] <= 1 for a, b in zip(p, p[1:]))
        assert all((x[1] < 0) == (ty == HIGHS) for x in p[1:]) and max(abs(x[1]) for x in p) < 0.8
    for u in (0, 1):
        o, st = 1 - u, DSP + 32 * u
        r = Rig()
        assert all(r.w(a) == n and r.w(a + 0x20000000) == n for a, _, n in SLOTS) and bytes(r.mem[NAME_A + k] for k in range(12)) == NAME_NEW
        assert bytes(r.mem[CR_RAM + k] for k in range(len(CODE))) == CODE
        same = (0.002, 1.0, 0.4, 0.6)
        for core in (0, 2, 3, 5, 7):                                   # other effects' messages pass through
            assert all(near(a, b) for a, b in zip(r.msg(u, core, 1)[0], same)) and not r.msg(u, core, 0)[1]
        for beat in range(12):                                         # type follows the beat index
            r.set(u, beat=beat)
            rate, step = par(beat % 3, START // 2)
            m, w = r.msg(u, 6, 1); assert not w and near(m[0], rate) and m[1] == m[2] == 0 and near(m[3], step), (beat, m)
            m, w = r.msg(u, 6, 0); assert near(m[0], rate) and m[1] == 1.0 and set(w) == {st + 16} and near(w[st + 16], step)
        r.set(u, beat=2); r.fs = 2; assert near(r.msg(u, 6, 1)[0][0], par(2, 64)[0] / 2)       # 96 kHz
        r.set(u, beat=1); assert r.msg(u, 6, 1)[0][0] == 1.0; r.fs = 1
        for ty in range(13):
            for on in (0, 1):
                if (ty, on) in ((2, 1), (1, 1)): continue
                r.set(u, ty, on)
                for k in (0, 60, 127, 200, 255): assert r.knob(u, k) == (k, {}), (ty, on, k)
        r.set(u, 2, 0, 0); r.knob(u, 200); r.set(u, on=1)
        assert r.knob(u, 200) == (127, {}) and r.knob(u, 203) == (127, {})
        for k in (204, 205, 0, 255, *range(256)):
            f, w = r.knob(u, k); rate, step = par(0, k // 2)
            assert f == 127 and (not w or (set(w) == {st + 4, st + 16} and near(w[st + 4], rate) and near(w[st + 16], step))), (k, w)
            assert near(r.msg(u, 6, 1)[0][3], step)
        assert near(r.msg(o, 6, 1)[0][3], par(0, 64)[1])                # per unit
        r.set(u, 1, 1); assert r.knob(u, 255) == (127, {})             # Echo + button on: the real knob reaches the feedback code ...
        assert set(r.knob(u, 240)[1]) == {B.DSP_FB + 72 * u}           # ... and sets the feedback
        r.set(u, 2, 0); assert r.knob(u, 240) == (127, {}) and r.knob(u, 120) == (120, {}) and r.knob(u, 240) == (240, {})
    print(f"crusher SH part: {len(CODE)} B blob, {len(SLOTS)} words redirected; types, knob, pick-up, 96 kHz, both units, together with the Echo feedback: OK")


def write_yaml():
    reason = ("Bit crusher in the Trans slot (unused flash after the Echo feedback): beat buttons choose the type, the PARAMETER knob with the Parameter button on sets the amount. Pointer wrappers in "
              "RAM, installed at start-up in normal mode only; inert until the mixer-ext installer calls flash 0xE2000. Needs the DSP part (tools/gen_dsp_crusher.py).")
    lines = ["name: crusher", "description: >", "  Bit crusher instead of Trans: SH part. Needs 204-echo-feedback, mixer-ext and the matching DSP package.",
             "  Runtime-patched in RAM in normal mode only; the update path is not touched.", "status: built, not flashed", "patches:",
             f"  - offset: {CR_FLASH:#x}", f'    expect: "{"ff" * len(CODE)}"', f'    new: "{bytes(CODE).hex()}"', f"    reason: {json.dumps(reason)}"]
    (ROOT / "patches/ext/205-crusher.yaml").write_text("\n".join(lines) + "\n")
    print("wrote patches/ext/205-crusher.yaml")


if __name__ == "__main__":
    check()
    print(f"blob @ flash {CR_FLASH:#x} -> RAM {CR_RAM:#x}..{CR_RAM + len(CODE):#x}")
    write_yaml()
