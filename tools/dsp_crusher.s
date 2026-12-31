; DN-X1700 DSP (TI C672x): bit crusher, written over Denon's Trans core at 0x81B10814 (356 bytes, only caller 0x1002983C).
; Entry: a4 = state (32 bytes per unit), b4 = input, a6 = output (interleaved L/R floats), b6 = samples, b3 = return. Returns a4 = 0.
; Uses A1-A9, A16-A31, B0, B4 only. State words:
;   +0 phase (0 = fresh start)  +4 inc = sample rate / fs (SH)  +8 held L  +12 low-pass R  +16 step size relative to the peak (SH; 0 = no
;   rounding, negative = the original highs are mixed back in)  +20 low-pass L  +24 held R  +28 peak
        .text
        .global cr_entry
cr_entry:
        lddw    .d1t1   *+a4(0),a17:a16         ; phase, inc
        lddw    .d1t1   *+a4(8),a19:a18         ; held L, lp R
        lddw    .d1t1   *+a4(16),a21:a20        ; step, lp L
        lddw    .d1t1   *+a4(24),a23:a22        ; held R, peak
        zero    .l1     a24
        zero    .s1     a25
        mvkh    .s1     0x3F800000,a24          ; 1.0
        cmpeqsp .s1     a16,a25,a1
  [a1]  mv      .l1     a17,a16                 ; fresh start: first sample ticks, peak = 0
     || [a1] zero .s1   a23
        mvkl    .s1     H_GAIN,a27
        mvkh    .s1     H_GAIN,a27
        subsp   .l1     a24,a17,a26             ; 1 - inc
        mvkl    .s1     DECAY,a28
        mvkh    .s1     DECAY,a28
        mpysp   .m1     a23,a28,a23
     || cmpltsp .s1     a20,a25,a2
        mpysp   .m1     a26,a27,a26             ; highs gain
     || abssp   .s1     a20,a20
        zero    .l1     a30
        mvkh    .s1     0x35800000,a30          ; about 1e-6
        addsp   .l1     a23,a30,a23             ; peak never reaches 0
  [!a2] zero    .s1     a26
        mvkl    .s1     LP_C,a29
        mvkh    .s1     LP_C,a29
        mv      .l2     b6,b0
cr_loop:
        ldw     .d2t1   *b4++,a5                ; L
        ldw     .d2t1   *b4++,a7                ; R
        subsp   .l1     a16,a17,a16
        sub     .l2     b0,1,b0
        nop     1
        subsp   .l1     a5,a21,a8               ; x - low-pass
     || abssp   .s1     a5,a3
        subsp   .l1     a7,a19,a9
     || abssp   .s1     a7,a31
        nop     1
        cmpgtsp .s1     a16,a25,a1              ; no tick: keep the held sample
        nop     1
  [a1]  b       .s1     cr_out
     || mpysp   .m1     a8,a29,a0
        mpysp   .m1     a9,a29,a2
        nop     1
        nop     1
        addsp   .l1     a21,a0,a21              ; a0 = c * (x - lp), from the line before the branch
        addsp   .l1     a19,a2,a19
        ; --- tick (the five lines above are the delay slots, so they run in both cases)
        cmpltsp .s1     a3,a23,a2
  [!a2] mv      .l1     a3,a23
        cmpltsp .s1     a31,a23,a2
  [!a2] mv      .l1     a31,a23
     || cmpeqsp .s1     a20,a25,a1
        addsp   .l1     a16,a24,a16
     || mv      .s1     a5,a18
     || mv      .d1     a7,a22
  [a1]  b       .s1     cr_out                  ; step 0: no rounding
     || mpysp   .m1     a23,a20,a3              ; step
        nop     3
        rcpsp   .s1     a3,a31
        nop     1
        mpysp   .m1     a18,a31,a18
        mpysp   .m1     a22,a31,a22
        nop     2
        spint   .l1     a18,a18
        spint   .l1     a22,a22
        nop     2
        intsp   .l1     a18,a18
        intsp   .l1     a22,a22
        nop     2
        mpysp   .m1     a18,a3,a18
        mpysp   .m1     a22,a3,a22
        nop     2
cr_out:
        mpysp   .m1     a8,a26,a8
        mpysp   .m1     a9,a26,a9
        nop     2
        addsp   .l1     a18,a8,a8
        addsp   .l1     a22,a9,a9
  [b0]  b       .s1     cr_loop
        nop     1
        stw     .d1t1   a8,*a6++
        stw     .d1t1   a9,*a6++
        nop     2
        stw     .d1t1   a16,*+a4(0)
        b       .s2     b3
     || stw     .d1t1   a18,*+a4(8)
        stw     .d1t1   a19,*+a4(12)
        stw     .d1t1   a21,*+a4(20)
        stw     .d1t1   a22,*+a4(24)
        stw     .d1t1   a23,*+a4(28)
        zero    .l1     a4
