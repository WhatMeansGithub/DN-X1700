#!/usr/bin/env python3
"""DSP package of the X1700 image: unpack, modify, repack, verify, emit a private patch file.

Container [C] (docs/filter-private.md): part 2 at flash 0x1041A8, big-endian header {magic 0x15223759, count 9, entry} + 9 x {src, dst, size, packed};
each section is a zlib stream stored as byte-swapped 32-bit words, padded to 4. The SH copies a fixed 0x1FFC8 bytes from flash 0x100000 (boot table,
never patched), so part 2 must end by flash 0x11FFC8: the repack must not be longer than the original.

The original part 2 is exactly full (0 bytes slack). zopfli gives smaller, standard zlib streams; use it only for the sections where space is needed
(everything else stays byte-identical to Denon's data, only moved).

CLI:  dsp_pkg.py info                      sections and sizes
      dsp_pkg.py zopfli [--sections 2 ...] [--yaml OUT]   repack only (no content change); OUT is a PRIVATE patch (contains Denon DSP bytes)
"""
import argparse
import pathlib
import struct
import sys
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
IMG = ROOT / "firmware/original/X1700FW.BIN"
P2_OFF, P2_END = 0x1041A8, 0x11FFC8
MAGIC = 0x15223759

swap = lambda b: b"".join(b[i:i + 4][::-1] for i in range(0, len(b), 4))


class Pkg:
    def __init__(self, img=None):
        img = IMG.read_bytes() if img is None else img
        self.img = img
        self.p2 = img[P2_OFF:P2_END]
        magic, self.count, self.entry = struct.unpack(">3I", self.p2[:12])
        assert magic == MAGIC and self.count == 9
        self.secs = [list(struct.unpack(">4I", self.p2[12 + 16 * k:28 + 16 * k])) for k in range(self.count)]
        self.data = [self.unpack(k) for k in range(self.count)]

    def stored(self, k):
        src, _, _, packed = self.secs[k]
        o = src - 0x80000000
        return self.p2[o:o + ((packed + 3) & ~3)]

    def unpack(self, k):
        d = zlib.decompressobj()
        out = d.decompress(swap(self.stored(k)))
        assert d.eof and len(out) == self.secs[k][2], f"section {k}"
        return bytearray(out)

    def repack(self, zop=(), modified=()):
        """sections in `zop` are compressed with zopfli, sections in `modified` (changed content) with the best plain zlib (or zopfli if also in zop);
        every other section keeps Denon's stored bytes. -> (new part 2, info)"""
        streams = {}
        for k in set(zop) | set(modified):
            streams[k] = best_stream(bytes(self.data[k]), k in zop)
        body, entries, src = b"", [], 0x80000000 + 12 + 16 * self.count
        for k in range(self.count):
            if k in streams:
                z = streams[k]
                blob, packed = swap(z + b"\0" * ((-len(z)) % 4)), len(z)
            else:
                blob, packed = self.stored(k), self.secs[k][3]
            entries.append((src, self.secs[k][1], len(self.data[k]), packed))
            body += blob
            src += len(blob)
        hdr = struct.pack(">3I", MAGIC, self.count, self.entry) + b"".join(struct.pack(">4I", *e) for e in entries)
        new = hdr + body
        slack = len(self.p2) - len(new)
        if slack < 0:
            raise SystemExit(f"DSP package does not fit: {-slack} bytes too long")
        new += b"\xff" * slack                                   # unused tail of the copied area (erased-flash value)
        verify(new, self.data)
        return new, {"slack": slack, "sizes": [e[3] for e in entries]}


def best_stream(data, zop):
    best = None
    for mem in (8, 9):
        for st in (zlib.Z_DEFAULT_STRATEGY, zlib.Z_FILTERED):
            c = zlib.compressobj(9, zlib.DEFLATED, 15, mem, st)
            z = c.compress(data) + c.flush()
            if best is None or len(z) < len(best):
                best = z
    if zop:
        import zopfli.zlib
        z = zopfli.zlib.compress(data, numiterations=60)
        if len(z) < len(best):
            best = z
    return best


def verify(p2, data):
    """every section of the new part 2 must unpack (strictly, to the end of the stream) to the intended content; header must be consistent"""
    magic, count, _ = struct.unpack(">3I", p2[:12])
    assert magic == MAGIC and count == len(data)
    expect_src = 0x80000000 + 12 + 16 * count
    for k in range(count):
        src, _, size, packed = struct.unpack(">4I", p2[12 + 16 * k:28 + 16 * k])
        assert src == expect_src, f"section {k}: src {src:#x} != {expect_src:#x}"
        o = src - 0x80000000
        d = zlib.decompressobj()
        out = d.decompress(swap(p2[o:o + ((packed + 3) & ~3)]))
        assert d.eof and out == bytes(data[k]) and size == len(out), f"section {k} does not round-trip"
        assert d.unused_data.strip(b"\0") == b"", f"section {k}: data after the end of the stream"
        expect_src += (packed + 3) & ~3


def diff_patch(old, new):
    d = [i for i in range(len(old)) if old[i] != new[i]]
    lo, hi = d[0], d[-1] + 1
    return P2_OFF + lo, old[lo:hi], new[lo:hi]


def write_yaml(path, name, description, off, old, new, status="untested"):
    pathlib.Path(path).write_text(f"""name: {name}
description: >
  {description}
status: {status}
patches:
  - offset: {off:#x}
    expect: "{old.hex()}"
    new: "{new.hex()}"
    reason: DSP package part 2 repacked (header + zlib sections); every section verified by unpacking. PRIVATE (contains Denon DSP bytes), do not publish.
""")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["info", "zopfli"])
    ap.add_argument("--sections", type=int, nargs="*", default=[2])
    ap.add_argument("--yaml")
    a = ap.parse_args()
    P = Pkg()
    if a.cmd == "info":
        for k, (src, dst, size, packed) in enumerate(P.secs):
            print(k, f"dst {dst:#x} size {size} packed {packed}")
    else:
        new, info = P.repack(zop=a.sections)
        print(f"zopfli on sections {a.sections}: slack {info['slack']} bytes; sizes {info['sizes']}")
        off, old, nw = diff_patch(P.p2, new)
        print(f"changed flash {off:#x}..{off + len(old):#x} ({len(old)} bytes)")
        if a.yaml:
            write_yaml(a.yaml, "dsp-zopfli", f"DSP package with section(s) {a.sections} recompressed with zopfli (no content change); frees {info['slack']} bytes in the 0x1FFC8-byte area.", off, old, nw)
            print("wrote", a.yaml)
