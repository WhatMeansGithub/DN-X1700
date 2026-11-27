; DN-X1700 DSP (TI C672x, C67x+): per-unit EFX send level ("Stage B").
; Runs right after Denon's fader/send stage 0x10026640 (called from the channel strip at 0x10025734 through a trampoline),
; and multiplies the per-channel send buffers of EFX1 (0x10016740, 4 channels x 8 stereo samples, 64 B per channel) and
; EFX2 (0x10016840) by a smoothed gain g:  per sample  g += K * (L - g),  L = target written by the SH over the host port.
; L = 1.0 (load value) means "untouched": when L == 1.0 and g == 1.0 the unit is skipped entirely (stock behaviour, no cost).
; ABI: entered like Denon's stage (b3 = return address), uses only A0-A9 / B0-B9 (predicates A2, B1, B2) (caller-saved) and keeps B15 balanced.
; Assembled at the end of DSP section 2 (SDRAM) by tools/gen_dsp_sendlvl.py; the trampoline lives in IRAM (see there).

        .text
        .global sl_entry
sl_entry:
        stw     .d2t2   b3,*b15--(8)            ; push return address (keeps B15 8-byte aligned)
        mvkl    .s2     0x10026640,b0
        mvkh    .s2     0x10026640,b0
        b       .s2     b0                      ; Denon's fader/send stage
        mvkl    .s2     sl_back,b3
        mvkh    .s2     sl_back,b3
        nop     3
sl_back:
        ldw     .d2t2   *++b15(8),b3            ; pop return address (used only at the very end)
        mvkl    .s1     sl_vars,a8              ; a8 -> {L, g} of the unit
        mvkh    .s1     sl_vars,a8
        mvkl    .s1     sl_k,a7
        mvkh    .s1     sl_k,a7
        ldw     .d1t1   *+a7(0),a4              ; a4 = K
        ldw     .d1t1   *+a7(4),a5              ; a5 = 1.0
        ldw     .d1t1   *+a7(8),a3              ; a3 = EPS
        mvkl    .s2     0x10016740,b4           ; b4 -> send buffer of the unit
        mvkh    .s2     0x10016740,b4
        mvk     .s2     2,b2                    ; units left
        nop     2

sl_unit:
        ldw     .d1t1   *+a8(0),a0              ; a0 = L
        ldw     .d1t1   *+a8(4),a1              ; a1 = g
        nop     4
        cmpeqsp .s1     a0,a5,a2                ; L == 1.0 ?
        cmpeqsp .s1     a1,a5,a6                ; g == 1.0 ?
        nop     1                               ; compare results: allow one delay slot
        and     .l1     a2,a6,a2
  [a2]  b       .s1     sl_next                 ; both 1.0: Denon's send untouched
        nop     5

        ldw     .d1t1   *+a7(12),a9             ; a9 = K_FALL
        ldw     .d1t1   *+a7(0),a4              ; a4 = K (reloaded: the previous unit may have switched it)
        nop     4
        cmpltsp .s1     a0,a3,a2                ; L < EPS, i.e. the send is being closed (L == 0)?
        nop     1
  [a2]  mv      .l1     a9,a4                   ; closing: fast fall (~0.5 ms time constant) so nothing keeps leaking to the external unit

        mvk     .s2     8,b1                    ; 8 stereo samples
        mvk     .s2     128,b9
        mv      .l2     b4,b5                   ; b5 -> sample i of channel 0
sl_samp:
        subsp   .l1     a0,a1,a6                ; L - g
        nop     3
        mpysp   .m1     a6,a4,a6                ; K * (L - g)
        nop     3
        addsp   .l1     a1,a6,a1                ; g += K * (L - g)
        nop     3
        mv      .l2x    a1,b6                   ; b6 = g
        add     .l2     b5,b9,b8                ; b8 -> channels 2/3 (offsets beyond the 5-bit range)
        ; the 8 floats of this sample index: channel c (0..3) at +64c, left +0 / right +4
        ldw     .d2t2   *+b5(0),b7
        nop     4
        mpysp   .m2     b7,b6,b7
        nop     3
        stw     .d2t2   b7,*+b5(0)
        ldw     .d2t2   *+b5(4),b7
        nop     4
        mpysp   .m2     b7,b6,b7
        nop     3
        stw     .d2t2   b7,*+b5(4)
        ldw     .d2t2   *+b5(64),b7
        nop     4
        mpysp   .m2     b7,b6,b7
        nop     3
        stw     .d2t2   b7,*+b5(64)
        ldw     .d2t2   *+b5(68),b7
        nop     4
        mpysp   .m2     b7,b6,b7
        nop     3
        stw     .d2t2   b7,*+b5(68)
        ldw     .d2t2   *+b8(0),b7
        nop     4
        mpysp   .m2     b7,b6,b7
        nop     3
        stw     .d2t2   b7,*+b8(0)
        ldw     .d2t2   *+b8(4),b7
        nop     4
        mpysp   .m2     b7,b6,b7
        nop     3
        stw     .d2t2   b7,*+b8(4)
        ldw     .d2t2   *+b8(64),b7
        nop     4
        mpysp   .m2     b7,b6,b7
        nop     3
        stw     .d2t2   b7,*+b8(64)
        ldw     .d2t2   *+b8(68),b7
        nop     4
        mpysp   .m2     b7,b6,b7
        nop     3
        stw     .d2t2   b7,*+b8(68)
        add     .l2     8,b5,b5                 ; next sample index
        add     .l2     -1,b1,b1
  [b1]  b       .s2     sl_samp
        nop     5

        subsp   .l1     a0,a1,a6                ; snap g to L once it is within EPS (so g reaches exactly 1.0 again)
        nop     3
        abssp   .s1     a6,a6
        nop     1
        cmpltsp .s1     a6,a3,a2
        nop     1
  [a2]  mv      .l1     a0,a1
        stw     .d1t1   a1,*+a8(4)              ; store g

        ; master feed (V26-J): Denon's message 0x52 stores {T, 1-M} at 0x1001AA38 / AA40 (stride 8 per unit): T = M while the master feed is on, 0 when off; the
        ; master stage's smoother turns T into a gain of 1.0 / 0.0. Scale T by this unit's smoothed send level g: AA38 = ref * (g + tiny), where ref = the value
        ; Denon wrote last. Denon's value is detected by comparing AA38 with what this code wrote last time (cur != last -> ref = cur); the tiny term keeps a
        ; scaled value from ever becoming exactly 0, so "feed off" (Denon's 0) stays distinguishable. Only reached when L != 1 or g != 1.
        mvkl    .s2     0x1001AA38,b6
        mvkh    .s2     0x1001AA38,b6
        mvk     .s2     2,b7
        sub     .l2     b7,b2,b7                ; b7 = unit index (b2 = units left: 2, 1)
        shl     .s2     b7,3,b7                 ; 8 * unit
        add     .l2     b6,b7,b6                ; b6 -> {T, 1-M} of this unit
        mvkl    .s2     sl_mf,b8
        mvkh    .s2     sl_mf,b8
        add     .l2     b8,b7,b8                ; b8 -> {ref, last} of this unit
        mvkl    .s1     sl_tiny,a0
        mvkh    .s1     sl_tiny,a0
        ldw     .d1t1   *+a0(0),a0              ; tiny
        ldw     .d2t2   *+b6(0),b9              ; cur
        ldw     .d2t2   *+b8(4),b1              ; last
        ldw     .d2t2   *+b8(0),b5              ; ref
        mv      .l2x    a1,b7                   ; g
        nop     4
        cmpeq   .l2     b9,b1,b0                ; cur == last ?
  [!b0] mv      .l2     b9,b5                   ; Denon wrote a new value: ref = cur
        mv      .l2x    a0,b1                   ; tiny
        addsp   .l2     b7,b1,b7                ; g + tiny
        nop     3
        mpysp   .m2     b5,b7,b7                ; ref * (g + tiny)
        nop     3
        stw     .d2t2   b7,*+b6(0)              ; AA38 / AA40
        stw     .d2t2   b7,*+b8(4)              ; last
        stw     .d2t2   b5,*+b8(0)              ; ref

sl_next:
        add     .l1     8,a8,a8                 ; next unit's {L, g}
        mvk     .s2     256,b6
        add     .l2     b4,b6,b4                ; next unit's send buffer (0x10016840)
        add     .l2     -1,b2,b2
  [b2]  b       .s1     sl_unit
        nop     5
        b       .s2     b3                      ; return to the channel strip
        nop     5

        .align  3
sl_vars:                                        ; written by the SH (L) and by this code (g); 1.0 = untouched
        .float  1.0, 1.0                        ; EFX1: L, g
        .float  1.0, 1.0                        ; EFX2: L, g
sl_k:   .float  0.002                           ; per-sample smoothing (time constant ~500 samples)
        .float  1.0
        .float  0.0001                          ; EPS (-80 dB)
        .float  0.04                            ; K_FALL: used only while L == 0 (send closed), time constant 25 samples (~0.5 ms), -80 dB after ~230 samples (~5 ms)
sl_tiny:
        .float  1.0e-30
sl_mf:                                          ; per unit {ref, last}: Denon's last master-feed value, and what this code wrote
        .float  0.0, 0.0
        .float  0.0, 0.0
