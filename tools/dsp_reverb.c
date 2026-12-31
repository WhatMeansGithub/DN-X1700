/* New reverb with Freeze for the TI C672x (V31), called instead of the stock reverb core 0x1002BC60 with the same arguments; built by gen_dsp_reverb.py, also compiled on the PC for the tests.
   8-line feedback delay network: 24 dB/oct high-pass at 150 Hz, one-pole input low-pass, 4 allpasses per channel, 8 lines (4 of them slowly modulated), damping, Hadamard matrix.
   Long delays go through Denon's own DMA: per block of 8 samples the core writes 6 stereo lanes and gets 16 stereo taps. The tap list is ours (rewritten every block), one tap = 2 * delay + 16 words
   + 32768 * lane.  Lane 0..3 = lines (0,1) (2,3) (4,5) (6,7), lane 4 / 5 = third / fourth allpass (L, R).
   Freeze: input muted, no damping, no decay; everything moves over 32 blocks (5 ms). */
typedef unsigned int u32;
typedef struct { float hist[4][22]; float hp[2][2][2], ilp[2], lp[8], lfo[4], fz; u32 pos, age, pad; } __attribute__((aligned(8))) St;       /* 114 words, internal RAM */
typedef unsigned long long __attribute__((may_alias)) u64;
typedef struct { float b, a1, a2; } Hp;
#ifdef HOST
#include <stdio.h>
#include <string.h>
static St g_st[2]; static float g_ap[2][4][512]; static u32 g_list[32]; static u32 g_par[2][4];
#define ST(u) (&g_st[u])
#define AP(u) (g_ap[u])
#define LIST(u) (&g_list[16 * (u)])
#define PAR(u) (g_par[u])
#else
#define ST(u) ((St *)IRAM + (u))
#define AP(u) ((float (*)[512])(APBUF + 0x2000 * (u)))
#define LIST(u) ((volatile u32 *)0x10014480 + 16 * (u))
#define PAR(u) ((volatile u32 *)PARAM + 4 * (u))
#endif
/* delays in samples at 44.1 / 48 kHz; doubled at 96 kHz. Lines 2, 3, 6, 7 are modulated +-9 samples around the value (their tap is read 11 samples early) */
static const int D[8] = {1487, 1777, 2081, 2411, 2777, 3163, 3547, 3943};
static const int DL[4] = {613, 599, 449, 461};
static const int DS[4] = {230, 242, 174, 182};                                                           /* L, R of the first, L, R of the second short allpass (even: read as pairs) */
#include "dsp_reverb_tab.h"                                                                                /* HP[fs][2], DAMP[fs], ILP[fs], LFO[fs][4], GAIN[96 kHz or 48 kHz / 44.1 kHz][decay][8], LEV[decay] */
#define R(p) const float *restrict p
#define W(p) float *restrict p

static inline void hpf(W(x), W(z), W(s), W(t), const Hp *h) {                                               /* L and R together; transposed form 2, b0 = b, b1 = -2b, b2 = b */
    float s0 = s[0], s1 = s[1], t0 = t[0], t1 = t[1], b = h->b, a1 = h->a1, a2 = h->a2;
    int n;
    for (n = 0; n < 8; n++) {
        float v = b * x[n], y = v + s0, w = b * z[n], q = w + t0;
        s0 = (s1 - (v + v)) - a1 * y; s1 = v - a2 * y; x[n] = y;
        t0 = (t1 - (w + w)) - a1 * q; t1 = w - a2 * q; z[n] = q;
    }
    s[0] = s0; s[1] = s1; t[0] = t0; t[1] = t1;
}

void rev(void *a4, const float *restrict in, float *restrict out, float *restrict wr, const float *restrict tap) {
    int u = ((u32)(unsigned long)a4 - 0x10018ED0u) >> 6, i, n, fs, big, on;
    St *s = ST(u);
    volatile u32 *par = PAR(u), *list = LIST(u);
    float x[2][8] __attribute__((aligned(8))), v[8][8] __attribute__((aligned(8)));
    float fz, ig, igs, d, k, lev;
    u32 dec;
    if (par[0]) {                                                                                          /* new start: the SH chip asked for it. par = {start, sample rate index, freeze, decay index} */
        u32 *w = (u32 *)s;
        for (i = 0; i < (int)(sizeof(St) / 4); i++) w[i] = 0;
        s->lfo[1] = .5f; s->lfo[2] = -.5f; s->lfo[3] = .25f;
        par[0] = 0;
    }
    fs = par[1]; if ((u32)fs > 2) fs = 1;
    dec = par[3]; if (dec > 9) dec = 4;
    lev = LEV[dec];
    big = fs == 2;
    on = s->age * 8 > (4200 << big);                                                                       /* the delay memory still holds other sound: don't listen to it yet */
    if (!on) s->age++;
    {   u32 base = 16 + 6 * 32768 * u;                                                                     /* tap list, lanes 6..11 for unit 2 */
        for (i = 0; i < 8; i++) list[i] = base + ((i >> 1) << 15) + 2 * ((D[i] << big) - ((i & 2) ? 11 : 0));
        for (i = 0; i < 4; i++) list[8 + i] = base + ((4 + (i >> 1)) << 15) + 2 * (DL[i] << big);
        for (i = 12; i < 16; i++) list[i] = base;
    }
    fz = s->fz;                                                                                            /* 0 = normal, 1 = frozen */
    ig = 1.f - fz;
    if (par[2]) { fz += 1.f / 32; if (fz > 1.f) fz = 1.f; } else { fz -= 1.f / 32; if (fz < 0.f) fz = 0.f; }
    s->fz = fz;
    igs = (1.f - fz - ig) * .125f;
    d = DAMP[fs]; d += fz * (1.f - d);

    for (n = 0; n < 8; n++) { x[0][n] = in[2 * n] + 1e-18f; x[1][n] = in[2 * n + 1] + 1e-18f; }
    hpf(x[0], x[1], s->hp[0][0], s->hp[1][0], &HP[fs][0]);
    hpf(x[0], x[1], s->hp[0][1], s->hp[1][1], &HP[fs][1]);
    {   float *restrict y = x[0], *restrict w = x[1], l = s->ilp[0], r = s->ilp[1], g = ig, k1;
        k = ILP[fs]; k1 = 1.f - k;
        for (n = 0; n < 8; n++) { l = k1 * l + k * y[n]; r = k1 * r + k * w[n]; y[n] = l * g; w[n] = r * g; g += igs; }
        s->ilp[0] = l; s->ilp[1] = r;
    }
    {   u32 pos = s->pos;                                                                                  /* short allpasses: own rings in SDRAM */
        float (*ap)[512] = AP(u);
        for (i = 0; i < 4; i++) {
            float *restrict y = x[i & 1], z[8] __attribute__((aligned(8)));
            float *restrict q = ap[i];
            u32 r = pos - (DS[i] << big);
            for (n = 0; n < 8; n += 2) { const float *e = q + ((r + n) & 511); z[n] = e[0]; z[n + 1] = e[1]; }
            if (!on) { for (n = 0; n < 8; n++) z[n] = 0; }
            for (n = 0; n < 8; n++) { float t = y[n] - .75f * z[n]; y[n] = z[n] + .75f * t; z[n] = t; }
            for (n = 0; n < 8; n++) q[pos + n] = z[n];
        }
        s->pos = (pos + 8) & 511;
    }
    k = on ? 1.f : 0.f;
    for (i = 0; i < 2; i++) {                                                                              /* long allpasses: DMA */
        float *restrict y = x[0], *restrict w = x[1];
        R(z) = tap + (8 + 2 * i) * 16; R(zr) = tap + (9 + 2 * i) * 16 + 1;
        W(q) = wr + (4 + i) * 16;
        for (n = 0; n < 8; n++) {
            float a = k * z[2 * n], t = y[n] - .625f * a, b = k * zr[2 * n], c = w[n] - .625f * b;
            y[n] = a + .625f * t; q[2 * n] = t; w[n] = b + .625f * c; q[2 * n + 1] = c;
        }
    }
    for (i = 0; i < 4; i++) {                                                                              /* the modulated lines 2, 3, 6, 7 */
        int e, t = i + 2 + (i & 2);
        R(z) = tap + t * 16 + (t & 1);
        float b[30] __attribute__((aligned(8)));
        float p = s->lfo[i], f, f1, w0, w1, w2, w3, s0, s1, s2, s3, *restrict o = v[t], *restrict h = s->hist[i];
        u64 *restrict hd = (u64 *)h, *restrict bd = (u64 *)b;
        for (n = 0; n < 4; n++) bd[n] = hd[n];                                                             /* 22 old samples + 8 new ones in a row; the history moves on by 8 */
        for (n = 0; n < 7; n++) { u64 q = hd[4 + n]; bd[4 + n] = q; hd[n] = q; }
        for (n = 0; n < 8; n++) { float q = k * z[2 * n]; b[22 + n] = q; h[14 + n] = q; }
        f = 11.f + 36.f * p * (1.f - __builtin_fabsf(p));                                                  /* extra delay now ... */
        p += LFO[fs][i]; if (p >= 1.f) p -= 2.f;
        s->lfo[i] = p;
        f1 = 11.f + 36.f * p * (1.f - __builtin_fabsf(p));                                                 /* ... and at the end of this block */
        e = (int)f; f -= e; f1 -= e;
#define WT(f, a, b, c, d) { float t2 = f * f, t3 = t2 * f; a = -.5f * t3 + t2 - .5f * f; b = 1.5f * t3 - 2.5f * t2 + 1.f; c = -1.5f * t3 + 2.f * t2 + .5f * f; d = .5f * t3 - .5f * t2; }
        WT(f, w0, w1, w2, w3)
        WT(f1, s0, s1, s2, s3)
        s0 = (s0 - w0) * .125f; s1 = (s1 - w1) * .125f; s2 = (s2 - w2) * .125f; s3 = (s3 - w3) * .125f;
        {   R(r) = b + 22 - e;
            for (n = 0; n < 8; n++) {
                o[n] = (w0 * r[n + 1] + w1 * r[n]) + (w2 * r[n - 1] + w3 * r[n - 2]);
                w0 += s0; w1 += s1; w2 += s2; w3 += s3;
            }
        }
    }
    {   float *restrict v0 = v[0], *restrict v1 = v[1], *restrict v4 = v[4], *restrict v5 = v[5];          /* the plain lines */
        R(z) = tap; R(y) = tap + 64;
        for (n = 0; n < 8; n++) { v0[n] = k * z[2 * n]; v1[n] = k * z[2 * n + 17]; v4[n] = k * y[2 * n]; v5[n] = k * y[2 * n + 17]; }
    }
    for (i = 0; i < 8; i += 4) {                                                                           /* damping and decay */
        float *restrict v0 = v[i], *restrict v1 = v[i + 1], *restrict v2 = v[i + 2], *restrict v3 = v[i + 3], *restrict lp = s->lp + i;
        const float *restrict G = GAIN[fs == 0][dec] + i;
        float l0 = lp[0], l1 = lp[1], l2 = lp[2], l3 = lp[3], g0 = G[0] + fz * (1.f - G[0]), g1 = G[1] + fz * (1.f - G[1]), g2 = G[2] + fz * (1.f - G[2]), g3 = G[3] + fz * (1.f - G[3]), a = 1.f - d;
        for (n = 0; n < 8; n++) {
            l0 = a * l0 + d * v0[n]; l1 = a * l1 + d * v1[n]; l2 = a * l2 + d * v2[n]; l3 = a * l3 + d * v3[n];
            v0[n] = l0 * g0; v1[n] = l1 * g1; v2[n] = l2 * g2; v3[n] = l3 * g3;
        }
        lp[0] = l0; lp[1] = l1; lp[2] = l2; lp[3] = l3;
    }
    for (n = 0; n < 8; n++) {                                                                              /* output, Hadamard matrix, lines + input back to the DMA */
        float a0 = v[0][n], a1 = v[1][n], a2 = v[2][n], a3 = v[3][n], a4 = v[4][n], a5 = v[5][n], a6 = v[6][n], a7 = v[7][n];
        float b0, b1, b2, b3, b4, b5, b6, b7, l = lev * x[0][n], r = lev * x[1][n];
        const float H = .35355339f;
        out[2 * n] = .38f * ((a0 - a2) + (a4 - a6)); out[2 * n + 1] = .38f * ((a1 - a3) + (a5 - a7));
        b0 = a0 + a1; b1 = a0 - a1; b2 = a2 + a3; b3 = a2 - a3; b4 = a4 + a5; b5 = a4 - a5; b6 = a6 + a7; b7 = a6 - a7;
        a0 = b0 + b2; a2 = b0 - b2; a1 = b1 + b3; a3 = b1 - b3; a4 = b4 + b6; a6 = b4 - b6; a5 = b5 + b7; a7 = b5 - b7;
        wr[2 * n +  0] = H * (a0 + a4) + l; wr[2 * n +  1] = H * (a1 + a5) + r;
        wr[2 * n + 16] = H * (a2 + a6) - l; wr[2 * n + 17] = H * (a3 + a7) - r;
        wr[2 * n + 32] = H * (a0 - a4) + l; wr[2 * n + 33] = H * (a1 - a5) + r;
        wr[2 * n + 48] = H * (a2 - a6) - l; wr[2 * n + 49] = H * (a3 - a7) - r;
    }
    {   float t = out[14] * out[14] + out[15] * out[15];                                                   /* NaN, infinity or a run-away level: start again from silence */
        if (!(t < 1e6f)) { for (n = 0; n < 16; n++) out[n] = 0; par[0] = 1; }
    }
}
