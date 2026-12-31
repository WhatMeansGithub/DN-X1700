/* New reverb with Freeze for the TI C672x, called instead of the stock reverb core 0x1002BC60 with the same arguments; built by gen_dsp_reverb.py, also compiled on the PC for the tests.
   8-line feedback delay network: 24 dB/oct high-pass at 150 Hz, one-pole input low-pass, 4 allpasses per channel, 8 lines (4 of them slowly modulated), damping, Hadamard matrix.
   Long delays go through Denon's own DMA: per block of 8 samples the core writes 6 stereo lanes and gets 16 stereo taps. The tap list is ours, one tap = 2 * delay + 16 words + 32768 * lane.
   Lane 0..3 = lines (0,1) (2,3) (4,5) (6,7), lane 4 / 5 = third / fourth allpass (L, R).
   Tap 0, 1 = lines 0, 1;  2, 3 = 4, 5;  4..7 = allpasses;  8, 9 = line 2: the 8 samples before, then the current 8;  10, 11 = line 3;  12, 13 = line 6;  14, 15 = line 7.
   Freeze: input muted, no damping, no decay; everything moves over 32 blocks (5 ms).
   The CPU has no data cache, and code in SDRAM is fetched again for every block. So the three sample loops run from internal RAM: here in C for the PC, on the DSP as hand-scheduled
   assembly from gen_dsp_reverb.py. Both read some values one sample late (the ones used above their new value); that only moves the sound by a few samples. */
typedef unsigned int u32;
typedef struct { u32 start, freeze; float d, lev, g[8]; u32 gap[2]; } Par;               /* 14 words per unit, as Denon's Pitch state (its messages write one unit's part only), written by the SH chip; g includes the 1 / sqrt(8) of the matrix */
typedef struct { float c[8], b, slope[4]; u32 big; } Rate;                               /* 14 words for both units, by sample rate; c = a1, a2 of both high-pass sections, low-pass, .75, .625, 0; b = b * b */
typedef struct { float in[2][10], lp[8], fz, f[4], s[4]; u32 age; } __attribute__((aligned(8))) St;       /* 38 words */
typedef unsigned long long __attribute__((may_alias)) u64;
typedef struct { float z[32], x[16], v[32], g[8], d, lev, sc, b; } __attribute__((aligned(8))) Buf;              /* z: short allpasses L1, R1, L2, R2; x: left, right; v: lines 2, 3, 6, 7; b: input gain */
#ifdef HOST
static St g_st[2]; static float g_ap[2][4][512]; static u32 g_list[32]; static Par g_par[2]; static Rate g_rate;
#define ST(u) (&g_st[u])
#define AP(u) (g_ap[u][0])
#define LIST(u) (&g_list[16 * (u)])
#define PAR(u) (&g_par[u])
#define RATE (&g_rate)
#else
#define ST(u) ((St *)(IRAM + IRAM2 * (u)))
#define AP(u) ((float *)(APBUF + 0x2000 * (u)))
#define LIST(u) ((volatile u32 *)0x10014480 + 16 * (u))
#define PAR(u) ((Par *)PARAM + (u))
#define RATE ((const Rate *)RATEP)
#endif
/* delays in samples at 44.1 / 48 kHz; doubled at 96 kHz. The modulated lines 2, 3, 6, 7 are read 1..7 samples behind a tap that is 4 samples early */
#define T(lane, d, o) 16 + lane * 32768 + 2 * ((d) + (o))
#define MT(lane, d) T(lane, d, 4), T(lane, d, -4)
#define LISTS(m) {T(0, 1487 * m, 0), T(0, 1777 * m, 0), T(2, 2777 * m, 0), T(2, 3163 * m, 0), T(4, 613 * m, 0), T(4, 599 * m, 0), T(5, 449 * m, 0), T(5, 461 * m, 0), \
    MT(1, 2081 * m), MT(1, 2411 * m), MT(3, 3547 * m), MT(3, 3943 * m)}
#define RARE(x) __builtin_expect(x, 0)                                                    /* moves the block out of the way */
#define A8 __attribute__((aligned(8)))
static const u32 TL[2][16] = {LISTS(1), LISTS(2)};
#define DS (232u | 240u << 8 | 176u << 16 | 184u << 24)                                    /* L, R of the first, L, R of the second short allpass: multiples of 8, so that a block never wraps */

#ifdef HOST
static void in_loop(const float *in, float (*st)[10], const float *c, const float *tap, float *wr, Buf *b) {
    int n, k;
    for (k = 0; k < 2; k++) {
        float *S = st[k], a0 = S[0], a1 = S[1], c0 = S[2], c1 = S[3], y1 = S[4], l = S[5], p1 = S[6], p2 = S[7], p3 = S[8];
        for (n = 0; n < 8; n++) {
            float s, t, v, q, e;
            s = tap[96 + 2 * n + 17 * k]; t = p3 - c[6] * s; wr[80 + 2 * n + k] = t; b->x[8 * k + n] = s + c[6] * t;
            s = tap[64 + 2 * n + 17 * k]; t = p2 - c[6] * s; wr[64 + 2 * n + k] = t; p3 = s + c[6] * t;
            s = b->z[16 + 8 * k + n]; t = p1 - c[5] * s; b->z[16 + 8 * k + n] = t; p2 = s + c[5] * t;
            s = b->z[8 * k + n]; t = l - c[5] * s; b->z[8 * k + n] = t; p1 = s + c[5] * t;
            q = y1 + c0; e = q - l; l = l + c[4] * e; c0 = (c1 - (y1 + y1)) - c[2] * q; c1 = y1 - c[3] * q;
            v = b->b * in[2 * n + k]; y1 = v + a0; a0 = (a1 - (v + v)) - c[0] * y1; a1 = v - c[1] * y1;
        }
        S[0] = a0; S[1] = a1; S[2] = c0; S[3] = c1; S[4] = y1; S[5] = l; S[6] = p1; S[7] = p2; S[8] = p3;
    }
}

static void mod_loop(const float *const *r, float *v, const float *h, const float *s) {                    /* Catmull-Rom between the samples 1 newer .. 2 older; stride 2 */
    int n, i;
    for (i = 0; i < 4; i++) {
        float x = h[i];
        for (n = 0; n < 8; n++) {
            const float *q = r[i] + 2 * n;
            float a = q[2], b = q[0], c = q[-2], d = q[-4], m = s[4] * (b - c), t = (c - d) + ((a - b) + (a - b));
            x += s[i];
            v[8 * i + n] = b + x * ((c - a) + x * (((t + t) - m) + x * (s[5] * (d - a) + (m + m))));
        }
    }
}

static void tank(const float *tap, Buf *b, float *lp, float *wr, float *out) {
    int n;
    for (n = 0; n < 8; n++) {
        float a[8], q[8], c[8], d[8], l = b->lev * b->x[n], r = b->lev * b->x[8 + n], in[8] = {tap[2 * n], tap[2 * n + 17], b->v[n], b->v[8 + n], tap[32 + 2 * n], tap[49 + 2 * n], b->v[16 + n], b->v[24 + n]};
        int i;
        for (i = 0; i < 8; i++) a[i] = lp[i] * b->g[i];
        for (i = 0; i < 8; i++) lp[i] = lp[i] + b->d * (in[i] - lp[i]);
        out[2 * n] = b->sc * ((a[0] - a[2]) + (a[4] - a[6])); out[2 * n + 1] = b->sc * ((a[1] - a[3]) + (a[5] - a[7]));
        for (i = 0; i < 8; i += 2) { q[i] = a[i] + a[i + 1]; q[i + 1] = a[i] - a[i + 1]; }
        for (i = 0; i < 8; i++) if (!(i & 2)) { c[i] = q[i] + q[i + 2]; c[i + 2] = q[i] - q[i + 2]; }
        for (i = 0; i < 4; i++) { d[i] = c[i] + c[i + 4]; d[i + 4] = c[i] - c[i + 4]; }
        for (i = 0; i < 8; i++) wr[8 * (i & 6) + 2 * n + (i & 1)] = i & 2 ? d[i] - (i & 1 ? r : l) : d[i] + (i & 1 ? r : l);
    }
}
#else
void in_loop(const float *in, float (*st)[10], const float *c, const float *tap, float *wr, Buf *b);
void mod_loop(const float *const *r, float *v, const float *h, const float *s);        /* writes v[-1] too */
void tank(const float *tap, Buf *b, float *lp, float *wr, float *out);
#endif

static inline void copy8(float *restrict d, const float *restrict q) {                                       /* 8 samples; pairs are read in one go */
    int n;
    for (n = 0; n < 4; n++) ((u64 *)d)[n] = ((const u64 *)q)[n];
}

void rev(void *a4, const float *in, float *out, float *wr, const float *tap) {
    int u = ((u32)(unsigned long)a4 - 0x10018ED0u) >> 6, i, n;
    St *s = ST(u);
    Par *p = PAR(u);
    const Rate *c = RATE;
    float *ap = AP(u);
    const float *r[4];
    Buf b;
    float fz;
    u32 big = c->big & 1, pos;
    if (RARE(p->start)) {                                                                                        /* new start: the SH chip asked for it */
        for (i = 0; i < (int)(sizeof(St) / 4); i++) ((u32 *)s)[i] = 0;
        for (i = 0; i < 4; i++) { s->f[i] = 4.f; s->s[i] = c->slope[i]; }
        p->start = 0;
    }
    s->age++;
    i = s->age & 15;                                                                                       /* one entry of the tap list per block: Denon's start messages overwrite the list now and then */
    LIST(u)[i] = TL[big][i] + 6 * 32768 * u;
    pos = (s->age << 3) & 511;
    if (RARE(s->age < (525u << big))) {                                                                          /* the delay memory still holds something else: fill it with silence first */
        for (n = 0; n < 16; n++) out[n] = 0;
        for (n = 0; n < 96; n++) wr[n] = 0;
        for (n = 0; n < 8; n++) ap[pos + n] = ap[pos + 512 + n] = ap[pos + 1024 + n] = ap[pos + 1536 + n] = 0;
        return;
    }
    fz = s->fz;                                                                                            /* 0 = normal, 1 = frozen */
    fz += p->freeze ? .03125f : -.03125f;
    if (fz < 0.f) fz = 0.f;
    if (RARE(fz > 1.f)) fz = 1.f;
    s->fz = fz;
    b.b = c->b * (1.f - fz); b.lev = p->lev; b.sc = 1.0748023f;
    b.d = p->d;
    copy8(b.g, p->g);
    if (RARE(fz != 0.f)) {
        b.d += fz * (1.f - b.d);
        for (i = 0; i < 8; i++) b.g[i] += fz * (.35355339f - b.g[i]);
    }
    for (i = 0; i < 4; i++) copy8(b.z + 8 * i, ap + 512 * i + ((pos - ((DS >> (8 * i) & 255) << big)) & 511));
    {   float h[4] A8, st[6] A8;                                                                       /* half the delay, one step early; half the steps; constants */
        st[4] = 6.f; st[5] = 4.f;
        for (i = 0; i < 4; i++) {                                                                          /* triangle between 1 and 7 samples */
            float x = s->f[i], y = s->s[i], e = x + 8.f * y;
            if (RARE(e > 6.9f || e < 1.1f)) { y = -y; s->s[i] = y; e = x + 8.f * y; }
            n = (int)(x < e ? x : e);
            s->f[i] = e;
            st[i] = .5f * y; h[i] = .5f * (x - (float)n) - .5f * y;
            r[i] = tap + (8 + 2 * i) * 16 + 16 - 2 * n + (i & 1);
        }
        mod_loop(r, b.v, h, st);
    }
    in_loop(in, s->in, c->c, tap, wr, &b);
    for (i = 0; i < 4; i++) copy8(ap + 512 * i + pos, b.z + 8 * i);
    tank(tap, &b, s->lp, wr, out);
    {   float t = out[14] * out[14] + out[15] * out[15];                                                   /* NaN, infinity or a run-away level: start again from silence */
        if (RARE(!(t < 1e6f))) { for (n = 0; n < 16; n++) out[n] = 0; p->start = 1; }
    }
}
