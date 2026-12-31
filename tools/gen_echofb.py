#!/usr/bin/env python3
"""Adjustable feedback for the Echo effect -> patches/ext/204-echo-feedback.yaml  (V29, 2026-12-31).

Reads Denon's image from firmware/original (not in the repo); the yaml holds only our own code.

FACTS [C = read in the code]
  - DSP: Echo core 0x1002D840, state struct 0x10018E40 + 72 * unit. It writes `input + F * last output` into the delay line; F is the float at +12 and is only read by the core.
  - SH: F is the first float of the Echo init message (type 0x84, bytes {unit, core 0, variant 1, 0}, builder 0x0C004B30 case 0x22), always 0.5. The later time
    messages (variant 0) do not carry it. So F can be set in the init message, and changed live by writing that one DSP word over the host port.
  - The PARAMETER knob (0..255, centre 127) and the Parameter ON/OFF button both end in the filter builder 0x0C0041E8(unit, knob), called through four pool literals that
    Filter Control already points at its own res_entry.

WHAT IT DOES (SH only, no DSP code change)
  Echo selected, Parameter button ON : the knob sets the feedback: left 0 %, centre 50 % (Denon's value), right 90 %. The Parameters filter is kept open (knob value 127).
  Echo selected, Parameter button OFF: the knob is the filter, as before; the feedback keeps its last value.
  Any other effect                   : as before.
  No jumps: after the button is switched ON the feedback stays until the knob has moved by 4 steps or more. After leaving feedback mode the filter stays open until the knob
  passes its centre. The feedback is remembered per unit until power off (start value 50 %), also when another effect was selected in between.
  Maximum 0.90: a signal that repeats exactly at the echo time can build up to 1 / (1 - F) = +20 dB (stock 0.5: +6 dB). Below 1.0 the loop always decays.
Install: blob at flash 0xE1000 (erased) -> RAM, called once from the mixer-ext installer after the EFX CUE gate (normal mode only); each word is rewritten only if it still
  holds the expected value.

usage: gen_echofb.py     build + check + write the yaml  (needs SH_ELF_BIN like gen_mixer_ext.py)
"""
import json
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import gen_efxgate as E  # noqa: E402

M, F, ORIG = E.M, E.F, E.ORIG
EF_FLASH = 0xE1000
EF_RAM = F.RES_RAM + (EF_FLASH - F.BLOB_FLASH)
TYPE, FLAG = M.TYPE, M.FLAG                      # per unit: effect type (1 = Echo); Parameter ON byte (stride 26)
COPY_SLOT, MSG_COPY = 0x0C004E5C, M.MSG_COPY     # message copier literal of cases 0x21 / 0x22 (Delay, Echo)
RES_ENTRY = F.SYM("res_entry")                   # Filter Control's filter entry, in the four slots when this installer runs
DSP_FB = 0x10018E40 + 12                         # + 72 * unit
HALF, FB_MAX = 0x3F000000, 0.90
LO, HI, MOVE = 124, 131, 4                       # centre zone (= 0.5) and the first movement that counts


def fb_of(k):
    if k < LO:
        return 0.5 * k / LO
    if k <= HI:
        return 0.5
    return 0.5 + (FB_MAX - 0.5) * (k - HI) / (255 - HI)


TAB = [struct.unpack(">I", struct.pack(">f", fb_of(k)))[0] for k in range(256)]
ASM = f"""
        .text
ef_start:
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
        mov     #5,r8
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
L_icf:  .long   {0x20000000 + EF_FLASH:#x} + icf - ef_start
L_src:  .long   {EF_FLASH:#x}
L_dstc: .long   {EF_RAM:#x}
L_dstu: .long   {EF_RAM + 0x20000000:#x}
L_nw:   .long   (blob_end - ef_start) / 4
L_unc:  .long   0x20000000
slots:  .long   {COPY_SLOT:#x}, {MSG_COPY:#x}, {EF_RAM:#x} + ef_copy - ef_start
{chr(10).join(f"        .long   {a:#x}, {RES_ENTRY:#x}, {EF_RAM:#x} + ef_flt - ef_start" for a in F.FILTER_SLOTS)}

ef_copy:                                ! message copier for Delay / Echo: r4 = data after the header {{unit, core, variant, 0}}, r5 = floats, r6 = count
        mov     r4,r1
        add     #-4,r1
        mov.b   @r1,r2                  ! unit
        add     #1,r1
        extu.b  r2,r2
        mov.b   @r1,r0                  ! core: 0 = Echo
        add     #1,r1
        tst     r0,r0
        bf      c_go
        mov.b   @r1,r0                  ! variant: 1 = init, the only message with the feedback
        cmp/eq  #1,r0
        bf      c_go
        mov     #1,r0
        cmp/hi  r0,r2
        bt      c_go
        mov.l   K_fb,r1
        shll2   r2
        add     r2,r1
        mov.l   @r1,r0
        mov.l   r0,@r5
c_go:   mov.l   K_copy,r1
        jmp     @r1
        nop

ef_flt:                                 ! r4 unit, r5 knob: in front of Filter Control's res_entry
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
f_s2:   mov.l   K_type,r1
        mov     r4,r0
        mov.b   @(r0,r1),r0
        cmp/eq  #1,r0
        bf      f_flt
        mov     #0,r0
        tst     r4,r4
        bt      f_u
        mov     #26,r0
f_u:    mov.l   K_flag,r1
        mov.b   @(r0,r1),r0
        tst     r0,r0
        bt      f_flt
        mov.l   K_hold,r1               ! ---- feedback mode
        add     r4,r1
        mov.b   r7,@r1                  ! the filter waits on this side of the centre afterwards
        mov.l   K_ref,r1
        mov     r4,r0
        shll2   r0
        add     r0,r1                   ! r1 -> reference position: -1 = just entered, 256 = the knob has the feedback, else position on entry
        mov.l   @r1,r2
        mov     #-1,r0
        cmp/eq  r0,r2
        bf      f_m
        mov.l   r6,@r1
        bra     f_open
        nop
f_m:    mov.l   K_256,r0
        cmp/eq  r0,r2
        bt      f_set
        mov     r6,r3
        sub     r2,r3
        add     #{MOVE - 1},r3
        mov     #{2 * MOVE - 2},r0
        cmp/hi  r0,r3                   ! moved by {MOVE} or more?
        bf      f_open
        mov.l   K_256,r0
        mov.l   r0,@r1
f_set:  mov.l   K_tab,r1
        mov     r6,r0
        shll2   r0
        add     r0,r1                   ! r1 -> table entry
        mov.l   @r1,r2
        mov.l   K_fb,r3
        mov     r4,r0
        shll2   r0
        add     r0,r3
        mov.l   @r3,r0
        cmp/eq  r0,r2                   ! unchanged: no write
        bt      f_open
        mov.l   r2,@r3
        sts.l   pr,@-r15
        mov.l   r4,@-r15
        mov.l   r11,@-r15
        mov     r3,r5                   ! source word
        mov     r4,r0
        mov.l   K_dsp,r4
        tst     r0,r0
        bt      f_w
        add     #72,r4
f_w:    mov     #4,r6
        stc     sr,r11
        mov     r11,r0
        or      #0xF0,r0
        ldc     r0,sr
        mov.l   K_wr,r1
        jsr     @r1
        nop
        ldc     r11,sr
        mov.l   @r15+,r11
        mov.l   @r15+,r4
        lds.l   @r15+,pr
f_open: mov     #127,r5
f_go:   mov.l   K_res,r1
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
        cmp/eq  r0,r7                   ! still on the side where feedback mode left the knob: filter stays open
        bt      f_open
        mov     #0,r0
        mov.b   r0,@r1
        bra     f_go
        nop
        .align  2
K_fb:   .long   {EF_RAM:#x} + fbv - ef_start
K_ref:  .long   {EF_RAM:#x} + ref - ef_start
K_hold: .long   {EF_RAM:#x} + hold - ef_start
K_tab:  .long   {EF_RAM:#x} + tab - ef_start
K_copy: .long   {MSG_COPY:#x}
K_res:  .long   {RES_ENTRY:#x}
K_type: .long   {TYPE:#x}
K_flag: .long   {FLAG:#x}
K_dsp:  .long   {DSP_FB:#x}
K_wr:   .long   {F.UHPI_WRITE:#x}
K_hi:   .long   {HI}
K_256:  .long   256
fbv:    .long   {HALF:#x}, {HALF:#x}
ref:    .long   -1, -1
hold:   .byte   0, 0, 0, 0
tab:
{chr(10).join("        .long   " + ", ".join(f"{v:#x}" for v in TAB[i:i + 8]) for i in range(0, 256, 8))}
        .align  4
blob_end:
"""
CODE, SYMS = F.assemble(ASM)
SYM = lambda n: EF_RAM + SYMS[n] - SYMS["ef_start"]
SLOTS = [(COPY_SLOT, MSG_COPY, SYM("ef_copy"))] + [(a, RES_ENTRY, SYM("ef_flt")) for a in F.FILTER_SLOTS]
assert len(CODE) % 16 == 0 and SYMS["blob_end"] == len(CODE)
assert set(ORIG[EF_FLASH:EF_FLASH + len(CODE)]) == {0xFF} and E.EG_FLASH + len(E.CODE) <= EF_FLASH and EF_FLASH + len(CODE) <= 0x100000
assert F.STAGE_LO <= EF_RAM and EF_RAM + len(CODE) <= F.STAGE_HI
assert F.delay_slots_are_nops(CODE[:SYMS["C_ccr1"]], EF_RAM) is None
assert F.delay_slots_are_nops(CODE[SYMS["ef_copy"]:SYMS["K_fb"]], SYM("ef_copy")) is None
assert F.be32(ORIG, F.fl(COPY_SLOT)) == MSG_COPY and all(F.be32(ORIG, F.fl(a)) == F.FILTER_FN for a in F.FILTER_SLOTS)
assert not ({a for a, *_ in M.CODE_SLOTS} | {a for a, *_ in M.DATA_SL} | {a for a, *_ in E.SLOTS}) & {a for a, *_ in SLOTS}
RETA, STK = 0x0C123456, 0x0C700000


class Rig:
    """our code in the emulator; Denon's copier, UHPI write and Filter Control's res_entry are recorded"""

    def __init__(s, slots_from=None):
        img = M.image()
        s.mem = F.mem_of(img)
        s.mem.update({0x20000000 + a: img[a] for a in range(EF_FLASH, EF_FLASH + len(CODE))})
        s.mem.update({M.CCR1 + k: b for k, b in enumerate(struct.pack(">I", 0x101))})
        for a in F.FILTER_SLOTS:
            E.put(s.mem, a, struct.pack(">I", RES_ENTRY if slots_from is None else slots_from))
        s.log = []

    def go(s, pc, **regs):
        def rec(name):
            def f(e):
                s.log.append((name, e.r[4], e.rd(e.r[5], 4) if name != "filter" else e.r[5], e.r[6], (e.sr >> 4) & 15))
                e.clob()
            return f
        e = E.EmuG(s.mem, None, {MSG_COPY: rec("copy"), F.UHPI_WRITE: rec("uhpi"), RES_ENTRY: rec("filter")})
        e.r = [0x22220000 + k for k in range(16)]
        e.r[15], e.pr = STK, RETA
        for k, v in regs.items():
            e.r[int(k[1:])] = v
        keep = list(e.r)
        assert e.run(pc, {RETA}) == RETA and e.r[8:16] == keep[8:16] and (e.sr >> 4) & 15 == 0
        s.mem = e.m
        return e

    def knob(s, u, k):
        s.log.clear()
        s.go(F.be32(bytes(s.mem[F.FILTER_SLOTS[0] + j] for j in range(4)), 0), r4=u, r5=k)
        assert s.log[-1][0] == "filter" and s.log[-1][1] == u and len(s.log) <= 2
        w = [x for x in s.log if x[0] == "uhpi"]
        assert all(x[1] == DSP_FB + 72 * u and x[3] == 4 and x[4] == 15 for x in w)
        return s.log[-1][2], (struct.unpack(">f", struct.pack(">I", w[0][2]))[0] if w else None)

    def set(s, u, ty=None, on=None):
        if ty is not None: s.mem[TYPE + u] = ty
        if on is not None: s.mem[FLAG + 26 * u] = on

    def init_msg(s, u, core, variant, first=HALF):
        d, f = 0x0C701004, 0x0C702000
        E.put(s.mem, d - 4, bytes([u, core, variant, 0])); E.put(s.mem, f, struct.pack(">3I", first, 0x43960000, 0x3F800000))
        s.log.clear(); s.go(F.be32(bytes(s.mem[COPY_SLOT + j] for j in range(4)), 0), r4=d, r5=f, r6=3)
        assert len(s.log) == 1 and s.log[0][0:2] == ("copy", d) and s.log[0][3] == 3
        assert bytes(s.mem[f + 4 + j] for j in range(8)) == struct.pack(">2I", 0x43960000, 0x3F800000)
        return struct.unpack(">f", struct.pack(">I", s.log[0][2]))[0]


def check():
    near = lambda a, b: a is not None and abs(a - b) < 1e-6
    assert near(fb_of(0), 0) and fb_of(127) == 0.5 and near(fb_of(255), FB_MAX) and all(fb_of(k) <= fb_of(k + 1) for k in range(255))
    r = Rig(slots_from=F.FILTER_FN)                                    # Filter Control not installed: the filter slots are left alone
    r.go(EF_FLASH)
    assert all(F.be32(bytes(r.mem[a + j] for j in range(4)), 0) == F.FILTER_FN for a in F.FILTER_SLOTS)
    for u in (0, 1):
        r = Rig(); r.go(EF_FLASH)
        assert bytes(r.mem[EF_RAM + k] for k in range(len(CODE))) == CODE
        for a, _, n in SLOTS:
            assert F.be32(bytes(r.mem[a + j] for j in range(4)), 0) == n and F.be32(bytes(r.mem[a + 0x20000000 + j] for j in range(4)), 0) == n
        o = 1 - u
        r.set(o, 1, 0)
        assert r.init_msg(u, 0, 1) == 0.5                              # untouched: Denon's init message
        for ty in range(13):                                           # every other effect, and Echo with the button off: the knob goes straight through
            for on in ((0, 1) if ty != 1 else (0,)):
                r.set(u, ty, on)
                for k in (0, 60, 124, 127, 131, 200, 255):
                    assert r.knob(u, k) == (k, None), (ty, on, k)
        r.set(u, 1, 0); r.knob(u, 200); r.set(u, on=1)                 # button ON with the knob at 200: feedback stays, filter opens
        assert r.knob(u, 200) == (127, None) and r.knob(u, 202) == (127, None) and r.knob(u, 197) == (127, None)
        assert r.init_msg(u, 0, 1) == 0.5
        k, v = r.knob(u, 204); assert k == 127 and near(v, fb_of(204))
        k, v = r.knob(u, 205); assert k == 127 and near(v, fb_of(205))
        assert r.knob(u, 205) == (127, None)
        for q in range(256):
            k, v = r.knob(u, q)
            assert k == 127 and (v is None or near(v, fb_of(q))) and near(r.init_msg(u, 0, 1), fb_of(q))
        assert near(r.init_msg(u, 0, 1), 0.9) and r.init_msg(o, 0, 1) == 0.5          # per unit
        assert r.init_msg(u, 2, 1, 0) == 0 and r.init_msg(u, 0, 0) == 0.5             # Delay init and Echo time messages untouched
        r.set(u, on=0)                                                 # button OFF with the knob far right: filter stays open until the centre
        assert r.knob(u, 255) == (127, None) and r.knob(u, 140) == (127, None)
        r.set(u, ty=4); assert r.knob(u, 180) == (127, None)           # also after changing the effect
        assert r.knob(u, 128) == (128, None) and r.knob(u, 180) == (180, None)
        assert near(r.init_msg(u, 0, 1), 0.9)                          # Echo again later: the feedback is remembered
        r.set(u, 1, 1); r.knob(u, 180); r.knob(u, 60); r.set(u, on=0)
        assert r.knob(u, 60) == (127, None) and r.knob(u, 140) == (140, None)         # a fast turn across the centre releases it too
        for q in (0, 127, 255):
            assert r.knob(o, q) == (q, None)
    print(f"echo feedback: {len(CODE)} B blob, 5 words redirected; knob, button, pickup, init message, both units: OK")


def write_yaml():
    reason = ("Adjustable Echo feedback (unused flash after the EFX CUE gate): with Echo selected and the Parameter button on, the PARAMETER knob sets the feedback (0 / 50 / 90 % at left / "
              "centre / right) instead of the filter. Pointer wrappers in RAM, installed at start-up in normal mode only; inert until the mixer-ext installer calls flash 0xE1000.")
    lines = ["name: echo-feedback", "description: >", "  Echo feedback on the PARAMETER knob while the Parameter button is on. Needs Filter Control and mixer-ext (its installer must call 0xE1000).",
             "  Runtime-patched in RAM in normal mode only; the update path is not touched.", "status: built, not flashed", "patches:",
             f"  - offset: {EF_FLASH:#x}", f'    expect: "{"ff" * len(CODE)}"', f'    new: "{bytes(CODE).hex()}"', f"    reason: {json.dumps(reason)}"]
    (ROOT / "patches/ext/204-echo-feedback.yaml").write_text("\n".join(lines) + "\n")
    print("wrote patches/ext/204-echo-feedback.yaml")


if __name__ == "__main__":
    check()
    print(f"blob @ flash {EF_FLASH:#x} -> RAM {EF_RAM:#x}..{EF_RAM + len(CODE):#x}")
    write_yaml()
