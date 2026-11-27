#!/usr/bin/env python3
"""Effect tails for DELAY ("Tails" patch): make effect type 0 (Delay) take Denon's Echo/Reverb tail path. Spec + checker, no image output.

Facts behind it (docs/roadmap.md / analysis/tails-notes.md; [C] = read in code or simulated, [H] = hypothesis):
  [C] The SH builders of the DSP messages 0x24 (channel -> effect send flags), 0x43/0x52 (unit / master-INS routing) and 0x81 (unit output ->
      master bus / EFX CUE bus gains) all special-case effect types 1 (Echo) and 6 (Reverb) with `cmp/eq #1,r0 ... cmp/eq #6,r0` on TYPE[unit]
      (0x0C51AF00 / 0x0C51AF01).
  [C] Effect OFF, type 1/6: channel send gain off (no new input; 0x24 flags 0x11/0x31 instead of 0x12/0x34) while message 0x81 bit0
      (effect output -> master gain, DSP 0x100178F8 / 0x10017900) stays 1 => the effect keeps running and its tail stays in the mix.
      Every other type (incl. Delay, type 0) closes that output gain when OFF and keeps feeding the input: the tail is cut. [C for the flags, H for
      the audible result: DSP effect cores not traced; the manual also lists DELAY, ECHO and REVERB together as the effects without EFX CUE when OFF]
  => Patch: at each of the 20 sites replace `cmp/eq #1,r0` (0x8801) by `tst #0xFE,r0` (0xC8FE). T is set for r0 in {0,1} (Delay, Echo) instead of
     {1}; the following `cmp/eq #6,r0` still catches Reverb. Same size, same T polarity, flags/registers otherwise untouched.

Integration (do not edit shared files from here): gen_mixer_ext.py adds each (ram, OLD, NEW) of `SLOTS` to its code slots (RAM patch at start-up, mode 0
only, only if the slot still holds Denon's word, then the existing icf flush). Nothing in flash changes, update path untouched.

usage: gen_tails.py            (verifies every site against firmware/original/X1700FW.BIN and prints the table)
"""
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
ORIG = ROOT / "firmware/original/X1700FW.BIN"
FLASH_OFF, RAM_BASE = 0x10000, 0x0C000000
OLD, NEW = 0x8801, 0xC8FE                    # cmp/eq #1,r0 -> tst #0xFE,r0
TYPE_ADDRS = (0x0C51AF00, 0x0C51AF01)        # TYPE[0], TYPE[1]

# (ram address of the cmp/eq #1,r0, builder / message). Every site reads TYPE[unit] into r0 shortly before and tests #6 shortly after.
SITES = [
    (0x0C002A00, "0x24 ch->EFX send flags, SEND2/unit1 branch"), (0x0C002A4C, "0x24, SEND1/unit0 branch"),
    (0x0C002B6A, "0x24 (second builder), unit1"), (0x0C002BB6, "0x24 (second builder), unit0"),
    (0x0C002DA0, "routing builder (not decoded), unit0"), (0x0C002DE8, "routing builder (not decoded), unit1"),
    (0x0C002E94, "routing builder (not decoded), unit0"), (0x0C002EDE, "routing builder (not decoded), unit1"),
    (0x0C002FA8, "routing builder (not decoded), unit0"), (0x0C002FF0, "routing builder (not decoded), unit1"),
    (0x0C0030A4, "0x43 unit routing (mask)"), (0x0C0030CC, "0x43 unit routing (mask)"),
    (0x0C0030F2, "0x43 unit routing (mask)"), (0x0C00311A, "0x43 unit routing (mask)"),
    (0x0C0034D6, "0x52 master/INS, unit1"), (0x0C003508, "0x52 master/INS, unit0"),
    (0x0C0035FA, "0x52 master/INS (second builder), unit1"), (0x0C00362C, "0x52 master/INS (second builder), unit0"),
    (0x0C003CC8, "0x81 unit output -> master gain, ON branch"), (0x0C003CEA, "0x81 unit output -> master gain, OFF branch"),
]
# Panel-side sites with the same pair (0x0C03BDA6, 0x0C03C870, 0x0C03CA02, 0x0C03CD12) are NOT touched: they decide what the buttons/LEDs do.
SLOTS = [(a, OLD, NEW) for a, _ in SITES]


def w16(d, ram):
    o = ram - RAM_BASE + FLASH_OFF
    return struct.unpack(">H", d[o:o + 2])[0]


def literal(d, ram_pc, word):
    """value of a `mov.l @(disp,pc),rn` literal (0xDnnn)"""
    disp = word & 0xFF
    a = ((ram_pc + 4) & ~3) + disp * 4
    o = a - RAM_BASE + FLASH_OFF
    return struct.unpack(">I", d[o:o + 4])[0]


def check(d=None):
    d = d or ORIG.read_bytes()
    for ram, what in SITES:
        assert w16(d, ram) == OLD, (hex(ram), hex(w16(d, ram)))
        # `cmp/eq #6,r0` within 10 bytes after
        assert any(w16(d, ram + k) == 0x8806 for k in range(2, 12, 2)), hex(ram)
        # TYPE[unit] was loaded into r0 within 0x24 bytes before: a literal of 0x0C51AF00/01 and a movu.b @(0..1,rn),r0 (0x3n51/0x3n61 8000|8001)
        lits = [literal(d, ram - k, w16(d, ram - k)) for k in range(2, 0x26, 2) if (w16(d, ram - k) & 0xF000) == 0xD000]
        movu = [k for k in range(2, 0x26, 2) if (w16(d, ram - k) & 0xFF0F) == 0x3001 and w16(d, ram - k + 2) in (0x8000, 0x8001)
                or (w16(d, ram - k) in (0x3051, 0x3061) and w16(d, ram - k + 2) in (0x8000, 0x8001))]
        assert any(t in TYPE_ADDRS for t in lits) and movu, (hex(ram), [hex(x) for x in lits])
    # semantics of the replacement: T set for r0 in {0,1}, and with the unchanged `cmp/eq #6` the tail set is {0,1,6}
    tails = [t for t in range(0, 16) if (t & 0xFE) == 0 or t == 6]
    assert tails == [0, 1, 6], tails
    assert [t for t in range(0, 16) if t == 1 or t == 6] == [1, 6]            # stock
    return True


def main():
    d = ORIG.read_bytes()
    check(d)
    try:
        import capstone
        md = capstone.Cs(capstone.CS_ARCH_SH, capstone.CS_MODE_BIG_ENDIAN | capstone.CS_MODE_SH2A)
        t = lambda w: " ".join(f"{i.mnemonic} {i.op_str}" for i in md.disasm(struct.pack(">H", w), 0))
        print(f"{OLD:#06x} = {t(OLD)}   ->   {NEW:#06x} = {t(NEW)}")
    except Exception as e:  # capstone optional
        print("capstone check skipped:", e)
    for ram, what in SITES:
        print(f"  {ram:#010x}  {OLD:#06x} -> {NEW:#06x}   {what}")
    print(f"{len(SITES)} sites verified against {ORIG.name}; tail set becomes Delay(0), Echo(1), Reverb(6)")


if __name__ == "__main__":
    sys.exit(main())
