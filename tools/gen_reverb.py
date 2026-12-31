#!/usr/bin/env python3
"""New reverb with Freeze, SH part -> patches/ext/206-reverb.yaml  (V31, reworked for V32, 2026-12-31). DSP part: gen_dsp_reverb.py / dsp_reverb.c.

FACTS [C = read in the code]
  - Reverb is effect type 6 = message core 1. All its messages go through the copier literal 0x0C0055D8 (header {unit, core, variant, 0} in front of the data); variant 1..5 = start, then time
    messages. A message with a core number above 13 is dropped by the DSP handler (0x1001BC60).
  - Parameter button and PARAMETER knob both post notify type 30 -> 0x0C0013B4 -> filter function through a literal that Filter Control, Echo feedback and the crusher already wrap. The filter
    function picks the filter type (0 Isolator, 1 Xover, 2 Through) from 0x0C51ACB2[Parameter byte] and reads that byte through the literal 0x0C00443C (only use).
  - The text under the PARAMETER knob picture ("PARAMETERS", 10 characters of 6 pixels) is drawn by 0x0C012DCA through the literal 0x0C012ED4, also each time the knob moves.

WHAT IT DOES (V32)
  Start (Reverb chosen): uploads the set-up part of the DSP code from flash (once per power-on, again if its number is missing in the DSP's memory), then writes the parameters and the start word.
  Later stock messages (tap delays, comb gains) are turned into unknown ones: the new code has its own. So are all messages for Pitch: its core now holds our loops and its state our parameters.
  Freeze = Parameter button while the effect is ON; the knob stays the filter and keeps its OFF type. Switching the effect ON or OFF, or choosing / leaving Reverb, ends Freeze: nothing sounds forever.
  BEAT buttons = decay time in 10 steps, 0.5 .. 20 s, start value 2.4 s; the time line shows "DECAY  2.4 S" or "DECAY FREEZE".
  Under the PARAMETER knob, all effects except SEND/RTN: Echo, crusher, Reverb show FILTER, or with the button on, in another colour, FEEDBACK / BITS / FREEZE; the others FILTER 1 / FILTER 2 (the filters
  chosen in the menu for button off / on). The number of bits is drawn together with the knob picture, in Denon's back buffer, over a copy of the background.
Install: blob at flash 0xE4000 -> RAM, called from the mixer-ext installer after the crusher (normal mode only). DSP code: flash 0xE5000.

usage: gen_reverb.py     build + check + write the yaml  (needs SH_ELF_BIN like gen_mixer_ext.py; the DSP image comes from patches/ext/dsp_reverb.hex)
"""
import json
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import gen_crusher as C  # noqa: E402

B, E, M, F, X, ORIG = C.B, C.E, C.M, C.F, C.X, C.ORIG
RV_FLASH, IMG_FLASH = 0xE4000, 0xE5000
RV_RAM = F.RES_RAM + (RV_FLASH - F.BLOB_FLASH)
_h = json.loads((ROOT / "patches/ext/dsp_reverb.json").read_text())
IMG, MAGIC, BASE, ENTRY, PARAM, DECAY = bytes.fromhex(_h["code"]), _h["magic"], _h["base"], _h["entry"], _h["param"], _h["decay"]
RATE_AT, RATES, DECAYS = _h["rate_at"], [bytes.fromhex(v) for v in _h["rates"]], [[bytes.fromhex(v) for v in r] for r in _h["decays"]]
PAR_N, RATE_N, DEC_N = 48, 56, 40                      # bytes: parameters per unit {start, freeze, decay block}, shared block per sample rate, decay block
ON_SLOT, SET_ON, ON0 = 0x0C03CED0, 0x0C024114, 0x0C51AEE0      # EFFECT ON byte: only this function writes it, only the button handler calls it (through this literal)
BG, BLIT, VAL_X, VAL_Y, VAL_W, VAL_H = 0x191F88, 0x0C02800A, 103, 99, 48, 16      # main-screen background (320 x 240, 16 bit, bottom row first); where the crusher's number stands
TYPE, FLAG, FTYPE = M.TYPE, M.FLAG, 0x0C51ACB2
COPY_SLOT, FLAG_SLOT, LBL_SLOT, DRAW6 = C.COPY_SLOT, 0x0C00443C, 0x0C012ED4, 0x0C027CA8
STR_PARAM = 0x0C0BD95C
HOT, OWN = 0xE505, 0xFFFF                          # colours: beat text; white label = the knob or the button works on the effect, not on the filter
LABELS = [b" FILTER 1 ", b" FILTER 2 ", b"  FILTER  ", b" FEEDBACK ", b"   BITS   ", b"  FREEZE  "]
CHUNK = 128
SET_TYPE = M.XSYM("set_type")
save = lambda *r: "\n".join(f"        mov.l   r{k},@-r15" for k in r)
load = lambda *r: "\n".join(f"        mov.l   @r15+,r{k}" for k in reversed(r))
FS = lambda n: f"{n:4.1f} S".encode()
ASM = f"""
        .text
rv_start:
{C.ASM[C.ASM.index("cr_start:") + 9:C.ASM.index("slots:  .long")].replace(f"{C.CR_FLASH:#x}", f"{RV_FLASH:#x}").replace(f"{C.CR_RAM:#x}", f"{RV_RAM:#x}").replace(f"{C.CR_RAM + 0x20000000:#x}", f"{RV_RAM + 0x20000000:#x}")
 .replace(f"{0x20000000 + C.CR_FLASH:#x}", f"{0x20000000 + RV_FLASH:#x}").replace("cr_start", "rv_start").replace(f"mov     #{len(F.FILTER_SLOTS) + 6},r8", f"mov     #{len(F.FILTER_SLOTS) + 8},r8")}
slots:  .long   {COPY_SLOT:#x}, {C.SYM("cr_copy"):#x}, {RV_RAM:#x} + rv_copy - rv_start
        .long   {M.SLOT_TXT:#x}, {C.SYM("cr_txt"):#x}, {RV_RAM:#x} + rv_txt - rv_start
        .long   {X.LIT_DEFA:#x}, {C.SYM("cr_beat"):#x}, {RV_RAM:#x} + rv_beat - rv_start
        .long   {LBL_SLOT:#x}, {DRAW6:#x}, {RV_RAM:#x} + rv_lbl - rv_start
        .long   {FLAG_SLOT:#x}, {FLAG:#x}, {RV_RAM:#x} + shadow - rv_start
        .long   {M.SLOT_TY0:#x}, {SET_TYPE:#x}, {RV_RAM:#x} + rv_type - rv_start
        .long   {M.SLOT_TY1:#x}, {SET_TYPE:#x}, {RV_RAM:#x} + rv_type - rv_start
        .long   {ON_SLOT:#x}, {SET_ON:#x}, {RV_RAM:#x} + rv_on - rv_start
{chr(10).join(f"        .long   {a:#x}, {C.SYM('cr_flt'):#x}, {RV_RAM:#x} + rv_flt - rv_start" for a in F.FILTER_SLOTS)}

rv_blk:                                 ! copy r6 bytes from r5 to the DSP address r4 with interrupts masked
        sts.l   pr,@-r15
        mov.l   r11,@-r15
        stc     sr,r11
        mov     r11,r0
        or      #0xF0,r0
        ldc     r0,sr
        mov.l   K_wr,r1
        jsr     @r1
        nop
        ldc     r11,sr
        mov.l   @r15+,r11
        lds.l   @r15+,pr
        rts
        nop

rv_put:                                 ! parameter word r2 (0 start, 1 freeze) of unit r4 = r1; keeps r4..r14
        sts.l   pr,@-r15
{save(4, 5, 6, 7)}
        mov.l   r1,@-r15
        bsr     rv_adr
        nop
        shll2   r2
        add     r2,r0
        mov     r0,r4
        mov     r15,r5
        mov     #4,r6
        bsr     rv_blk
        nop
        add     #4,r15
{load(4, 5, 6, 7)}
        lds.l   @r15+,pr
        rts
        nop

rv_adr:                                 ! r0 = DSP address of the parameters of unit r4; uses r1
        mov     r4,r1
        shll2   r1
        shll2   r1                      ! * 16
        mov     r1,r0
        add     r1,r0
        add     r1,r0                   ! * 48
        mov.l   K_param,r1
        add     r1,r0
        rts
        nop

rv_dec:                                 ! decay block of unit r4 for its decay step and the sample rate last seen; keeps r4..r14
        sts.l   pr,@-r15
{save(4, 5, 6, 7)}
        mov.l   K_fsi,r1
        mov.b   @r1,r2                  ! sample rate index
        mov     r2,r5
        shll2   r5
        add     r2,r5
        shll    r5                      ! * 10 steps
        mov.l   K_dec,r3
        add     r4,r3
        mov.b   @r3,r1
        add     r1,r5
        shll2   r5
        shll    r5                      ! * 8
        mov     r5,r1
        shll2   r1                      ! * 32
        add     r1,r5                   ! * 40 bytes
        mov.l   K_decs,r1
        add     r1,r5
        bsr     rv_adr
        nop
        mov     r0,r4
        add     #8,r4
        mov     #{DEC_N},r6
        bsr     rv_blk
        nop
{load(4, 5, 6, 7)}
        lds.l   @r15+,pr
        rts
        nop

rv_up:                                  ! DSP code there? if not, upload it; keeps r4..r14
        sts.l   pr,@-r15
{save(4, 5, 6, 7, 8, 9, 10, 11)}
        add     #-4,r15
        mov.l   K_have,r8
        mov.l   @r8,r0
        tst     r0,r0
        bt      u_go                    ! first time since power-on: always (memory can look right and still have lost bits)
        mov.l   K_base,r4
        mov     r15,r5
        mov     #4,r6
        stc     sr,r11
        mov     r11,r0
        or      #0xF0,r0
        ldc     r0,sr
        mov.l   K_rd,r1
        jsr     @r1
        nop
        ldc     r11,sr
        mov.l   @r15,r0
        mov.l   K_magic,r1
        cmp/eq  r0,r1
        bt      u_end
u_go:   mov     #0,r0
        mov.l   r0,@r15
        mov.l   K_base,r4
        mov     r15,r5
        mov     #4,r6
        bsr     rv_blk
        nop
        mov.l   K_entry,r9
        mov.l   K_img,r10
        mov.l   K_nblk,r7
u_l:    mov.l   r7,@-r15
        mov     r9,r4
        mov     r10,r5
        mov.l   K_chunk,r6
        bsr     rv_blk
        nop
        mov.l   @r15+,r7
        mov.l   K_chunk,r0
        add     r0,r9
        add     r0,r10
        dt      r7
        bf      u_l
        mov.l   K_magic,r0
        mov.l   r0,@r15
        mov.l   r0,@r8
        mov.l   K_base,r4
        mov     r15,r5
        mov     #4,r6
        bsr     rv_blk
        nop
u_end:  add     #4,r15
{load(4, 5, 6, 7, 8, 9, 10, 11)}
        lds.l   @r15+,pr
        rts
        nop

rv_go:                                  ! start the reverb of unit r4: code, sample rate, decay, freeze, then the start word; keeps r4..r14
        sts.l   pr,@-r15
        bsr     rv_up
        nop
        bsr     rv_rate
        nop
        bsr     rv_dec
        nop
        bsr     rv_frz
        nop
        mov.l   K_sent,r3
        add     r4,r3
        mov.b   r0,@r3
        mov     r0,r1
        mov     #1,r2
        bsr     rv_put
        nop
        mov     #1,r1
        mov     #0,r2
        bsr     rv_put
        nop
        mov.l   K_on,r3
        add     r4,r3
        mov     #1,r0
        mov.b   r0,@r3
        lds.l   @r15+,pr
        rts
        nop

rv_rate:                                ! read the sample rate index, write the shared block; keeps r4..r14
        sts.l   pr,@-r15
{save(4, 5, 6, 7)}
        mov.l   K_fs,r1
        jsr     @r1
        nop
        extu.b  r0,r5
        mov     #2,r1
        cmp/hi  r1,r5
        bf      r_ok
        mov     #1,r5
r_ok:   mov.l   K_fsi,r1
        mov.b   r5,@r1
        shll2   r5
        shll    r5                      ! * 8
        mov     r5,r1
        shll2   r5
        shll    r5                      ! * 64
        sub     r1,r5                   ! * 56 bytes
        mov.l   K_rates,r1
        add     r1,r5
        mov.l   K_rat,r4
        mov     #{RATE_N},r6
        bsr     rv_blk
        nop
{load(4, 5, 6, 7)}
        lds.l   @r15+,pr
        rts
        nop

rv_new:                                 ! sample rate changed? then new parameters and a new start for both units; keeps r4..r14
        sts.l   pr,@-r15
{save(4, 5, 6, 7)}
        mov.l   K_fs,r1
        jsr     @r1
        nop
        extu.b  r0,r0
        mov.l   K_fsi,r1
        mov.b   @r1,r2
        cmp/eq  r0,r2
        bt      n_x
        bsr     rv_rate
        nop
        mov     #1,r4
n_l:    bsr     rv_dec
        nop
        mov     #1,r1
        mov     #0,r2
        bsr     rv_put
        nop
        tst     r4,r4
        bt      n_x
        mov     #0,r4
        bra     n_l
        nop
n_x:
{load(4, 5, 6, 7)}
        lds.l   @r15+,pr
        rts
        nop

rv_copy:                                ! message copier: r4 = data after the header {{unit, core, variant, 0}}, r5 = floats, r6 = count
        mov     r4,r1
        add     #-4,r1
        mov.b   @(1,r1),r0
        cmp/eq  #7,r0
        bf      y_1
        mov     #0xFF,r0                ! Pitch: its DSP code and state are ours now
        mov.b   r0,@(1,r1)
        bra     y_go
        nop
y_1:    cmp/eq  #1,r0
        bf      y_go
        mov.b   @r1,r2
        extu.b  r2,r2
        mov     #1,r0
        cmp/hi  r0,r2
        bt      y_go
        sts.l   pr,@-r15
{save(4, 5, 6, 7, 8, 9, 10)}
        mov     r1,r8                   ! r8 = header, r9 = variant, r4 = unit
        mov     r2,r4
        mov.b   @(2,r1),r0
        extu.b  r0,r9
        mov     #1,r0
        cmp/eq  r0,r9
        bf      y_t
        bsr     rv_go                   ! ---- start
        nop
        bra     y_seq
        nop
y_t:    bsr     rv_new                  ! ---- later message: only the sample rate is ours
        nop
        mov.l   K_seq,r3
        add     r4,r3
        mov.b   @r3,r1
        add     #1,r1
        cmp/eq  r1,r9                   ! variants 2, 3, 4, 5 right after a start: Denon's DSP code sets up its counters with them
        bt      y_seq
        mov     #0xFF,r0
        mov.b   r0,@(1,r8)              ! anything else: unknown core, the DSP drops it
        bra     y_end
        nop
y_seq:  mov.l   K_seq,r3
        add     r4,r3
        mov.b   r9,@r3
y_end:
{load(4, 5, 6, 7, 8, 9, 10)}
        lds.l   @r15+,pr
y_go:   mov.l   K_copy,r1
        jmp     @r1
        nop

rv_frz:                                 ! r4 = unit -> r0 = 1 when it is Reverb, ON, with the Parameter button on; uses r0..r2
        mov.l   K_type,r1
        add     r4,r1
        mov.b   @r1,r0
        cmp/eq  #6,r0
        bf      z_no
        mov     #0,r0
        tst     r4,r4
        bt      z_u
        mov     #26,r0
z_u:    mov.l   K_flag,r1
        mov.b   @(r0,r1),r2
        add     #{ON0 - FLAG},r1
        mov.b   @(r0,r1),r1
        mov     #0,r0
        tst     r2,r2
        bt      z_x
        tst     r1,r1
        bt      z_x
        mov     #1,r0
z_x:    rts
        nop
z_no:   mov     #0,r0
        rts
        nop

rv_draw:                                ! ask for the full main-screen redraw (only when the main screen is shown); keeps r4..r14
        mov.l   K_scr,r1
        mov.l   @r1,r0
        mov.l   K_main,r1
        cmp/eq  r0,r1
        bf      d_x
        sts.l   pr,@-r15
{save(4, 5, 6, 7)}
        mov     #3,r4
        mov     #0x10,r5
        mov.l   K_setf,r1
        jsr     @r1
        nop
{load(4, 5, 6, 7)}
        lds.l   @r15+,pr
d_x:    rts
        nop

rv_flt:                                 ! r4 unit, r5 knob: in front of the crusher's wrapper; runs for the knob and for the Parameter button
        mov     #1,r0
        cmp/hi  r0,r4
        bt      f_go
        sts.l   pr,@-r15
{save(4, 5, 8, 9)}
        bsr     rv_frz
        nop
        mov     r0,r8                   ! r8 = frozen
        mov     #0,r0
        tst     r4,r4
        bt      f_u
        mov     #26,r0
f_u:    mov.l   K_flag,r1
        add     r0,r1
        mov.b   @r1,r9                  ! r9 = Parameter byte
        mov     r0,r2
        mov.l   K_type,r3
        add     r4,r3
        mov.b   @r3,r0
        cmp/eq  #6,r0
        bf      f_s
        mov     #0,r9                   ! Reverb: the filter keeps its OFF type
        tst     r8,r8
        bf      f_s
        mov.b   r9,@r1                  ! effect OFF: there is nothing to freeze, the button goes off again
f_s:    mov.l   K_shad,r1
        add     r2,r1
        mov.b   r9,@r1
        or      r8,r9                   ! button as shown
        cmp/eq  #6,r0
        mov.l   K_on,r3
        add     r4,r3
        bt      f_on
        mov     #0,r0                   ! other effect
        mov.b   r0,@r3
        bra     f_n
        nop
f_on:   mov.b   @r3,r0
        tst     r0,r0
        bf      f_run
        bsr     rv_go                   ! Reverb, but its start message never came by (chosen before this code was installed): start it now
        nop
f_run:  mov.l   K_sent,r3
        add     r4,r3
        mov.b   @r3,r1
        cmp/eq  r1,r8
        bt      f_n
        mov.b   r8,@r3
        mov     r8,r1
        mov     #1,r2
        bsr     rv_put
        nop
f_n:    mov.l   K_type,r1               ! type or button changed since the last call: new text under the knob
        add     r4,r1
        mov.b   @r1,r0
        shll    r0
        tst     r9,r9
        bt      f_k
        add     #1,r0
f_k:    mov.l   K_seen,r1
        add     r4,r1
        mov.b   @r1,r2
        cmp/eq  r0,r2
        bt      f_e
        mov.b   r0,@r1
        bsr     rv_draw
        nop
f_e:
{load(4, 5, 8, 9)}
        lds.l   @r15+,pr
f_go:   mov.l   K_flt,r1
        jmp     @r1
        nop
        .align  2
K_wr:   .long   {F.UHPI_WRITE:#x}
K_rd:   .long   {F.UHPI_READ:#x}
K_param: .long  {PARAM:#x}
K_base: .long   {BASE:#x}
K_entry: .long  {ENTRY:#x}
K_magic: .long  {MAGIC:#x}
K_img:  .long   {IMG_FLASH:#x}
K_nblk: .long   {len(IMG) // CHUNK}
K_chunk: .long  {CHUNK}
K_have: .long   {RV_RAM:#x} + have - rv_start
K_fs:   .long   {C.FS_IDX:#x}
K_copy: .long   {C.SYM("cr_copy"):#x}
K_flt:  .long   {C.SYM("cr_flt"):#x}
K_type: .long   {TYPE:#x}
K_flag: .long   {FLAG:#x}
K_shad: .long   {RV_RAM:#x} + shadow - rv_start
K_sent: .long   {RV_RAM:#x} + sent - rv_start
K_on:   .long   {RV_RAM:#x} + on - rv_start
K_seen: .long   {RV_RAM:#x} + seen - rv_start
K_seq:  .long   {RV_RAM:#x} + seq - rv_start
K_fsi:  .long   {RV_RAM:#x} + fsi - rv_start
K_rat:  .long   {RATE_AT:#x}
K_rates: .long  {IMG_FLASH + len(IMG):#x}
K_decs: .long   {IMG_FLASH + len(IMG) + 3 * RATE_N:#x}
K_dec:  .long   {RV_RAM:#x} + dec - rv_start
K_scr:  .long   {M.SCREEN:#x}
K_main: .long   0x201
K_setf: .long   {M.SET_FLG:#x}

rv_txt:                                 ! time-line text: r4 string, r5 x, r6 y, r7 colour
        mov     #0,r3
        mov.l   Q_161,r1
        cmp/hs  r1,r5
        bf      x_u
        mov     #1,r3
x_u:    mov.l   Q_type,r1
        add     r3,r1
        mov.b   @r1,r0
        cmp/eq  #6,r0
        bf      x_go
        mov.l   Q_ms,r0
        cmp/eq  r0,r4
        bt      x_no
        mov.l   Q_buf,r0
        cmp/eq  r0,r4
        bt      x_val
        mov.l   Q_str,r1
        mov     r4,r0
        sub     r1,r0
        mov     #{C.BEAT_N},r1
        cmp/hs  r1,r0
        bt      x_go
        mov.l   Q_decay,r4
x_go:   mov.l   Q_txt,r1
        jmp     @r1
        nop
x_no:   rts
        nop
x_val:  mov     #0,r0
        tst     r3,r3
        bt      x_f
        mov     #26,r0
x_f:    mov.l   Q_flag,r1
        mov.b   @(r0,r1),r2
        mov.l   Q_frz,r4
        tst     r2,r2
        bf      x_d
        mov.l   Q_dec,r1
        add     r3,r1
        mov.b   @r1,r0
        shll2   r0
        shll    r0
        mov.l   Q_secs,r4
        add     r0,r4
x_d:    add     #11,r5                  ! right edge where "ms" ended
        bra     x_go
        nop

rv_beat:                                ! time/beat step: r4 unit, r5 mode (0 = ms, 1 = beat, 2 = recompute), r6 direction (1 = up), r7 step, two stack words
        mov     #1,r0
        cmp/hi  r0,r4
        bt      b_go
        cmp/hi  r0,r5
        bt      b_go
        mov.l   Q_type,r1
        add     r4,r1
        mov.b   @r1,r0
        cmp/eq  #6,r0
        bf      b_go
        mov.l   Q_dec,r3
        add     r4,r3
        mov.b   @r3,r1
        extu.w  r6,r0
        cmp/eq  #1,r0
        bt      b_up
        tst     r1,r1
        bt      b_x
        add     #-1,r1
        bra     b_set
        nop
b_up:   mov     #{len(DECAY) - 1},r0
        cmp/hs  r0,r1
        bt      b_x
        add     #1,r1
b_set:  mov.b   r1,@r3
        sts.l   pr,@-r15
        mov.l   Q_sdec,r3
        jsr     @r3
        nop
        mov.l   Q_draw,r3
        jsr     @r3
        nop
        lds.l   @r15+,pr
b_x:    mov     #0,r0
        rts
        nop
b_go:   mov.l   Q_beat,r1
        jmp     @r1
        nop

rv_type:                                ! r4 unit, r5 new type: Parameter button off when Reverb is chosen or left
        mov     #1,r0
        cmp/hi  r0,r4
        bt      t_go
        mov.l   Q_type,r1
        add     r4,r1
        mov.b   @r1,r2
        extu.b  r2,r2
        extu.b  r5,r3
        cmp/eq  r2,r3
        bt      t_go
        mov     #6,r0
        cmp/eq  r0,r2
        bt      t_c
        cmp/eq  r0,r3
        bf      t_go
t_c:    mov     #0,r0
        tst     r4,r4
        bt      t_u
        mov     #26,r0
t_u:    mov.l   Q_flag,r1
        mov     #0,r2
        mov.b   r2,@(r0,r1)
t_go:   mov.l   Q_set,r1
        jmp     @r1
        nop

rv_on:                                  ! EFFECT ON byte of unit r4 = r5 (button): Freeze ends
        mov     #1,r0
        cmp/hi  r0,r4
        bt      o_go
        mov.l   Q_type,r1
        add     r4,r1
        mov.b   @r1,r0
        cmp/eq  #6,r0
        bf      o_go
        mov     #0,r0
        tst     r4,r4
        bt      o_u
        mov     #26,r0
o_u:    mov.l   Q_flag,r1
        add     r0,r1
        mov.b   @r1,r2
        tst     r2,r2
        bt      o_go
        mov     #0,r0
        mov.b   r0,@r1
        mov.l   Q_sent,r1
        add     r4,r1
        mov.b   r0,@r1
        sts.l   pr,@-r15
        mov     #0,r1
        mov     #1,r2
        mov.l   Q_put,r3
        jsr     @r3
        nop
        mov.l   Q_draw,r3
        jsr     @r3
        nop
        lds.l   @r15+,pr
o_go:   mov.l   Q_seton,r1
        jmp     @r1
        nop

rv_lbl:                                 ! small text: r4 string, r5 x, r6 y, r7 colour; only "PARAMETERS" is changed. Drawn with the knob picture, by the display task
        mov.l   Q_par,r0
        cmp/eq  r0,r4
        bf      l_go
        mov     #0,r3
        mov.l   Q_161,r1
        cmp/hs  r1,r5
        bf      l_u
        mov     #1,r3
l_u:    mov     #0,r0
        tst     r3,r3
        bt      l_f
        mov     #26,r0
l_f:    mov.l   Q_flag,r1
        mov.b   @(r0,r1),r2             ! r2 = Parameter button
        mov.l   Q_type,r1
        add     r3,r1
        mov.b   @r1,r0
        mov     #3,r1
        cmp/eq  #1,r0
        bt      l_own                   ! Echo: feedback
        mov     #5,r1
        cmp/eq  #6,r0
        bt      l_own                   ! Reverb: freeze
        mov     #4,r1
        cmp/eq  #2,r0
        bt      l_num                   ! Crusher: bits
        mov     #0,r1                   ! others: the button switches between the two filters of the menu
        tst     r2,r2
        bt      l_put
        mov     #1,r1
        bra     l_put
        nop
l_num:  sts.l   pr,@-r15
{save(1, 2, 3, 4, 5, 6, 7)}
        mov     r3,r4
        bsr     rv_num
        nop
{load(1, 2, 3, 4, 5, 6, 7)}
        lds.l   @r15+,pr
l_own:  tst     r2,r2
        bf      l_hot
        mov     #2,r1
        bra     l_put
        nop
l_hot:  mov.l   Q_own,r7
l_put:  shll2   r1
        mov     r1,r0
        shll    r0
        add     r0,r1                   ! * 12
        mov.l   Q_lab,r4
        add     r1,r4
l_go:   mov.l   Q_lbl,r1
        jmp     @r1
        nop

rv_num:                                 ! crusher on unit r4: if the number of bits on the screen is old, put the background back and draw the new one
        sts.l   pr,@-r15
{save(8, 9, 10, 11)}
        mov     r4,r8
        mov.l   Q_crlab,r1
        jsr     @r1
        nop
        mov.l   Q_shown,r1
        add     r8,r1
        mov.b   @r1,r2
        cmp/eq  r0,r2
        bt      m_x
        mov     #0,r9
        tst     r8,r8
        bt      m_u
        mov.l   Q_161,r9
m_u:    mov     r9,r11
        shll    r11
        mov.l   Q_bg,r1
        add     r1,r11                  ! r11 = background, row {VAL_Y}, first pixel (stored bottom row first)
        mov     #{VAL_Y},r10
m_l:    mov     #1,r0
        mov.l   r0,@-r15                ! height 1
        mov     #{VAL_W},r0
        mov.l   r0,@-r15                ! width
        mov     r11,r4
        mov.l   Q_one,r5
        mov     #{VAL_X},r6
        add     r9,r6
        mov     r10,r7
        mov.l   Q_blit,r1
        jsr     @r1
        nop
        add     #8,r15
        mov.l   Q_row,r1
        sub     r1,r11
        add     #1,r10
        mov     #{VAL_Y + VAL_H},r0
        cmp/eq  r0,r10
        bf      m_l
        mov.l   Q_buf,r4
        mov     #{VAL_X - 11},r5
        add     r9,r5
        mov     #{VAL_Y},r6
        mov.l   Q_hot,r7
        mov.l   Q_txt,r1                ! the crusher's own text wrapper: fills in the number and notes it as shown
        jsr     @r1
        nop
m_x:
{load(8, 9, 10, 11)}
        lds.l   @r15+,pr
        rts
        nop
        .align  2
Q_161:  .long   161
Q_type: .long   {TYPE:#x}
Q_flag: .long   {FLAG:#x}
Q_sent: .long   {RV_RAM:#x} + sent - rv_start
Q_seton: .long  {SET_ON:#x}
Q_crlab: .long  {C.SYM("cr_lab"):#x}
Q_shown: .long  {C.SYM("shown"):#x}
Q_bg:   .long   {BG + (239 - VAL_Y) * 640 + 2 * VAL_X:#x}
Q_one:  .long   0x10000
Q_blit: .long   {BLIT:#x}
Q_row:  .long   640
Q_ms:   .long   {C.STR_MS:#x}
Q_buf:  .long   {C.VAL_BUF:#x}
Q_str:  .long   {C.BEAT_STR:#x}
Q_par:  .long   {STR_PARAM:#x}
Q_hot:  .long   {HOT:#x}
Q_own:  .long   {OWN:#x}
Q_txt:  .long   {C.SYM("cr_txt"):#x}
Q_beat: .long   {C.SYM("cr_beat"):#x}
Q_set:  .long   {SET_TYPE:#x}
Q_lbl:  .long   {DRAW6:#x}
Q_put:  .long   {RV_RAM:#x} + rv_put - rv_start
Q_sdec: .long   {RV_RAM:#x} + rv_dec - rv_start
Q_draw: .long   {RV_RAM:#x} + rv_draw - rv_start
Q_dec:  .long   {RV_RAM:#x} + dec - rv_start
Q_decay: .long  {RV_RAM:#x} + s_decay - rv_start
Q_frz:  .long   {RV_RAM:#x} + s_frz - rv_start
Q_secs: .long   {RV_RAM:#x} + secs - rv_start
Q_lab:  .long   {RV_RAM:#x} + labels - rv_start
have:   .long   0
dec:    .byte   {DECAY.index(2.4)}, {DECAY.index(2.4)}
sent:   .byte   0, 0
on:     .byte   0, 0
seen:   .byte   -1, -1
seq:    .byte   0, 0
fsi:    .byte   1, 0
        .align  2
shadow: .space  28
s_decay: .asciz "DECAY"
        .align  2
s_frz:  .asciz  "FREEZE"
        .align  2
secs:
{chr(10).join(f'        .ascii  "{FS(v).decode()}"' + chr(10) + "        .byte   0, 0" for v in DECAY)}
labels:
{chr(10).join(f'        .ascii  "{v.decode()}"' + chr(10) + "        .byte   0, 0" for v in LABELS)}
        .align  4
blob_end:
"""
ASM = ASM.replace("        bsr     rv_blk\n        mov     #4,r6\n", "        mov     #4,r6\n        bsr     rv_blk\n        nop\n")
CODE, SYMS = F.assemble(ASM)
SYM = lambda n: RV_RAM + SYMS[n] - SYMS["rv_start"]
SLOTS = [(COPY_SLOT, C.SYM("cr_copy"), SYM("rv_copy")), (M.SLOT_TXT, C.SYM("cr_txt"), SYM("rv_txt")), (X.LIT_DEFA, C.SYM("cr_beat"), SYM("rv_beat")), (LBL_SLOT, DRAW6, SYM("rv_lbl")),
         (FLAG_SLOT, FLAG, SYM("shadow")), (M.SLOT_TY0, SET_TYPE, SYM("rv_type")), (M.SLOT_TY1, SET_TYPE, SYM("rv_type")), (ON_SLOT, SET_ON, SYM("rv_on"))] + [(a, C.SYM("cr_flt"), SYM("rv_flt")) for a in F.FILTER_SLOTS]
_all = IMG + b"".join(RATES) + b"".join(b for r in DECAYS for b in r)
FIMG = b"".join(_all[k:k + 4][::-1] for k in range(0, len(_all), 4))        # the host port write takes SH words: same value on both sides
assert len(IMG) % CHUNK == 0 and len(CODE) % 16 == 0 and SYMS["blob_end"] == len(CODE) and all(len(FS(v)) == 6 for v in DECAY) and all(len(v) == 10 for v in LABELS)
assert set(ORIG[RV_FLASH:IMG_FLASH + len(FIMG)]) == {0xFF} and C.CR_FLASH + len(C.CODE) <= RV_FLASH and RV_FLASH + len(CODE) <= IMG_FLASH and IMG_FLASH + len(FIMG) <= 0x100000
assert F.STAGE_LO <= RV_RAM and RV_RAM + len(CODE) <= F.STAGE_HI and C.CR_RAM + len(C.CODE) <= RV_RAM
for a, b in (("rv_blk", "K_wr"), ("rv_txt", "Q_161")): assert F.delay_slots_are_nops(CODE[SYMS[a]:SYMS[b]], SYM(a)) is None
assert [len(v) for v in RATES] == [RATE_N] * 3 and [len(v) for r in DECAYS for v in r] == [DEC_N] * 30 and F.be32(ORIG, F.fl(ON_SLOT)) == SET_ON and ORIG.count(struct.pack(">I", SET_ON)) == 1
assert F.be32(ORIG, F.fl(LBL_SLOT)) == DRAW6 and F.be32(ORIG, F.fl(FLAG_SLOT)) == FLAG and ORIG[F.fl(STR_PARAM):F.fl(STR_PARAM) + 11] == b"PARAMETERS\0"
print(f"SH part {len(CODE)} bytes at {RV_FLASH:#x} -> {RV_RAM:#x}, DSP code {len(IMG)} bytes at {IMG_FLASH:#x}")
fl = C.fl
_x = E._src.replace("class EmuG(", "class EmuR(", 1).replace("""            else:
                raise Stop(("unimplemented\"""", """            elif hw >> 8 == 0x84: s.r[0] = (lambda v: (v - 256 if v & 128 else v) & 0xFFFFFFFF)(s.rd(s.r[m] + (hw & 15), 1))      # mov.b @(disp,rm),r0
            elif hw & 0xF00F == 4: s.wr((s.r[0] + s.r[n]) & 0xFFFFFFFF, s.r[m], 1)                                          # mov.b rm,@(r0,rn)
            elif hw >> 8 == 0x80: s.wr(s.r[m] + (hw & 15), s.r[0], 1)                                                       # mov.b r0,@(disp,rn)
            else:
                raise Stop(("unimplemented\"""", 1)
_ns = dict(F.__dict__); _ns["F"] = F
exec(compile(_x, "EmuR", "exec"), _ns)


class Rig:
    """the whole installer chain (Echo feedback -> crusher -> reverb) with Denon's functions recorded; the DSP's memory is a dict fed by the host port write"""

    def __init__(s, ty=(0, 0)):
        c = C.Rig()
        s.mem, s.fs, s.log, s.dsp = c.mem, 1, [], {}
        s.mem.update({RV_FLASH + k: b for k, b in enumerate(CODE)}); s.mem.update({0x20000000 + RV_FLASH + k: b for k, b in enumerate(CODE)})
        s.mem.update({IMG_FLASH + k: b for k, b in enumerate(FIMG)})
        for a, v in [(LBL_SLOT, DRAW6), (FLAG_SLOT, FLAG), (M.SLOT_TY0, SET_TYPE), (M.SLOT_TY1, SET_TYPE), (ON_SLOT, SET_ON), (M.SCREEN, 0x201), (M.CCR1, 0x101)]: E.put(s.mem, a, struct.pack(">I", v))
        s.screen(0x201)
        for u in (0, 1): s.set(u, ty[u], 0, 4, 0)
        s.go(RV_FLASH)

    def screen(s, v): E.put(s.mem, M.SCREEN, struct.pack(">I", v))

    def w(s, a): return F.be32(bytes(s.mem[a + j] for j in range(4)), 0)

    def set(s, u, ty=None, on=None, beat=None, eff=None):
        if eff is not None: s.mem[ON0 + 26 * u] = eff
        if ty is not None: s.mem[TYPE + u] = ty
        if on is not None: s.mem[FLAG + 26 * u] = on
        if beat is not None: s.mem[C.BEAT + 68 * u] = beat

    def go(s, pc, **regs):
        def reg(name, n=4):
            def f(e): s.log.append((name, *e.r[4:4 + n])); e.clob()
            return f

        def wr(e):
            assert (e.sr >> 4) & 15 == 15 and e.r[6] % 4 == 0
            ws = [e.rd(e.r[5] + k, 4) for k in range(0, e.r[6], 4)]
            s.dsp.update({e.r[4] + 4 * k: v for k, v in enumerate(ws)}); s.log.append(("uhpi", e.r[4], ws)); e.clob()

        def rd(e):
            assert (e.sr >> 4) & 15 == 15 and e.r[6] == 4
            e.wr(e.r[5], s.dsp.get(e.r[4], 0x12345678), 4); e.clob()

        def fs(e): e.clob(); e.r[0] = s.fs

        def st(e): s.log.append(("settype", e.r[4], e.r[5], e.rd(FLAG + 26 * (e.r[4] & 1), 1))); e.m[TYPE + e.r[4]] = e.r[5] & 255; e.clob()

        def cp(e):
            h = e.r[4] - 4
            s.log.append(("copy", [e.rd(h + k, 1) for k in range(4)], [e.rd(e.r[5] + 4 * k, 4) for k in range(e.r[6])])); e.clob()

        def blit(e): s.log.append(("blit", *e.r[4:8], e.rd(e.r[15], 4), e.rd(e.r[15] + 4, 4))); e.clob()

        def flt(e): s.log.append(("filter", e.r[4], e.r[5], e.rd(e.rd(FLAG_SLOT, 4) + 26 * (e.r[4] & 1), 1))); e.clob()
        e = _ns["EmuR"](s.mem, None, {C.MSG_COPY: cp, F.UHPI_WRITE: wr, F.UHPI_READ: rd, B.RES_ENTRY: flt, C.FS_IDX: fs, C.TXT: reg("text"), C.ACC: reg("step"), M.SET_FLG: reg("flag", 2), DRAW6: reg("small"), SET_TYPE: st, SET_ON: reg("seton", 2), BLIT: blit})
        e.r = [0x22220000 + k for k in range(16)]; e.r[15], e.pr = B.STK, B.RETA
        for k, v in regs.items(): e.r[int(k[1:])] = v
        keep = list(e.r)
        assert e.run(pc, {B.RETA}, 400000) == B.RETA and e.r[8:16] == keep[8:16] and (e.sr >> 4) & 15 == 0
        s.mem = e.m

    def call(s, slot, **regs): s.log.clear(); s.go(s.w(slot), **regs); return list(s.log)

    def msg(s, u, core, variant):
        d = 0x0C701004
        E.put(s.mem, d - 4, bytes([u, core, variant, 0])); E.put(s.mem, 0x0C702000, struct.pack(">5f", 1, 2, 3, 4, 5))
        l = s.call(COPY_SLOT, r4=d, r5=0x0C702000, r6=5); assert l[-1][0] == "copy" and l[-1][2] == [C.be(v) for v in (1, 2, 3, 4, 5)] or core == 6
        return l[-1][1], l[:-1]

    def par(s, u): return [s.dsp.get(PARAM + PAR_N * u + 4 * k) for k in range(12)]
    def cstr(s, a): return bytes(s.mem[a + k] for k in range(12)).split(b"\0")[0].decode()


def check(part):
    LE = {ENTRY + k: struct.unpack_from("<I", IMG, k)[0] for k in range(0, len(IMG), 4)}
    le = lambda b: list(struct.unpack(f"<{len(b) // 4}I", b))
    rate = lambda r: [r.dsp.get(RATE_AT + 4 * k) for k in range(RATE_N // 4)]
    P = lambda u: PARAM + PAR_N * u
    if part == 0:                                                        # install, start, upload, messages, sample rate
        for u in (0, 1):
            r = Rig(); o = 1 - u
            assert all(r.w(a) == n and r.w(a + 0x20000000) == n for a, _, n in SLOTS)
            assert all(r.mem[RV_RAM + k] == b for k, b in enumerate(CODE))
            r.set(u, 6)
            r.dsp[BASE] = MAGIC                                          # looks loaded after a quick restart: upload anyway
            h, l = r.msg(u, 1, 1)
            assert h == [u, 1, 1, 0] and l[0] == ("uhpi", BASE, [0]) and all(r.dsp[a] == v for a, v in LE.items()) and r.dsp[BASE] == MAGIC
            assert l[1 + len(IMG) // CHUNK] == ("uhpi", BASE, [MAGIC]) and r.par(u) == [1, 0] + le(DECAYS[1][4]) and rate(r) == le(RATES[1]) and l[-1] == ("uhpi", P(u), [1]) and r.par(o) == [None] * 12
            assert not any(P(0) + 2 * PAR_N <= a < 0x100190F0 for a in r.dsp) and len(l) == 2 + len(IMG) // CHUNK + 4
            assert [r.msg(u, 1, v)[0][1] for v in (2, 3, 4, 5)] == [1] * 4                                          # Denon's start sequence passes
            for v in (0, 2, 3, 4, 5, 0): assert r.msg(u, 1, v) == ([u, 255, v, 0], [])                            # later ones are dropped by the DSP
            r.dsp[P(u)] = r.dsp[P(o)] = 0
            for f in (2, 0, 1):                                          # other sample rate: new parameters and a new start for both units, the start words last
                r.fs = f; h, l = r.msg(u, 1, 0)
                assert h[1] == 255 and rate(r) == le(RATES[f]) and [x[1] for x in l] == [RATE_AT, P(1) + 8, P(1), P(0) + 8, P(0)]
                assert all(r.par(v)[0] == 1 and r.par(v)[2:] == le(DECAYS[f][4]) for v in (0, 1)) and r.msg(u, 1, 0)[1] == []
            r.fs = 2; h, l = r.msg(u, 1, 1); assert len(l) == 4 and l[-1] == ("uhpi", P(u), [1]) and rate(r) == le(RATES[2]) and r.par(u) == [1, 0] + le(DECAYS[2][4])       # second start: no upload
            r.dsp[BASE] = 5; h, l = r.msg(u, 1, 1); assert len(l) == 4 + 2 + len(IMG) // CHUNK and r.dsp[BASE] == MAGIC   # DSP memory lost: upload again
            for core in (0, 2, 3, 5, 11): assert r.msg(u, core, 1) == ([u, core, 1, 0], [])
            for v in (0, 1): assert r.msg(u, 7, v) == ([u, 255, v, 0], [])                                    # Pitch would overwrite our parameters
            r.set(u, 2); assert r.msg(u, 6, 1)[0] == [u, 6, 1, 0]
    if part == 1:                                                        # Freeze, filter, labels, type change, effect ON / OFF, the crusher's number
        flag = ("flag", 3, 0x10)
        for u in (0, 1):
            r = Rig(); r.set(u, 6, eff=1); S = F.FILTER_SLOTS[0]; frz = lambda v: ("uhpi", P(u) + 4, [v])
            l = r.call(S, r4=u, r5=9); assert r.par(u)[:2] == [1, 0] and r.dsp[BASE] == MAGIC and l[-1] == ("filter", u, 9, 0)       # already on Reverb at power-on: started by the first knob value
            r.msg(u, 1, 1); r.mem[SYM("seen") + u] = 255
            fcol = lambda l: [x for x in l if x[0] == "filter"]
            assert r.call(S, r4=u, r5=100) == [flag, ("filter", u, 100, 0)] and r.call(S, r4=u, r5=100) == [("filter", u, 100, 0)]
            r.set(u, on=1); assert r.call(S, r4=u, r5=100) == [frz(1), flag, ("filter", u, 100, 0)]
            for k in (0, 50, 200, 255): assert r.call(S, r4=u, r5=k) == [("filter", u, k, 0)]                      # moving the knob never asks for a full redraw
            r.set(u, on=0); assert r.call(S, r4=u, r5=90) == [frz(0), flag, ("filter", u, 90, 0)]
            r.screen(0x305); r.set(u, on=1); assert flag not in r.call(S, r4=u, r5=90); r.screen(0x201)
            byte = lambda: r.mem[FLAG + 26 * u]
            for ef in (0, 1):                                            # effect button: Freeze ends, whichever way it goes
                r.set(u, on=1); r.call(S, r4=u, r5=90); assert r.par(u)[1] == 1
                assert r.call(ON_SLOT, r4=u, r5=ef) == [frz(0), flag, ("seton", u, ef)] and byte() == 0 and r.par(u)[1] == 0
                assert r.call(ON_SLOT, r4=u, r5=ef) == [("seton", u, ef)] and fcol(r.call(S, r4=u, r5=90)) == [("filter", u, 90, 0)]
            r.set(u, on=1, eff=0); l = r.call(S, r4=u, r5=90); assert byte() == 0 and r.par(u)[1] == 0 and l[-1] == ("filter", u, 90, 0) and frz(1) not in l        # Freeze needs the effect ON
            r.set(u, eff=1)
            for ty in (0, 1, 2, 9): r.set(u, ty, 1); assert r.call(ON_SLOT, r4=u, r5=0) == [("seton", u, 0)] and byte() == 1
            assert r.call(ON_SLOT, r4=3, r5=1) == [("seton", 3, 1)]
            r.set(u, 6, 1)
            sl = M.SLOT_TY1 if u else M.SLOT_TY0
            assert r.call(sl, r4=u, r5=6) == [("settype", u, 6, 1)] and r.call(sl, r4=u, r5=3) == [("settype", u, 3, 0)]
            r.set(u, on=1); assert r.call(sl, r4=u, r5=5) == [("settype", u, 5, 1)] and r.call(sl, r4=u, r5=6) == [("settype", u, 6, 0)]
            for ty in (0, 3, 4, 5, 7, 8, 9, 10, 11):
                for on in (0, 1): r.set(u, ty, on); assert fcol(r.call(S, r4=u, r5=77)) == [("filter", u, 77, on)] and not any(x[0] == "uhpi" for x in r.log) and byte() == on
            r.set(u, 1, 1); assert any(x[0] == "uhpi" for x in r.call(S, r4=u, r5=77) + r.call(S, r4=u, r5=200) + r.call(S, r4=u, r5=250))          # Echo feedback still reached
            lbl = lambda: r.call(LBL_SLOT, r4=STR_PARAM, r5=161 * u + 19, r6=228, r7=0xF4E1)
            for ty in range(13):
                for on in (0, 1):
                    r.set(u, ty, on); (_, s4, x, y, c) = lbl()[-1]
                    want = ({1: " FEEDBACK ", 2: "   BITS   ", 6: "  FREEZE  "}.get(ty, " FILTER 2 "), OWN if ty in (1, 2, 6) else 0xF4E1) if on else ("  FILTER  " if ty in (1, 2, 6) else " FILTER 1 ", 0xF4E1)
                    assert (r.cstr(s4), c) == want and (x, y) == (161 * u + 19, 228) and (len(r.log) == 1 or ty == 2), (ty, on, want)
            r.set(u, 2, 1, 1)
            for k in range(0, 256, 15):
                r.mem[C.SYM("amt") + u] = k; r.mem[C.SYM("shown") + u] = 99; l = lbl()
                assert [x[0] for x in l] == ["blit"] * VAL_H + ["text", "small"] and r.cstr(l[-2][1]) == "%2d BIT" % round(C.bits(1, k // 2)) and l[-2][2:] == (VAL_X + 161 * u, VAL_Y, HOT)
                assert l[:VAL_H] == [("blit", BG + (239 - VAL_Y - n) * 640 + 2 * (VAL_X + 161 * u), 0x10000, VAL_X + 161 * u, VAL_Y + n, VAL_W, 1) for n in range(VAL_H)]
                assert [x[0] for x in lbl()] == ["small"]                # number already there: nothing but the label
            assert r.call(LBL_SLOT, r4=0x0C0BD968, r5=96, r6=228, r7=5) == [("small", 0x0C0BD968, 96, 228, 5)]
    if part == 2:                                                        # decay time, time line
        for u in (0, 1):
            r = Rig(); r.set(u, 6, eff=1); r.msg(u, 1, 1)

            def text(a, x): return [(r.cstr(t[1]), t[2] - 161 * u, *t[3:]) for t in r.call(M.SLOT_TXT, r4=a, r5=161 * u + x, r6=99, r7=7)]
            step = lambda d, mode=1: r.call(X.LIT_DEFA, r4=u, r5=mode, r6=d, r7=1)
            assert text(C.BEAT_STR + 16, 26) == [("DECAY", 26, 99, 7)] and text(C.STR_MS, 135) == [] and text(C.VAL_BUF, 92) == [(" 2.4 S", 103, 99, 7)]
            for d, seq in ((1, range(5, 10)), (0, range(8, -1, -1)), (1, range(1, 4))):
                for i in seq:
                    l = step(d, i & 1); assert l == [("uhpi", P(u) + 8, le(DECAYS[1][i])), ("flag", 3, 0x10)], l
                    assert text(C.VAL_BUF, 92) == [(f"{DECAY[i]:4.1f} S", 103, 99, 7)]
                if i in (0, 9): assert step(d) == []
            r.set(u, on=1); assert text(C.VAL_BUF, 92) == [("FREEZE", 103, 99, 7)]; r.set(u, on=0)
            r.msg(u, 1, 1); assert r.par(u)[2:] == le(DECAYS[1][3])
            assert step(1, 2) == [("step", u, 2, 1, 1)]
            for ty in (0, 1, 3, 9, 12):
                r.set(u, ty); assert step(1) == [("step", u, 1, 1, 1)] and [t[1] for t in r.call(M.SLOT_TXT, r4=C.BEAT_STR, r5=161 * u + 26, r6=99, r7=7)] == [C.BEAT_STR]
            r.set(u, 2, 0, 4); assert text(C.BEAT_STR, 26) == [("BITS ", 26, 99, 7)] and step(1) == [("step", u, 1, 1, 1)]                       # crusher behind it still works
            bad = [(f, i) for f in range(3) for i in range(10) if FIMG[len(IMG) + 3 * RATE_N + DEC_N * (10 * f + i):][:4] != DECAYS[f][i][:4][::-1]]; assert not bad
    print(("install, start, upload, messages, sample rate", "Freeze, effect ON / OFF, filter, labels, number of bits", "decay time, time line")[part] + ": OK")


def write_yaml():
    out = ["name: reverb", "description: >", "  New reverb with Freeze instead of Denon's Reverb: SH part and the DSP code it uploads. Needs 205-crusher, mixer-ext and the matching DSP package.",
           "  Runtime-patched in RAM in normal mode only; the update path is not touched.", "status: built, not flashed", "patches:"]
    for off, b, why in ((RV_FLASH, CODE, "Reverb start / Freeze / decay time / texts (unused flash after the crusher); inert until the mixer-ext installer calls flash 0xE4000. Needs the DSP part (tools/gen_dsp_reverb.py)."),
                        (IMG_FLASH, FIMG, "Own DSP code of the new reverb (tools/dsp_reverb.c), uploaded to the DSP's SDRAM when Reverb is chosen.")):
        out += [f"  - offset: {off:#x}", f'    expect: "{"ff" * len(b)}"', f'    new: "{bytes(b).hex()}"', f"    reason: {json.dumps(why)}"]
    (ROOT / "patches/ext/206-reverb.yaml").write_text("\n".join(out) + "\n")
    print("wrote patches/ext/206-reverb.yaml")


if __name__ == "__main__":
    if len(sys.argv) > 1: check(int(sys.argv[1]))
    else:
        import subprocess
        ps = [subprocess.Popen([sys.executable, __file__, str(k)]) for k in range(3)]
        assert all(p.wait() == 0 for p in ps)
        write_yaml()
