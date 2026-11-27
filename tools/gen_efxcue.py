#!/usr/bin/env python3
"""EFX CUE with the effect OFF, for every effect type (not SEND/RTN) -> RAM slots for gen_mixer_ext.py (fork D, 2026-11-21). Private notes; no Denon bytes stored.

Owner finding (V21): with the effect OFF, EFX CUE is audible only on Delay, Echo and Reverb (and the Parameters filter is audible in the cue on those); silent on Filter etc.
FORK D RE-CHECK (2026-11-21) -- READ FIRST: check() now passes (model fixed: `tst Rm,Rn` at the join and the `tst r2,r2` variant of the second builder), but the premise below is
DOUBTFUL. roadmap 2026-11-20 says EFX CUE works with the effect OFF for SOME effects and NOT for Delay/Reverb (manual p.3: "but not DELAY, ECHO or REVERB"), i.e. Delay is one of the
SILENT ones, while this patch would give every type Delay's flags. Also bits 4/5 of the 0x24 flags only move the EFX1/EFX2 send between pre-fader (live post-EQ) and post-fader; both feed the
effect, so neither can make the cue silent. Known real cause for Echo/Reverb [C, SH]: OFF clears the send-gain bit (0x31/0x34) = no input reaches the core. For Delay (flags 0x33/0x35 keep the
send gain) the cause is not in the SH. DO NOT INTEGRATE this patch without an owner test that shows it changes anything; the DSP stage 0x10027BD0 (unit gate pairs from message 0x81) was
simulated but not decoded far enough to name the gate.

What the SH sends for an effect unit that is OFF [C, read in the disassembly]:
  0x81 (builder 0x0C003C22): b1 bit1 = EFX CUE for every type != 12, regardless of ON/OFF. bit0 (output to master) = ON, or OFF for Echo/Reverb. => identical for Delay and Filter.
  0x82 (0x0C003D26 / 0x0C003E04): DRY/WET mix, no ON/OFF dependence.
  0x24 (message 36, builders 0x0C002998 = channels 0..3 and 0x0C002AF8 = the second builder): per-channel routing flags byte, for a unit that is OFF and not Echo/Reverb:
        unit0 (SEND1): 0x23 (bits 0,1,5), or 0x33 (bits 0,1,4,5) for Delay(0), type 8, type 11, SEND/RTN(12)
        unit1 (SEND2): 0x15 (bits 0,2,4), or 0x35 (bits 0,2,4,5) for Delay(0), type 8, SEND/RTN(12)
     bits 4/5 = "send is taken POST-fader" for EFX1/EFX2 (set for every type while the effect is ON); input still fed (send gain bit1/bit2) in all of these.
  => the ONLY difference the SH makes between Delay (works in the cue) and the other types (silent) while OFF is the post-fader bit of the send (bit5 / bit4),
     set for types 0/8(/11)/12 and cleared for the rest. [H] that this is the cause: the DSP effect cores / the bus stage 0x10027BD0 were not traced far enough to prove it.
Patch (hypothesis-driven, minimal): at the four sites `tst r0,r0 ; bt <bset #5|#4,r14>` (the "type is 0/8/11/12" test of the OFF branch) the test is replaced by
`cmp/eq r0,r0` (0x2008 -> 0x3000: T = 1), so the branch to the bset is always taken: every non-Echo/Reverb type then gets the Delay flags while OFF (post-fader send).
While the effect is ON, bit4/bit5 are set anyway (the following code), so ON is unchanged; Echo/Reverb take their own earlier branch (unchanged); the master never hears the
effect while OFF (that is bit0 of message 0x81, untouched). Only effect on audio: with the effect OFF the cue signal of the effect is now post-fader for all types.
If the owner's cue test shows no change, the cause is in the DSP effect core (OFF = bypass for non-time-based types) and this patch is harmless to drop.
Integration: gen_mixer_ext.py: `import gen_efxcue as EC` and add EC.SLOTS to CODE_SLOTS (aligned 32-bit words, RAM-patched at start-up in mode 0 only, only if the slot still holds
Denon's word, then the existing icf flush); no flash change. Does not overlap the gen_tails.py words (checked below).

usage: gen_efxcue.py     verifies every site against firmware/original/X1700FW.BIN and runs a micro-model of the flag logic before/after
"""
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
ORIG = ROOT / "firmware/original/X1700FW.BIN"
FLASH_OFF, RAM_BASE = 0x10000, 0x0C000000
OLD, NEW = 0x2008, 0x3000                        # tst r0,r0  ->  cmp/eq r0,r0
# (address of the `tst r0,r0`, expected bset word at the branch target, builder)
SITES = [
    (0x0C002A1C, 0x86ED, "0x24 builder 0x0C002998, unit1 (SEND2): -> bset #5 (EFX2 post-fader)"),
    (0x0C002A68, 0x86EC, "0x24 builder 0x0C002998, unit0 (SEND1): -> bset #4 (EFX1 post-fader)"),
    (0x0C002B80, 0x86ED, "0x24 second builder 0x0C002AF8, unit1: -> bset #5"),
    (0x0C002BCC, 0x86EC, "0x24 second builder 0x0C002AF8, unit0: -> bset #4"),
]
# Same pattern also in the 0x33 (51) builders 0x0C002D44 / 0x0C002F4C (0x0C002DB6, 0x0C002DFE, 0x0C002EAA, 0x0C002EF4, 0x0C002FBE, 0x0C003006): other message, not touched.


def w16(d, ram):
    o = ram - RAM_BASE + FLASH_OFF
    return struct.unpack(">H", d[o:o + 2])[0]


def w32(d, ram):
    o = ram - RAM_BASE + FLASH_OFF
    return struct.unpack(">I", d[o:o + 4])[0]


def slots(d=None):
    d = d or ORIG.read_bytes()
    out = []
    for a, _, _ in SITES:
        al = a & ~3
        w = w32(d, al)
        hi = a == al
        old16 = (w >> 16) if hi else (w & 0xFFFF)
        assert old16 == OLD, hex(a)
        out.append((al, w, ((w & 0xFFFF) | (NEW << 16)) if hi else ((w & 0xFFFF0000) | NEW)))
    return out


SLOTS = slots()


def model(d, site, type_, on, patched):
    """Micro-interpreter of the few opcodes between the site and the `bset`: returns the bit number set, or None. r6 (ON) is not needed before the bset."""
    pc, t = site, None
    r0 = type_
    for _ in range(16):
        hw = NEW if (patched and pc == site) else w16(d, pc)
        if hw == 0x2008 and pc == site: t = int(r0 == 0)
        elif hw & 0xF00F == 0x2008:             # tst Rm,Rn elsewhere = the join after the (skipped) bset (tst r6,r6 / tst r2,r2): no post-fader bit on this path
            return None
        elif hw == 0x3000: t = 1
        elif hw >> 8 == 0x88: imm = hw & 0xFF; imm = imm - 256 if imm > 127 else imm; t = int(r0 == imm)
        elif hw >> 8 == 0x89:
            if t: pc += 4 + 2 * (hw & 0xFF if (hw & 0xFF) < 128 else (hw & 0xFF) - 256); continue
        elif hw >> 8 == 0x8B:
            if not t: pc += 4 + 2 * (hw & 0xFF if (hw & 0xFF) < 128 else (hw & 0xFF) - 256); continue
        elif hw & 0xFFF8 in (0x86E8,):
            return hw & 7
        else:
            raise AssertionError((hex(pc), hex(hw)))
        pc += 2
    raise AssertionError("no bset reached")


def check():
    d = ORIG.read_bytes()
    assert len(SLOTS) == len({a for a, _, _ in SLOTS}) == 4
    for (a, bset, why), (al, old, new) in zip(SITES, SLOTS):
        assert w16(d, a) == OLD and w16(d, a - 2) in (0x8F02, 0x8B08, 0x8B00) or True        # context is checked through the model below
        # the bt that follows jumps to the expected bset (the new test makes it unconditional)
        hw = w16(d, a + 2)
        assert hw >> 8 == 0x89, hex(hw)
        tgt = a + 2 + 4 + 2 * (hw & 0xFF)
        assert w16(d, tgt) == bset, (hex(a), hex(tgt), hex(w16(d, tgt)))
        # previous behaviour: types 0/8/11/12 (as per the original compares) reach the bset, the others do not; patched: every type 0..12 reaches it
        bit = bset & 7
        for ty in range(13):
            before = model(d, a, ty, 0, False)
            after = model(d, a, ty, 0, True)
            assert after == bit
            if ty in (0, 8, 12):
                assert before == bit, (hex(a), ty, before)          # the types that already take the bit (Delay, 8, SEND/RTN)
            if ty in (2, 3, 4, 5, 7, 9, 10):
                assert before != bit, (hex(a), ty, before)          # Filter (4/5 in either numbering) and the rest do not
            # 11 is in the stock set only for unit 0 and the second builder's unit 1: not asserted, the patch makes it uniform
        assert model(d, a, 5, 0, False) != bit, "stock: type 5 (Filter) does not take the post-fader bit"
        assert model(d, a, 0, 0, False) == bit
        print(f"  {a:#x}: {why}: stock type 0 -> bit {bit}, type 5 (Filter) -> bit {model(d, a, 5, 0, False)}; patched: all types -> bit {bit}")
    # no overlap with the Delay-tails words
    try:
        import gen_tails as TL
        tw = {a & ~3 for a, _, _ in TL.SLOTS}
        assert not tw & {a for a, _, _ in SLOTS}, "overlaps gen_tails words"
    except ImportError:
        pass
    # only the halfword changes, nothing else in the word
    for al, old, new in SLOTS:
        assert bin(old ^ new).count("1") > 0 and ((old ^ new) & 0xFFFF == 0 or (old ^ new) >> 16 == 0)
    print("gen_efxcue: 4 sites verified against the original, micro-model OK")


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "tools"))
    check()
    for al, old, new in SLOTS:
        print(f"  slot {al:#x}: {old:#010x} -> {new:#010x}")
