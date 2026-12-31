#!/usr/bin/env python3
"""Time-line extensions: time bar scaled to each effect's own range + faster ms adjust -> patches/ext/202-disp-ext.yaml.

Facts [C, read in the SH application, see docs/roadmap.md "Display / ms adjust"]:
  - BEAT up/down (and the TIME button: EC9 flag per unit) are handled by panel handler 84 (0x0C03BE6E). In time (ms) mode a press calls the beat/time
    step function 0x0C03DEFA(unit, mode = 0, dir, step = 1, 0, 0) through the literal at 0x0C03C200; 0x0C03D9FC adds/subtracts `step` ms and clamps
    to 5 .. LIMIT, LIMIT = 8000 ms (effect types 0, 1, 7, 8, 11), 16000 ms (type 2), 64000 ms (all others). So one press is one millisecond.
  - The time bar (main screen, time mode) is drawn by 0x0C0122E8: width in pixels = ms * 0x86053C35 / 2^32 + ms, >> 8 (= ms / 489), clamped to 133.
    The bar is therefore scaled to 65 s for every effect, although most effects stop at 8 s or 16 s: the bar is only 12 % / 25 % full when the value
    hits its limit (the owner's observation). Two copies of that multiply sequence exist (unit 1 at 0x0C0128F8, unit 2 at 0x0C012A58) and share the
    constant in the literal 0x0C012B28.
What this does (RAM patches only, normal mode only, each slot only if it still holds Denon's value; nothing in flash is touched):
  1. Bar: both multiply sequences call bar_fn through that literal (`mov #-8,rX` -> `jsr @rY`, the `mov.l @(r0,r15),r5` after it becomes its delay slot).
     bar_fn multiplies the millisecond value by 64000 / LIMIT(type) (x8 / x4 / x1) and sets the two registers the original instructions still use,
     so the bar is full exactly at the effect's own limit. All three words are patched together or not at all (a half patch would jump to the constant).
  2. ms step: the literal 0x0C03C200 (handler 84's DEFA calls) points at acc_fn, which only touches a time-mode step of 1: while the same button is held
     (events less than 500 ms apart, same unit and direction) the step grows with the hold time: 1 ms (< 0.6 s), 5, 20, 50, 100 ms (>= 3 s) per event.
     Single presses stay 1 ms. Beat steps and everything else pass through unchanged (tail call to Denon's function, same stack and PR).
  The system tick (ITRON SYSTIM low word, 0x0C51B5F4, incremented by the kernel tick ISR 0x0C02AF72) is assumed to count milliseconds; if it counted
  10 ms the steps would ramp ten times slower in wall-clock terms, nothing else changes.
Install: the blob lives at flash 0xDF800 (erased) -> RAM 0x0C0CFA00. It is inert until dx_install is called: the mixer-ext installer must call
  flash 0xDF800 once after its own work (see the integration note printed by this script).

usage: gen_disp_ext.py     build + check + write patches/ext/202-disp-ext.yaml  (needs SH_ELF_BIN like gen_mixer_ext.py)
"""
import json
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import gen_mixer_ext as M  # noqa: E402  (Filter Control + mixer-ext: assembler, emulator, flash layout; imported only, never modified)

F = M.F
ORIG = F.ORIG
DX_FLASH = 0xDF800
DX_RAM = F.RES_RAM + (DX_FLASH - F.BLOB_FLASH)
CCR1, CCR1_ICF, CCR1_OCF = M.CCR1, M.CCR1_ICF, M.CCR1_OCF

# Denon addresses [C]
LIT_K = 0x0C012B28            # literal 0x86053C35 (bar scale), loaded by both multiply sequences
K_VAL = 0x86053C35
A_WORD, A_OLD, A_NEW = 0x0C0128F8, 0xDD8BEEF8, 0xDD8B4D0B     # unit 1: mov.l LIT_K,r13 ; mov #-8,r14  ->  ... ; jsr @r13   (delay slot: mov.l @(r0,r15),r5)
B_WORD, B_OLD, B_NEW = 0x0C012A58, 0xD133E4F8, 0xD133410B     # unit 2: mov.l LIT_K,r1  ; mov #-8,r4   ->  ... ; jsr @r1
RET_A, RET_B = 0x0C0128FE, 0x0C012A5E                        # the instruction after each delay slot: dmuls.l r5,r13 / dmuls.l r5,r1
LIT_DEFA = 0x0C03C200         # handler 84's literal for the step function
DEFA = 0x0C03DEFA
DTYPE = 0x0C4CB088            # display state, 16 bytes per unit: byte 0 = effect type
SYSTIM = 0x0C51B5F4           # ITRON system time, low word (ticks)
GAP, T1, T2, T3, T4 = 500, 600, 1200, 2000, 3000
STEPS = (1, 5, 20, 50, 100)

ASM = f"""
        .text
dx_start:
dx_install:                             ! called from the mixer-ext installer (normal mode only); keeps r8..r15 and pr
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
        mova    slots,r0                ! group 1 (bar): three words, all or nothing: (slot, Denon's value, new value)
        mov     r0,r9
        mov     #3,r8
chk:    mov.l   @r9+,r3
        mov.l   @r9+,r10
        mov.l   @r9+,r2
        mov.l   @r3,r0
        cmp/eq  r10,r0
        bf      g2
        dt      r8
        bf      chk
        mova    slots,r0
        mov     r0,r9
        mov     #3,r8
app:    mov.l   @r9+,r3
        mov.l   @r9+,r10
        mov.l   @r9+,r2
        mov.l   L_unc,r1
        or      r3,r1
        mov.l   r2,@r1                  ! uncached alias first: SDRAM changes at once (also right for an instruction word)
        mov.l   r2,@r3
        dt      r8
        bf      app
g2:     mova    slots2,r0               ! group 2 (ms step): one literal
        mov     r0,r9
        mov.l   @r9+,r3
        mov.l   @r9+,r10
        mov.l   @r9+,r2
        mov.l   @r3,r0
        cmp/eq  r10,r0
        bf      done
        mov.l   L_unc,r1
        or      r3,r1
        mov.l   r2,@r1
        mov.l   r2,@r3
done:   mov.l   L_icf,r1                ! instruction words may have changed: invalidate the I-cache (run from the uncached flash mirror)
        jsr     @r1
        nop
        mov.l   @r15+,r10
        mov.l   @r15+,r9
        mov.l   @r15+,r8
        lds.l   @r15+,pr
        rts
        nop
icf:                                    ! CCR1 |= ICF (OCF kept 0: dirty operand-cache data is never dropped); same as the mixer-ext installer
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
L_icf:  .long   {0x20000000 + DX_FLASH:#x} + icf - dx_start
L_src:  .long   {DX_FLASH:#x}
L_dstc: .long   {DX_RAM:#x}
L_dstu: .long   {DX_RAM + 0x20000000:#x}
L_nw:   .long   (blob_end - dx_start) / 4
L_unc:  .long   0x20000000
slots:  .long   {LIT_K:#x}, {K_VAL:#x}, {DX_RAM:#x} + bar_fn - dx_start
        .long   {A_WORD:#x}, {A_OLD:#x}, {A_NEW:#x}
        .long   {B_WORD:#x}, {B_OLD:#x}, {B_NEW:#x}
slots2: .long   {LIT_DEFA:#x}, {DEFA:#x}, {DX_RAM:#x} + acc_fn - dx_start

bar_fn:                                 ! called through the bar-scale literal (jsr @r13 / @r1); r5 = ms, pr = after the delay slot (A: unit 1, B: unit 2)
        mov.l   r1,@-r15
        mov.l   r2,@-r15
        mov.l   r3,@-r15
        mov.l   L_dtype,r2
        sts     pr,r0
        mov.l   L_retb,r1
        cmp/eq  r1,r0
        bf      b_u0
        mov     #16,r1                  ! block B draws unit 2: its display-state record is 16 bytes further
        add     r1,r2
b_u0:   mov.b   @r2,r0                  ! effect type shown
        extu.b  r0,r0
        cmp/eq  #2,r0
        bt      b_x4
        cmp/eq  #0,r0
        bt      b_x8
        cmp/eq  #1,r0
        bt      b_x8
        cmp/eq  #7,r0
        bt      b_x8
        cmp/eq  #8,r0
        bt      b_x8
        cmp/eq  #11,r0
        bt      b_x8
        mov     r5,r3                   ! all other effects: limit 64000 ms: x 65000/64000 (= 1 + 1/64), so the bar reaches its full width at the limit
        shlr2   r3
        shlr2   r3
        shlr2   r3
        add     r3,r5
        bra     b_out
        nop
b_x8:   mov     r5,r3                   ! limit 8000 ms: x 65000/8000 (= 8 + 1/8): the bar is full at 8000 ms (stock: 65037 ms = 133 px for everyone)
        shll2   r5
        shll    r5
        shlr2   r3
        shlr    r3
        add     r3,r5
        bra     b_out
        nop
b_x4:   mov     r5,r3                   ! limit 16000 ms: x 65000/16000 (= 4 + 1/16)
        shll2   r5
        shlr2   r3
        shlr2   r3
        add     r3,r5
b_out:  sts     pr,r0
        mov.l   L_retb,r1
        cmp/eq  r1,r0
        bt      b_ob
        mov.l   @r15+,r3                ! block A: r1..r3 as they were; the two registers the original dmuls/shad still use are r13 / r14
        mov.l   @r15+,r2
        mov.l   @r15+,r1
        mov.l   L_k,r13
        mov     #-8,r14
        rts
        nop
b_ob:   mov.l   @r15+,r3                ! block B: r1 / r4 are the outputs
        mov.l   @r15+,r2
        add     #4,r15
        mov.l   L_k,r1
        mov     #-8,r4
        rts
        nop

acc_fn:                                 ! r4 unit, r5 mode (0 = ms), r6 dir, r7 step (1); two stack words; pr = handler 84: tail call to Denon's step function
        tst     r5,r5
        bf      a_go                    ! beat step etc.: unchanged
        mov     #1,r0
        cmp/eq  r0,r7
        bf      a_go
        mov.l   L_st,r2
        mov.l   L_tick,r1
        mov.l   @r1,r1                  ! r1 = now
        mov.l   @(4,r2),r3
        mov.l   r1,@(4,r2)              ! last = now
        mov     r1,r0
        sub     r3,r0                   ! r0 = time since the previous step event
        mov.l   L_gap,r3
        cmp/hi  r3,r0
        bt      a_new                   ! pause: a new press
        extu.b  r4,r0
        mov.l   @(8,r2),r3
        cmp/eq  r3,r0
        bf      a_new                   ! other unit
        mov.l   @(12,r2),r3
        cmp/eq  r6,r3
        bf      a_new                   ! other direction
        bra     a_have
        nop
a_new:  mov.l   r1,@r2                  ! start = now
        extu.b  r4,r0
        mov.l   r0,@(8,r2)
        mov.l   r6,@(12,r2)
a_have: mov.l   @r2,r3
        sub     r3,r1                   ! r1 = how long the button has been held
        mov.l   L_t4,r3
        cmp/hs  r3,r1
        bt      a_s4
        mov.l   L_t3,r3
        cmp/hs  r3,r1
        bt      a_s3
        mov.l   L_t2,r3
        cmp/hs  r3,r1
        bt      a_s2
        mov.l   L_t1,r3
        cmp/hs  r3,r1
        bt      a_s1
        bra     a_go
        nop
a_s1:   mov     #{STEPS[1]},r7
        bra     a_go
        nop
a_s2:   mov     #{STEPS[2]},r7
        bra     a_go
        nop
a_s3:   mov     #{STEPS[3]},r7
        bra     a_go
        nop
a_s4:   mov     #{STEPS[4]},r7
a_go:   mov.l   L_defa,r0
        jmp     @r0
        nop
        .align  2
L_dtype: .long  {DTYPE:#x}
L_retb: .long   {RET_B:#x}
L_k:    .long   {K_VAL:#x}
L_st:   .long   dx_state - dx_start + {DX_RAM:#x}
L_tick: .long   {SYSTIM:#x}
L_gap:  .long   {GAP}
L_t1:   .long   {T1}
L_t2:   .long   {T2}
L_t3:   .long   {T3}
L_t4:   .long   {T4}
L_defa: .long   {DEFA:#x}
dx_state: .long 0, 0, 0, 0              ! start tick, last tick, unit, direction of the current hold
        .align  4
blob_end:
"""
CODE, SYMS = F.assemble(ASM)
assert len(CODE) % 16 == 0 and SYMS["blob_end"] == len(CODE), (len(CODE), SYMS["blob_end"])
SYM = lambda n: DX_RAM + SYMS[n] - SYMS["dx_start"]
assert set(ORIG[DX_FLASH:DX_FLASH + len(CODE)]) == {0xFF} and DX_FLASH >= M.EXT_FLASH + len(M.EXT_CODE) + 0x10 and DX_FLASH + len(CODE) <= 0x100000
assert F.STAGE_LO <= DX_RAM and DX_RAM + len(CODE) <= F.STAGE_HI
SLOTS_ALL = [(LIT_K, K_VAL, SYM("bar_fn")), (A_WORD, A_OLD, A_NEW), (B_WORD, B_OLD, B_NEW), (LIT_DEFA, DEFA, SYM("acc_fn"))]
assert all(F.be32(ORIG, F.fl(a)) == o and a % 4 == 0 for a, o, _ in SLOTS_ALL)
assert F.delay_slots_are_nops(CODE[:SYMS["C_ccr1"]], DX_RAM) is None
assert F.delay_slots_are_nops(CODE[SYMS["bar_fn"]:SYMS["L_dtype"]], SYM("bar_fn")) is None
# only the intended halfword changes in the two instruction words
assert A_OLD >> 16 == A_NEW >> 16 == 0xDD8B and A_OLD & 0xFFFF == 0xEEF8 and A_NEW & 0xFFFF == 0x4D0B      # mov #-8,r14 -> jsr @r13
assert B_OLD >> 16 == B_NEW >> 16 == 0xD133 and B_OLD & 0xFFFF == 0xE4F8 and B_NEW & 0xFFFF == 0x410B      # mov #-8,r4  -> jsr @r1
# the original code after each patched instruction is what bar_fn relies on (delay slot load, return address instruction, dmuls on r13 / r1)
for a, w in ((0x0C0128FC, 0x05FE), (0x0C012A5C, 0x05FE), (RET_A, 0x3D5D), (RET_B, 0x315D)):
    assert F.be32(ORIG, F.fl(a & ~3)) >> (16 if a % 4 == 0 else 0) & 0xFFFF == w, hex(a)
assert F.be32(ORIG, F.fl(0x0C0128EC)) >> 16 == 0xE064 and F.be32(ORIG, F.fl(0x0C012A4C)) >> 16 == 0xE064      # mov #100,r0 before both (r0 = 100 at the delay slot)
import guard_update_path as G  # noqa: E402
_rs = G.load_ranges()
_prot = lambda a: any(s <= F.fl(a) < e for s, e in _rs)
PROT = {hex(a): _prot(a) for a, _, _ in SLOTS_ALL}


def image():
    img = bytearray(M.image())
    img[DX_FLASH:DX_FLASH + len(CODE)] = CODE
    return img


import inspect  # noqa: E402
_src3 = inspect.getsource(F.Emu).replace("class Emu:", "class Emu3(F.Emu):", 1)
_x3 = """            elif hw >> 12 == 4 and hw & 0xFF in (0x01, 0x09, 0x19):                                                  # shlr / shlr2 / shlr8
                k = {0x01: 1, 0x09: 2, 0x19: 8}[hw & 0xFF]; s.t = (s.r[n] >> (k - 1)) & 1; s.r[n] >>= k
"""
_src3 = _src3.replace("""            elif hw >> 8 == 0xCB: s.r[0] |= i8""", _x3 + "            elif hw >> 8 == 0xCB: s.r[0] |= i8", 1)
_src3 = _src3.replace("""            else:
                raise Stop(("unimplemented\"""", M._extra, 1)
_ns3 = dict(F.__dict__); _ns3["F"] = F
exec(compile(_src3, "Emu3", "exec"), _ns3)
Emu3 = _ns3["Emu3"]

RETA = 0x0C123456
STK = 0x0C700000


def mem_of(img):
    m = F.mem_of(img)
    m.update({0x20000000 + a: img[a] for a in range(DX_FLASH, DX_FLASH + len(CODE))})        # uncached flash mirror (icf runs from there)
    m.update({CCR1 + k: b for k, b in enumerate(struct.pack(">I", 0x101))})
    return m


def put32(m, a, v):
    m.update({a + k: b for k, b in enumerate(struct.pack(">I", v & 0xFFFFFFFF))})


def run(entry, mem, regs=None, pr=RETA, stubs=None):
    e = Emu3(mem, None, stubs or {})
    e.r = [0x22220000 + k for k in range(16)]
    for k, v in (regs or {}).items():
        e.r[k] = v
    e.r[15] = STK
    e.pr = pr
    before = list(e.r)
    stop = e.run(entry, {pr})
    return e, before, stop


def install(mem):
    e, before, stop = run(DX_FLASH, mem)
    assert stop == RETA and e.pr == RETA and e.r[15] == STK and e.sr == 0
    assert e.r[8:15] == before[8:15], "callee-saved registers changed"
    return e


def bar_px(ms, regs_out):
    """what Denon's instructions after bar_fn compute: dmuls.l r5,rK ; sts mach ; add r5 ; shad -8 ; round toward zero ; clamp 133"""
    r5, k, sh = regs_out
    prod = (r5 if r5 < 1 << 31 else r5 - (1 << 32)) * (k - (1 << 32) if k & 0x80000000 else k)
    mach = prod >> 32
    v = mach + r5
    assert sh - (1 << 32) == -8
    px = v >> 8 if v >= 0 else -((-v) >> 8)
    return min(px, 133)


def check():
    img = image()
    mem = mem_of(img)
    # 1) installer: blob copied (cached + uncached), group 1 + group 2 patched, I-cache flushed, other registers kept
    e = install(dict(mem))
    assert bytes(e.rd(DX_RAM + k, 1) for k in range(len(CODE))) == CODE and bytes(e.rd(DX_RAM + 0x20000000 + k, 1) for k in range(len(CODE))) == CODE
    for a, _, n in SLOTS_ALL:
        assert e.rd(a, 4) == n and e.rd(a + 0x20000000, 4) == n, hex(a)
    assert e.rd(CCR1, 4) == 0x901, hex(e.rd(CCR1, 4))
    print(f"install: blob {len(CODE)} B -> RAM {DX_RAM:#x}, 4 words patched (3 bar, 1 step literal), CCR1 = 0x901: OK")
    # a bar word that no longer holds Denon's value: no bar word is touched, the step literal still is
    for victim in (LIT_K, A_WORD, B_WORD):
        m = dict(mem); put32(m, victim, 0x0C999999)
        e = install(m)
        assert e.rd(victim, 4) == 0x0C999999 and all(e.rd(a, 4) == o for a, o, _ in SLOTS_ALL[:3] if a != victim), hex(victim)
        assert e.rd(LIT_DEFA, 4) == SYM("acc_fn"), hex(victim)
    m = dict(mem); put32(m, LIT_DEFA, 0x0C999999)
    e = install(m)
    assert e.rd(LIT_DEFA, 4) == 0x0C999999 and all(e.rd(a, 4) == n for a, _, n in SLOTS_ALL[:3])
    m = dict(mem); put32(m, CCR1, 0x109)
    e = install(m)
    assert e.rd(CCR1, 4) == 0x109 and e.rd(A_WORD, 4) == A_NEW
    print("install: a changed slot is left alone (bar words all-or-nothing), CCR1 with OCF set is not written: OK")

    mem = dict(install(dict(mem)).m)                       # memory after a normal install: the blob is in RAM
    # 2) bar_fn: width = ms * 133 / limit for both units and every effect type, registers kept
    LIMIT = {t: 8000 for t in (0, 1, 7, 8, 11)} | {2: 16000} | {t: 64000 for t in (3, 4, 5, 6, 9, 10, 12)}
    for unit, (pr, kreg, sreg) in enumerate(((RET_A, 13, 14), (RET_B, 1, 4))):
        for typ, lim in LIMIT.items():
            for ms in (5, 100, 999, lim // 2, lim - 1, lim):
                m = dict(mem)
                m[DTYPE + 16 * unit] = typ; m[DTYPE + 16 * (1 - unit)] = 99
                e, before, stop = run(SYM("bar_fn"), m, {5: ms}, pr=pr)
                assert stop == pr and e.r[15] == STK and e.pr == pr
                keep = [k for k in range(16) if k not in (0, 5, kreg, sreg)]
                assert all(e.r[k] == before[k] for k in keep), (unit, typ, [k for k in keep if e.r[k] != before[k]])
                px = bar_px(ms, (e.r[5], e.r[kreg], e.r[sreg]))
                want = min(133, ms * 133 // lim)
                assert abs(px - want) <= 2, (unit, typ, ms, px, want)
                if ms == lim:
                    assert 128 <= px <= 133, (typ, px)
    print("bar_fn: bar width = ms * 133 / limit within 2 px for both units, all 13 types (limit = full bar), only r0/r5 and the two scale registers change: OK")

    # 3) acc_fn: hold-time step ramp; pass-through for beat steps, other steps, pauses, other unit/direction
    calls = []

    def defa(e):
        calls.append((e.r[4], e.r[5], e.r[6], e.r[7], e.rd(e.r[15], 4), e.rd(e.r[15] + 4, 4)))
        e.clob()

    def step(mem0, regs, tick, st=None):
        m = dict(mem0); put32(m, SYSTIM, tick)
        if st:
            for k, v in enumerate(st):
                put32(m, SYM("dx_state") + 4 * k, v)
        put32(m, STK, 0x1111); put32(m, STK + 4, 0x2222)
        calls.clear()
        e, before, stop = run(SYM("acc_fn"), m, regs, stubs={DEFA: defa})
        assert stop == RETA and e.pr == RETA and e.r[15] == STK
        assert e.r[8:15] == before[8:15]
        return e, calls[-1]
    base = {4: 0, 5: 0, 6: 1, 7: 1}
    # a held button: events every 100 ms
    st = None
    seen = []
    mm = dict(mem)
    for k in range(0, 4000, 100):
        e, c = step(mm, base, 1000 + k, st)
        st = [e.rd(SYM("dx_state") + 4 * j, 4) for j in range(4)]
        seen.append((k, c[3]))
        assert c[:3] == (0, 0, 1) and c[4:] == (0x1111, 0x2222)
    exp = lambda held: STEPS[0] if held < T1 else STEPS[1] if held < T2 else STEPS[2] if held < T3 else STEPS[3] if held < T4 else STEPS[4]
    assert all(s == exp(k) for k, s in seen), seen
    assert seen[0][1] == 1 and seen[-1][1] == STEPS[4] and sorted(set(s for _, s in seen)) == sorted(STEPS)
    # the first event after any pause is a plain 1 ms step again, whatever the state before
    e, c = step(mm, base, 100000, st); assert c[3] == 1
    # other unit / other direction restart the hold
    e, c = step(mm, {**base, 4: 1}, 1000 + 3900, [1000, 1000 + 3800, 0, 1]); assert c[3] == 1
    e, c = step(mm, {**base, 6: 0}, 1000 + 3900, [1000, 1000 + 3800, 0, 1]); assert c[3] == 1
    e, c = step(mm, base, 1000 + 3900, [1000, 1000 + 3800, 0, 1]); assert c[3] == STEPS[4]
    # a gap of exactly GAP still counts as held, GAP + 1 does not
    e, c = step(mm, base, 1000 + 3000 + GAP, [1000, 1000 + 3000, 0, 1]); assert c[3] == STEPS[4]
    e, c = step(mm, base, 1000 + 3000 + GAP + 1, [1000, 1000 + 3000, 0, 1]); assert c[3] == 1
    # tick counter wrap-around
    e, c = step(mm, base, 100, [0xFFFFFC00, 0xFFFFFFC0, 0, 1]); assert c[3] == STEPS[1] and c[0] == 0, c
    # beat mode (r5 = 1) and any step other than 1 are passed through untouched, in the middle of a long hold
    for regs in ({**base, 5: 1}, {**base, 7: 0}, {**base, 7: 8}):
        e, c = step(mm, regs, 1000 + 3900, [1000, 1000 + 3800, 0, 1]); assert c[:4] == (regs[4], regs[5], regs[6], regs[7]), (regs, c)
    print("acc_fn: ms step ramps 1/5/20/50/100 with hold time, resets on pause / unit / direction, beat step and other steps pass through, tick wrap OK, stack + pr kept")

    # 4) integration dry-run: the exact change the mixer-ext installer needs (call 0xDF800 at the end of ext_install) works in the real chain
    asm2 = M.EXT_ASM                                       # the installer now carries the call itself
    assert asm2.count("L_disp: .long") == 1 and "jsr     @r1\n        nop\n        mov.l   @r15+,r10" in asm2
    code2, syms2 = F.assemble(asm2)
    assert len(code2) % 16 == 0 and len(code2) + M.EXT_FLASH <= DX_FLASH and F.delay_slots_are_nops(code2[:syms2["C_ccr1"]], M.EXT_RAM) is None
    img2 = bytearray(img); img2[M.EXT_FLASH:M.EXT_FLASH + len(code2)] = code2
    img2[0xDFC00:0xDFC04] = bytes.fromhex('000B0009')      # the CUE menu blob (gen_cuemenu.py) is called after this one: stub it here
    img2[0xE0000:0xE0004] = bytes.fromhex('000B0009')      # the EFX CUE gate (gen_efxgate.py) is called after this one: stub it here
    img2[0xE1000:0xE1004] = bytes.fromhex('000B0009')      # Echo feedback (gen_echofb.py), likewise
    img2[0xE2000:0xE2004] = bytes.fromhex('000B0009')      # bit crusher (gen_crusher.py), likewise
    img2[0xE4000:0xE4004] = bytes.fromhex('000B0009')      # reverb (gen_reverb.py), likewise
    m = mem_of(img2); m.update({0x20000000 + a: img2[a] for a in range(M.EXT_FLASH, M.EXT_FLASH + len(code2))})
    e, before, stop = run(M.EXT_FLASH, m, stubs=M.stubs([]))
    assert stop == RETA and e.pr == RETA and e.r[15] == STK and e.r[8:15] == before[8:15]
    xs = lambda n: M.EXT_RAM + syms2[n] - syms2["ext_start"]                 # the extended mixer-ext blob is a few bytes longer: its entry points move
    mine = [(M.SLOT_MSG, xs("par_send")), (M.SLOT_TXT, xs("txt")), (M.SLOT_TY0, xs("set_type")), (M.SLOT_TY1, xs("set_type"))]
    bad = [(hex(a), hex(e.rd(a, 4)), hex(n)) for a, n in mine if e.rd(a, 4) != n]
    bad += [(hex(a), hex(e.rd(a, 4)), hex(n)) for a, _, n in SLOTS_ALL + M.CODE_SLOTS if e.rd(a, 4) != n]
    assert not bad, ("chained install", bad)
    assert e.rd(CCR1, 4) == 0x901
    print(f"integration dry-run: mixer-ext installer + call to {DX_FLASH:#x}: both sets of slots patched, registers kept: OK")
    return img


def write_yaml(img):
    reason = ("Time-line extensions (unused flash after the mixer-ext blob): the time bar is scaled to each effect's own ms limit (8000 / 16000 / 64000 ms; "
              "stock: always 65 s, so the bar is only 12 % / 25 % full at the limit) and the ms adjust speeds up while BEAT is held (1 ms single press; "
              "5 / 20 / 50 / 100 ms per event after 0.6 / 1.2 / 2 / 3 s). RAM patches at start-up in normal mode only, each only if it still holds "
              "Denon's value; inert until the mixer-ext installer calls flash 0xDF800.")
    lines = ["name: disp-ext", "description: >",
             "  Time bar scaled to the effect's own limit + faster ms adjust while BEAT is held. Needs mixer-ext (its installer must call 0xDF800).",
             "  Runtime-patched in RAM in normal mode only; the update path is not touched.",
             "status: tested by one owner on one unit (V26)", "patches:",
             f"  - offset: {DX_FLASH:#x}", f'    expect: "{"ff" * len(CODE)}"', f'    new: "{bytes(CODE).hex()}"', f"    reason: {json.dumps(reason)}"]
    out = ROOT / "patches/ext"
    out.mkdir(exist_ok=True)
    (out / "202-disp-ext.yaml").write_text("\n".join(lines) + "\n")
    print("wrote patches/ext/202-disp-ext.yaml")


if __name__ == "__main__":
    img = check()
    print(f"disp-ext blob {len(CODE)} B @ flash {DX_FLASH:#x} -> RAM {DX_RAM:#x}..{DX_RAM + len(CODE):#x}; protected (update-path) slot words: "
          f"{[a for a, p in PROT.items() if p] or 'none'} (RAM-only anyway)")
    write_yaml(img)
    print("INTEGRATION: in tools/gen_mixer_ext.py, ext_install must call flash %#x at the end: replace '\\ni_end:  mov.l   @r15+,r10\\n' by "
          "'\\ni_end:  mov.l   L_disp,r1 / jsr @r1 / nop / mov.l @r15+,r10' and add 'L_disp: .long %#x' next to L_src (verified by check() step 4)." % (DX_FLASH, DX_FLASH))
