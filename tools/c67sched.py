#!/usr/bin/env python3
"""Small scheduler for sample loops on the TI C67x+: a loop body is given as a list of operations, the result is an assembly kernel of one iteration (no software-pipeline prolog or epilog).
  * Every value has one register. A name that is read before it is written in the list is a state: that read sees the value of the previous iteration.
  * Results may land in the next iteration (a state is ready when it is first read there), so long chains are cut by reading a state before its update.
  * Units, cross paths, T paths, write hazards of .L / .S and register reads per cycle are respected. The loop must run with interrupts off (registers are reused while results are in flight).
"""
import random

LAT = dict(add=4, sub=4, mpy=4, ld=5, st=0, ptr=1, mv=1, dec=1, br=0)
POOL = {0: [f"a{k}" for k in (*range(16, 32), *range(2, 10))], 1: [f"b{k}" for k in (*range(16, 32), 1, 2, *range(4, 10))]}       # b3 = return address


class Loop:
    def __init__(s, n):
        s.n, s.ops, s.side, s.perm, s.pairs, s.fixed, s.extra, s.avoid = n, [], {}, [], [], {}, {0: [], 1: []}, set()

    def _op(s, k, dst, srcs, side, **kw): s.ops.append(dict(k=k, d=dst, s=list(srcs), side=side, **kw)); return dst

    def const(s, side, *names):
        for v in names: s.side[v] = side; s.perm.append(v)

    def alu(s, k, dst, a, b, side):
        s.side.setdefault(dst, side); return s._op(k, dst, (a, b), side)

    def ld(s, dst, ptr, off=0, bump=0):
        """dst = ptr[off] (words); bump: afterwards ptr += bump (off must be 0)"""
        s.side.setdefault(dst, s.side[ptr]); return s._op("ld", dst, (ptr,), s.side[ptr], ptr=ptr, off=off, bump=bump)

    def st(s, src, ptr, off=0, bump=0): return s._op("st", None, (src, ptr), s.side[ptr], ptr=ptr, off=off, bump=bump)

    # ---- scheduling
    def deps(s):
        """edges (from, to, latency, distance)"""
        E, last, first_reads = [], {}, {}
        wr = {}
        for i, o in enumerate(s.ops):
            if o["d"]: assert o["d"] not in wr, o; wr[o["d"]] = i
        for i, o in enumerate(s.ops):
            for v in o["s"]:
                if v in wr and v != o["d"] or v in wr and wr[v] == i:
                    j = wr[v]
                    if j < i: E.append((j, i, LAT[s.ops[j]["k"]], 0))
                    else:                                                   # reads the old value: new one ready at the next iteration's read, and must not land before this read
                        E.append((j, i, LAT[s.ops[j]["k"]], 1))
                        if j != i: E.append((i, j, 1 - LAT[s.ops[j]["k"]], 0))
            if o.get("bump"):                                               # other uses of the pointer in the list: before the bump
                for j, p in enumerate(s.ops):
                    if j != i and p.get("ptr") == o["ptr"]: E.append((j, i, 0, 0)); E.append((i, j, 1, 1))
        return E

    def units(s, o):
        k, sd = o["k"], o["side"]
        if k in ("add", "sub"): return [("L", sd), ("S", sd)]
        if k == "mpy": return [("M", sd)]
        if k in ("ld", "st"): return [("D", sd)]
        if k in ("dec", "ptr", "mv"): return [("L", sd), ("S", sd), ("D", sd)]
        return [("S", sd)]

    def solve(s, L, tries=300, seed=1, ctrl=0, budget=300, anneal=40000):
        rnd = random.Random(seed)
        s.__dict__.pop('nfree', None)
        cnt = {0: "a1", 1: "b0"}[ctrl]
        ops = s.ops + [dict(k="dec", d=None, s=[], side=ctrl), dict(k="br", d=None, s=[], side=ctrl)]
        nb, nd = len(ops) - 1, len(ops) - 2
        E = s.deps() + [(nd, nb, 1, 0)]
        n = len(ops)
        succ = [[] for _ in range(n)]; pred = [[] for _ in range(n)]
        for a, b, l, d in E: succ[a].append((b, l - d * L)); pred[b].append((a, l - d * L))
        # longest paths (Bellman-Ford) for ASAP / ALAP
        def relax(edges, init, sign):
            t = list(init)
            for _ in range(n + 1):
                ch = False
                for i in range(n):
                    for j, w in edges[i]:
                        v = t[j] + w
                        if v > t[i]: t[i] = v; ch = True
                if not ch: return t
            return None
        asap = relax(pred, [0] * n, 1)
        if asap is None: return None
        tail = relax(succ, [0] * n, 1)
        alap = [L - 1 - x for x in tail]
        alap[nb] = min(alap[nb], L - 6)
        tail = relax(succ, [L - 1 - a for a in alap], 1); alap = [L - 1 - x for x in tail]
        if any(a > b for a, b in zip(asap, alap)): return None
        import math
        wr = {o["d"]: i for i, o in enumerate(ops) if o["d"]}
        for t in range(tries):
            tm = {}
            if not s._place(ops, E, succ, pred, asap, alap, L, rnd, nb, budget * n, tm): continue
            occ = {}
            for i, (c, u) in tm.items(): occ.setdefault(c, set()).add(i)
            cost, T = s._over(ops, wr, tm, L), 1.0
            for step in range(anneal):                                       # move single operations until the values fit into the registers
                if cost < 1:
                    r = s._regs(ops, tm, L)
                    if r: s.sched, s.regs, s.L, s.cnt, s.allops = dict(tm), r, L, cnt, ops; return True
                T = max(.02, T * .9998)
                i = rnd.randrange(n)
                if i == nb: continue
                lo = max([asap[i]] + [tm[j][0] + w for j, w in pred[i] if j != i]); hi = min([alap[i]] + [tm[j][0] - w for j, w in succ[i] if j != i])
                if lo > hi: continue
                old = tm[i]; c = rnd.randint(lo, hi); u = rnd.choice(s.units(ops[i]))
                if (c, u) == old: continue
                occ[old[0]].discard(i); del tm[i]
                if s._res(ops, tm, i, c, u, L, occ):
                    tm[i] = (c, u); new = s._over(ops, wr, tm, L)
                    if new <= cost or rnd.random() < math.exp((cost - new) / T): cost = new; occ.setdefault(c, set()).add(i); continue
                tm[i] = old; occ[old[0]].add(i)
            s.best = min(getattr(s, "best", 99), cost)
        return None

    def _over(s, ops, wr, tm, L):
        """how many temporaries too many are alive (plus a little for total lifetime)"""
        if not hasattr(s, "nfree"):
            state = {v for i, o in enumerate(ops) for v in o["s"] if v in wr and wr[v] >= i} | {o["ptr"] for o in ops if o.get("bump")}
            perm = set(s.perm) | state
            s.nfree = [len(POOL[sd]) + len(s.extra[sd]) - sum(s.side[v] == sd for v in perm) for sd in (0, 1)]
            s.uses = [(v, wr[v], [j for j, o in enumerate(ops) if v in o["s"]]) for v in wr if v not in perm]
        live = {0: [0] * (L + 8), 1: [0] * (L + 8)}; tot = 0
        for v, i, us in s.uses:
            a = tm[i][0] + LAT[ops[i]["k"]]; b = max(tm[j][0] for j in us); tot += b - a
            row = live[s.side[v]]
            for c in range(a, b + 1): row[c] += 1
        return sum(max(0, x - s.nfree[sd]) for sd in (0, 1) for x in live[sd]) + tot * .0005

    def _place(s, ops, E, succ, pred, asap, alap, L, rnd, nb, budget, tm):
        n = len(ops); occ = {}                                              # cycle -> list of (op index, resources)
        pr = [alap[i] - asap[i] * .0 + rnd.random() * 2.5 for i in range(n)]
        todo = sorted(range(n), key=lambda i: pr[i]); last = {}
        res = s._res
        while todo:
            budget -= 1
            if budget < 0: return False
            i = todo.pop(0)
            lo = max([asap[i]] + [tm[j][0] + w for j, w in pred[i] if j in tm]); hi = min([alap[i]] + [tm[j][0] - w for j, w in succ[i] if j in tm])
            if i == nb: lo = hi = L - 6
            done = False
            for c in range(lo, hi + 1):
                us = s.units(ops[i]); rnd.shuffle(us)
                for u in us:
                    if res(ops, tm, i, c, u, L, occ): tm[i] = (c, u); occ.setdefault(c, set()).add(i); done = True; break
                if done: break
            if done: continue
            c = max(lo, last.get(i, -1) + 1)                                # forced: throw out whatever is in the way
            if c > alap[i]: c = asap[i] + int(rnd.random() * (alap[i] - asap[i] + 1))
            if i == nb: c = L - 6
            last[i] = c
            us = s.units(ops[i]); u = rnd.choice(us)
            out = set()
            for j in list(occ.get(c, ())):
                if not s._compat(ops, i, u, j, tm[j][1]): out.add(j)
            for j in list(tm):
                if j not in out and not s._hazard(ops, i, c, u, j, *tm[j], L): out.add(j)
            for j, w in succ[i]:
                if j in tm and tm[j][0] < c + w: out.add(j)
            for j, w in pred[i]:
                if j in tm and tm[j][0] + w > c: out.add(j)
            out.discard(i)
            for j in out: occ[tm[j][0]].discard(j); del tm[j]; todo.append(j)
            tm[i] = (c, u); occ.setdefault(c, set()).add(i)
            todo.sort(key=lambda i: pr[i])
        return True

    def _x(s, o):
        """register read over the cross path"""
        if o["k"] in ("add", "sub", "mpy"): return {v for v in o["s"] if s.side[v] != o["side"]}
        return set()

    def _t(s, o): return s.side[o["d"] if o["k"] == "ld" else o["s"][0]] if o["k"] in ("ld", "st") else None

    def _compat(s, ops, i, u, j, v):
        if u == v: return False
        a, b = ops[i], ops[j]
        if a["side"] == b["side"] and s._x(a) and s._x(b): return False
        if s._t(a) is not None and s._t(a) == s._t(b): return False
        return True

    def _hazard(s, ops, i, c, u, j, cj, uj, L):
        """a one-cycle result 3 cycles after a 4-cycle one on the same unit"""
        if u != uj: return True
        a, b = ops[i]["k"], ops[j]["k"]
        if a in ("dec", "ptr", "mv") and b in ("add", "sub") and (c - cj) % L == 3: return False
        if b in ("dec", "ptr", "mv") and a in ("add", "sub") and (cj - c) % L == 3: return False
        return True

    def _res(s, ops, tm, i, c, u, L, occ):
        return all(s._compat(ops, i, u, j, tm[j][1]) for j in occ.get(c, ())) and (u[0] in "MD" or all(s._hazard(ops, i, c, u, j, *tm[j], L) for j in tm if tm[j][1] == u))

    def _regs(s, ops, tm, L):
        wr = {o["d"]: i for i, o in enumerate(ops) if o["d"]}
        state = {v for i, o in enumerate(ops) for v in o["s"] if v in wr and wr[v] >= i} | {o["ptr"] for o in ops if o.get("bump")}
        s.state = state
        reg = {}; free = {k: list(v) for k, v in POOL.items()}
        for sd in (0, 1): free[sd] += s.extra[sd]
        for v, r in s.fixed.items(): reg[v] = r; free[s.side[v]].remove(r)
        perm = list(dict.fromkeys(s.perm + sorted(state)))
        held = {sd: [r for r in free[sd] if r in s.avoid] for sd in (0, 1)}      # argument registers: temporaries only
        for sd in (0, 1): free[sd] = [r for r in free[sd] if r not in s.avoid]
        for a, b in sorted(s.pairs, key=lambda p: 0):                       # even / odd pairs for lddw: a = even
            sd = s.side[a]
            for r in free[sd]:
                k = int(r[1:]); o = r[0] + str(k + 1)
                if k % 2 == 0 and o in free[sd]: reg[a], reg[b] = r, o; free[sd].remove(r); free[sd].remove(o); break
            else: return None
        for v in perm:
            if v in reg: continue
            if not free[s.side[v]]: return None
            reg[v] = free[s.side[v]].pop()
        for sd in (0, 1): free[sd] += held[sd]
        iv = []
        for v, i in wr.items():
            if v in state or v in reg: continue
            land = tm[i][0] + LAT[ops[i]["k"]]; end = max([tm[j][0] for j, o in enumerate(ops) if v in o["s"]], default=land)
            iv.append((land, end, v))
        busy = {r: -1 for sd in (0, 1) for r in free[sd]}
        for land, end, v in sorted(iv):
            c = [r for r in free[s.side[v]] if busy[r] < land]
            if not c: return None
            r = max(c, key=lambda r: busy[r]); busy[r] = end; reg[v] = r
        return reg

    # ---- output
    def kernel(s, label):
        out, r = [], s.regs
        by = {}
        for i, (c, u) in s.sched.items(): by.setdefault(c, []).append((i, u))
        c = 0
        while c < s.L:
            if c not in by:
                e = c
                while e < s.L and e not in by: e += 1
                out.append(f"        nop     {e - c}"); c = e; continue
            for k, (i, u) in enumerate(sorted(by[c], key=lambda x: x[1])):
                o = s.allops[i]; un = f".{u[0]}{u[1] + 1}"
                pre = " ||     " if k else "        "
                if o["k"] in ("add", "sub", "mpy"):
                    a, b = o["s"]
                    if o["k"] != "sub" and s.side[a] != o["side"]: a, b = b, a      # the cross operand comes second
                    x = "X" if s._x(o) else ""
                    t = f"{o['k']}sp   {un}{x}    {r[a]},{r[b]},{r[o['d']]}"
                elif o["k"] in ("ld", "st"):
                    p, off, bu = r[o["ptr"]], o["off"], o["bump"]
                    m = f"*{p}++({4 * bu})" if bu else f"*+{p}({4 * off})" if off >= 0 else f"*-{p}({-4 * off})"
                    v = r[o["d"] if o["k"] == "ld" else o["s"][0]]
                    t = f"ldw     {un}T{s._t(o) + 1}  {m},{v}" if o["k"] == "ld" else f"stw     {un}T{s._t(o) + 1}  {v},{m}"
                elif o["k"] == "ptr": t = f"add     {un}     " + (f"{r[o['ptr']]},{4 * o['bump']}" if u[0] == "D" else f"{4 * o['bump']},{r[o['ptr']]}") + f",{r[o['ptr']]}"
                elif o["k"] == "mv": t = f"add     {un}     " + (f"{r[o['s'][0]]},0" if u[0] == "D" else f"0,{r[o['s'][0]]}") + f",{r[o['d']]}"
                elif o["k"] == "dec": t = f"sub     {un}     {s.cnt},1,{s.cnt}"
                else: t = f"[{s.cnt}] b  {un}     {label}"
                out.append(pre + t)
            c += 1
        return "\n".join([f"{label}:"] + out)


def straight(ops):
    """list-schedules straight-line code. ops: (text with {u} for the unit, units, reads, writes, latency[, side of the T path]); order in the list = meaning, registers may be reused"""
    t, busy, rd, wrs, out = 0, set(), {}, {}, {}
    ready, lastread, issue_w = {}, {}, {}
    for op in ops:
        text, units, reads, writes, lat = op[:5]; tp = op[5] if len(op) > 5 else None
        c = max([0] + [ready.get(r, 0) for r in reads] + [lastread.get(w, 0) + 1 - lat for w in writes] + [ready.get(w, 0) - lat + 1 for w in writes])
        while True:
            us = [u for u in units if (c, u) not in busy and (tp is None or (c, "T", tp) not in busy)]
            if us: break
            c += 1
        busy.add((c, us[0]))
        if tp is not None: busy.add((c, "T", tp))
        for r in reads: lastread[r] = max(lastread.get(r, -1), c)
        for w in writes: ready[w] = c + lat
        out.setdefault(c, []).append(text.replace("{u}", us[0]))
    end = max([max(out)] + [v - 1 for v in ready.values()])
    lines, c = [], 0
    while c <= max(out):
        if c in out: lines += [(" ||     " if k else "        ") + x for k, x in enumerate(out[c])]; c += 1
        else:
            e = c
            while e not in out: e += 1
            lines.append(f"        nop     {e - c}"); c = e
    return lines, end - max(out)                                             # second value: cycles until everything has landed
