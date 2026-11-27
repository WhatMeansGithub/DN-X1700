#!/usr/bin/env python3
"""Tiny symbolic simulator for TI C67x code, driven by GNU objdump listings.

Integers and control flow are concrete; floats may be symbolic (expression strings), so a run shows
what a routine stores where, as formulas of its inputs. Delay slots are modelled (loads 4, branch 5,
mpysp/addsp/subsp/dpsp 3, spdp 1, adddp/subdp 6, mpydp 9, mpy 1). Unknown memory reads become
symbols M[addr]. Used for the X1700 DSP (C672x), sections in firmware/extracted/ (not published).

usage as a library:
    sim = Sim(["listing1.txt", ...]); sim.reg["b9"] = ...; sim.mem.update(...); sim.run(entry, ret=...)
"""
import re
import struct

DS = {"ldw": 4, "ldbu": 4, "ldb": 4, "ldhu": 4, "ldh": 4, "lddw": 4,
      "mpysp": 3, "addsp": 3, "subsp": 3, "dpsp": 3, "spdp": 1, "intsp": 3, "sptrunc": 3, "spint": 3,
      "adddp": 6, "subdp": 6, "mpydp": 9, "mpy": 1, "mpyu": 1, "mpyi": 8, "rcpsp": 1, "abssp": 1,
      "cmpltsp": 1, "cmpgtsp": 1, "cmpeqsp": 1}


class Sym:
    def __init__(self, e):
        self.e = e

    def __repr__(self):
        return self.e


def f2i(f):
    return struct.unpack("<I", struct.pack("<f", f))[0]


def i2f(i):
    return struct.unpack("<f", struct.pack("<I", i & 0xFFFFFFFF))[0]


def fmtf(x):
    return f"{x:.6g}"


def fval(v):
    """register value -> float or Sym"""
    return v if isinstance(v, Sym) else i2f(v)


def fop(op, a, b):
    if not isinstance(a, Sym) and not isinstance(b, Sym):
        return {"+": a + b, "-": a - b, "*": a * b}[op]
    sa = a.e if isinstance(a, Sym) else fmtf(a)
    sb = b.e if isinstance(b, Sym) else fmtf(b)
    if op == "*":
        if sa == "1": return b
        if sb == "1": return a
        if sa == "0" or sb == "0": return 0.0
    if op == "+":
        if sa == "0": return b
        if sb == "0": return a
    if op == "-" and sb == "0":
        return a
    return Sym(f"({sa} {op} {sb})")


def enc(x):
    """float or Sym -> register value"""
    return x if isinstance(x, Sym) else f2i(x)


class Sim:
    def __init__(self, listings):
        self.ins = {}
        self.order = []
        for fn in listings:
            prev, gap = None, False
            for line in open(fn):
                if line.strip() == "...":
                    gap = True
                    continue
                m = re.match(r"\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(.*)$", line)
                if not m:
                    continue
                a = int(m.group(1), 16)
                self.ins[a] = m.group(3).strip()
                if prev is not None and gap:
                    for z in range(prev + 4, a, 4):   # objdump '...' = zero words = serial nop 1
                        self.ins[z] = "nop 1"
                prev, gap = a, False
            prev, gap = None, False
        self.reg = {}
        self.mem = {}       # byte address -> 32-bit word or Sym (word granularity, aligned)
        self.bytemem = {}   # byte address -> byte value (for ldbu)
        self.stores = []
        self.trace = False
        self.log = []

    # ---- registers
    def r(self, name):
        if re.fullmatch(r"-?\d+", name):
            return int(name) & 0xFFFFFFFF
        return self.reg.get(name, Sym(f"?{name}"))

    def pair(self, name):  # "a9:a8" -> (hi, lo) values
        hi, lo = name.split(":")
        return self.r(hi), self.r(lo)

    def dval(self, name):
        hi, lo = self.pair(name)
        if isinstance(hi, Sym):
            return hi
        if isinstance(lo, Sym):
            return Sym(f"dbl({hi:#x}:{lo})")
        return struct.unpack("<d", struct.pack("<II", lo, hi))[0]

    def setd(self, writes, name, val, when):
        hi, lo = name.split(":")
        if isinstance(val, Sym):
            writes.append((when, hi, val)); writes.append((when, lo, Sym("_lo")))
        else:
            lo_v, hi_v = struct.unpack("<II", struct.pack("<d", val))
            writes.append((when, hi, hi_v)); writes.append((when, lo, lo_v))

    # ---- memory
    def load(self, addr, size):
        if isinstance(addr, Sym):
            return Sym(f"M[{addr}]")
        if size == 1:
            if addr in self.bytemem:
                return self.bytemem[addr]
            w = self.mem.get(addr & ~3)
            if isinstance(w, int):
                return (w >> (8 * (addr & 3))) & 0xFF
            return Sym(f"B[{addr:#x}]")
        return self.mem.get(addr, Sym(f"M[{addr:#x}]"))

    def store(self, addr, val, cyc, pc):
        self.stores.append((cyc, pc, addr, val))
        if not isinstance(addr, Sym):
            self.mem[addr] = val

    def ea(self, op, size, writes, when):
        """parse a memory operand, return effective address, schedule base update"""
        m = re.fullmatch(r"\*(\+\+|--|\+|-)?([ab]\d+)(\+\+|--)?(?:\((-?\d+)\)|\[([ab]?\d+)\])?", op)
        pre, base, post, off, idx = m.groups()
        b = self.r(base)
        if off is not None:
            o = int(off)
        elif idx is not None:
            iv = self.r(idx)
            o = iv * size if re.fullmatch(r"\d+", idx) else iv * size
        else:
            o = size if (pre in ("++", "--") or post) else 0
        if isinstance(b, Sym) or isinstance(o, Sym):
            return Sym(f"{b}+{o}")
        if post:
            nb = (b + o) & 0xFFFFFFFF if post == "++" else (b - o) & 0xFFFFFFFF
            writes.append((0, base, nb))
            return b
        if pre == "++":
            nb = (b + o) & 0xFFFFFFFF; writes.append((0, base, nb)); return nb
        if pre == "--":
            nb = (b - o) & 0xFFFFFFFF; writes.append((0, base, nb)); return nb
        return (b - o) & 0xFFFFFFFF if pre == "-" else (b + o) & 0xFFFFFFFF

    # ---- execution
    def run(self, entry, ret=0xDEAD0000, maxcyc=20000):
        pc = entry
        cyc = 0
        pending = []     # (cycle_ready, reg, value)
        branch = None    # (cycle_taken, target)
        while cyc < maxcyc:
            if pc == ret:
                return cyc
            # gather execute packet
            packet = [(pc, self.ins[pc])]
            nxt = pc + 4
            while nxt in self.ins and self.ins[nxt].startswith("||"):
                packet.append((nxt, self.ins[nxt][2:].strip()))
                nxt += 4
            nopc = 1
            writes = []
            newbranch = None
            for a, text in packet:
                r = self.exec1(a, text, cyc, writes)
                if r is None:
                    continue
                kind, v = r
                if kind == "nop":
                    nopc = max(nopc, v)
                elif kind == "branch":
                    newbranch = (cyc + 6, v)
            # apply this cycle's zero-delay writes and schedule others
            for d, rn, val in writes:
                pending.append((cyc + d + 1, rn, val))
            if newbranch:
                branch = newbranch
            for step in range(nopc):
                cyc += 1
                for item in [p for p in pending if p[0] <= cyc]:
                    self.reg[item[1]] = item[2]
                    pending.remove(item)
                if branch and branch[0] <= cyc:
                    pc = branch[1]
                    branch = None
                    break
            else:
                pc = nxt
        raise RuntimeError("cycle limit")

    def pred(self, p):
        neg = p.startswith("!")
        v = self.r(p.lstrip("!"))
        if isinstance(v, Sym):
            raise RuntimeError(f"symbolic predicate {p}={v}")
        return (v == 0) if neg else (v != 0)

    def exec1(self, a, text, cyc, writes):
        m = re.match(r"(?:\[(!?[ab]\d+)\]\s+)?(\w+)(?:\s+\.\w+)?\s*(.*)$", text)
        p, mn, ops = m.groups()
        if self.trace:
            self.log.append(f"{cyc:5d} {a:08x} {text}")
        if mn == "nop":
            return ("nop", int(ops or 1))
        if p and not self.pred(p):
            return None
        o = [x.strip() for x in re.split(r",(?![^\[\(]*[\]\)])", ops)] if ops else []
        ds = DS.get(mn, 0)
        W = lambda reg, val: writes.append((ds, reg, val))
        R = self.r
        if mn == "b":
            t = o[0]
            return ("branch", int(t, 16) if t.startswith("0x") else R(t))
        if mn == "mvk":
            v = int(o[0]) & 0xFFFF
            W(o[1], v | 0xFFFF0000 if v & 0x8000 else v)
        elif mn == "mvkh" or mn == "mvklh":
            v = int(o[0]) & 0xFFFFFFFF
            hi = v & 0xFFFF0000 if v > 0xFFFF else (v << 16) & 0xFFFF0000
            old = R(o[1])
            if isinstance(old, Sym):
                old = 0
            W(o[1], hi | (old & 0xFFFF))
        elif mn == "mvc":
            pass
        elif mn == "addk":
            x = R(o[1])
            W(o[1], Sym(f"({x}+{o[0]})") if isinstance(x, Sym) else (x + int(o[0])) & 0xFFFFFFFF)
        elif mn in ("mv", "zero"):
            W(o[-1], 0 if mn == "zero" else R(o[0]))
        elif mn == "stdw":
            addr = self.ea(o[1], 8, writes, 0)
            hi, lo = o[0].split(":")
            self.store(addr, R(lo), cyc, a)
            self.store(addr + 4 if isinstance(addr, int) else Sym(f"{addr}+4"), R(hi), cyc, a)
        elif mn in ("add", "sub", "and", "or", "xor", "shl", "shru", "shr", "addad", "addaw", "addah", "addab", "subaw"):
            x, y = R(o[0]), R(o[1])
            if mn in ("sub", "xor") and o[0] == o[1]:
                W(o[2], 0)
            elif mn == "add" and o[0] == "0" and not re.fullmatch(r"-?\d+", o[1]):
                W(o[2], y)
            elif mn == "add" and o[1] == "0":
                W(o[2], x)
            elif isinstance(x, Sym) or isinstance(y, Sym):
                W(o[2], Sym(f"({x} {mn} {y})"))
            else:
                res = {"add": x + y, "sub": x - y, "and": x & y, "or": x | y, "xor": x ^ y,
                       "shl": x << y, "shru": x >> y,
                       "shr": (x - (1 << 32) if x & 0x80000000 else x) >> y,
                       "addad": x + (y << 3), "addaw": x + (y << 2), "addah": x + (y << 1), "addab": x + y,
                       "subaw": x - (y << 2)}[mn]
                W(o[2], res & 0xFFFFFFFF)
        elif mn == "extu":
            x = R(o[0])
            W(o[3], Sym(f"extu({x})") if isinstance(x, Sym) else ((x << int(o[1])) & 0xFFFFFFFF) >> int(o[2]))
        elif mn == "clr":
            x = R(o[0]); lo, hi = int(o[1]), int(o[2])
            mask = ((1 << (hi - lo + 1)) - 1) << lo
            W(o[3], Sym(f"clr({x})") if isinstance(x, Sym) else x & ~mask & 0xFFFFFFFF)
        elif mn == "set":
            x = R(o[0]); lo, hi = int(o[1]), int(o[2])
            mask = ((1 << (hi - lo + 1)) - 1) << lo
            W(o[3], Sym(f"set({x})") if isinstance(x, Sym) else x | mask)
        elif mn in ("cmpeq", "cmpgt", "cmplt", "cmpgtu", "cmpltu"):
            x, y = R(o[0]), R(o[1])
            sx = lambda v: v - (1 << 32) if v & 0x80000000 else v
            if isinstance(x, Sym) or isinstance(y, Sym):
                W(o[2], Sym(f"({x} {mn} {y})"))
            else:
                W(o[2], int({"cmpeq": x == y, "cmpgt": sx(x) > sx(y), "cmplt": sx(x) < sx(y),
                             "cmpgtu": x > y, "cmpltu": x < y}[mn]))
        elif mn in ("ldw", "ldbu", "ldb", "ldhu", "ldh"):
            size = {"ldw": 4, "ldbu": 1, "ldb": 1, "ldhu": 2, "ldh": 2}[mn]
            addr = self.ea(o[0], size, writes, 0)
            W(o[1], self.load(addr, 4 if size == 4 else 1) if size != 2 else Sym(f"H[{addr}]"))
        elif mn == "lddw":
            addr = self.ea(o[0], 8, writes, 0)
            hi, lo = o[1].split(":")
            if isinstance(addr, Sym):
                W(lo, Sym(f"M[{addr}]")); W(hi, Sym(f"M[{addr}+4]"))
            else:
                W(lo, self.load(addr, 4)); W(hi, self.load(addr + 4, 4))
        elif mn == "mpysu":
            x, y = R(o[0]), R(o[1])
            W(o[2], Sym(f"({x}*{y})") if isinstance(x, Sym) or isinstance(y, Sym) else (x * y) & 0xFFFFFFFF)
        elif mn in ("stw", "stb", "sth"):
            size = {"stw": 4, "stb": 1, "sth": 2}[mn]
            addr = self.ea(o[1], size, writes, 0)
            self.store(addr, R(o[0]), cyc, a)
        elif mn == "spdp":
            self.setd(writes_ds(writes, ds), o[1], fval(R(o[0])), 0)
        elif mn == "dpsp":
            W(o[1], enc(self.dval(o[0])))
        elif mn in ("mpysp", "addsp", "subsp"):
            op = {"mpysp": "*", "addsp": "+", "subsp": "-"}[mn]
            W(o[2], enc(fop(op, fval(R(o[0])), fval(R(o[1])))))
        elif mn in ("cmpeqsp", "cmpltsp", "cmpgtsp"):
            x, y = fval(R(o[0])), fval(R(o[1]))
            if isinstance(x, Sym) or isinstance(y, Sym):
                W(o[2], Sym(f"({x} {mn} {y})"))
            else:
                W(o[2], int({"cmpeqsp": x == y, "cmpltsp": x < y, "cmpgtsp": x > y}[mn]))
        elif mn == "abssp":
            x = fval(R(o[0]))
            W(o[1], Sym(f"abs({x})") if isinstance(x, Sym) else enc(abs(x)))
        elif mn in ("adddp", "subdp", "mpydp"):
            op = {"adddp": "+", "subdp": "-", "mpydp": "*"}[mn]
            self.setd(writes_ds(writes, ds), o[2], fop(op, self.dval(o[0]), self.dval(o[1])), 0)
        else:
            raise RuntimeError(f"unhandled {mn} at {a:#x}: {text}")
        return None


class writes_ds(list):
    """adapter: setd appends (when, reg, val) with when=0; re-tag with the instruction's delay"""
    def __init__(self, target, ds):
        self.t, self.ds = target, ds

    def append(self, item):
        self.t.append((self.ds, item[1], item[2]))
