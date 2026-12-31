#!/usr/bin/env python3
"""Mixer extensions on top of Filter Control -> patches/ext/201-mixer-ext.yaml.

Stage A: SEND/RTN "Parallel" mode, switched live with the PARAMETER ON/OFF button of the effect unit. Chain [C, read in the code]:
  - Panel event -> dispatcher 0x0C0398F0: control code (0x0C525340) indexes the handler table 0x0C0C043C (code 89 = PARAMETER knob 0x0C03CADE,
    90 = Parameter ON/OFF 0x0C03CB38, 92 = EFFECT ON 0x0C03CCA4). The button handler is blocked for effect type 12 by its helper 0x0C03CB20
    (the knob's helper has no such check, which is why the knob works in SEND/RTN). Patch 1: that helper's `cmp/eq #12` -> `cmp/eq #-1`.
  - Unblocked, Denon's handler toggles the per-unit Parameter byte (0x0C51AEDC + unit * 26) and posts DSP notify type 30. For type 12 the notify
    handler 0x0C0013B4 rebuilds the SEND/RTN message (0x0C0031CC); for every other type it runs the effect builder 0x0C0041E8.
  - The SEND/RTN builder calls the message copier through the literal at 0x0C003574: the wrapper installed there looks at the unit's Parameter byte.
    Parallel -> DRY = 1.0 and WET = 1.0 in the message floats and the "effect ON" bit (0x40) of the routing mask is forced, so the dry signal always
    stays at full level and the return is always open (external tails keep ringing). Insert (byte 0) -> untouched, Denon's behaviour.
  - Panel LED builder (0x0C00FA98..): the Parameter LED is the Parameter byte, but FORCED on when the unit's type is 12. Patches 2 + 3: those two
    `cmp/eq #12` -> `cmp/eq #-1`, so the LED shows Parallel. (V15 replaced the handler instead; the toggle probably worked but the LED could not show it.)
  - The three patched words are instructions: written to SDRAM through the uncached alias first, then the I-cache is invalidated (CCR1.ICF, run from
    the uncached flash mirror as the SH-2A requires for cache control; OCF is never set, so no dirty data is lost).
How it is installed: Filter Control's start-up hook (normal mode only) gets one extra call after its own work; that call copies this blob to RAM and
rewrites the slots, but only if they still hold Denon's value. Nothing in the update path is touched, nothing is written to flash by this code.

usage: gen_mixer_ext.py          build + check + write patches/ext/201-mixer-ext.yaml (needs SH_ELF_BIN like gen_filter_menu.py)
"""
import inspect
import json
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import gen_filter_menu as F  # noqa: E402  (assembles Filter Control; the generator's own checks run in F.check())

ORIG = F.ORIG
_F_IMAGE, _F_HOOK = F.image, F.HOOK            # originals, restored after the checks that patch Filter Control's globals
EXT_FLASH = 0xDF000
EXT_RAM = F.RES_RAM + (EXT_FLASH - F.BLOB_FLASH)

# Denon addresses [C]
MSG_COPY = 0x0C002062          # message copier the builder calls through the literal at SLOT_MSG
SLOT_MSG = 0x0C003574
BTN_ORIG = 0x0C03CB38          # Parameter button event handler
SLOT_HLP = 0x0C03CB2C          # aligned word holding `mov.b @(r0,r6),r0 ; cmp/eq #12,r0` in Denon's block helper 0x0C03CB20 [C]
HLP_OLD = 0x006C880C
HLP_NEW = 0x006C88FF           # cmp/eq #-1,r0: a type byte is never -1, so SEND/RTN is no longer blocked (lock check stays)
# Panel LED builder [C]: bit 2 / bit 6 of the LED byte = Parameter LED of unit 1 / 2, set from the Parameter byte (+20 / +46) and FORCED when the unit's
# type is 12 (SEND/RTN): 0x0C00FB86 mov.l TYPE,r6 / mov.b @r6,r0 / cmp/eq #12,r0 / bf / bset.b #2 ... mov.b @(1,r6),r0 / cmp/eq #12,r0 / bf / bset.b #6.
# Same change as the helper: 12 -> -1, so in SEND/RTN the LED shows the Parameter byte (= Parallel) like for every other effect.
SLOT_LED0, LED0_OLD, LED0_NEW = 0x0C00FB88, 0x6060880C, 0x606088FF     # mov.b @r6,r0 ; cmp/eq #12,r0
SLOT_LED1, LED1_OLD, LED1_NEW = 0x0C00FB94, 0x880C8B01, 0x88FF8B01     # cmp/eq #12,r0 ; bf
CCR1, CCR1_ICF, CCR1_OCF = 0xFFFC1000, 0x800, 0x008     # cache control [C: boot 0x6000 writes 0x808 (flush both) then 0x101 (both on)]
# Master INS feed in Parallel [C, DSP c67sim of 0x1001F0F4 + SH disassembly of 0x0C003474 / 0x0C003598]: message 0x52 (built by A = 0x0C003474 when the effect goes ON,
# B = 0x0C003598 when it goes OFF) carries the master's routing in one flags byte: bit0 / bit1 = master FED to unit 0 / 1 (DSP gain 0x1001AA38 / 0x1001AA40 = ramp M),
# bit4 = master direct (0x1001A9B8), bit2 = master replaced while ON. For SEND/RTN the SH builds 0x11 / 0x12 while the effect is OFF (fed AND direct), 0x05 / 0x06 while ON.
# The per-channel send of Parallel is scaled by the DSP send level L (0 while OFF), the master's feed is not: Parallel forces the return open (mask 0x40, wet 1.0, DSP
# 0x1001B118 = M * WET) so with the effect OFF the master went through the external effect and came back. Fix: the builders read the unit's type and EFFECT ON through 8
# single-use pool literals; they are pointed at shadow bytes that sh_ref() refreshes (called through the builders' own slot-getter literal) so that a SEND/RTN unit in
# Parallel with the effect OFF looks like "Echo, OFF" (flags 0x14: master direct, NOT fed). Everything else reads Denon's values. Message 0x52 is only rebuilt by Denon
# on EFFECT ON/OFF, so h30 (notify type 30 table entry) rebuilds it through A when a Parameter-button press changes a shadow.
SLOT_GA, SLOT_GB = 0x0C003578, 0x0C003808               # slot-getter literals of A and B (0x0C003808 is shared with the 0x53 builders: they only run sh_ref too)
SLOT_ATY1, SLOT_AON1, SLOT_ATY0, SLOT_AON0 = 0x0C003588, 0x0C00358C, 0x0C003590, 0x0C003594      # A: unit 1 type, unit 1 ON, unit 0 type, unit 0 ON
SLOT_BTY1, SLOT_BON1, SLOT_BTY0, SLOT_BON0 = 0x0C00381C, 0x0C003820, 0x0C003824, 0x0C003828      # B: same
SLOT_N30 = 0x0C0BC5BC                                   # notify table entry 30 (table 0x0C0BC544)
A_SITES = (0x0C000F44, 0x0C0014A8, 0x0C001718, 0x0C001984, 0x0C001AF8, 0x0C001D18, 0x0C006668, 0x0C006820, 0x0C006A98)   # pool literals that hold builder A's address
N30_ORIG, BLD_A, SLOT_GETTER = 0x0C0013B4, 0x0C003474, 0x0C002094
ONBYTE = 0x0C51AEE0                                     # unit 0 EFFECT ON byte (0x0C51AEC8 + 0x18), unit 1 at +26
UNIT_GLOB = 0x0C0C417C                                  # unit of the notify being handled
import os
MASTER_FIX = os.environ.get('MASTER_FIX','0') == '1'   # bisect switch (V26): shadow bytes + h30 for the master INS feed
DATA_SLOTS = (15 + len(A_SITES) if MASTER_FIX else 4)                                         # message copier, time-line text draw, 2 x type setter, 2 slot getters, 8 type/ON literals, notify 30
UNIT_ID = 0x0C5254DF           # unit of the current button event
EVENT_FN = 0x0C021C30          # returns the event word
SETTER = 0x0C0240F8            # unit, state -> per-unit Parameter byte
NOTIFY = 0x0C03979A            # (30, unit, value, state, 0): LED / event
FLAG = 0x0C51AEDC              # per-unit Parameter ON byte, stride 26
PARAM = 0x0C51AEDA             # per-unit PARAMETER knob value (u16), stride 26
TYPE = 0x0C51AF00              # per-unit effect type byte; 12 = SEND/RTN
LOCK = 0x0C51AF14              # Denon's "ignore buttons" byte
ONE = 0x3F800000
MASK_ON = 0x40

# Display [C]: the time line of each unit is drawn only by the full main-screen redraw (0x0C011C90 -> 0x0C0122E8(value, time, unit)), on a freshly
# painted background. At its end the ms value (itoa 0x0C04047C into buffer 0x0C4CB008) and "ms" (0x0C0BD94C) are drawn with the 8x16 text routine
# 0x0C027DCE (r4 string, r5 x, r6 y, r7 colour; transparent) through the literal 0x0C012EB4, at x = 161 * unit + 92 / + 135, y = 99. For types 9, 10
# and 12 that part is skipped (0x0C012D6A: cmp/eq #9 / #10 / #12), which is why the field is empty on SEND/RTN.
SLOT_TXT, TXT_FN = 0x0C012EB4, 0x0C027DCE
VAL_BUF, STR_MS = 0x0C4CB008, 0x0C0BD94C
SLOT_SKIP, SKIP_OLD, SKIP_NEW = 0x0C012D74, 0x8902880C, 0x890288FF     # bt ; cmp/eq #12,r0 -> #-1: SEND/RTN reaches the value draw
SCREEN = 0x0C51AC4C                             # current screen word; 0x201 = main screen
SET_FLG = 0x0C02DCE6                            # set_flg(id, pattern); display task waits on flag 3, bit 0x10 = full main-screen redraw
# Effect type change [C]: effect-select handler (code 88) commits the new type through setter 0x0C024122 (r4 unit, r5 type), literals:
SLOT_TY0, SLOT_TY1, TYPE_SET = 0x0C03C990, 0x0C03CBF0, 0x0C024122
import gen_dsp_sendlvl as D  # noqa: E402  (DSP side of the send level; its package patch is patches/dsp/002-dsp-sendlvl.yaml)
DSP_VARS = D.VARS                               # DSP {L, g} of EFX1, then EFX2 (8 bytes each); L = 1.0 means Denon's send untouched
CODE_SLOTS = [(SLOT_HLP, HLP_OLD, HLP_NEW), (SLOT_LED0, LED0_OLD, LED0_NEW), (SLOT_LED1, LED1_OLD, LED1_NEW), (SLOT_SKIP, SKIP_OLD, SKIP_NEW)]
# Tails for Delay (gen_tails.py): 20 halfword sites (cmp/eq #1,r0 -> tst #0xFE,r0), widened to the aligned word that holds each one
import gen_tails as TL  # noqa: E402
_tw = {}
for _a, _o, _n in TL.SLOTS:
    _al = _a & ~3
    _w = F.be32(ORIG, F.fl(_al))
    _hi = _a == _al                                 # halfword in the upper (first) or lower half of the big-endian word
    _old = (_w >> 16) if _hi else (_w & 0xFFFF)
    assert _old == _o, hex(_a)
    _nw = _tw.get(_al, _w)
    _tw[_al] = (_nw & 0x0000FFFF) | (_n << 16) if _hi else (_nw & 0xFFFF0000) | _n
DELAY_TAILS = False                              # owner (2026-11-21) prefers Delay's stock cut-off; gen_tails.py stays available
if DELAY_TAILS:
    CODE_SLOTS += [(_al, F.be32(ORIG, F.fl(_al)), _nw) for _al, _nw in sorted(_tw.items())]
EFX_CUE_ALL = os.environ.get('EFX_CUE_ALL','1') == '1'                               # experiment (owner 2026-11-21: EFX CUE with the effect OFF works on Delay): give every type Delay's OFF send flags
if EFX_CUE_ALL:
    import gen_efxcue as EC  # noqa: E402
    CODE_SLOTS += list(EC.SLOTS)
CUE_MENU = False                                 # V25: OFF. gen_cuemenu.py stored its two settings in bytes 96/97 of the settings record, which alias the live channel struct at 0x0C51AD94
                                                 # (input source / routing): owner saw scrambled inputs + routing after reboots. Do not re-enable before the storage is redesigned.
CM_CALL = ("        mov.l   L_cmenu,r1              ! CUE / VU Pre-/Post-EQ menu (gen_cuemenu.py, flash 0xDFC00); runs after Filter Control's slots are patched\n"
           "        jsr     @r1\n        nop\n") if CUE_MENU else ""
CM_LIT = "L_cmenu: .long  0xDFC00\n" if CUE_MENU else ""
A_CNT = F.be32(ORIG, F.fl(0x0C00357C))
MFIX_SLOTS = (f"""        .long   {SLOT_GA:#x}, {SLOT_GETTER:#x}, {EXT_RAM:#x} + g52 - ext_start
        .long   {SLOT_GB:#x}, {SLOT_GETTER:#x}, {EXT_RAM:#x} + g52 - ext_start
        .long   {SLOT_ATY1:#x}, {TYPE + 1:#x}, {EXT_RAM:#x} + shd - ext_start + 1
        .long   {SLOT_AON1:#x}, {ONBYTE + 26:#x}, {EXT_RAM:#x} + shd - ext_start + 3
        .long   {SLOT_ATY0:#x}, {TYPE:#x}, {EXT_RAM:#x} + shd - ext_start + 0
        .long   {SLOT_AON0:#x}, {ONBYTE:#x}, {EXT_RAM:#x} + shd - ext_start + 2
        .long   {SLOT_BTY1:#x}, {TYPE + 1:#x}, {EXT_RAM:#x} + shd - ext_start + 1
        .long   {SLOT_BON1:#x}, {ONBYTE + 26:#x}, {EXT_RAM:#x} + shd - ext_start + 3
        .long   {SLOT_BTY0:#x}, {TYPE:#x}, {EXT_RAM:#x} + shd - ext_start + 0
        .long   {SLOT_BON0:#x}, {ONBYTE:#x}, {EXT_RAM:#x} + shd - ext_start + 2
        .long   {SLOT_N30:#x}, {N30_ORIG:#x}, {EXT_RAM:#x} + h30 - ext_start""" + "".join(f"\n        .long   {s:#x}, {BLD_A:#x}, {EXT_RAM:#x} + a2 - ext_start" for s in A_SITES)) if MASTER_FIX else ""
EXT_ASM = f"""
        .text
ext_start:
ext_install:                            ! called from Filter Control's hook, normal mode only; keeps r8..r15 and pr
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
        mova    slots,r0                ! (slot, Denon's value, new value): rewrite only if the slot still holds Denon's value
        mov     r0,r9
        mov     #{DATA_SLOTS + len(CODE_SLOTS)},r8
ps:     mov.l   @r9+,r3
        mov.l   @r9+,r10
        mov.l   @r9+,r2
        mov.l   @r3,r0
        cmp/eq  r10,r0
        bf      nx
        mov.l   L_unc,r1
        or      r3,r1
        mov.l   r2,@r1                  ! uncached alias first: SDRAM changes at once (also right for an instruction word)
        mov.l   r2,@r3
nx:     dt      r8
        bf      ps
        mov.l   L_icf,r1                ! instruction words were changed: invalidate the I-cache (run from the uncached flash mirror)
        jsr     @r1
        nop
        mov.l   L_type,r1               ! a unit already on SEND/RTN starts in Insert (same rule as on a type change)
        mov.l   L_flag,r2
        mov     #0,r9                   ! r9 = 1 if a unit is on SEND/RTN
        mov.b   @r1,r0
        cmp/eq  #12,r0
        bf      i_u1
        mov     #0,r0
        mov.b   r0,@r2
        mov     #1,r9
i_u1:   mov     #1,r0
        add     r0,r1
        mov.b   @r1,r0
        cmp/eq  #12,r0
        bf      i_rd
        add     #26,r2
        mov     #0,r0
        mov.b   r0,@r2
        mov     #1,r9
i_rd:   bsr     sh_ref                  ! shadow bytes start in sync with Denon's per-unit state (after a SEND/RTN unit was reset to Insert)
        nop
        tst     r9,r9
        bt      i_end
        mov.l   L_scr,r1                ! main screen already up: let Denon redraw it so the label shows INSERT
        mov.l   @r1,r1
        mov.l   L_main,r2
        cmp/eq  r2,r1
        bf      i_end
        mov     #3,r4
        mov     #16,r5
        mov.l   L_setflg,r1
        jsr     @r1
        nop
i_end:  mov.l   L_disp,r1               ! display extension (gen_disp_ext.py, flash 0xDF800): bar scale + faster ms step
        jsr     @r1
        nop
        mov.l   L_eg,r1                 ! EFX CUE gate for Echo/Reverb (gen_efxgate.py, flash 0xE0000)
        jsr     @r1
        nop
        mov.l   L_ef,r1                 ! Echo feedback (gen_echofb.py, flash 0xE1000)
        jsr     @r1
        nop
        mov.l   L_cr,r1                 ! bit crusher (gen_crusher.py, flash 0xE2000)
        jsr     @r1
        nop
        mov.l   L_rv,r1                 ! reverb (gen_reverb.py, flash 0xE4000)
        jsr     @r1
        nop
{CM_CALL}        mov.l   @r15+,r10
        mov.l   @r15+,r9
        mov.l   @r15+,r8
        lds.l   @r15+,pr
        rts
        nop
icf:                                    ! CCR1 |= ICF (OCF kept 0: dirty operand-cache data is never dropped); Denon's boot does the same write
        mov.l   C_ccr1,r1
        mov.l   @r1,r0
        mov     #{CCR1_OCF},r2
        tst     r2,r0
        bf      icf_x                   ! OCF reads as set (never expected): do not write CCR1 at all
        mov.l   C_icf,r2
        or      r2,r0
        mov.l   r0,@r1
        nop
        mov.l   @r1,r0                  ! read back, as Denon does after writing CCR1
icf_x:  rts
        nop
        .align  2
C_ccr1: .long   {CCR1:#x}
C_icf:  .long   {CCR1_ICF:#x}
L_icf:  .long   {0x20000000 + EXT_FLASH:#x} + icf - ext_start
L_src:  .long   {EXT_FLASH:#x}
L_disp: .long   0xDF800
L_eg:   .long   0xE0000
L_ef:   .long   0xE1000
L_cr:   .long   0xE2000
L_rv:   .long   0xE4000
{CM_LIT}L_dstc: .long   {EXT_RAM:#x}
L_dstu: .long   {EXT_RAM + 0x20000000:#x}
L_nw:   .long   (blob_end - ext_start) / 4
L_unc:  .long   0x20000000
L_type: .long   {TYPE:#x}
L_flag: .long   {FLAG:#x}
L_scr:  .long   {SCREEN:#x}
L_main: .long   0x201
L_setflg: .long {SET_FLG:#x}
slots:  .long   {SLOT_MSG:#x}, {MSG_COPY:#x}, {EXT_RAM:#x} + par_send - ext_start
        .long   {SLOT_TXT:#x}, {TXT_FN:#x}, {EXT_RAM:#x} + txt - ext_start
        .long   {SLOT_TY0:#x}, {TYPE_SET:#x}, {EXT_RAM:#x} + set_type - ext_start
        .long   {SLOT_TY1:#x}, {TYPE_SET:#x}, {EXT_RAM:#x} + set_type - ext_start
{MFIX_SLOTS}
{chr(10).join(f"        .long   {a:#x}, {o:#x}, {n:#x}" for a, o, n in CODE_SLOTS)}

par_send:                               ! r4 = data after the 4 header bytes [0, flags, unit, mask], r5 = floats {{ret, dry, wet}}, r6 = 3, pr = builder
        mov     r4,r1
        add     #-2,r1
        mov.b   @r1,r3                  ! unit
        extu.b  r3,r3
        mov     #1,r2
        cmp/hi  r2,r3                   ! unit > 1: not ours
        bt      p_orig
        mov     #0,r0
        tst     r3,r3
        bt      p_i0
        mov     #26,r0
p_i0:   mov.l   P_flag,r2
        mov.b   @(r0,r2),r0             ! unit's Parameter byte
        sts.l   pr,@-r15
        mov.l   r4,@-r15
        mov.l   r5,@-r15
        mov.l   r6,@-r15
        mov.l   r0,@-r15
        tst     r0,r0                   ! r0 = state 0/1
        mov     #0,r0
        bt      p_n
        mov     #1,r0
p_n:    mov.l   P_drawn,r1
        add     r3,r1
        mov.b   @r1,r2
        extu.b  r2,r2
        mov     #-1,r4
        extu.b  r4,r4
        cmp/eq  r4,r2                   ! label state unknown: nothing to refresh
        bt      p_nr
        cmp/eq  r0,r2                   ! the label already shows this state
        bt      p_nr
        mov.l   P_scr,r1
        mov.l   @r1,r1
        mov.l   P_main,r2
        cmp/eq  r2,r1                   ! only on the main screen (a full redraw elsewhere would paint over it)
        bf      p_nr
        mov     #3,r4
        mov     #16,r5
        mov.l   P_setflg,r1             ! ask the display task for Denon's full main-screen redraw
        jsr     @r1
        nop
p_nr:   mov.l   @r15+,r0
        mov.l   @r15+,r6
        mov.l   @r15+,r5
        mov.l   @r15+,r4
        lds.l   @r15+,pr
        sts.l   pr,@-r15                ! keep the builder's return while sl_set is called
        mov.l   r4,@-r15
        mov.l   r5,@-r15
        mov.l   r6,@-r15
        mov     r4,r2
        add     #-1,r2                  ! r2 -> routing mask byte
        mov.l   P_one,r7                ! Insert: send level 1.0 (DSP leaves Denon's send untouched), message unchanged
        tst     r0,r0
        bf      p_parl
        mov.b   @r2,r0                  ! Insert with the effect OFF: Denon (master, stock) or the EFX CUE patch (channels) keeps feeding the external effect and only the return is closed, so switching to
        mov     r0,r1                   ! Parallel opened the return on a running effect (burst). Close the send instead: send level 0 (any SEND/RTN unit, channel or master).
        and     #{MASK_ON},r0
        tst     r0,r0
        bf      p_lvl
        mov     #0,r7
        bra     p_lvl
        nop
p_parl: mov.b   @r2,r0
        mov     r0,r1
        and     #0x30,r0                ! mask bit 4 / 5: the master is assigned to this unit (DSP: master direct gain = DRY, master return gain = WET; return closed while the ON bit is off)
        tst     r0,r0
        bt      p_chan
        mov     r1,r0                   ! master Parallel (as for channels): send level = DRY/WET wet value with EFFECT ON, 0 without (the DSP scales the master feed with it too);
        and     #{MASK_ON},r0           ! dry stays 1.0, the return reaches the master at the PARAMETER (return) level and stays open (tails)
        tst     r0,r0
        mov     #0,r7
        bt      p_mst
        mov.l   @(8,r5),r7
p_mst:  mov.l   P_one,r0
        mov.l   r0,@(4,r5)              ! dry = 1.0
        mov.l   r0,@(8,r5)              ! wet = 1.0 as for the channels: the DSP applies RET (the PARAMETER knob) to the return separately, so wet := ret would square it
        mov     r1,r0
        or      #{MASK_ON},r0
        mov.b   r0,@r2
        bra     p_lvl
        nop
p_chan: mov     r1,r0
        and     #{MASK_ON},r0
        tst     r0,r0
        mov     #0,r7                   ! Parallel, EFFECT ON off: send level 0 (nothing new goes out, the return keeps ringing)
        bt      p_par
        mov.l   @(8,r5),r7              ! Parallel, EFFECT ON: send level = Denon's wet value of the DRY/WET knob
p_par:  mov.l   P_one,r0
        mov.l   r0,@(4,r5)              ! dry = 1.0
        mov.l   r0,@(8,r5)              ! wet = 1.0: return at the level PARAMETER sets (RTN LEVEL)
        mov     r1,r0
        or      #{MASK_ON},r0
        mov.b   r0,@r2                  ! return always open in Parallel (tails)
p_lvl:  mov     r4,r1
        add     #-2,r1
        mov.b   @r1,r4
        extu.b  r4,r4                   ! unit
        mov     r7,r5
        bsr     sl_set
        nop
        mov.l   @r15+,r6
        mov.l   @r15+,r5
        mov.l   @r15+,r4
        lds.l   @r15+,pr
p_orig: mov.l   P_copy,r1
        jmp     @r1
        nop

sh_ref:                                 ! shadow bytes {{type0, type1, on0, on1}}: a SEND/RTN unit in Parallel with EFFECT ON off looks like "Echo, OFF"; clobbers r1..r3
        mov.l   R_tp,r1
        mov.b   @r1,r2
        extu.b  r2,r2                   ! type of unit 0
        mov.l   R_on0,r1
        mov.b   @r1,r3
        extu.b  r3,r3                   ! EFFECT ON of unit 0
        mov.l   R_pa0,r1
        mov.b   @r1,r1
        extu.b  r1,r1                   ! Parameter byte of unit 0
        mov     #12,r0
        cmp/eq  r0,r2
        bf      sr_k0
        tst     r1,r1
        bt      sr_k0
        tst     r3,r3                   ! SEND/RTN in Parallel: OFF -> "Echo, OFF" (direct only); ON -> "SEND/RTN, OFF" (fed + direct, master not replaced); ON shadow always 0
        bf      sp0
        mov     #1,r2
sp0:   mov     #0,r3
sr_k0:  mov.l   R_shd,r1
        mov.b   r2,@r1
        add     #2,r1
        mov.b   r3,@r1
        mov.l   R_tp,r1
        add     #1,r1
        mov.b   @r1,r2
        extu.b  r2,r2                   ! type of unit 1
        mov.l   R_on1,r1
        mov.b   @r1,r3
        extu.b  r3,r3
        mov.l   R_pa1,r1
        mov.b   @r1,r1
        extu.b  r1,r1
        mov     #12,r0
        cmp/eq  r0,r2
        bf      sr_k1
        tst     r1,r1
        bt      sr_k1
        tst     r3,r3                   ! SEND/RTN in Parallel: OFF -> "Echo, OFF" (direct only); ON -> "SEND/RTN, OFF" (fed + direct, master not replaced); ON shadow always 0
        bf      sp1
        mov     #1,r2
sp1:   mov     #0,r3
sr_k1:  mov.l   R_shd,r1
        add     #1,r1
        mov.b   r2,@r1
        add     #2,r1
        mov.b   r3,@r1
        rts
        nop

a2:                                     ! stands in for builder A (0x0C003474): Denon's flags, then bit 2 (return added to the master) when the fed unit is SEND/RTN, Parallel, EFFECT ON
        sts.l   pr,@-r15
        mov.l   R_get,r1
        jsr     @r1
        nop
        mov.l   r0,@-r15                ! slot pointer (0 = ring full: A writes nothing)
        mov.l   R_cnt,r1
        mov.l   @r1,r2
        mov.l   r2,@-r15                ! message counter before A
        mov.l   R_bld,r1
        jsr     @r1
        nop
        mov.l   @r15+,r2
        mov.l   @r15+,r1
        tst     r1,r1
        bt      a2_end
        mov     #10,r3
a2_m:   cmp/hs  r3,r2
        bf      a2_f
        sub     r3,r2
        bra     a2_m
        nop
a2_f:   add     #12,r1
a2_w:   tst     r2,r2
        bt      a2_g
        add     #24,r1
        add     #-1,r2
        bra     a2_w
        nop
a2_g:   mov.b   @r1,r4                  ! r1 = the flags byte A just wrote
        mov     #1,r0
        tst     r0,r4
        bt      a2_u1
        mov.l   R_tp,r5
        mov.l   R_on0,r6
        mov.l   R_pa0,r7
        bra     a2_c
        nop
a2_u1:  mov     #2,r0
        tst     r0,r4
        bt      a2_end
        mov.l   R_tp,r5
        add     #1,r5
        mov.l   R_on1,r6
        mov.l   R_pa1,r7
a2_c:   mov.b   @r5,r0
        cmp/eq  #12,r0
        bf      a2_end
        mov.b   @r6,r0
        tst     r0,r0
        bt      a2_end
        mov.b   @r7,r0
        tst     r0,r0
        bt      a2_end
        mov     r4,r0
        or      #4,r0
        mov.b   r0,@r1
a2_end: lds.l   @r15+,pr
        rts
        nop

sh_sig:                                 ! r2 = the 4 shadow bytes as one word; clobbers r1, r3
        mov.l   R_shd,r1
        mov.b   @r1,r2
        extu.b  r2,r2
        add     #1,r1
        mov.b   @r1,r3
        extu.b  r3,r3
        shll8   r3
        or      r3,r2
        add     #1,r1
        mov.b   @r1,r3
        extu.b  r3,r3
        shll8   r3
        shll8   r3
        or      r3,r2
        add     #1,r1
        mov.b   @r1,r3
        extu.b  r3,r3
        shll8   r3
        shll8   r3
        shll8   r3
        or      r3,r2
        rts
        nop

g52:                                    ! stands in for Denon's slot getter in the message 0x52 builders: refresh the shadows, then the getter
        sts.l   pr,@-r15
        mov.l   R_get,r1
        jsr     @r1
        nop
        mov.l   r0,@-r15
        bsr     sh_ref
        nop
        mov.l   @r15+,r0
        lds.l   @r15+,pr
        rts
        nop

h30:                                    ! notify type 30 (Denon's 0x0C0013B4): if the Parameter byte of a SEND/RTN unit changed a shadow, rebuild message 0x52 first
        sts.l   pr,@-r15
        mov.l   r4,@-r15                ! Denon's handler needs r4..r7 unchanged; this code and builder A (0x0C003474) both clobber them
        mov.l   r5,@-r15
        mov.l   r6,@-r15
        mov.l   r7,@-r15
        bsr     sh_sig
        nop
        mov.l   r2,@-r15
        bsr     sh_ref
        nop
        bsr     sh_sig
        nop
        mov.l   @r15+,r3
        cmp/eq  r2,r3
        bt      h_end
h_snd:  mov.l   R_a2,r1
        jsr     @r1
        nop
h_end:  mov.l   @r15+,r7
        mov.l   @r15+,r6
        mov.l   @r15+,r5
        mov.l   @r15+,r4
        lds.l   @r15+,pr
        mov.l   R_n30,r1
        jmp     @r1
        nop
        .align  2
R_tp:   .long   {TYPE:#x}
R_on0:  .long   {ONBYTE:#x}
R_on1:  .long   {ONBYTE + 26:#x}
R_pa0:  .long   {FLAG:#x}
R_pa1:  .long   {FLAG + 26:#x}
R_shd:  .long   {EXT_RAM:#x} + shd - ext_start
R_get:  .long   {SLOT_GETTER:#x}
R_bld:  .long   {BLD_A:#x}
R_cnt:  .long   {A_CNT:#x}
R_a2:   .long   {EXT_RAM:#x} + a2 - ext_start
R_n30:  .long   {N30_ORIG:#x}

txt:                                    ! time-line text draw (8x16): r4 string, r5 x, r6 y, r7 colour; only called from the full redraw
        mov     #0,r3
        mov.l   T_161,r1
        cmp/hs  r1,r5                   ! x >= 161: unit 2
        bf      t_u
        mov     #1,r3
t_u:    mov.l   T_type,r1
        add     r3,r1
        mov.b   @r1,r0
        cmp/eq  #12,r0
        bf      t_go                    ! not SEND/RTN: Denon's text, unchanged
        mov.l   T_ms,r0
        cmp/eq  r0,r4
        bf      t_val
        rts                             ! "ms" on SEND/RTN: not drawn
        nop
t_val:  mov.l   T_buf,r0
        cmp/eq  r0,r4
        bf      t_go
        mov.l   T_drawn,r1
        add     r3,r1                   ! r1 = &drawn[unit]
        mov     #0,r0
        tst     r3,r3
        bt      t_f
        mov     #26,r0
t_f:    mov.l   T_flag,r2
        mov.b   @(r0,r2),r0
        tst     r0,r0
        mov     #0,r0
        bt      t_n
        mov     #1,r0                   ! r0 = current state 0/1
t_n:    mov.b   r0,@r1                  ! remember what the screen shows
        tst     r0,r0
        mov.l   T_ins,r4
        bt      t_x
        mov.l   T_par,r4
        add     #-16,r5                 ! PARALLEL: 2 characters longer
t_x:    add     #11,r5                  ! right edge = right edge of "ms" (x + 59)
t_go:   mov.l   T_draw,r0
        jmp     @r0
        nop

set_type:                               ! Denon's type setter wrapper: r4 unit, r5 new type
        mov     #1,r1
        cmp/hi  r1,r4
        bt      s_go
        mov.l   T_type,r2
        mov     r4,r0
        mov.b   @(r0,r2),r1
        extu.b  r1,r1                   ! old type
        extu.b  r5,r3                   ! new type
        cmp/eq  r1,r3
        bt      s_go
        mov     #12,r0
        cmp/eq  r0,r1
        bt      s_clr                   ! leaving SEND/RTN
        cmp/eq  r0,r3
        bf      s_go                    ! not entering SEND/RTN either: Denon's behaviour (state carries over)
s_clr:  mov     #0,r0
        tst     r4,r4
        bt      s_i
        mov     #26,r0
s_i:    mov.l   T_flag,r2
        add     r0,r2
        mov     #0,r0
        mov.b   r0,@r2                  ! Parameter OFF (= Insert on SEND/RTN)
        mov.l   T_drawn,r2
        add     r4,r2
        mov     #-1,r0
        mov.b   r0,@r2                  ! label state unknown until the next full redraw
        sts.l   pr,@-r15
        mov.l   r4,@-r15
        mov.l   r5,@-r15
        mov.l   P_one,r5
        bsr     sl_set                  ! send level back to 1.0 (Denon's send) for this unit
        nop
        mov.l   @r15+,r5
        mov.l   @r15+,r4
        lds.l   @r15+,pr
s_go:   mov.l   T_set,r0
        jmp     @r0
        nop

sl_set:                                 ! r4 unit (0/1), r5 send level (float bits) -> DSP send level L of that unit, via Denon's UHPI write, interrupts masked
        sts.l   pr,@-r15
        mov.l   r11,@-r15
        mov.l   S_buf,r1
        mov.l   r5,@r1
        shll2   r4
        shll    r4                      ! unit * 8
        mov.l   S_vars,r0
        add     r0,r4                   ! DSP address of L
        mov     r1,r5
        mov     #4,r6
        stc     sr,r11
        mov     r11,r0
        or      #0xF0,r0
        ldc     r0,sr
        mov.l   S_wr,r1
        jsr     @r1
        nop
        ldc     r11,sr
        mov.l   @r15+,r11
        lds.l   @r15+,pr
        rts
        nop
        .align  2
S_buf:  .long   {EXT_RAM:#x} + lbuf - ext_start
S_vars: .long   {DSP_VARS:#x}
S_wr:   .long   {F.UHPI_WRITE:#x}
P_flag: .long   {FLAG:#x}
P_one:  .long   {ONE:#x}
P_copy: .long   {MSG_COPY:#x}
P_drawn: .long  {EXT_RAM:#x} + drawn - ext_start
P_scr:  .long   {SCREEN:#x}
P_main: .long   0x201
P_setflg: .long {SET_FLG:#x}
T_161:  .long   161
T_ms:   .long   {STR_MS:#x}
T_buf:  .long   {VAL_BUF:#x}
T_drawn: .long  {EXT_RAM:#x} + drawn - ext_start
T_flag: .long   {FLAG:#x}
T_ins:  .long   {EXT_RAM:#x} + s_ins - ext_start
T_par:  .long   {EXT_RAM:#x} + s_par - ext_start
T_draw: .long   {TXT_FN:#x}
T_type: .long   {TYPE:#x}
T_set:  .long   {TYPE_SET:#x}
        .align  2
lbuf:   .long   0                       ! source word of the UHPI write
drawn:  .byte   0xFF, 0xFF              ! state the label shows per unit (0xFF = unknown)
shd:    .byte   0, 0, 0, 0              ! shadow copies read by the message 0x52 builders: type 0, type 1, EFFECT ON 0, EFFECT ON 1
s_ins:  .asciz  "INSERT"
s_par:  .asciz  "PARALLEL"
        .align  4
blob_end:
"""
EXT_CODE, EXT_SYMS = F.assemble(EXT_ASM)
assert len(EXT_CODE) % 16 == 0 and EXT_SYMS["blob_end"] == len(EXT_CODE), (len(EXT_CODE), EXT_SYMS["blob_end"])
XSYM = lambda n: EXT_RAM + EXT_SYMS[n] - EXT_SYMS["ext_start"]
DATA_SL_ALL = [(SLOT_MSG, MSG_COPY, XSYM("par_send")), (SLOT_TXT, TXT_FN, XSYM("txt")), (SLOT_TY0, TYPE_SET, XSYM("set_type")), (SLOT_TY1, TYPE_SET, XSYM("set_type")),
           (SLOT_GA, SLOT_GETTER, XSYM("g52")), (SLOT_GB, SLOT_GETTER, XSYM("g52")),
           (SLOT_ATY1, TYPE + 1, XSYM("shd") + 1), (SLOT_AON1, ONBYTE + 26, XSYM("shd") + 3), (SLOT_ATY0, TYPE, XSYM("shd")), (SLOT_AON0, ONBYTE, XSYM("shd") + 2),
           (SLOT_BTY1, TYPE + 1, XSYM("shd") + 1), (SLOT_BON1, ONBYTE + 26, XSYM("shd") + 3), (SLOT_BTY0, TYPE, XSYM("shd")), (SLOT_BON0, ONBYTE, XSYM("shd") + 2),
           (SLOT_N30, N30_ORIG, XSYM("h30"))] + [(s, BLD_A, XSYM("a2")) for s in A_SITES]
DATA_SL = DATA_SL_ALL if MASTER_FIX else DATA_SL_ALL[:4]
assert len(DATA_SL) == DATA_SLOTS and all(F.be32(ORIG, F.fl(a)) == o and a % 4 == 0 for a, o, _ in DATA_SL)
assert F.be32(ORIG, F.fl(0x0C012EB8)) == VAL_BUF and F.be32(ORIG, F.fl(0x0C012EC0)) == STR_MS and ORIG[F.fl(STR_MS):F.fl(STR_MS) + 3] == b"ms\0"
assert set(ORIG[EXT_FLASH:EXT_FLASH + len(EXT_CODE)]) == {0xFF}
assert EXT_FLASH >= F.BLOB_FLASH + len(F.BLOB) and EXT_FLASH + len(EXT_CODE) <= 0x100000
assert F.STAGE_LO <= EXT_RAM and EXT_RAM + len(EXT_CODE) <= F.STAGE_HI and EXT_RAM >= F.RES_RAM + len(F.BLOB)

# ---- Filter Control's hook with one extra call (normal mode only: reached after the mode check; also when the DSP wait times out)
HOOK_ASM = F.HOOK_ASM
assert HOOK_ASM.count("        bt      out\n") == 1 and HOOK_ASM.count("\nout:    mov     r10,r0\n") == 1 and HOOK_ASM.count("L_apply:") == 1
HOOK_ASM = HOOK_ASM.replace("        bt      out\n", "        bt      extout\n")
HOOK_ASM = HOOK_ASM.replace("\nout:    mov     r10,r0\n", "\nextout: mov.l   L_ext,r1\n        jsr     @r1\n        nop\nout:    mov     r10,r0\n")
HOOK_ASM = HOOK_ASM.replace("L_apply:", f"L_ext:     .long {EXT_FLASH:#x}\nL_apply:")
HOOK2, _ = F.assemble(HOOK_ASM)
assert F.HOOK_FLASH + len(HOOK2) <= F.BLOB_FLASH
assert F.delay_slots_are_nops(HOOK2[:HOOK2.index(bytes.fromhex("000b0009")) + 4], F.HOOK_FLASH) is None
assert F.delay_slots_are_nops(EXT_CODE[:EXT_SYMS["C_ccr1"]], EXT_RAM) is None
assert F.delay_slots_are_nops(EXT_CODE[EXT_SYMS["par_send"]:EXT_SYMS["R_tp"]], XSYM("par_send")) is None          # (the literal pool R_tp.. is data)
assert F.delay_slots_are_nops(EXT_CODE[EXT_SYMS["txt"]:EXT_SYMS["S_buf"]], XSYM("txt")) is None
assert all(F.be32(ORIG, F.fl(a)) == o and a % 4 == 0 for a, o, _ in CODE_SLOTS)
assert F.delay_slots_are_nops(EXT_CODE[EXT_SYMS["icf"]:EXT_SYMS["C_ccr1"]], 0x20000000 + EXT_FLASH + EXT_SYMS["icf"]) is None
import guard_update_path as G  # noqa: E402
_rs = G.load_ranges()
_prot = lambda a: any(s <= F.fl(a) < e for s, e in _rs)
assert _prot(SLOT_LED0) and _prot(SLOT_LED1) and not _prot(SLOT_HLP)    # (SLOT_SKIP / SLOT_TXT: display code, same rule)   # LED words are update-path code: RAM-only, mode 0 only (never in flash)


def image(cue_menu=True):
    img = bytearray(_F_IMAGE())
    img[F.HOOK_FLASH:F.HOOK_FLASH + len(HOOK2)] = HOOK2
    img[EXT_FLASH:EXT_FLASH + len(EXT_CODE)] = EXT_CODE
    dx = _dx()
    img[dx.DX_FLASH:dx.DX_FLASH + len(dx.CODE)] = dx.CODE      # display extension (called at the end of ext_install)
    eg = _eg()
    img[eg.EG_FLASH:eg.EG_FLASH + len(eg.CODE)] = eg.CODE      # EFX CUE gate (called after the display extension)
    ef = _ef()
    img[ef.EF_FLASH:ef.EF_FLASH + len(ef.CODE)] = ef.CODE      # Echo feedback (called after the EFX CUE gate)
    cr = _cr()
    img[cr.CR_FLASH:cr.CR_FLASH + len(cr.CODE)] = cr.CODE      # bit crusher (called after the Echo feedback)
    rv = _rv()
    img[rv.RV_FLASH:rv.RV_FLASH + len(rv.CODE)] = rv.CODE      # reverb (called last)
    img[rv.IMG_FLASH:rv.IMG_FLASH + len(rv.FIMG)] = rv.FIMG      # its DSP code
    if not cue_menu:
        img[rv.RV_FLASH:rv.RV_FLASH + 4] = bytes.fromhex("000B0009")
        img[cr.CR_FLASH:cr.CR_FLASH + 4] = bytes.fromhex("000B0009")
        img[ef.EF_FLASH:ef.EF_FLASH + 4] = bytes.fromhex("000B0009")   # test only, rts / nop: Filter Control's own tests expect to own its four filter slots
    cm = _cm() if CUE_MENU else None                          # gen_cuemenu.py is a parked local tool, only needed when CUE_MENU is on
    if cue_menu and CUE_MENU:
        img[cm.CM_FLASH:cm.CM_FLASH + len(cm.CODE)] = cm.CODE  # CUE Pre/Post-EQ menu (called after the display extension)
    elif CUE_MENU:
        img[cm.CM_FLASH:cm.CM_FLASH + 4] = bytes.fromhex("000B0009")   # test only: rts / nop (Filter Control's own tests expect to be the last in the slot chain)
    return img


def _dx():
    import gen_disp_ext                                          # lazy: gen_disp_ext itself imports this module
    return gen_disp_ext


def _eg():
    import gen_efxgate                                          # lazy, like _dx
    return gen_efxgate


def _ef():
    import gen_echofb                                           # lazy, like _dx
    return gen_echofb


def _cr():
    import gen_crusher                                           # lazy, like _dx
    return gen_crusher


def _rv():
    import gen_reverb                                            # lazy, like _dx
    return gen_reverb


def _late(slots):
    """slots without those that a later blob (Echo feedback, crusher, reverb) takes over in its turn"""
    late = {a for g in (_ef(), _cr(), _rv()) for a, _, _ in g.SLOTS}
    return [x for x in slots if x[0] not in late]


def _final():
    """last writer of each slot of the later blobs"""
    return {a: n for g in (_ef(), _cr(), _rv()) for a, _, n in g.SLOTS}.items()


def _cm():
    import gen_cuemenu                                           # lazy, like _dx
    return gen_cuemenu


# ---------------------------------------------------------------- emulator: Filter Control's Emu plus the few opcodes this code needs
_src = inspect.getsource(F.Emu).replace("class Emu:", "class Emu2(F.Emu):", 1)
_extra = """            elif hw >> 12 == 0 and hw & 0xFF == 0x2A: s.r[n] = s.pr                                                  # sts pr,rn
            elif hw >> 12 == 1: s.wr(s.r[n] + 4 * (hw & 0xF), s.r[m], 4)                                            # mov.l rm,@(disp,rn)
            elif hw >> 12 == 0 and hw & 0xF == 0xD: s.r[n] = (lambda v: (v - 0x10000 if v & 0x8000 else v) & 0xFFFFFFFF)(s.rd(s.r[0] + s.r[m], 2))   # mov.w @(r0,rm),rn
            else:
                raise Stop(("unimplemented\""""
_src = _src.replace("""            else:
                raise Stop(("unimplemented\"""", _extra, 1)
_ns = dict(F.__dict__)
_ns["F"] = F
exec(compile(_src, "Emu2", "exec"), _ns)
Emu2 = _ns["Emu2"]

RETA = 0x0C123456
STK = 0x0C700000


def be32(img, o):
    return struct.unpack(">I", img[o:o + 4])[0]


A_SIM = None


def stubs(log, ev=0x0100):
    def rec(name, nargs=0):
        def f(e):
            log.append((name, [e.r[4], e.r[5], e.r[6], e.r[7]], e.rd(e.r[15], 4)))
            e.clob()
        return f

    def copy(e):                                           # Denon's message copier: record the header and the three floats it was given
        log.append(("copy", e.r[4], e.r[5], e.r[6], [e.rd(e.r[5] + 4 * k, 4) for k in range(3)], [e.rd(e.r[4] - 4 + k, 1) for k in range(4)]))
        e.clob()

    def event(e):
        e.clob(); e.r[0] = ev

    def uhpi(e):                                           # Denon's UHPI write: DSP address, the word at the source, length, interrupts masked?
        log.append(("uhpi", e.r[4], e.rd(e.r[5], 4), e.r[6], (e.sr >> 4) & 0xF == 0xF)); e.clob()

    def draw(e):                                           # Denon's text draw: record string, x, y, colour
        log.append(("draw", e.cstr(e.r[4]), e.r[5], e.r[6], e.r[7])); e.clob()

    def getter(e):                                         # Denon's slot getter: a non-zero slot pointer
        log.append(("get",)); e.clob(); e.r[0] = 0x0C4C1234

    bld = rec("bldA")

    def bldA(e):                                           # Denon's builder A: when A_SIM is set, write that flags byte into the ring entry and count the message
        if A_SIM is not None:
            c = e.rd(A_CNT, 4)
            e.wr(0x0C4C1234 + 12 + 24 * (c % 10), A_SIM, 1); e.wr(A_CNT, c + 1, 4)
        bld(e)

    return {SLOT_GETTER: getter, BLD_A: bldA, N30_ORIG: rec("orig30"),
            MSG_COPY: copy, BTN_ORIG: rec("orig_btn"), SETTER: rec("setter"), NOTIFY: rec("notify"), EVENT_FN: event,
            TXT_FN: draw, TYPE_SET: rec("set_type"), SET_FLG: rec("set_flg"), F.UHPI_WRITE: uhpi}


def run(entry, mem, regs=None, ev=0x0100, ret=RETA):
    log = []
    e = Emu2(mem, None, stubs(log, ev))
    e.r = [0x22220000 + k for k in range(16)]
    for k, v in (regs or {}).items():
        e.r[k] = v
    e.r[15] = STK
    e.pr = ret
    before = list(e.r)
    pc = e.run(entry, {ret})
    assert pc == ret and e.pr == ret and e.r[15] == STK and e.sr == 0, (hex(pc), hex(e.pr), hex(e.r[15]))
    assert e.r[8:15] == before[8:15], "callee-saved registers changed"
    return e, log


def base_mem(img):
    return F.mem_of(img)


def check():
    img = image()
    # 1) Filter Control still passes all of its own emulator checks with the modified hook (patched in, ext blob present)
    _mem_of = F.mem_of

    def mem_of_mirror(im):                                 # Filter Control's tests run the whole hook, so they need the uncached flash mirror + CCR1 too
        m = _mem_of(im)
        im = bytearray(im)
        m.update({0x20000000 + a: im[a] for a in list(range(EXT_FLASH, EXT_FLASH + len(EXT_CODE))) + list(range(_dx().DX_FLASH, _dx().DX_FLASH + len(_dx().CODE))) + list(range(_eg().EG_FLASH, _eg().EG_FLASH + len(_eg().CODE))) + list(range(_ef().EF_FLASH, _ef().EF_FLASH + len(_ef().CODE))) + list(range(_cr().CR_FLASH, _cr().CR_FLASH + len(_cr().CODE))) + list(range(_rv().RV_FLASH, _rv().RV_FLASH + len(_rv().CODE))) + (list(range(_cm().CM_FLASH, _cm().CM_FLASH + len(_cm().CODE))) if CUE_MENU else [])})
        m.update({CCR1 + k: b for k, b in enumerate(struct.pack(">I", 0x101))})
        return m
    F.HOOK, F.image, F.mem_of = HOOK2, lambda: image(cue_menu=False), mem_of_mirror
    try:
        F.check()
    finally:
        F.HOOK, F.image, F.mem_of = _F_HOOK, _F_IMAGE, _mem_of
    print("Filter Control checks with the extended hook: OK")

    # 2) boot: normal mode installs the two slots (only when they hold Denon's value); other modes install nothing
    def boot(mode, tweak=None):
        ready = lambda a, k: {F.DSP_DONE: 1, F.DSP_CHECK: 0x3EB4AF90}[a]
        mem = F.mem_of(img); mem[F.MODE_BYTE] = mode
        mem.update({0x20000000 + a: img[a] for a in list(range(EXT_FLASH, EXT_FLASH + len(EXT_CODE))) + list(range(_dx().DX_FLASH, _dx().DX_FLASH + len(_dx().CODE))) + list(range(_eg().EG_FLASH, _eg().EG_FLASH + len(_eg().CODE))) + list(range(_ef().EF_FLASH, _ef().EF_FLASH + len(_ef().CODE))) + list(range(_cr().CR_FLASH, _cr().CR_FLASH + len(_cr().CODE))) + list(range(_rv().RV_FLASH, _rv().RV_FLASH + len(_rv().CODE))) + (list(range(_cm().CM_FLASH, _cm().CM_FLASH + len(_cm().CODE))) if CUE_MENU else [])})     # uncached flash mirror
        mem.update({CCR1 + k: b for k, b in enumerate(struct.pack(">I", 0x101))})
        if tweak:
            tweak(mem)
        e = Emu2(mem, ready, F.boot_stubs() | F.menu_stubs()); e.dspmem = dict(F.dsp_model())
        e.r = [0x11110000 + k for k in range(16)]; e.r[4] = 1; e.r[15] = STK; e.pr = 0x0C006B9A
        b = list(e.r)
        e.run(F.HOOK_FLASH, {0x0C006B9A})
        assert e.r[8:16] == b[8:16] and e.pr == 0x0C006B9A and e.sr == 0
        return e
    for mode in (2, 3, 4):
        e = boot(mode)
        assert all(e.rd(a, 4) == o for a, o, _ in DATA_SL + CODE_SLOTS) and e.rd(CCR1, 4) == 0x101
        assert not [c for c in e.calls if c[0] == "set_flg" and c[1] == 3]
        assert all(e.rd(EXT_RAM + k, 1) == 0 for k in range(0, len(EXT_CODE), 64)), "ext blob copied in a non-normal mode"
        print(f"boot, mode {mode}: OK (ext not installed, both slots keep Denon's value)")
    e = boot(0)
    assert all(e.rd(a, 4) == n for a, _, n in _late(DATA_SL))
    assert all(e.rd(a, 4) == n and e.rd(a + 0x20000000, 4) == n for a, _, n in _late(CODE_SLOTS))
    assert all(e.rd(a, 4) == n and e.rd(a + 0x20000000, 4) == n for a, n in _final())      # Echo feedback, crusher, reverb: the last one in each chain
    assert e.rd(CCR1, 4) == 0x901, hex(e.rd(CCR1, 4))                      # ICF set, ICE + OCE kept, OCF never set
    assert bytes(e.rd(EXT_RAM + k, 1) for k in range(len(EXT_CODE))) == EXT_CODE
    assert bytes(e.rd(EXT_RAM + 0x20000000 + k, 1) for k in range(len(EXT_CODE))) == EXT_CODE
    print("boot, normal mode: OK (blob copied to RAM cached + uncached, 4 data slots redirected, 4 code words patched, I-cache flushed with CCR1 = 0x901)")
    e = boot(0, lambda m: [m.__setitem__(SLOT_HLP + k, v) for k, v in enumerate(struct.pack(">I", 0x0C999999))])
    assert e.rd(SLOT_HLP, 4) == 0x0C999999 and e.rd(SLOT_MSG, 4) == XSYM("par_send") and e.rd(SLOT_LED0, 4) == LED0_NEW
    print("boot, a slot that no longer holds Denon's value is left alone: OK")
    e = boot(0, lambda m: m.update({CCR1 + k: b for k, b in enumerate(struct.pack(">I", 0x109))}))
    assert e.rd(CCR1, 4) == 0x109 and e.rd(SLOT_LED0, 4) == LED0_NEW
    print("boot, CCR1 reads with OCF set: OK (CCR1 not written)")
    def sr_units(m, scr):
        m[TYPE + 1] = 12; m[FLAG + 26] = 1; m[FLAG] = 1
        m.update({SCREEN + k: b for k, b in enumerate(struct.pack(">I", scr))})
    e = boot(0, lambda m: sr_units(m, 0x201))
    assert e.rd(FLAG + 26, 1) == 0 and e.rd(FLAG, 1) == 1 and ("set_flg", 3, 16) in e.calls
    e = boot(0, lambda m: sr_units(m, 0x101))
    assert e.rd(FLAG + 26, 1) == 0 and not [c for c in e.calls if c[0] == "set_flg" and c[1] == 3]
    e = boot(0)
    assert not [c for c in e.calls if c[0] == "set_flg" and c[1] == 3]
    e = boot(3, lambda m: sr_units(m, 0x201))
    assert e.rd(FLAG + 26, 1) == 1
    print("boot: a unit already on SEND/RTN starts in Insert; main-screen redraw only on screen 0x201; other units and modes untouched: OK")

    # 3) par_send
    mem = base_mem(img)
    for k, v in enumerate(struct.pack(">I", EXT_RAM)):
        pass
    blob = {EXT_RAM + k: EXT_CODE[k] for k in range(len(EXT_CODE))}
    mem.update(blob)
    DATA, FL = 0x0C0C5000, 0x0C0C414C

    def msg(unit, flag, mask=0x01, unit_flag_other=0):
        m = dict(mem)
        for u in (0, 1):
            m[FLAG + 26 * u] = flag if u == unit else unit_flag_other
        hdr = [0, 0x01, unit, mask]
        for k, b in enumerate(hdr):
            m[DATA + k] = b
        for k, w in enumerate((0x3F000000, 0x3E800000, 0x3F400000)):
            for j, b in enumerate(struct.pack(">I", w)):
                m[FL + 4 * k + j] = b
        return m
    STOCK = [0x3F000000, 0x3E800000, 0x3F400000]                     # ret, dry, wet as Denon computed them
    U = lambda unit, lvl: ("uhpi", DSP_VARS + 8 * unit, lvl, 4, True)
    for unit in (0, 1):
        for mask in (0x41, 0x4F, 0xC1, 0x01, 0x0F, 0x00, 0x81):
            on = bool(mask & 0x40)
            e, log = run(XSYM("par_send"), msg(unit, 0, mask=mask, unit_flag_other=1), {4: DATA + 4, 5: FL, 6: 3})
            assert log == [U(unit, ONE if on else 0), ("copy", DATA + 4, FL, 3, STOCK, [0, 1, unit, mask])], log          # Insert: stock message, send 1.0 with the effect ON, 0 with it OFF (no running effect behind a closed return)
            e, log = run(XSYM("par_send"), msg(unit, 1, mask=mask, unit_flag_other=0), {4: DATA + 4, 5: FL, 6: 3})
            assert log == [U(unit, STOCK[2] if on else 0), ("copy", DATA + 4, FL, 3, [STOCK[0], ONE, ONE], [0, 1, unit, mask | 0x40])], log
    for unit in (0, 1):                                              # master on the unit (mask bit 4 / 5): Insert = stock message; Parallel = dry 1.0, wet 1.0 (as channels), return open, send level as for channels
        for mask in (0x50, 0x60, 0x71, 0x10, 0x20):
            e, log = run(XSYM("par_send"), msg(unit, 0, mask=mask, unit_flag_other=1), {4: DATA + 4, 5: FL, 6: 3})
            assert log == [U(unit, ONE if mask & 0x40 else 0), ("copy", DATA + 4, FL, 3, STOCK, [0, 1, unit, mask])], (unit, hex(mask), log)   # Insert: master + effect OFF -> feed closed
            e, log = run(XSYM("par_send"), msg(unit, 1, mask=mask, unit_flag_other=0), {4: DATA + 4, 5: FL, 6: 3})
            assert log == [U(unit, STOCK[2] if mask & 0x40 else 0), ("copy", DATA + 4, FL, 3, [STOCK[0], ONE, ONE], [0, 1, unit, mask | 0x40])], (unit, hex(mask), log)
    m3 = msg(0, 1, mask=0x41); m3[DATA + 2] = 2                       # unit 2 does not exist: untouched, no DSP write
    e, log = run(XSYM("par_send"), m3, {4: DATA + 4, 5: FL, 6: 3})
    assert log == [("copy", DATA + 4, FL, 3, STOCK, [0, 1, 2, 0x41])], log
    print("par_send: OK (Insert: stock message, send level 1.0; Parallel: dry = wet = 1.0, return open, send level = DRY/WET wet value with EFFECT ON, 0 without; "
          "DSP write with interrupts masked; both units; bad unit untouched)")
    DR = XSYM("drawn")
    def scr(m, v):
        m.update({SCREEN + k: b for k, b in enumerate(struct.pack(">I", v))}); return m
    for unit in (0, 1):
        for flag, shown, screen, want in ((1, 0, 0x201, True), (0, 1, 0x201, True), (1, 1, 0x201, False), (1, 0xFF, 0x201, False), (1, 0, 0x20A, False)):
            m = scr(msg(unit, flag), screen); m[DR + unit] = shown; m[DR + 1 - unit] = 1 - flag
            e, log = run(XSYM("par_send"), m, {4: DATA + 4, 5: FL, 6: 3})
            post = [c for c in log if c[0] == "set_flg"]
            assert (post == [("set_flg", [3, 16, post[0][1][2], post[0][1][3]], post[0][2])]) if want else not post, (unit, flag, shown, hex(screen), log)
            assert log[-1][0] == "copy" and log[-1][1:4] == (DATA + 4, FL, 3) and log[-1][4] == ([STOCK[0], ONE, ONE] if flag else STOCK)
            assert [c for c in log if c[0] == "uhpi"] == [U(unit, 0)]          # mask 0x01 = EFFECT ON off: send closed in both modes
    print("par_send: label refresh OK (full redraw posted only when the state differs from the label, label known, main screen; message still correct)")

    # 4) txt: the SEND/RTN state in the time line's ms field
    def tmem(types, flags, shown=(0xFF, 0xFF)):
        m = dict(mem)
        for u in (0, 1):
            m[TYPE + u] = types[u]; m[FLAG + 26 * u] = flags[u]; m[DR + u] = shown[u]
        return m
    Y, COL = 99, 0x967B
    for unit in (0, 1):
        xv, xm = 161 * unit + 92, 161 * unit + 135
        for flag in (0, 1):
            word, x = ("PARALLEL", xv - 5) if flag else ("INSERT", xv + 11)
            e, log = run(XSYM("txt"), tmem([12, 12], [flag if u == unit else 1 - flag for u in (0, 1)]), {4: VAL_BUF, 5: xv, 6: Y, 7: COL})
            assert log == [("draw", word, x, Y, COL)] and e.rd(DR + unit, 1) == flag and e.rd(DR + 1 - unit, 1) == 0xFF, log
            assert x + 8 * len(word) == 161 * unit + 151                    # right edge = right edge of "ms"
            e, log = run(XSYM("txt"), tmem([12, 12], [flag, flag]), {4: STR_MS, 5: xm, 6: Y, 7: COL})
            assert log == [], log                                           # no "ms" on SEND/RTN
        for typ in (0, 5, 9, 11):                                          # other effects: value and "ms" drawn as Denon does
            m = tmem([typ, typ], [1, 1]); m.update({VAL_BUF + k: b for k, b in enumerate(b" 500\0")})
            e, log = run(XSYM("txt"), m, {4: VAL_BUF, 5: xv, 6: Y, 7: COL})
            assert log == [("draw", " 500", xv, Y, COL)] and e.rd(DR + unit, 1) == 0xFF
            e, log = run(XSYM("txt"), tmem([typ, typ], [1, 1]), {4: STR_MS, 5: xm, 6: Y, 7: COL})
            assert log == [("draw", "ms", xm, Y, COL)]
        m = tmem([12 if u == unit else 5 for u in (0, 1)], [1, 1])           # only the unit on SEND/RTN is replaced
        e, log = run(XSYM("txt"), m, {4: STR_MS, 5: 161 * (1 - unit) + 135, 6: Y, 7: COL})
        assert log == [("draw", "ms", 161 * (1 - unit) + 135, Y, COL)]
    e, log = run(XSYM("txt"), tmem([12, 12], [1, 1]), {4: 0x0C0BD924, 5: 26, 6: 107, 7: 0xFFFF})
    assert log == [("draw", "Custom", 26, 107, 0xFFFF)]                    # other strings of the time line untouched
    print("txt: OK (SEND/RTN: INSERT / PARALLEL right-aligned in the ms field, no 'ms'; other effects and other strings unchanged; per unit)")

    # 5) set_type: reset the Parameter byte when a unit enters or leaves SEND/RTN
    for unit in (0, 1):
        for old, new, reset in ((12, 5, True), (5, 12, True), (5, 6, False), (12, 12, False), (0, 12, True), (12, 0, True), (3, 3, False)):
            m = dict(mem); m[TYPE + unit] = old; m[FLAG + 26 * unit] = 1; m[FLAG + 26 * (1 - unit)] = 1; m[DR + unit] = 1; m[DR + 1 - unit] = 1
            e, log = run(XSYM("set_type"), m, {4: unit, 5: new})
            assert log[-1][0] == "set_type" and log[-1][1][:2] == [unit, new], log                       # Denon's setter last, same unit/type
            assert e.rd(FLAG + 26 * unit, 1) == (0 if reset else 1) and e.rd(FLAG + 26 * (1 - unit), 1) == 1
            assert e.rd(DR + unit, 1) == (0xFF if reset else 1) and e.rd(DR + 1 - unit, 1) == 1
            assert [c for c in log if c[0] == "uhpi"] == ([U(unit, ONE)] if reset else []), log            # send level back to 1.0 on a reset
    m = dict(mem); m[FLAG + 52] = 1
    e, log = run(XSYM("set_type"), m, {4: 2, 5: 12})
    assert log[0][1][:2] == [2, 12] and e.rd(FLAG + 52, 1) == 1
    print("set_type: OK (Parameter byte cleared only when entering/leaving SEND/RTN, that unit only; Denon's setter always called with the same unit/type)")

    if MASTER_FIX:
        # 6) message 0x52 (master INS): shadow bytes, builder flags, resend on a Parameter change
        SH = XSYM("shd")
        TYPES, ONS, PARS = (0, 1, 5, 6, 12), (0, 1), (0, 1)

        def umem(types, ons, pars, shadow=None):
            m = dict(mem)
            for u in (0, 1):
                m[TYPE + u] = types[u]; m[ONBYTE + 26 * u] = ons[u]; m[FLAG + 26 * u] = pars[u]
            if shadow:
                for k, b in enumerate(shadow):
                    m[SH + k] = b
            return m
        par_ = lambda ty, par: ty == 12 and par                              # SEND/RTN in Parallel
        park = lambda ty, on, par: par_(ty, par) and not on                  # ... with EFFECT ON off
        sh_t = lambda ty, on, par: (12 if on else 1) if par_(ty, par) else ty
        sh_o = lambda ty, on, par: 0 if par_(ty, par) else on
        shadow_of = lambda types, ons, pars: [sh_t(types[u], ons[u], pars[u]) for u in (0, 1)] + [sh_o(types[u], ons[u], pars[u]) for u in (0, 1)]

        def flags_a(m0, m1, t0, o0, t1, o1):                                   # Denon's builder A (0x0C003474) / B (0x0C003598, plus bit 4 always), as disassembled
            if m1:
                return (0x06 if o1 else 0x14) if t1 in (1, 6) else (0x06 if o1 else 0x12)
            if m0:
                return (0x05 if o0 else 0x14) if t0 in (1, 6) else (0x05 if o0 else 0x11)
            return 0x10
        n = 0
        for types in [(a, b) for a in TYPES for b in TYPES]:
            for ons in [(a, b) for a in ONS for b in ONS]:
                for pars in [(a, b) for a in PARS for b in PARS]:
                    e, log = run(XSYM("g52"), umem(types, ons, pars, shadow=[9, 9, 9, 9]), {})
                    assert log == [("get",)] and e.r[0] == 0x0C4C1234, log          # the slot getter runs once and its result is returned
                    got = [e.rd(SH + k, 1) for k in range(4)]
                    assert got == shadow_of(types, ons, pars), (types, ons, pars, got)
                    for m0, m1 in ((0, 0), (1, 0), (0, 1), (1, 1)):
                        stock = flags_a(m0, m1, types[0], ons[0], types[1], ons[1])
                        new = flags_a(m0, m1, got[0], got[2], got[1], got[3])
                        u = 1 if m1 else 0 if m0 else None
                        if u is not None and park(types[u], ons[u], pars[u]):
                            assert stock & 3 and not new & 3 and new & 0x10, (types, ons, pars, m0, m1, stock, new)   # fed + direct  ->  direct only
                            assert new == 0x14
                        elif u is not None and par_(types[u], pars[u]):
                            assert new == (0x12 if m1 else 0x11), (types, ons, pars, m0, m1, hex(new))             # Parallel ON: fed + direct, master not replaced
                        else:
                            assert new == stock, (types, ons, pars, m0, m1, hex(stock), hex(new))
                    n += 1
        print(f"message 0x52: OK ({n} unit states x 4 master assignments: only SEND/RTN + Parallel + EFFECT OFF changes, from 'fed + direct' to 'direct only'; "
              "everything else byte-identical to Denon's flags; slot getter called once, its result kept)")
        base = [(SLOT_GA, SLOT_GB), (SLOT_ATY0, SLOT_BTY0), (SLOT_AON0, SLOT_BON0), (SLOT_ATY1, SLOT_BTY1), (SLOT_AON1, SLOT_BON1)]
        for a, b in base:
            assert dict((s, n) for s, _, n in DATA_SL)[a] == dict((s, n) for s, _, n in DATA_SL)[b], (hex(a), hex(b))   # builder A and B read the same shadow bytes
        # h30: rebuilds message 0x52 (A) before Denon's handler only when a shadow changed
        cases = [((12, 5), (0, 1), (0, 1), (12, 5), (0, 1), (1, 1), True, "unit 0 enters Parallel with the effect OFF"),
                 ((12, 5), (0, 1), (1, 1), (12, 5), (0, 1), (0, 1), True, "back to Insert"),
                 ((12, 5), (1, 1), (0, 1), (12, 5), (1, 1), (1, 1), True, "unit 0 enters Parallel with the effect ON: ON shadow goes to 0 (master fed + direct, not replaced)"),
                 ((12, 5), (0, 1), (1, 1), (12, 5), (0, 1), (1, 1), False, "knob / no change"),
                 ((5, 12), (0, 0), (0, 0), (5, 12), (0, 0), (0, 1), True, "unit 1 enters Parallel with the effect OFF"),
                 ((5, 6), (0, 0), (0, 0), (5, 6), (0, 0), (1, 1), False, "other effects: the button changes nothing in the shadows"),
                 ((12, 12), (0, 0), (1, 1), (12, 12), (0, 0), (1, 1), False, "no change, both Parallel")]
        for ty, on, par0, _t, _o, par1, want_send, why in cases:
            m = umem(ty, on, par1, shadow=shadow_of(ty, on, par0))
            e, log = run(XSYM("h30"), m, {4: 0xA4, 5: 0xA5, 6: 0xA6, 7: 0xA7})
            names = [c[0] for c in log if c[0] != "get"]
            assert names == (["bldA", "orig30"] if want_send else ["orig30"]), (why, names)
            assert log[-1][0] == 'orig30' and log[-1][1][:4] == [0xA4, 0xA5, 0xA6, 0xA7], (why, log)      # Denon's handler gets r4..r7 unchanged
            assert [e.rd(SH + k, 1) for k in range(4)] == shadow_of(ty, on, par1)
        print("h30: OK (message 0x52 rebuilt before Denon's notify handler only when a SEND/RTN unit's shadow changed; otherwise Denon's handler alone)")
        global A_SIM
        mx = 0
        for ty0 in (12, 5, 1):
            for on0 in (0, 1):
                for pa0 in (0, 1):
                    for fl, u in ((0x05, 0), (0x11, 0), (0x06, 1), (0x12, 1), (0x14, 0), (0x10, 0)):
                        for cnt in (0, 7, 13, 69):
                            ty = [ty0, 12] if u == 0 else [12, ty0]
                            m = umem(ty, [on0, on0], [pa0, pa0])
                            m[0x0C4C1234 + 12 + 24 * (cnt % 10)] = 0xEE
                            for k in range(4):
                                m[A_CNT + k] = (cnt >> (8 * (3 - k))) & 0xFF
                            A_SIM = fl
                            e, log = run(XSYM("a2"), m, {})
                            A_SIM = None
                            got = e.rd(0x0C4C1234 + 12 + 24 * (cnt % 10), 1)
                            want = fl | 4 if (ty0 == 12 and on0 and pa0 and fl & 3) else fl
                            assert got == want, (ty0, on0, pa0, hex(fl), cnt, hex(got), hex(want))
                            assert e.rd(A_CNT, 4) == cnt + 1 and [c[0] for c in log] == ["get", "bldA"], log
                            mx += 1
        print(f"a2: OK ({mx} states: builder A's flags get bit 2 added only when the fed unit is SEND/RTN + Parallel + EFFECT ON; counter and ring entry as A left them)")
        # at start-up the shadows already hold Denon's per-unit state (install calls sh_ref; a unit on SEND/RTN starts in Insert, so the shadow is the real type)
        e = boot(0, lambda m: m.update({TYPE: 12, TYPE + 1: 5, ONBYTE: 0, ONBYTE + 26: 1, FLAG: 1, FLAG + 26: 1}))
        assert [e.rd(SH + k, 1) for k in range(4)] == [12, 5, 0, 1] and e.rd(FLAG, 1) == 0, [e.rd(SH + k, 1) for k in range(4)]
        print("boot: shadow bytes initialised from Denon's state (SEND/RTN unit starts in Insert, so its real type is shown): OK")

    # 4) the patched helper: decode both words with the emulator semantics of cmp/eq #imm,r0 (sign-extended imm8) for every possible type byte
    for typ in range(0, 256):
        sx = typ - 256 if typ & 0x80 else typ                      # mov.b sign-extends
        assert (sx == 12) == (typ == 12)
        assert (sx == -1) == (typ == 255)
    assert HLP_NEW & 0xFFFF == 0x88FF and HLP_OLD & 0xFFFF == 0x880C and HLP_NEW >> 16 == HLP_OLD >> 16
    assert LED0_OLD >> 16 == LED0_NEW >> 16 == 0x6060 and LED0_OLD & 0xFFFF == 0x880C and LED0_NEW & 0xFFFF == 0x88FF
    assert LED1_OLD & 0xFFFF == LED1_NEW & 0xFFFF == 0x8B01 and LED1_OLD >> 16 == 0x880C and LED1_NEW >> 16 == 0x88FF
    assert SKIP_OLD >> 16 == SKIP_NEW >> 16 == 0x8902 and SKIP_OLD & 0xFFFF == 0x880C and SKIP_NEW & 0xFFFF == 0x88FF
    print("code patches: only the immediates change (12 -> -1) in the helper, the two LED checks and the time line's ms skip")
    return img


def write_yaml(img):
    old_hook = _F_HOOK + b"\xff" * (len(HOOK2) - len(_F_HOOK))
    spans = [(F.HOOK_FLASH, old_hook, HOOK2), (EXT_FLASH, b"\xff" * len(EXT_CODE), EXT_CODE)]
    reasons = [
        "Filter Control's start-up hook with one extra call (normal mode only): after its own work, or when its DSP wait times out, it calls the "
        "mixer-extension installer. In Version UP Mode and the service modes it still does nothing.",
        "Mixer extensions (unused flash after the Filter Control program): installer, SEND/RTN Parallel with send level (writes the DSP send level of patch "
        "dsp/002 over the host port), INSERT/PARALLEL in the time line, Parameter reset on SEND/RTN enter/leave, and four one-word RAM patches (button "
        "block, two LED checks, ms-field skip). Copied to RAM at start-up in normal mode; each slot is patched only if it still holds Denon's value; then the "
        "instruction cache is invalidated (CCR1.ICF).",
    ]
    lines = ["name: mixer-ext", "description: >",
             "  Mixer extensions (needs Filter Control, patch 101, and the DSP package patch dsp/002-dsp-sendlvl). SEND/RTN Parallel (Xone-style): with a unit",
             "  on SEND/RTN, PARAMETER ON/OFF toggles Insert/Parallel (LED + INSERT/PARALLEL in the time line). Parallel: dry full, return always open (tails),",
             "  DRY/WET = send level (0 while EFFECT ON is off). Insert = Denon. Runtime-patched in RAM in normal mode only; nothing in the update path is touched.",
             "status: tested by one owner on one unit (V26)", "patches:"]
    for (off, old, new), reason in zip(spans, reasons):
        assert ORIG[off:off + len(old)] == b"\xff" * len(old) or off == F.HOOK_FLASH
        lines += [f"  - offset: {off:#x}", f'    expect: "{old.hex()}"', f'    new: "{bytes(new).hex()}"', f"    reason: {json.dumps(reason)}"]
    out = ROOT / "patches/ext"
    out.mkdir(exist_ok=True)
    (out / "201-mixer-ext.yaml").write_text("\n".join(lines) + "\n")
    print("wrote patches/ext/201-mixer-ext.yaml")


if __name__ == "__main__":
    img = check()
    print(f"hook {len(HOOK2)} B (was {len(_F_HOOK)}) @ flash {F.HOOK_FLASH:#x}; ext {len(EXT_CODE)} B @ flash {EXT_FLASH:#x} -> RAM {EXT_RAM:#x}..{EXT_RAM + len(EXT_CODE):#x}")
    write_yaml(img)
