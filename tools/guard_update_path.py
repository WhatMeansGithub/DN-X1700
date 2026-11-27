#!/usr/bin/env python3
"""Update-path guard for the DN-X1700 firmware (owner's rule #1: the stick reflash must always keep working).

What it does
  1. Computes, from the ORIGINAL image, the set of app-code bytes the update path depends on: everything reachable (by direct and
     literal-pool calls) from the start-up roots below, plus explicit data ranges (task table, start-up lists).
  2. Compares any built image against the original over that set. Any difference outside an explicit, documented exemption fails.

Roots (all [C] unless noted; see docs/memory-map.md and docs/filter-private.md): the power-on button check that decides the system mode
(0x0C008708..), initTask (picks the task list by the mode byte), the task entries that run in Version UP Mode, the updater dispatcher
(0x0C02700C) and the update function (0x0C040A54), the flash routines (0x0C040500..) and the Version UP UI (0x0C0159E8, 0x0C03912A).

Method: recursive descent over SH-2A code (own decoder: only control flow, PC-relative literals and instruction length matter). Every
literal-pool word that points into the code area is treated as a possible callee, so the set over-approximates (safe direction).
Inside each function's span a linear sweep also harvests bsr targets and literals (covers switch cases reached via braf).

usage: guard_update_path.py compute            write tools/update_path_ranges.json (addresses only, no Denon bytes)
       guard_update_path.py check IMAGE        compare IMAGE with the original over the protected set
       guard_update_path.py report             sizes and overlaps with the existing patches
"""
import json
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
ORIG_PATH = ROOT / "firmware/original/X1700FW.BIN"
RANGES = ROOT / "tools/update_path_ranges.json"
A0, A_END = 0x10000, 0xD3908                 # app in flash; RAM = flash - 0x10000 + 0x0C000000
CODE_END_RAM = 0x0C04D14C                    # code | data boundary in RAM
R0 = 0x0C000000
ram = lambda f: f - A0 + R0
flash = lambda r: r - R0 + A0

# ---- roots (RAM addresses) -------------------------------------------------------------------------------------------------------
TASK_TABLE = 0x0C0BE394                       # 10 records of 28 bytes, entry pointer = word 1
TASK_IDS = [0, 1, 2, 3, 4, 5, 7]              # record index: initTask, Disp, 0x0C03926E, Buttontask, 0x0C01728E, KmonMain, 0x0C040D04
CODE_ROOTS = {
    "power-on button check": 0x0C008708,
    "initTask": 0x0C0251CC,
    "updater dispatcher": 0x0C02700C,
    "update function": 0x0C040A54,
    "flash routines": 0x0C040500,
    "USB stick file read": 0x0C04061C,
    "Version UP UI": 0x0C0159E8,
    "display mode switch": 0x0C03912A,
    "display task": 0x0C0392AE,
}
DATA_RANGES = {                               # RAM [start, end) of data the update path reads
    "start-up task lists": (0x0C0BE2D4, 0x0C0BE320),
    "task table": (TASK_TABLE, TASK_TABLE + 28 * 10),
}


def load(path=ORIG_PATH):
    return pathlib.Path(path).read_bytes()


# ---- decoder ---------------------------------------------------------------------------------------------------------------------
def insn_len(hw):
    """SH-2A: 32-bit forms are movi20/movi20s (0x0n_i0 / 0x0n_i1) and the 0x3nm1 / 0x3n_i9 prefixes."""
    if hw >> 12 == 0x3 and (hw & 0xF) in (0x1, 0x9):
        return 4
    if hw >> 12 == 0x0 and (hw & 0xF) in (0x0, 0x1):
        return 4
    return 2


class Tracer:
    def __init__(self, img):
        self.img = img
        self.visited = {}                     # RAM addr -> length (instruction bytes)
        self.lits = set()                     # RAM addrs of literal words (4 bytes) / halfwords used
        self.entries = {}                     # function entries found (RAM) -> why
        self.work = []
        self.spans = []

    def hw(self, a):
        o = flash(a)
        return struct.unpack(">H", self.img[o:o + 2])[0]

    def w32(self, a):
        o = flash(a)
        return struct.unpack(">I", self.img[o:o + 4])[0]

    def in_code(self, a):
        return R0 <= a < CODE_END_RAM and a % 2 == 0

    def add_entry(self, a, why):
        if self.in_code(a) and a not in self.entries:
            self.entries[a] = why
            self.work.append(a)

    def trace_function(self, entry):
        stack = [entry]
        lo = hi = entry
        local = {}
        while stack:
            a = stack.pop()
            while self.in_code(a) and a not in local:
                hw = self.hw(a)
                n = insn_len(hw)
                local[a] = n
                lo, hi = min(lo, a), max(hi, a + n)
                nxt = a + n
                top = hw >> 12
                if top == 0xD:                                   # mov.l @(d,PC),Rn
                    la = ((a + 4) & ~3) + (hw & 0xFF) * 4
                    self.lits.add(la)
                    v = self.w32(la) if flash(la) + 4 <= len(self.img) else 0
                    self.add_entry(v, f"literal @{a:#x}")
                elif top == 0x9:                                  # mov.w @(d,PC),Rn
                    self.lits.add(a + 4 + (hw & 0xFF) * 2)
                elif top == 0xA or top == 0xB:                    # bra / bsr
                    d = hw & 0xFFF
                    d = d - 0x1000 if d & 0x800 else d
                    t = a + 4 + d * 2
                    self.mark_delay(local, nxt)
                    if top == 0xB:
                        self.add_entry(t, f"bsr @{a:#x}")
                        a = nxt + 2
                        continue
                    stack.append(t)
                    break
                elif hw >> 8 in (0x89, 0x8B):                     # bt / bf
                    d = hw & 0xFF
                    d = d - 0x100 if d & 0x80 else d
                    stack.append(a + 4 + d * 2)
                elif hw >> 8 in (0x8D, 0x8F):                     # bt/s / bf/s
                    d = hw & 0xFF
                    d = d - 0x100 if d & 0x80 else d
                    stack.append(a + 4 + d * 2)
                    self.mark_delay(local, nxt)
                    a = nxt + 2
                    continue
                elif hw == 0x000B or hw == 0x002B:                # rts / rte (delay slot)
                    self.mark_delay(local, nxt)
                    break
                elif hw == 0x006B:                                # rts/n
                    break
                elif (hw & 0xF0FF) == 0x402B:                     # jmp @Rm (delay slot)
                    self.mark_delay(local, nxt)
                    break
                elif (hw & 0xF0FF) == 0x400B:                     # jsr @Rm (delay slot), continues
                    self.mark_delay(local, nxt)
                    a = nxt + 2
                    continue
                elif (hw & 0xF0FF) == 0x404B:                     # jsr/n @Rm
                    pass
                elif (hw & 0xF0FF) == 0x4023 or (hw & 0xF0FF) == 0x0023 or (hw & 0xF0FF) == 0x0003:   # braf / bsrf (switch tables)
                    self.mark_delay(local, nxt)
                    if (hw & 0xF0FF) == 0x0003:
                        a = nxt + 2
                        continue
                    break
                a = nxt
        for k, v in local.items():
            self.visited[k] = v
        self.spans.append((lo, hi))
        # linear sweep inside the span: harvest bsr targets and literals missed because braf switch cases were not followed
        a = lo
        while a < hi:
            hw = self.hw(a)
            n = insn_len(hw)
            if hw >> 12 == 0xB:
                d = hw & 0xFFF
                d = d - 0x1000 if d & 0x800 else d
                self.add_entry(a + 4 + d * 2, f"sweep bsr @{a:#x}")
            elif hw >> 12 == 0xD:
                la = ((a + 4) & ~3) + (hw & 0xFF) * 4
                if flash(la) + 4 <= len(self.img) and R0 <= la < CODE_END_RAM:
                    self.lits.add(la)
                    self.add_entry(self.w32(la), f"sweep literal @{a:#x}")
            a += n

    def mark_delay(self, local, a):
        if self.in_code(a) and a not in local:
            local[a] = insn_len(self.hw(a))

    def run(self):
        while self.work:
            e = self.work.pop()
            if e in self.visited:
                continue
            self.trace_function(e)


def compute(img):
    t = Tracer(img)
    for name, a in CODE_ROOTS.items():
        t.add_entry(a, name)
    for i in TASK_IDS:
        e = struct.unpack(">I", img[flash(TASK_TABLE + 28 * i + 4):flash(TASK_TABLE + 28 * i + 8)])[0]
        t.add_entry(e, f"task record {i}")
    t.run()
    # byte set (flash offsets)
    prot = bytearray(len(img))
    for a, n in t.visited.items():
        for k in range(n):
            prot[flash(a) + k] = 1
    for la in t.lits:
        for k in range(4):
            if A0 <= flash(la) + k < A_END:
                prot[flash(la) + k] = 1
    for lo, hi in t.spans:                                        # whole span (inline pools, switch tables, case bodies)
        for o in range(flash(lo), flash(hi)):
            prot[o] = 1
    for name, (s, e) in DATA_RANGES.items():
        for o in range(flash(s), flash(e)):
            prot[o] = 1
    prot[0:A0] = b"\x01" * A0                                     # boot area is always protected
    return t, prot


def to_ranges(prot):
    out, start = [], None
    for i, b in enumerate(prot):
        if b and start is None:
            start = i
        elif not b and start is not None:
            out.append([start, i]); start = None
    if start is not None:
        out.append([start, len(prot)])
    return out


def load_ranges():
    return [tuple(r) for r in json.loads(RANGES.read_text())["ranges"]]


def diff_ranges(orig, img, ranges):
    bad = []
    for s, e in ranges:
        if img[s:e] != orig[s:e]:
            for i in range(s, e):
                if img[i] != orig[i]:
                    bad.append(i)
    return bad


# existing, already flashed edits that fall in the closure; each needs a reason (evidence the update path still worked)
EXEMPT = {}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "report"
    orig = load()
    if cmd == "compute":
        t, prot = compute(orig)
        rs = to_ranges(prot)
        RANGES.write_text(json.dumps({"note": "flash offsets [start,end) of the update-path closure; addresses only",
                                      "roots": {k: hex(v) for k, v in CODE_ROOTS.items()},
                                      "functions": len(t.entries), "ranges": rs}, indent=1))
        n = sum(e - s for s, e in rs)
        print(f"{len(t.entries)} functions, {len(rs)} ranges, {n} bytes protected (of app {A_END - A0}); wrote {RANGES}")
    elif cmd == "check":
        img = load(sys.argv[2])
        ranges = load_ranges()
        bad = [i for i in diff_ranges(orig, img, ranges) if i not in EXEMPT]
        if bad:
            print(f"FAIL: {len(bad)} byte(s) of the update path differ, first at flash {bad[0]:#x} (RAM {ram(bad[0]) if bad[0] >= A0 else 0:#x})")
            sys.exit(1)
        print("OK: update path byte-identical to the original")
    elif cmd == "report":
        t, prot = compute(orig)
        n = sum(prot[A0:A_END])
        print(f"{len(t.entries)} functions; {n} of {A_END - A0} app bytes protected ({100 * n / (A_END - A0):.1f} %)")
        why = {}
        for a, w in t.entries.items():
            why.setdefault(w.split(" @")[0], 0)
            why[w.split(" @")[0]] += 1
        print(why)


if __name__ == "__main__":
    main()
