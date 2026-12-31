#!/usr/bin/env python3
"""EFX CUE for Echo and Reverb with the effect OFF -> patches/ext/203-efx-cue-gate.yaml  (V27 2026-12-09, rewritten for V28 2026-12-30).

Reads Denon's image from firmware/original (not in the repo); the yaml holds only our own code plus four 32-bit words of RAM patches applied at start-up.

WHY ECHO / REVERB WERE SILENT [C = read in the SH code]
  1) The EFX CUE button handler (0x0C03BD26) refuses the press: type 1 (Echo) or 6 (Reverb) and EFFECT ON = 0 -> it calls 0x0C010BD4 (refused) and returns.
     The cue byte is never set and event 29 is never posted, so nothing downstream (V27's gate included) ever saw the press.
  2) The effect-select handler clears a cue that is on when the new type is Echo/Reverb and the unit is OFF (0x0C03C870.. unit 1 path, 0x0C03CA02.. unit 2 path).
  3) Even with the cue on, OFF closes the send into Echo/Reverb and leaves the output open to the master (tails), so the cue would hear silence.
  EFFECT OFF itself also drops the cue of an Echo/Reverb unit (0x0C03CD12). That one is KEPT: the tail then rings out on the master as before; press EFX CUE again to pre-listen.

WHAT THIS DOES (SH only, no DSP change)
  - The three refusals above are removed: `tst r2,r2` / `cmp/eq #1,r0` -> `clrt`, so the branch that follows takes the path of every other effect type.
  - While a unit is Echo/Reverb, OFF and cued, Denon's message builders see type 0 (Delay). The messages are then byte for byte those of a Delay that is OFF and cued,
    a state that works on the unit: channel dry path open, effect fed, effect output closed to the master, cue on. (V27 made the unit look ON instead; with the output
    closed that would also have closed the channel's dry path to the master.)
  - After the cue is released the send closes again, and the output stays closed to the master until the effect is switched ON (latch per unit), so what was fed for the
    cue does not ring out on the master.
  - An EFX CUE press only makes Denon send message 0x81, so the event-29 call is wrapped to re-send the routing (channels, master INS, mic INS) of that unit too.
  How: pointer wrappers around the builders. With interrupts masked (microseconds) the TYPE byte is set to 0, Denon's builder runs, the byte is put back.
  Not covered: builder 0x24 is also called directly (bsr) in 0x0C001B7C (all channels, after a settings change) and 0x0C00218E (start-up): such a rebuild while an
  Echo/Reverb cue is held drops the feed until the next cue press [H, untested].
Install: blob at flash 0xE0000 (erased) -> RAM; called once from the mixer-ext installer after the display extension (normal mode only); each word is rewritten only if it
  still holds Denon's value. Needs Filter Control (same hook chain as the other extensions).
[C] the effect cores produce output when fed while OFF: V28 confirmed on the mixer by the owner (2026-12-31). Full story: docs/efx-cue.md

usage: gen_efxgate.py     build + check + write patches/ext/203-efx-cue-gate.yaml  (needs SH_ELF_BIN like gen_mixer_ext.py)
"""
import inspect
import json
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import gen_mixer_ext as M  # noqa: E402

F = M.F
ORIG = F.ORIG
EG_FLASH = 0xE0000
EG_RAM = F.RES_RAM + (EG_FLASH - F.BLOB_FLASH)
CCR1, CCR1_ICF, CCR1_OCF = M.CCR1, M.CCR1_ICF, M.CCR1_OCF

TYPE, ON0, CUE0 = 0x0C51AF00, 0x0C51AEE0, 0x0C51AEC8       # per unit: TYPE[u]; +26*u: EFFECT ON (+0x18), EFX CUE (+0)
CH = 0x0C51AD94                                             # channel struct (stride 34): byte 21 + u = channel sends to unit u
SEND0, MIC0, MST0 = CH + 21, CH + 143, CH + 154             # MIC0[u] / MST0[u]: unit u is the mic / master insert
EV29 = 0x0C0014A0                                           # literal of builder 0x81 used by the EFX CUE event handler (0x0C001370)
# builder: (address, "latch" builders also look at the latch, literals)
BUILDERS = {
    "w81": (0x0C003C22, 1, (0x0C001710, 0x0C00196C, 0x0C001D1C, 0x0C006678, 0x0C00680C, 0x0C006A6C)),                 # unit output -> master / cue
    "w41": (0x0C003044, 1, (0x0C0014AC, 0x0C00170C, 0x0C001994, 0x0C001B20, 0x0C006684, 0x0C006808, 0x0C006A94)),     # insert return
    "w24a": (0x0C002998, 0, (0x0C001224, 0x0C001704, 0x0C00198C, 0x0C006664, 0x0C0067FC, 0x0C006A8C)),                # channel -> unit
    "w24b": (0x0C002AF8, 0, (0x0C000F84, 0x0C001998)),
    "w33a": (0x0C002D44, 0, (0x0C000F38, 0x0C001714, 0x0C001980, 0x0C001AFC, 0x0C006A90)),                            # mic -> unit
    "w33b": (0x0C002E38, 0, (0x0C000F74, 0x0C001990)),
    "w33c": (0x0C002F4C, 0, (0x0C0016F8, 0x0C0066D0)),
    "w52a": (0x0C003474, 0, (0x0C000F44, 0x0C0014A8, 0x0C001718, 0x0C001984, 0x0C001AF8, 0x0C001D18, 0x0C006668, 0x0C006820, 0x0C006A98)),   # master -> unit
    "w52b": (0x0C003598, 0, (0x0C0016FC, 0x0C0066D4)),
}
B81 = BUILDERS["w81"][0]
CLRT = 0x0008
# (word address, Denon's word, new word): the test in front of a `bf` becomes `clrt`, so the branch is always taken
CODE_WORDS = [
    (0x0C03BDB4, 0x22288B06, CLRT << 16 | 0x8B06),          # EFX CUE button: tst r2,r2 (EFFECT ON?) ; bf <accept the press>
    (0x0C03C884, 0x88018B24, CLRT << 16 | 0x8B24),          # effect select, first path: cmp/eq #1,r0 (cue on?) ; bf <leave the cue alone>
    (0x0C03CA14, 0x004C8801, 0x004C0000 | CLRT),            # effect select, second path: mov.b @(r0,r4),r0 ; cmp/eq #1,r0
]

ASM = f"""
        .text
eg_start:
eg_install:                             ! called from the mixer-ext installer (normal mode only); keeps r8..r15 and pr
        sts.l   pr,@-r15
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
        mov.l   L_slots,r9              ! (address, Denon's value, new value): rewrite only if the word still holds Denon's value
        mov     #(slots_end - slots) / 12,r8
ps:     mov.l   @r9+,r3
        mov.l   @r9+,r10
        mov.l   @r9+,r2
        mov.l   @r3,r0
        cmp/eq  r10,r0
        bf      nx
        mov.l   L_unc,r1
        or      r3,r1
        mov.l   r2,@r1                  ! uncached alias first, then the cached word
        mov.l   r2,@r3
nx:     dt      r8
        bf      ps
        mov.l   L_icf,r1                ! code was just written: invalidate the I-cache (run from the uncached flash mirror)
        jsr     @r1
        nop
        mov.l   @r15+,r10
        mov.l   @r15+,r9
        mov.l   @r15+,r8
        lds.l   @r15+,pr
        rts
        nop
icf:                                    ! CCR1 |= ICF (OCF kept 0); same routine as the other installers
        mov.l   C_ccr1,r1
        mov.l   @r1,r0
        mov     #{CCR1_OCF},r2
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
C_ccr1: .long   {CCR1:#x}
C_icf:  .long   {CCR1_ICF:#x}
L_icf:  .long   {0x20000000 + EG_FLASH:#x} + icf - eg_start
L_src:  .long   {EG_FLASH:#x}
L_dstc: .long   {EG_RAM:#x}
L_dstu: .long   {EG_RAM + 0x20000000:#x}
L_nw:   .long   (blob_end - eg_start) / 4
L_unc:  .long   0x20000000
L_slots: .long  {EG_RAM:#x} + slots - eg_start

look:                                   ! r1 = unit (0/1), r10 = 1: also honour the latch -> r0 = 1 if Denon's builder must see "Delay"; keeps r1, clobbers r0, r2, r3
        mov.l   K_tp,r2
        add     r1,r2
        mov.b   @r2,r0
        cmp/eq  #1,r0
        bt      lk_t
        cmp/eq  #6,r0
        bf      lk_c
lk_t:   mov     #0,r0
        tst     r1,r1
        bt      lk_a
        mov     #26,r0
lk_a:   mov.l   K_on,r2
        mov.b   @(r0,r2),r3
        tst     r3,r3
        bf      lk_c                    ! effect ON: Denon's own state
        mov.l   K_cue,r2
        mov.b   @(r0,r2),r3
        tst     r3,r3
        bt      lk_l
        mov     #1,r0                   ! Echo/Reverb, OFF, cued
        tst     r10,r10
        bt      lk_r
        mov.l   K_lat,r2
        add     r1,r2
        mov.b   r0,@r2                  ! latch: the output stays closed to the master until the effect is switched ON
lk_r:   rts
        nop
lk_l:   mov     #0,r0                   ! OFF, not cued: closed only if it was cued since it was last ON
        tst     r10,r10
        bt      lk_r
        mov.l   K_lat,r2
        add     r1,r2
        mov.b   @r2,r0
        rts
        nop
lk_c:   mov     #0,r0
        tst     r10,r10
        bt      lk_r
        mov.l   K_lat,r2
        add     r1,r2
        mov.b   r0,@r2                  ! ON or another type: latch off
        rts
        nop

w24a:   mov.l   T_w24a,r1
        bra     w_c
        nop
w24b:   mov.l   T_w24b,r1
        bra     w_c
        nop
w33a:   mov.l   T_w33a,r1
        bra     w_c
        nop
w33b:   mov.l   T_w33b,r1
        bra     w_c
        nop
w33c:   mov.l   T_w33c,r1
        bra     w_c
        nop
w52a:   mov.l   T_w52a,r1
        bra     w_c
        nop
w52b:   mov.l   T_w52b,r1
w_c:    mov     #0,r0
        bra     w_go
        nop
w41:    mov.l   T_w41,r1
        bra     w_l
        nop
w81:    mov.l   T_w81,r1
w_l:    mov     #1,r0
w_go:                                   ! r1 = Denon's builder, r0 = latch mode, r4 / r5 = the builder's arguments
        sts.l   pr,@-r15
        mov.l   r8,@-r15
        mov.l   r9,@-r15
        mov.l   r10,@-r15
        mov.l   r11,@-r15
        mov     r1,r11
        mov     r0,r10
        stc     sr,r9
        mov     r9,r0
        or      #240,r0
        ldc     r0,sr                   ! interrupts masked while a TYPE byte is changed
        mov.l   K_tp,r2
        mov.l   @r2,r8                  ! both TYPE bytes (and the two after them, which nobody changes while masked)
        mov     #0,r1
        bsr     look
        nop
        tst     r0,r0
        bt      w_1
        mov.l   K_tp,r2
        mov     #0,r0
        mov.b   r0,@r2
w_1:    mov     #1,r1
        bsr     look
        nop
        tst     r0,r0
        bt      w_2
        mov.l   K_tp,r2
        add     #1,r2
        mov     #0,r0
        mov.b   r0,@r2
w_2:    jsr     @r11
        nop
        mov.l   K_tp,r2
        mov.l   r8,@r2
        ldc     r9,sr
        mov.l   @r15+,r11
        mov.l   @r15+,r10
        mov.l   @r15+,r9
        mov.l   @r15+,r8
        lds.l   @r15+,pr
        rts
        nop

w29:                                    ! EFX CUE event (r4 = unit): message 0x81, then for Echo/Reverb OFF the routing messages of everything that feeds the unit
        sts.l   pr,@-r15
        mov.l   r8,@-r15
        mov.l   r9,@-r15
        mov.l   r10,@-r15
        extu.b  r4,r10
        bsr     w81
        nop
        mov     #1,r0
        cmp/hi  r0,r10
        bt      e_x
        mov.l   K_tp,r2
        add     r10,r2
        mov.b   @r2,r0
        cmp/eq  #1,r0
        bt      e_t
        cmp/eq  #6,r0
        bf      e_x
e_t:    mov     #0,r0
        tst     r10,r10
        bt      e_a
        mov     #26,r0
e_a:    mov.l   K_on,r2
        mov.b   @(r0,r2),r3
        tst     r3,r3
        bf      e_x
        mov     #0,r8                   ! channel
        mov.l   K_chn,r9
        add     r10,r9
e_l:    mov.b   @r9,r0
        tst     r0,r0
        bt      e_n
        mov     r8,r4
        bsr     w24a
        nop
e_n:    add     #1,r8
        add     #34,r9
        mov     r8,r0
        cmp/eq  #4,r0
        bf      e_l
        mov.l   K_mst,r2                ! same order as Denon's EFFECT ON/OFF handler: insert return, then the feed
        add     r10,r2
        mov.b   @r2,r0
        tst     r0,r0
        bt      e_m
        mov     r10,r4
        mov     #0,r5
        bsr     w41
        nop
        bsr     w52a
        nop
        bra     e_x
        nop
e_m:    mov.l   K_mic,r2
        add     r10,r2
        mov.b   @r2,r0
        tst     r0,r0
        bt      e_x
        mov     r10,r4
        mov     #1,r5
        bsr     w41
        nop
        bsr     w33a
        nop
e_x:    mov.l   @r15+,r10
        mov.l   @r15+,r9
        mov.l   @r15+,r8
        lds.l   @r15+,pr
        rts
        nop
        .align  2
K_tp:   .long   {TYPE:#x}
K_on:   .long   {ON0:#x}
K_cue:  .long   {CUE0:#x}
K_chn:  .long   {SEND0:#x}
K_mst:  .long   {MST0:#x}
K_mic:  .long   {MIC0:#x}
K_lat:  .long   {EG_RAM:#x} + eg_lat - eg_start
{chr(10).join(f"T_{n}: .long   {b[0]:#x}" for n, b in BUILDERS.items())}
eg_lat: .byte   0, 0, 0, 0              ! per unit: cued while OFF since it was last ON
slots:
        .long   {EV29:#x}, {B81:#x}, {EG_RAM:#x} + w29 - eg_start
{chr(10).join(f"        .long   {a:#x}, {b[0]:#x}, {EG_RAM:#x} + {n} - eg_start" for n, b in BUILDERS.items() for a in b[2])}
{chr(10).join(f"        .long   {a:#x}, {o:#x}, {n:#x}" for a, o, n in CODE_WORDS)}
slots_end:
        .align  4
blob_end:
"""
CODE, SYMS = F.assemble(ASM)
assert len(CODE) % 16 == 0 and SYMS["blob_end"] == len(CODE), (len(CODE), SYMS["blob_end"])
SYM = lambda n: EG_RAM + SYMS[n] - SYMS["eg_start"]
SLOTS = [(EV29, B81, SYM("w29"))] + [(a, b[0], SYM(n)) for n, b in BUILDERS.items() for a in b[2]] + CODE_WORDS
assert len({a for a, _, _ in SLOTS}) == len(SLOTS) == (SYMS["slots_end"] - SYMS["slots"]) // 12 < 128


def w16(ram):
    return struct.unpack(">H", ORIG[F.fl(ram):F.fl(ram) + 2])[0]


def loads(lit):
    """pc of the mov.l @(disp,pc),rn instructions that read the pool literal at lit"""
    return [pc for pc in range(lit - 1020, lit, 2) if w16(pc) & 0xF000 == 0xD000 and ((pc + 4) & ~3) + (w16(pc) & 0xFF) * 4 == lit]


assert set(ORIG[EG_FLASH:EG_FLASH + len(CODE)]) == {0xFF} and EG_FLASH >= 0xDFC00 + 0x400 and EG_FLASH + len(CODE) <= 0x100000
assert F.STAGE_LO <= EG_RAM and EG_RAM + len(CODE) <= F.STAGE_HI
assert F.delay_slots_are_nops(CODE[:SYMS["C_ccr1"]], EG_RAM) is None
assert F.delay_slots_are_nops(CODE[SYMS["look"]:SYMS["K_tp"]], SYM("look")) is None
_other = {a for a, *_ in M.CODE_SLOTS} | {a for a, *_ in M.DATA_SL}
assert not _other & {a for a, _, _ in SLOTS}, "a word is also patched by the mixer extension"
import guard_update_path as G  # noqa: E402
_rs = G.load_ranges()
PROT = [hex(a) for a, _, _ in SLOTS if any(s <= F.fl(a) < e for s, e in _rs)]
RETA, STK = 0x0C123456, 0x0C700000

# Emulator for the installer: Filter Control's (nop delay slots only), plus what the mixer extension's emulator adds
_src = inspect.getsource(F.Emu).replace("class Emu:", "class EmuG(F.Emu):", 1).replace("""            else:
                raise Stop(("unimplemented\"""", M._extra, 1)
_ns = dict(F.__dict__)
_ns["F"] = F
exec(compile(_src, "EmuG", "exec"), _ns)
EmuG = _ns["EmuG"]


class Sh:
    """Small SH-2A interpreter WITH delay slots, enough to run Denon's own button handler, event handler and message builders together with our wrappers.
    stubs: address -> function(self); an unknown opcode raises."""

    def __init__(s, mem, stubs):
        s.m, s.stubs = mem, stubs
        s.r, s.pr, s.sr, s.t, s.mach, s.macl = [0x22220000 + k for k in range(16)], RETA, 0, 0, 0x1111, 0x2222
        s.r[15], s.masked_type_writes = STK, True

    def rd(s, a, n):
        return int.from_bytes(bytes(s.m[a + k] for k in range(n)), "big")

    def rds(s, a, n):
        v = s.rd(a, n)
        return (v - (1 << 8 * n) if v >> (8 * n - 1) else v) & 0xFFFFFFFF

    def wr(s, a, v, n):
        if TYPE <= a < TYPE + 4 and (s.sr >> 4) & 0xF != 0xF:
            s.masked_type_writes = False
        for k in range(n):
            s.m[a + k] = (v >> (8 * (n - 1 - k))) & 0xFF

    def one(s, pc):
        """run the instruction at pc; returns (length, branch target or None, delayed?)"""
        r, U = s.r, 0xFFFFFFFF
        hw = s.rd(pc, 2)
        o, n, m, x = hw >> 12, hw >> 8 & 15, hw >> 4 & 15, hw & 15
        i8 = hw & 255
        si = i8 - 256 if i8 > 127 else i8
        sg = lambda v: v - (1 << 32) if v >> 31 else v
        if o == 0:
            if hw == 9: return 2, None, 0
            if hw == 8: s.t = 0; return 2, None, 0
            if hw == 0xB: return 2, s.pr, 1
            if hw == 0x6B: return 2, s.pr, 0                                           # rts/n
            if i8 == 0x02: r[n] = s.sr & ~1 | s.t; return 2, None, 0
            if i8 == 0x0A: r[n] = s.mach; return 2, None, 0
            if i8 == 0x1A: r[n] = s.macl; return 2, None, 0
            if i8 == 0x39: r[n] = 1 - s.t; return 2, None, 0                           # movrt
            if x == 0:                                                                # movi20
                v = m << 16 | s.rd(pc + 2, 2)
                r[n] = (v - (1 << 20) if v >> 19 else v) & U; return 4, None, 0
            if x in (4, 5, 6): s.wr((r[0] + r[n]) & U, r[m], 1 << (x - 4)); return 2, None, 0
            if x in (12, 13, 14): r[n] = s.rds((r[0] + r[m]) & U, 1 << (x - 12)); return 2, None, 0
        if hw & 0xF0FF == 0x007B: r[0] = r[n]; return 2, s.pr, 0                         # rtv/n rn
        if o == 1: s.wr(r[n] + 4 * x, r[m], 4); return 2, None, 0
        if o == 2:
            if x < 3: s.wr(r[n], r[m], 1 << x); return 2, None, 0
            if 4 <= x < 7: v = r[m]; r[n] = (r[n] - (1 << (x - 4))) & U; s.wr(r[n], v, 1 << (x - 4)); return 2, None, 0
            if x == 8: s.t = int(r[n] & r[m] == 0); return 2, None, 0
            if x == 9: r[n] &= r[m]; return 2, None, 0
            if x == 11: r[n] |= r[m]; return 2, None, 0
        if o == 3:
            if x == 1:                                                                # 32-bit mov.b / movu.b @(disp12,rm),rn
                w2 = s.rd(pc + 2, 2); d = w2 & 0xFFF; k = w2 >> 12
                if k == 4: r[n] = s.rds(r[m] + d, 1); return 4, None, 0
                if k == 8: r[n] = s.rd(r[m] + d, 1); return 4, None, 0
            if x == 0: s.t = int(r[n] == r[m]); return 2, None, 0
            if x == 2: s.t = int(r[n] >= r[m]); return 2, None, 0
            if x == 3: s.t = int(sg(r[n]) >= sg(r[m])); return 2, None, 0
            if x == 6: s.t = int(r[n] > r[m]); return 2, None, 0
            if x == 7: s.t = int(sg(r[n]) > sg(r[m])); return 2, None, 0
            if x == 8: r[n] = (r[n] - r[m]) & U; return 2, None, 0
            if x == 12: r[n] = (r[n] + r[m]) & U; return 2, None, 0
            if x == 13:
                p = sg(r[n]) * sg(r[m]); s.mach, s.macl = p >> 32 & U, p & U; return 2, None, 0
        if o == 4:
            if i8 == 0x0B: s.pr = pc + 4; return 2, r[n], 1
            if i8 == 0x4B: s.pr = pc + 2; return 2, r[n], 0                              # jsr/n
            if i8 == 0x2B: return 2, r[n], 1
            if i8 == 0x80: r[n] = r[n] * r[0] & U; return 2, None, 0                    # mulr
            if i8 == 0xF0:                                                             # movmu.l rn,@-r15 : pr, r14 .. rn
                for v in [s.pr] + [r[k] for k in range(14, n - 1, -1)]:
                    r[15] -= 4; s.wr(r[15], v, 4)
                return 2, None, 0
            if i8 == 0xF4:
                for k in range(n, 15): r[k] = s.rd(r[15], 4); r[15] += 4
                s.pr = s.rd(r[15], 4); r[15] += 4; return 2, None, 0
            if i8 in (0x02, 0x12, 0x22): v = {0x02: s.mach, 0x12: s.macl, 0x22: s.pr}[i8]; r[n] -= 4; s.wr(r[n], v, 4); return 2, None, 0
            if i8 in (0x06, 0x16, 0x26):
                v = s.rd(r[n], 4); r[n] += 4
                if i8 == 0x06: s.mach = v
                elif i8 == 0x16: s.macl = v
                else: s.pr = v
                return 2, None, 0
            if i8 == 0x00: s.t = r[n] >> 31; r[n] = r[n] << 1 & U; return 2, None, 0
            if i8 == 0x04: s.t = r[n] >> 31; r[n] = (r[n] << 1 | s.t) & U; return 2, None, 0
            if i8 == 0x21: s.t = r[n] & 1; r[n] = sg(r[n]) >> 1 & U; return 2, None, 0
            if i8 == 0x08: r[n] = r[n] << 2 & U; return 2, None, 0
            if i8 == 0x18: r[n] = r[n] << 8 & U; return 2, None, 0
            if i8 == 0x10: r[n] = (r[n] - 1) & U; s.t = int(r[n] == 0); return 2, None, 0
            if i8 == 0x0E: s.sr = r[n] & ~1; s.t = r[n] & 1; return 2, None, 0
        if o == 5: r[n] = s.rd(r[m] + 4 * x, 4); return 2, None, 0
        if o == 6:
            if x < 3: r[n] = s.rds(r[m], 1 << x); return 2, None, 0
            if x == 3: r[n] = r[m]; return 2, None, 0
            if 4 <= x < 7:
                v = s.rds(r[m], 1 << (x - 4)); r[m] = (r[m] + (1 << (x - 4))) & U; r[n] = v; return 2, None, 0
            if x == 12: r[n] = r[m] & 0xFF; return 2, None, 0
            if x == 13: r[n] = r[m] & 0xFFFF; return 2, None, 0
        if o == 7: r[n] = (r[n] + si) & U; return 2, None, 0
        if o == 8:
            if n == 0: s.wr(r[m] + x, r[0], 1); return 2, None, 0
            if n == 4: r[0] = s.rds(r[m] + x, 1); return 2, None, 0
            if n == 6: r[m] = (r[m] | 1 << (x & 7) if x & 8 else r[m] & ~(1 << (x & 7))) & U; return 2, None, 0      # bset / bclr #imm,rn
            if n == 7:                                                               # bld / bst #imm,rn
                if x & 8: s.t = r[m] >> (x & 7) & 1
                else: r[m] = r[m] & ~(1 << x) | s.t << x
                return 2, None, 0
            if n == 8: s.t = int(r[0] == si & U); return 2, None, 0
            if n in (9, 11, 13, 15):
                take = s.t == (1 if n in (9, 13) else 0)
                return 2, (pc + 4 + 2 * si if take else None), int(n in (13, 15))
        if o in (10, 11):
            d = hw & 0xFFF; d -= 4096 if d > 2047 else 0
            if o == 11: s.pr = pc + 4
            return 2, pc + 4 + 2 * d, 1
        if o == 12 and n == 9: r[0] &= i8; return 2, None, 0
        if o == 12 and n == 11: r[0] |= i8; return 2, None, 0
        if o == 13: r[n] = s.rd(((pc + 4) & ~3) + 4 * i8, 4); return 2, None, 0
        if o == 14: r[n] = si & U; return 2, None, 0
        raise AssertionError(f"opcode {hw:04x} at {pc:#x}")

    def call(s, pc, r4=0, r5=0):
        s.r[4], s.r[5], s.pr = r4, r5, RETA
        keep = s.r[8:16]
        for _ in range(20000):
            if pc == RETA:
                assert s.r[8:16] == keep and (s.sr >> 4) & 0xF == 0, "registers or interrupt mask not restored"
                return
            if pc in s.stubs:
                s.stubs[pc](s)
                for k in range(1, 8): s.r[k] = 0xDEAD0000 + k
                pc = s.pr; continue
            ln, tgt, dly = s.one(pc)
            if tgt is not None:
                if dly:
                    l2, t2, _ = s.one(pc + 2); assert t2 is None and l2 == 2
                pc = tgt
            else:
                pc += ln
        raise AssertionError("no return")


def image():
    img = bytearray(M.image())
    img[EG_FLASH:EG_FLASH + len(CODE)] = CODE
    return img


def put(m, a, b):
    m.update({a + k: v for k, v in enumerate(b)})


BTN, EVH, NOTIFY, EVGET, REFUSED, LEDS = 0x0C03BD26, 0x0C001370, 0x0C03979A, 0x0C021C30, 0x0C010BD4, 0x0C03A3CE
CNT, RING = 0x0C0C4174, 0x0C0C392C


def installed():
    """RAM after start-up: Denon's app, the mixer extension's code words (V26) and this installer, run for real"""
    img = image()
    mem = F.mem_of(img)
    mem.update({0x20000000 + a: img[a] for a in range(EG_FLASH, EG_FLASH + len(CODE))})
    put(mem, CCR1, struct.pack(">I", 0x101))
    for a, o, n in M.CODE_SLOTS:
        put(mem, a, struct.pack(">I", n))
    stock = dict(mem)

    def run(m):
        e = EmuG(m, None, {})
        e.r = [0x22220000 + k for k in range(16)]
        e.r[15], e.pr = STK, RETA
        before = list(e.r)
        assert e.run(EG_FLASH, {RETA}) == RETA and e.r[15] == STK and e.r[8:15] == before[8:15]
        return e
    e = run(dict(mem))
    assert bytes(e.rd(EG_RAM + k, 1) for k in range(len(CODE))) == CODE
    for a, o, n in SLOTS:
        assert e.rd(a, 4) == n and e.rd(a + 0x20000000, 4) == n, hex(a)
    assert e.rd(CCR1, 4) == 0x901
    m2 = dict(mem)
    put(m2, SLOTS[3][0], struct.pack(">I", 0x12345678))      # a word that no longer holds Denon's value is left alone
    e2 = run(m2)
    assert e2.rd(SLOTS[3][0], 4) == 0x12345678 and e2.rd(SLOTS[2][0], 4) == SLOTS[2][2]
    print(f"install: {len(CODE)} B blob, {len(SLOTS)} words redirected, a foreign word is kept, CCR1 = 0x901: OK")
    return stock, e.m


class World:
    def __init__(s, base, ty=(0, 0), on=(0, 0), cue=(0, 0), sends=((0, 0),) * 4, mst=(0, 0), mic=(0, 0)):
        s.m = m = dict(base)
        put(m, STK - 512, bytes(512)); put(m, 0x0C51AC00, bytes(0x400)); put(m, 0x0C525300, bytes(0x300))
        put(m, 0x0C0C4170, bytes(16)); put(m, RING, bytes(7 * 252)); put(m, 0x0C4C4000, bytes(0x400))
        for u in (0, 1):
            m[TYPE + u] = ty[u]; m[ON0 + 26 * u] = on[u]; m[CUE0 + 26 * u] = cue[u]; m[MST0 + u] = mst[u]; m[MIC0 + u] = mic[u]
        m[0x0C51AE1C + 7], m[0x0C51AE1C + 8] = mic               # same bytes as MIC0 (0x0C51AE23 / 24)
        for c in range(4):
            put(m, SEND0 + 34 * c, bytes(sends[c]))
        s.log = []

    def go(s, pc, r4=0, r5=0):
        def ev(e): e.r[0] = 0x0201
        def note(e): s.log.append(("event", e.r[4], e.r[5], e.r[6]))
        def refused(e): s.log.append(("refused",))
        def nothing(e): pass
        e = Sh(s.m, {EVGET: ev, NOTIFY: note, REFUSED: refused, LEDS: nothing})
        put(s.m, CNT, bytes(4))
        e.call(pc, r4, r5)
        assert e.masked_type_writes, "TYPE changed with interrupts enabled"
        n, out = e.rd(CNT, 4), []
        for k in range(n):                                       # ring: 7 blocks of 252 bytes, each 10 type bytes (+2) and 10 x 24 bytes
            b, i = divmod(k, 10)
            p = RING + 252 * b
            q = p + 12 + 24 * i
            out.append((s.m[p + i],) + tuple(s.m[q + j] for j in range(4)))
        return out

    def press(s, u):
        """the EFX CUE button, then the event it posts"""
        put(s.m, 0x0C5254DF, bytes([u]))
        s.log.clear()
        s.go(BTN)
        msgs = []
        for x in [x for x in s.log if x[0] == "event" and x[1] == 29]:
            put(s.m, 0x0C0C417C, struct.pack(">I", x[2]))
            msgs += s.go(EVH)
        return msgs


def check():
    for a, o, _ in SLOTS:
        assert a % 4 == 0 and F.be32(ORIG, F.fl(a)) == o, hex(a)
        assert a in {w[0] for w in CODE_WORDS} or loads(a), hex(a)
    stock, new = installed()
    sends = ((1, 0), (0, 1), (1, 0), (0, 0))
    # A) the finding: on V26 the button refuses Echo/Reverb when OFF (no cue byte, no event); every other type but these is accepted
    for ty in range(12):
        w = World(stock, ty=(ty, ty), sends=sends)
        got = w.press(0)
        assert (("refused",) in w.log) == (ty in (1, 6)) and w.m[CUE0] == int(ty not in (1, 6)) and bool(got) == (ty not in (1, 6)), (ty, w.log, got)
    print("stock button handler: EFX CUE is refused for Echo and Reverb when OFF, no event is posted: reproduced")
    # B) new: every type is accepted, and an OFF + cued Echo/Reverb sends exactly what an OFF + cued Delay has in the DSP
    for u in (0, 1):
        for route in ("channels", "master", "mic"):
            kw = dict(sends=tuple(x[::-1] if u else x for x in sends)) if route == "channels" else dict(mst=(1 - u, u)) if route == "master" else dict(mic=(1 - u, u))

            def full(base, ty, cue, other=None):                             # all routing messages for this state, built from scratch
                o = ty if other is None else other                # type of the other unit
                w = World(base, ty=(o, ty) if u else (ty, o), cue=(cue * (1 - u), cue * u), **kw)
                r = []
                for name, arg in [("w24a", (c, 0)) for c in range(4)] + [("w24b", (c, 0)) for c in range(4)] + [("w33a", (0, 0)), ("w52a", (0, 0)), ("w41", (u, 0)), ("w41", (u, 1)), ("w81", (u, 0))]:
                    lit = BUILDERS[name][2][0]
                    r.append((name, arg, w.go(int.from_bytes(bytes(w.m[lit + k] for k in range(4)), "big"), *arg)))
                return r
            for ty in (1, 6):
                assert full(new, ty, 1) == full(stock, 0, 1, other=ty), (u, route, ty)      # cued: same bytes as Delay
                assert full(new, ty, 0) == full(stock, ty, 0), (u, route, ty)     # not cued: Denon's own messages (tails unchanged)
                w = World(new, ty=(ty, ty), **kw)
                got = w.press(u)
                assert ("refused",) not in w.log and w.m[CUE0 + 26 * u] == 1 and got[0] == (0x81, u, 2, 0, 0), (w.log, got)
                kinds = [x[0] for x in got]
                assert kinds == {"channels": [0x81, 0x24, 0x24], "master": [0x81, 0x41, 0x52], "mic": [0x81, 0x41, 0x33]}[route], [hex(k) for k in kinds]
                if route == "channels":
                    assert all(x[2] == (0x35 if u else 0x33) for x in got[1:]), got        # dry open, fed, post-fader
                # release: the send closes again, the output stays closed to the master
                got = w.press(u)
                assert w.m[CUE0 + 26 * u] == 0 and got[0] == (0x81, u, 0, 0, 0), got
                if route == "channels":
                    assert all(x[2] == 0x31 for x in got[1:]), got
                if route != "channels":
                    assert got[1][0] == 0x41 and got[1][2] == 0, got
                # ON, then OFF: the latch is gone and Denon's tail is back
                w81 = SYM("w81")
                w.m[ON0 + 26 * u] = 1
                on = w.go(w81, u)
                w.m[ON0 + 26 * u] = 0
                off = w.go(w81, u)
                exp = 1 if route == "channels" else 0
                assert on == [(0x81, u, exp, 0, 0)] and off == [(0x81, u, exp, 0, 0)], (route, on, off)
                assert (w.m[TYPE], w.m[TYPE + 1]) == (ty, ty)
            # other types and ON units: bit for bit as before, for cue off / on
            for ty in (0, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12):
                for cue in (0, 1):
                    assert full(new, ty, cue) == full(stock, ty, cue), (u, route, ty, cue)
    for ty in range(13):
        for on in ((1, 0), (0, 1), (1, 1)):
            for lit in [a for _, b in BUILDERS.items() for a in b[2][:1]]:
                res = []
                for base in (stock, new):
                    u_on = on
                    w = World(base, ty=(ty if on[0] else 2, ty if on[1] else 2), on=u_on, cue=(1, 1), sends=((1, 0), (0, 1), (1, 0), (0, 1)), mst=(1, 0), mic=(0, 1))
                    res.append([w.go(int.from_bytes(bytes(w.m[lit + k] for k in range(4)), "big"), a, 0) for a in (0, 1)])
                assert res[0] == res[1], (ty, on, hex(lit))
    # one unit cued, the other unit's Echo keeps its own state
    w = World(new, ty=(1, 6), sends=((1, 0), (0, 1), (0, 0), (0, 0)))
    got = w.press(0)
    assert got == [(0x81, 0, 2, 0, 0), (0x24, 0, 0x33, 0, 0)] and w.go(SYM("w24a"), 1) == [(0x24, 1, 0x31, 0, 0)] and w.go(SYM("w81"), 1) == [(0x81, 1, 1, 0, 0)], got
    print("new: Denon's button handler, event handler and builders run with the wrappers. OFF + cued Echo/Reverb sends the same bytes as Delay (channels, master INS, mic INS,"
          " both units); release closes the send and keeps the master closed until ON; every other type and state is unchanged; TYPE restored, interrupts masked: OK")


def write_yaml():
    reason = ("EFX CUE for Echo and Reverb with the effect OFF (unused flash after the display extension): the panel accepts the press, and while such a unit is cued Denon's message "
              "builders see it as a Delay, so it is fed, its output is closed to the master and it is heard only in the cue. After the cue the output stays closed until the effect is "
              "switched ON. Pointer wrappers and three RAM words, installed at start-up in normal mode only; inert until the mixer-ext installer calls flash 0xE0000.")
    lines = ["name: efx-cue-gate", "description: >",
             "  EFX CUE with the effect OFF for Echo and Reverb (input fed, master output closed while the cue is held). Needs mixer-ext (its installer must call 0xE0000).",
             "  Runtime-patched in RAM in normal mode only; the update path is not touched.",
             "status: built, not flashed", "patches:",
             f"  - offset: {EG_FLASH:#x}", f'    expect: "{"ff" * len(CODE)}"', f'    new: "{bytes(CODE).hex()}"', f"    reason: {json.dumps(reason)}"]
    out = ROOT / "patches/ext"
    out.mkdir(exist_ok=True)
    (out / "203-efx-cue-gate.yaml").write_text("\n".join(lines) + "\n")
    print("wrote patches/ext/203-efx-cue-gate.yaml")


if __name__ == "__main__":
    check()
    print(f"efx-gate blob {len(CODE)} B @ flash {EG_FLASH:#x} -> RAM {EG_RAM:#x}..{EG_RAM + len(CODE):#x}; update-path (protected) words: {PROT or 'none'} (RAM-only anyway)")
    write_yaml()
