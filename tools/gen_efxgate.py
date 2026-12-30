#!/usr/bin/env python3
"""EFX CUE gate for Echo and Reverb with the effect OFF -> patches/ext/203-efx-cue-gate.yaml  (2026-12-09).

PRIVATE tool (reads Denon's image from firmware/original, never commits Denon bytes: the yaml holds only our own blob). Nothing is flashed.

WHY ECHO / REVERB WERE SILENT IN EFX CUE WITH THE EFFECT OFF [C = read in the SH code, docs/roadmap.md + analysis/tails-notes.md]
  Denon built Echo (type 1) and Reverb (type 6) as "tail" effects: switching them OFF closes the channel send gain (message 0x24 flags 0x11 / 0x31 instead of
  0x12 / 0x34, builders 0x0C002998 and 0x0C002AF8) so no new signal enters the effect, while message 0x81 (builder 0x0C003C22) bit 0 keeps the effect OUTPUT open to the
  master so the tail rings out. With nothing fed in, the EFX CUE (bit 1 of 0x81) monitors silence. gen_efxcue.py already gives the other types Delay's flags; that cannot help here.

WHAT THIS DOES (SH only, no DSP change)
  While a unit is Echo/Reverb, OFF, and its EFX CUE is on ("key"):
    - message 0x24 builders see the unit as ON: the channels that send to it feed the effect again (post-fader, exactly the flags of ON),
    - message 0x81 builder sees a type that is neither Echo nor Reverb: bit 0 (output to the master) is 0, bit 1 (EFX CUE) stays 1, so the effect is heard ONLY in the cue.
  Tails are cut while the cue is held (it is a monitor): releasing the cue restores Denon's OFF behaviour.
  How: three pointer wrappers. The builders are called through pool literals (7 x 0x0C003C22, 6 x 0x0C002998, 2 x 0x0C002AF8); the literals are pointed at wrappers
  that, with interrupts masked (SR.IMASK = 15, microseconds), set the unit's ON byte (0x24) or TYPE byte (0x81) to the "key" value, call Denon's builder and put the byte back.
  Nothing else sees the changed byte. When the key of a unit changes (cue pressed / released, effect switched while cued) the 0x81 wrapper re-sends the 0x24 flags of
  every channel that sends to that unit, the same loop Denon runs on EFFECT ON/OFF (0x0C001634).
  Direct `bsr` callers (notify 45, routing change) are not wrapped: a routing change while an Echo/Reverb cue is held drops the feed until the cue is pressed again [H, untested].
Install: blob at flash 0xE0000 (erased) -> RAM; called once from the mixer-ext installer after the display extension (normal mode only); each slot is rewritten only if it still holds
  Denon's value. Needs Filter Control (same hook chain as the other extensions).
[H] that the effect core runs while OFF and produces output when fed again (Echo/Reverb tails prove the core keeps running; the DSP gains in 0x81/0x24 are the only gates read so far).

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
SEND0 = 0x0C51ADA9                                          # channel struct (stride 34): byte u = channel sends to unit u
B81, B24A, B24B = 0x0C003C22, 0x0C002998, 0x0C002AF8
S81 = (0x0C0014A0, 0x0C001710, 0x0C00196C, 0x0C001D1C, 0x0C006678, 0x0C00680C, 0x0C006A6C)
S24A = (0x0C001224, 0x0C001704, 0x0C00198C, 0x0C006664, 0x0C0067FC, 0x0C006A8C)
S24B = (0x0C000F84, 0x0C001998)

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
        mova    slots,r0                ! (literal, Denon's value, wrapper): rewrite only if the literal still holds Denon's value
        mov     r0,r9
        mov     #{len(S81) + len(S24A) + len(S24B)},r8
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
        mov.l   L_icf,r1                ! the blob was just copied: invalidate the I-cache (run from the uncached flash mirror)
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
slots:
{chr(10).join(f"        .long   {a:#x}, {B81:#x}, {EG_RAM:#x} + w81 - eg_start" for a in S81)}
{chr(10).join(f"        .long   {a:#x}, {B24A:#x}, {EG_RAM:#x} + w24a - eg_start" for a in S24A)}
{chr(10).join(f"        .long   {a:#x}, {B24B:#x}, {EG_RAM:#x} + w24b - eg_start" for a in S24B)}

kcalc:                                  ! r1 = unit (0/1) -> r0 = 1 if the unit is Echo/Reverb, OFF and its EFX CUE is on, else 0; clobbers r2, r3
        mov.l   K_tp,r2
        add     r1,r2
        mov.b   @r2,r0
        cmp/eq  #1,r0
        bt      kc_t
        cmp/eq  #6,r0
        bf      kc_0
kc_t:   mov     #0,r0
        tst     r1,r1
        bt      kc_a
        mov     #26,r0
kc_a:   mov.l   K_on,r2
        mov.b   @(r0,r2),r3
        tst     r3,r3
        bf      kc_0                    ! effect ON: Denon's own state
        mov.l   K_cue,r2
        mov.b   @(r0,r2),r3
        tst     r3,r3
        bt      kc_0
        mov     #1,r0
        rts
        nop
kc_0:   mov     #0,r0
        rts
        nop

w24a:   mov.l   T_a,r1
        bra     w24
        nop
w24b:   mov.l   T_b,r1
w24:                                    ! stands in for the 0x24 builders (r4 = channel): units in "key" look ON while the builder runs
        sts.l   pr,@-r15
        mov.l   r8,@-r15
        mov.l   r9,@-r15
        mov.l   r10,@-r15
        mov.l   r11,@-r15
        mov.l   r4,@-r15
        mov     r1,r11                  ! Denon's builder
        stc     sr,r9
        mov     r9,r0
        or      #240,r0
        ldc     r0,sr                   ! interrupts masked while a state byte is changed
        mov     #0,r8                   ! bit 0 / 1: ON byte of unit 0 / 1 was forced
        mov     #0,r1
        bsr     kcalc
        nop
        tst     r0,r0
        bt      w24_1
        mov.l   K_on,r2
        mov     #1,r0
        mov.b   r0,@r2
        mov     #1,r8
w24_1:  mov     #1,r1
        bsr     kcalc
        nop
        tst     r0,r0
        bt      w24_g
        mov.l   K_on,r2
        add     #26,r2
        mov     #1,r0
        mov.b   r0,@r2
        mov     r8,r0
        or      #2,r0
        mov     r0,r8
w24_g:  mov.l   @r15,r4
        jsr     @r11
        nop
        mov.l   K_on,r2
        mov     r8,r0
        tst     #1,r0
        bt      w24_r
        mov     #0,r1
        mov.b   r1,@r2                  ! forced only when it was 0
w24_r:  mov     r8,r0
        tst     #2,r0
        bt      w24_x
        add     #26,r2
        mov     #0,r1
        mov.b   r1,@r2
w24_x:  ldc     r9,sr
        add     #4,r15
        mov.l   @r15+,r11
        mov.l   @r15+,r10
        mov.l   @r15+,r9
        mov.l   @r15+,r8
        lds.l   @r15+,pr
        rts
        nop

w81:                                    ! stands in for the 0x81 builder (r4 = unit): a unit in "key" looks like a non-tail type, so its output to the master is closed
        sts.l   pr,@-r15
        mov.l   r8,@-r15
        mov.l   r9,@-r15
        mov.l   r10,@-r15
        mov.l   r11,@-r15
        mov.l   r4,@-r15
        extu.b  r4,r11                  ! unit
        mov     #1,r0
        cmp/hi  r0,r11
        bf      w81_u
        mov.l   T_81,r1                 ! not unit 0/1: Denon only
        jsr     @r1
        nop
        bra     w81_x
        nop
w81_u:  mov     r11,r1
        bsr     kcalc
        nop
        mov     r0,r10                  ! key of this unit
        stc     sr,r9
        mov     r9,r0
        or      #240,r0
        ldc     r0,sr
        mov.l   K_tp,r2
        add     r11,r2
        mov.b   @r2,r8                  ! Denon's type byte
        tst     r10,r10
        bt      w81_c
        mov     #-2,r0                  ! neither 1 nor 6 nor 12
        mov.b   r0,@r2
w81_c:  mov.l   @r15,r4
        mov.l   T_81,r1
        jsr     @r1
        nop
        mov.l   K_tp,r2
        add     r11,r2
        mov.b   r8,@r2                  ! type byte back
        ldc     r9,sr
        mov.l   K_last,r2
        add     r11,r2
        mov.b   @r2,r0
        cmp/eq  r10,r0
        bt      w81_x                   ! key unchanged
        mov.b   r10,@r2
        mov     #0,r8                   ! channel
        mov.l   K_chn,r9
        add     r11,r9
w81_l:  mov.b   @r9,r0
        tst     r0,r0
        bt      w81_n                   ! channel does not send to this unit
        mov     r8,r4
        bsr     w24a
        nop
w81_n:  add     #1,r8
        add     #34,r9
        mov     r8,r0
        cmp/eq  #4,r0
        bf      w81_l
w81_x:  add     #4,r15
        mov.l   @r15+,r11
        mov.l   @r15+,r10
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
K_last: .long   eg_last - eg_start + {EG_RAM:#x}
T_a:    .long   {B24A:#x}
T_b:    .long   {B24B:#x}
T_81:   .long   {B81:#x}
eg_last: .byte  0, 0                    ! key per unit as last sent
        .align  4
blob_end:
"""
CODE, SYMS = F.assemble(ASM)
assert len(CODE) % 16 == 0 and SYMS["blob_end"] == len(CODE), (len(CODE), SYMS["blob_end"])
SYM = lambda n: EG_RAM + SYMS[n] - SYMS["eg_start"]
SLOTS = [(a, B81, SYM("w81")) for a in S81] + [(a, B24A, SYM("w24a")) for a in S24A] + [(a, B24B, SYM("w24b")) for a in S24B]
assert len(set(a for a, _, _ in SLOTS)) == len(SLOTS) == 15


def w16(ram):
    return struct.unpack(">H", ORIG[F.fl(ram):F.fl(ram) + 2])[0]


def loads(lit):
    """pc of the mov.l @(disp,pc),rn instructions that read the pool literal at lit"""
    return [pc for pc in range(lit - 1020, lit, 2) if w16(pc) & 0xF000 == 0xD000 and ((pc + 4) & ~3) + (w16(pc) & 0xFF) * 4 == lit]


assert set(ORIG[EG_FLASH:EG_FLASH + len(CODE)]) == {0xFF} and EG_FLASH >= 0xDFC00 + 0x400 and EG_FLASH + len(CODE) <= 0x100000
assert F.STAGE_LO <= EG_RAM and EG_RAM + len(CODE) <= F.STAGE_HI
assert F.delay_slots_are_nops(CODE[:SYMS["C_ccr1"]], EG_RAM) is None
assert F.delay_slots_are_nops(CODE[SYMS["kcalc"]:SYMS["K_tp"]], SYM("kcalc")) is None
import guard_update_path as G  # noqa: E402
_rs = G.load_ranges()
PROT = [hex(a) for a, _, _ in SLOTS if any(s <= F.fl(a) < e for s, e in _rs)]

# Emulator: Filter Control's, plus `tst #imm,r0`
_src = inspect.getsource(F.Emu).replace("class Emu:", "class EmuG(F.Emu):", 1)
_src = _src.replace("            elif hw >> 8 == 0xCB: s.r[0] |= i8",
                    "            elif hw >> 8 == 0xC8: s.t = int((s.r[0] & i8) == 0)\n            elif hw >> 8 == 0xCB: s.r[0] |= i8", 1)
_src = _src.replace("""            else:
                raise Stop(("unimplemented\"""", M._extra, 1)
_ns = dict(F.__dict__)
_ns["F"] = F
exec(compile(_src, "EmuG", "exec"), _ns)
EmuG = _ns["EmuG"]
RETA, STK = 0x0C123456, 0x0C700000


def image():
    img = bytearray(M.image())
    img[EG_FLASH:EG_FLASH + len(CODE)] = CODE
    return img


def put(m, a, b):
    m.update({a + k: v for k, v in enumerate(b)})


def run(entry, mem, regs=None, stubs=None):
    e = EmuG(mem, None, stubs or {})
    e.r = [0x22220000 + k for k in range(16)]
    for k, v in (regs or {}).items():
        e.r[k] = v
    e.r[15], e.pr = STK, RETA
    before = list(e.r)
    stop = e.run(entry, {RETA})
    assert stop == RETA and e.pr == RETA and e.r[15] == STK and e.sr == 0, (hex(stop), hex(e.pr), hex(e.r[15]), hex(e.sr))
    assert e.r[8:15] == before[8:15], "callee-saved registers changed"
    return e


def check():
    # 1) every site holds Denon's builder address, is read by a mov.l and nothing else matters
    for a, o, _ in SLOTS:
        assert a % 4 == 0 and F.be32(ORIG, F.fl(a)) == o and loads(a), hex(a)
    # the three builders really start with the movmu.l prologue the wrappers rely on (callee-saved r8..r11 untouched), and no pool word sits between literal and users that we skip
    for b, w in ((B81, 0x4CF0), (B24A, 0x4DF0), (B24B, None)):
        if w:
            assert w16(b) == w, hex(b)
    # builder A reads ON / TYPE through single-use pool literals (0x0C002AEC / 0x0C002AF4: one load each)
    assert loads(0x0C002AEC) == [0x0C0029FE] and loads(0x0C002AF4) == [0x0C002A4A]
    # 2) install dry-run
    img = image()
    mem = F.mem_of(img)
    mem.update({0x20000000 + a: img[a] for a in range(EG_FLASH, EG_FLASH + len(CODE))})
    put(mem, CCR1, struct.pack(">I", 0x101))
    e = run(EG_FLASH, dict(mem))
    assert bytes(e.rd(EG_RAM + k, 1) for k in range(len(CODE))) == CODE
    for a, _, n in SLOTS:
        assert e.rd(a, 4) == n and e.rd(a + 0x20000000, 4) == n, hex(a)
    assert e.rd(CCR1, 4) == 0x901
    # a literal that no longer holds Denon's value is left alone
    m2 = dict(mem)
    put(m2, SLOTS[3][0], struct.pack(">I", 0x12345678))
    e2 = run(EG_FLASH, m2)
    assert e2.rd(SLOTS[3][0], 4) == 0x12345678 and e2.rd(SLOTS[2][0], 4) == SLOTS[2][2]
    print(f"install: {len(CODE)} B blob, {len(SLOTS)} literals redirected, a foreign literal is kept, CCR1 = 0x901: OK")

    # 3) behaviour of the wrappers (builders are stubs that record what they see)
    def world(types, ons, cues, sends, last=(0, 0)):
        m = dict(mem)
        put(m, TYPE, bytes(types))
        for u in (0, 1):
            put(m, ON0 + 26 * u, bytes([ons[u]]))
            put(m, CUE0 + 26 * u, bytes([cues[u]]))
        for ch in range(4):
            put(m, SEND0 + 34 * ch, bytes(sends[ch]))
        put(m, EG_RAM, CODE)
        put(m, EG_RAM + 0x20000000, CODE)
        put(m, EG_RAM + SYMS["eg_last"] - SYMS["eg_start"], bytes(last))
        return m

    def stubs(log):
        def b81(e):
            assert (e.sr >> 4) & 0xF == 0xF or (e.r[4] & 0xFF) > 1          # unit > 1 goes straight to Denon
            log.append(("81", e.r[4] & 0xFF, tuple(e.rd(TYPE + u, 1) for u in (0, 1))))
            e.clob()

        def b24(name):
            def f(e):
                assert (e.sr >> 4) & 0xF == 0xF
                log.append((name, e.r[4], tuple(e.rd(ON0 + 26 * u, 1) for u in (0, 1))))
                e.clob()
            return f
        return {B81: b81, B24A: b24("24a"), B24B: b24("24b")}

    def call(entry, m, unit_or_ch):
        log = []
        e = run(SYM(entry), m, {4: unit_or_ch}, stubs(log))
        return e, log

    NO = [(0, 0)] * 4
    ALL = [(1, 1)] * 4
    ok = 0
    for ty in range(13):
        for on in (0, 1):
            for cue in (0, 1):
                m = world([ty, 3], [on, 0], [cue, 0], NO)
                e, log = call("w81", m, 0)
                key = ty in (1, 6) and on == 0 and cue == 1
                assert log[0] == ("81", 0, (0xFE if key else ty, 3)) or (key and log[0][2][0] == 0xFE), (ty, on, cue, log)
                assert e.rd(TYPE, 1) == ty and e.rd(TYPE + 1, 1) == 3 and e.rd(ON0, 1) == on, "state restored"
                assert e.rd(EG_RAM + SYMS["eg_last"] - SYMS["eg_start"], 1) == int(key)
                assert len(log) == 1, (ty, on, cue, log)                       # nobody sends to the unit: no re-send
                ok += 1
    # unit 1 and bytes of the other unit are not touched
    m = world([2, 6], [1, 0], [1, 1], NO)
    e, log = call("w81", m, 1)
    assert log == [("81", 1, (2, 0xFE))] and e.rd(TYPE + 1, 1) == 6
    # unit > 1: Denon only
    e, log = call("w81", world([1, 1], [0, 0], [1, 1], NO), 5)
    assert log == [("81", 5, (1, 1))]
    # key goes 0 -> 1: Denon's message, then the 0x24 flags of the channels that send to unit 0, through builder A, with unit 0 looking ON
    sends = [(1, 0), (0, 1), (1, 1), (0, 0)]
    m = world([1, 0], [0, 0], [1, 0], sends)
    e, log = call("w81", m, 0)
    assert log == [("81", 0, (0xFE, 0)), ("24a", 0, (1, 0)), ("24a", 2, (1, 0))], log
    assert e.rd(ON0, 1) == 0 and e.rd(EG_RAM + SYMS["eg_last"] - SYMS["eg_start"], 1) == 1
    # key stays 1: no second round
    m = world([1, 0], [0, 0], [1, 0], sends, last=(1, 0))
    e, log = call("w81", m, 0)
    assert [x[0] for x in log] == ["81"]
    # cue released: key 1 -> 0, Denon's type, flags re-sent with the real (OFF) state
    m = world([1, 0], [0, 0], [0, 0], sends, last=(1, 0))
    e, log = call("w81", m, 0)
    assert log == [("81", 0, (1, 0)), ("24a", 0, (0, 0)), ("24a", 2, (0, 0))], log
    # unit 1 (Reverb) re-sends the channels with a send to unit 1
    m = world([0, 6], [0, 0], [0, 1], sends)
    e, log = call("w81", m, 1)
    assert log == [("81", 1, (0, 0xFE)), ("24a", 1, (0, 1)), ("24a", 2, (0, 1))], log
    # 0x24 wrappers: key units look ON, others untouched, everything restored, builder B too
    for name in ("w24a", "w24b"):
        tag = name[1:]
        for ons, cues, types, exp in (([0, 0], [1, 1], [1, 6], (1, 1)), ([0, 0], [1, 0], [1, 6], (1, 0)), ([0, 0], [0, 1], [1, 6], (0, 1)), ([0, 1], [1, 1], [1, 6], (1, 1)),
                                      ([0, 0], [1, 1], [0, 2], (0, 0)), ([0, 0], [1, 1], [1, 12], (1, 0)), ([1, 1], [1, 1], [1, 6], (1, 1))):
            m = world(types, ons, cues, NO)
            e, log = call(name, m, 3)
            assert log == [(tag, 3, exp)], (name, ons, cues, types, log, exp)
            assert (e.rd(ON0, 1), e.rd(ON0 + 26, 1)) == tuple(ons) and e.rd(TYPE, 1) == types[0]
    print(f"wrappers: {ok} (type x ON x CUE) cases for 0x81, key-change re-send for both units, 0x24 override for both builders, state restored, interrupts masked, registers kept: OK")
    return img


def write_yaml():
    reason = ("EFX CUE gate (unused flash after the display extension): Echo and Reverb with the effect OFF and EFX CUE on are fed again (the 0x24 channel flags see the unit as ON) "
              "and their output to the master is closed (the 0x81 message sees a non-tail type), so the effect is heard only in the cue. "
              "Pointer wrappers around Denon's message builders, installed as RAM literal patches at start-up in normal mode only; inert until the mixer-ext installer calls flash 0xE0000.")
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
    print(f"efx-gate blob {len(CODE)} B @ flash {EG_FLASH:#x} -> RAM {EG_RAM:#x}..{EG_RAM + len(CODE):#x}; update-path (protected) literals: {PROT or 'none'} (RAM-only anyway)")
    write_yaml()
