"""The three sample loops of the new reverb (tools/dsp_reverb.c shows the same arithmetic in C), scheduled by c67sched.py. Left / even lines on side A, right / odd lines on side B."""
from c67sched import Loop, straight


def in_loop():
    l = Loop(8)
    for sd, c in ((0, "L"), (1, "R")):
        v = lambda n: n + c
        l.const(sd, *map(v, ("A1", "A2", "C1", "C2", "K", "G5", "G6", "B")))
        l.const(sd, *map(v, ("pin", "pt", "pw", "pb")))
        l.pairs += [(v(a), v(b)) for a, b in (("A1", "A2"), ("C1", "C2"), ("K", "G5"), ("a0", "a1"), ("c0", "c1"), ("y1", "l"), ("p1", "p2"))]
        for n in ("a0", "a1", "c0", "c1", "y1", "l", "p1", "p2", "p3"): l.side[v(n)] = sd

        def A(k, d, a, b): l.alu(k, v(d), v(a), v(b), sd)

        def apf(i, y, g, ld, st, out, put=None):
            l.ld(v(f"s{i}"), *ld); A("mpy", f"m{i}", g, f"s{i}"); A("sub", f"t{i}", y, f"m{i}"); l.st(v(f"t{i}"), *st)
            A("mpy", f"n{i}", g, f"t{i}"); A("add", out, f"s{i}", f"n{i}")
        apf(4, "p3", "G6", (v("pt"), 16), (v("pw"), 16), "x"); l.st(v("x"), v("pb"), 16)
        apf(3, "p2", "G6", (v("pt"), -16), (v("pw"), 0, 2), "p3")
        apf(2, "p1", "G5", (v("pb"), 0), (v("pb"), 0, 1), "p2")
        apf(1, "l", "G5", (v("pb"), -16), (v("pb"), -16), "p1")
        l._op("ptr", v("pt"), (v("pt"),), sd, ptr=v("pt"), off=0, bump=2)
        A("add", "q", "y1", "c0"); A("sub", "e", "q", "l"); A("mpy", "f", "K", "e"); A("add", "l", "l", "f")
        A("add", "w2", "y1", "y1"); A("sub", "u", "c1", "w2"); A("mpy", "o", "C1", "q"); A("sub", "c0", "u", "o"); A("mpy", "o2", "C2", "q"); A("sub", "c1", "y1", "o2")
        l.ld(v("i"), v("pin"), 0, 2); A("mpy", "v", "B", "i"); A("add", "y1", "v", "a0")
        A("add", "v2", "v", "v"); A("sub", "r", "a1", "v2"); A("mpy", "r1", "A1", "y1"); A("sub", "a0", "r", "r1"); A("mpy", "r2", "A2", "y1"); A("sub", "a1", "v", "r2")
    return l


def tank():
    l = Loop(8)
    S = ("L", "R")
    for sd in (0, 1):
        v = lambda n: n + S[sd]
        l.const(sd, *map(v, ("g0", "g2", "g4", "g6", "d", "lev", "sc", "pt", "pv", "pw", "pq", "po")))
        for i in (0, 2, 4, 6): l.side[v(f"l{i}")] = sd
        l.pairs += [(v("d"), v("lev"))]
    A = lambda k, d, a, b, sd: l.alu(k, d, a, b, sd)
    for sd in (0, 1):
        v = lambda n: n + S[sd]
        for i in (0, 2, 4, 6): A("mpy", v(f"a{i}"), v(f"l{i}"), v(f"g{i}"), sd)
        l.ld(v("x"), v("pv"), -16); A("mpy", v("in"), v("lev"), v("x"), sd)
        A("sub", v("o1"), v("a0"), v("a2"), sd); A("sub", v("o2"), v("a4"), v("a6"), sd); A("add", v("o3"), v("o1"), v("o2"), sd); A("mpy", v("o4"), v("sc"), v("o3"), sd); l.st(v("o4"), v("po"), 0, 2)
        for i, ld in ((0, (v("pt"), -16)), (4, (v("pt"), 16)), (6, (v("pv"), 16)), (2, (v("pv"), 0, 1))):
            l.ld(v(f"i{i}"), *ld); A("sub", v(f"e{i}"), v(f"i{i}"), v(f"l{i}"), sd); A("mpy", v(f"f{i}"), v("d"), v(f"e{i}"), sd); A("add", v(f"l{i}"), v(f"l{i}"), v(f"f{i}"), sd)
        l._op("ptr", v("pt"), (v("pt"),), sd, ptr=v("pt"), off=0, bump=2)
    for sd in (0, 1):
        v = lambda n: n + S[sd]
        for i in (0, 2, 4, 6): A("sub" if sd else "add", v(f"b{i}"), f"a{i}L", f"a{i}R", sd)
        for i in (0, 4): A("add", v(f"c{i}"), v(f"b{i}"), v(f"b{i + 2}"), sd); A("sub", v(f"c{i + 2}"), v(f"b{i}"), v(f"b{i + 2}"), sd)
        for i in (0, 2): A("add", v(f"d{i}"), v(f"c{i}"), v(f"c{i + 4}"), sd); A("sub", v(f"d{i + 4}"), v(f"c{i}"), v(f"c{i + 4}"), sd)
        for i in (0, 4): A("add", v(f"w{i}"), v(f"d{i}"), v("in"), sd); A("sub", v(f"w{i + 2}"), v(f"d{i + 2}"), v("in"), sd)
        l.st(v("w2"), v("pw"), 16); l.st(v("w0"), v("pw"), 0, 2); l.st(v("w6"), v("pq"), 16); l.st(v("w4"), v("pq"), 0, 2)
    return l


def mod_loop():
    """9 rounds: the values read in one round are used in the next, so the first store of each line goes to v[-1] and means nothing.
    h = half the delay: v = b + h * (c - a + h * (2 * (2a - 5b + 4c - d) + h * 4 * (d - a + 3 * (b - c))))"""
    l = Loop(9)
    for sd, c in ((0, "L"), (1, "R")):
        l.const(sd, *(n + c for n in ("six", "four", "pv"))); l.pairs.append(("six" + c, "four" + c))
        for j in "01":
            v = lambda n: n + c + j
            K = ("six" + c, "four" + c)
            A = lambda k, d, a, b: l.alu(k, v(d), a if a in K else v(a), v(b), sd)
            l.const(sd, v("p"), v("s"))
            for n in ("h", "t2", "t3", "ca", "b"): l.side[v(n)] = sd
            A("mpy", "k1", "h", "t3"); A("add", "k2", "t2", "k1"); A("mpy", "k3", "h", "k2"); A("add", "k4", "ca", "k3"); A("mpy", "k5", "h", "k4"); A("add", "y", "b", "k5")
            l.st(v("y"), "pv" + c, *((16,) if j == "1" else (0, 1)))
            l.ld(v("c"), v("p"), -2); l.ld(v("d"), v("p"), -4); l.ld(v("a"), v("p"), 2); l.ld(v("b0"), v("p"), 0, 2)
            A("sub", "bc", "b0", "c"); A("mpy", "n", K[0], "bc"); A("add", "n2", "n", "n"); A("sub", "da", "d", "a"); A("mpy", "q", K[1], "da"); A("add", "t3", "q", "n2")
            l._op("mv", v("b"), (v("b0"),), sd); A("sub", "ab", "a", "b0"); A("add", "ab2", "ab", "ab"); A("sub", "cd", "c", "d"); A("add", "z", "cd", "ab2"); A("add", "z2", "z", "z"); A("sub", "t2", "z2", "n"); A("sub", "ca", "c", "a")
            A("add", "h", "h", "s")
    return l


# ---- entry and exit code. Arguments: a4, b4, a6, b6, a8 (, b8)
LS, D = (".L", ".S", ".D"), (".D",)
PLAN = {"in_loop": (24, 6, 4), "tank": (27, 0, 0), "mod_loop": (31, 2, 2)}       # cycles per sample, extra saved registers on side A / B


class Code:
    def __init__(s, l): s.l, s.r, s.o = l, l.regs, []

    def add(s, src, k, dst):
        """dst = src + 4 * k words (dst, src: registers)"""
        sd = "ab".index(dst[0]); x = src[0] != dst[0]; n = 4 * k
        if -16 <= n <= 15: s.o.append((f"add     {{u}}{'X' if x else ''}    {n},{src},{dst}", [f".{u}{sd + 1}" for u in ("L" if x else "LS")], [src], [dst], 1))
        else:
            if x: s.add(src, 0, dst); src = dst
            if src == dst: s.o.append((f"addk    {{u}}    {n},{dst}", [f".S{sd + 1}"], [dst], [dst], 1))
            else: s.add(src, 0, dst); s.add(dst, k, dst)

    def ld2(s, base, k, lo, hi):
        sd = "ab".index(base[0]); s.o.append((f"lddw    {{u}}T{'ab'.index(lo[0]) + 1}  *+{base}({4 * k}),{hi}:{lo}", [f".D{sd + 1}"], [base], [lo, hi], 5, lo[0]))

    def ld(s, base, k, dst):
        sd = "ab".index(base[0]); s.o.append((f"ldw     {{u}}T{'ab'.index(dst[0]) + 1}  *+{base}({4 * k}),{dst}", [f".D{sd + 1}"], [base], [dst], 5, dst[0]))

    def st(s, src, base, k):
        sd = "ab".index(base[0]); s.o.append((f"stw     {{u}}T{'ab'.index(src[0]) + 1}  {src},*+{base}({4 * k})", [f".D{sd + 1}"], [src, base], [], 0, src[0]))

    def mvk(s, v, dst):
        sd = "ab".index(dst[0]); s.o.append((f"mvk     {{u}}    {v},{dst}", [f".S{sd + 1}"], [], [dst], 1))
        if not -32768 <= v < 32768: raise ValueError(v)

    def flush(s):
        lines, rest = straight(s.o); s.o = []
        return lines, rest


def _solve(name):
    L, ea, eb = PLAN[name]
    for seed in range(1, 40):
        l = globals()[name]()
        l.extra = {0: [f"a{k}" for k in range(10, 10 + ea)], 1: [f"b{k}" for k in range(10, 10 + eb)]}
        l.avoid = {"in_loop": {"a4", "b4", "a6", "b6", "a8", "b8"}, "tank": {"a4", "b4", "a6", "b6", "a8"}, "mod_loop": {"a4", "b4", "a6", "b6"}}[name]
        if l.solve(L, tries=8, seed=seed): return l
    raise RuntimeError(name)


def emit(name):
    """complete function `name` as asm text"""
    l = _solve(name); c = Code(l); saved = sorted({r for r in l.regs.values() if 10 <= int(r[1:]) < 16}, key=lambda r: (r[0], int(r[1:])))
    n = (len(saved) + 1 + 2) // 2 * 8                                       # one more word: the state pointer
    out = [f"        .section .hot.{name},\"ax\"", "        .align  3", f"        .global {name}", f"{name}:"]
    # interrupts off (Denon's own cores do the same): registers are reused while results are in flight
    c.o += [("mvc     {u}     csr,b0", [".S2"], [], ["b0"], 1), ("and     {u}     -2,b0,b0", [".S2"], ["b0"], ["b0"], 1), ("mvc     {u}     b0,csr", [".S2"], ["b0"], ["csr"], 1)]
    c.o.append((f"addk    {{u}}    {-n},b15", [".S2"], ["b15"], ["b15"], 1))
    for i, r in enumerate(saved): c.st(r, "b15", i + 2)
    done = globals()["_" + name](c, l.regs)
    c.mvk(l.n, l.cnt)
    c.o[-1] = (*c.o[-1][:2], ["csr"], *c.o[-1][3:])
    c.o = [(*x[:2], [*x[2], "csr"], *x[3:]) if x[0].startswith("l") else x for x in c.o]      # loads only once the interrupts are off: an interrupt would let them land early
    lines, rest = c.flush(); out += lines
    if rest: out.append(f"        nop     {rest}")
    out += [l.kernel(f"{name}_k"), "        nop     4"]
    done()
    for i, r in enumerate(saved): c.ld("b15", i + 2, r)
    c.o += [(f"addk    {{u}}    {n},b15", [".S2"], ["b15"], ["b15"], 1), ("mvc     {u}     csr,b0", [".S2"], [], ["b0"], 1), ("or      {u}     1,b0,b0", [".S2"], ["b0"], ["b0"], 1)]
    lines, rest = c.flush(); out += lines
    assert rest <= 4
    return "\n".join(out + ["        b       .S2     b3", "        mvc     .S2     b0,csr", "        nop     4"]) + "\n"


def _in_loop(c, r):                                                         # in a4, state b4, constants a6, tap b6, wr a8, Buf b8
    c.st("b4", "b15", 1)
    c.add("a4", 0, r["pinL"]); c.add("a4", 1, r["pinR"]); c.add("a8", 64, r["pwL"]); c.add("a8", 65, r["pwR"])
    c.add("b6", 80, r["ptL"]); c.add("b6", 97, r["ptR"]); c.add("b8", 16, r["pbL"]); c.add("b8", 24, r["pbR"])
    c.add("b8", 88, "a8"); c.add("a6", 0, "b6"); c.add("b4", 0, "a4")
    c.ld("a8", 3, r["BL"]); c.ld("a8", 3, r["BR"])
    for k, (x, y) in enumerate((("A1", "A2"), ("C1", "C2"), ("K", "G5"))): c.ld2("a6", 2 * k, r[x + "L"], r[y + "L"]); c.ld2("b6", 2 * k, r[x + "R"], r[y + "R"])
    c.ld("a6", 6, r["G6L"]); c.ld("b6", 6, r["G6R"])
    S = ("a0", "a1", "c0", "c1", "y1", "l", "p1", "p2", "p3")
    for k in (0, 2, 4, 6): c.ld2("a4", k, r[S[k] + "L"], r[S[k + 1] + "L"]); c.ld2("b4", k + 10, r[S[k] + "R"], r[S[k + 1] + "R"])
    c.ld("a4", 8, r["p3L"]); c.ld("b4", 18, r["p3R"])

    def done():
        c.ld("b15", 1, "b4"); c.add("b4", 0, "a4")
        for k, n in enumerate(S): c.st(r[n + "L"], "a4", k); c.st(r[n + "R"], "b4", k + 10)
    return done


def _tank(c, r):                                                            # tap a4, Buf b4, state a6, wr b6, out a8
    c.st("a6", "b15", 1)
    c.add("a4", 16, r["ptL"]); c.add("a4", 33, r["ptR"]); c.add("b4", 48, r["pvL"]); c.add("b4", 56, r["pvR"])
    c.add("b6", 0, r["pwL"]); c.add("b6", 1, r["pwR"]); c.add("b6", 32, r["pqL"]); c.add("b6", 33, r["pqR"]); c.add("a8", 0, r["poL"]); c.add("a8", 1, r["poR"])
    c.add("b4", 80, "b4"); c.add("b4", 0, "a4"); c.add("a6", 0, "b6")
    for sd, g, p in (("L", "a4", "a6"), ("R", "b4", "b6")):
        o = int(sd == "R")
        for i in (0, 2, 4, 6): c.ld(g, i + o, r[f"g{i}{sd}"]); c.ld(p, i + o, r[f"l{i}{sd}"])
        c.ld2(g, 8, r["d" + sd], r["lev" + sd]); c.ld(g, 10, r["sc" + sd])

    def done():
        c.ld("b15", 1, "b4"); c.add("b4", 0, "a4")
        for i in (0, 2, 4, 6): c.st(r[f"l{i}L"], "a4", i); c.st(r[f"l{i}R"], "b4", i + 1)
    return done


def _mod_loop(c, r):                                                        # pointers a4, v b4, h a6, steps b6 {4 steps, 6, 4}
    c.add("b4", -1, r["pvL"]); c.add("b4", 7, r["pvR"]); c.add("a4", 0, "b4")
    for j in "01":
        c.ld("a4", 2 * int(j), r["pL" + j]); c.ld("b4", 2 * int(j) + 1, r["pR" + j])
    c.add("a6", 0, "b4"); c.add("b6", 0, "a4")
    for j in "01":
        for n, a, b in (("h", "a6", "b4"), ("s", "a4", "b6")): c.ld(a, 2 * int(j), r[n + "L" + j]); c.ld(b, 2 * int(j) + 1, r[n + "R" + j])
    c.ld2("a4", 4, r["sixL"], r["fourL"]); c.ld2("b6", 4, r["sixR"], r["fourR"])
    return lambda: None


if __name__ == "__main__":
    for n in PLAN: print(emit(n))
