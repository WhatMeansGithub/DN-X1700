#!/usr/bin/env python3
"""DSP package with the per-unit EFX send level ("Stage B") -> patches/dsp/002-dsp-sendlvl.yaml (PRIVATE: contains Denon DSP bytes).

What changes in the DSP package (part 2, flash 0x1041A8..0x11FFC8), all verified by unpacking the result:
  sec 2 (SDRAM code, 0x81B00000): tools/dsp_sendlvl.s appended at 0x81B19680 (the routine + its variables L/g per unit).
  sec 5 (IRAM, 0x10034D30): extended by 24 bytes into the unused gap before sec 0 (0x10035208..0x1003521F): a trampoline
        mvkl/mvkh routine -> b0, b b0, nop 5 (the channel strip's b3 = 0x10025744 is passed through unchanged).
  sec 8 (IRAM code): the channel strip's call of Denon's fader/send stage (0x10025734: b .S2 0x10026640) -> b .S2 trampoline.
Everything else is Denon's data; sections 2, 5 and 8 are recompressed (zopfli) and must fit the fixed 0x1FFC8-byte area.
Facts [C, see docs/roadmap.md]: stage 0x10026640 writes the EFX1/EFX2 send buffers 0x10016740 / 0x10016840 (4 ch x 64 B);
the 0x24 handler points the effect inputs at them. Nothing in the DSP code or data references 0x10035208..0x1003521F or SDRAM above 0x81B19260.

usage: gen_dsp_sendlvl.py      (needs .toolchain/tic6x-elf: binutils 2.43.1 --target=tic6x-elf, built with MAKEINFO=true --with-system-zlib)
"""
import pathlib
import struct
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import dsp_pkg as P  # noqa: E402

TC = ROOT / ".toolchain/tic6x-elf/bin"
OBJDUMP = "/opt/homebrew/opt/binutils/bin/objdump"
SEC2_END = 0x81B19680
TRAMP = 0x10035208
CALL_SITE, CALL_OLD = 0x10025734, 0x0001E412          # b .S2 0x10026640 (fetch packet 0x10025720)
STAGE = 0x10026640
SEC0 = 0x10035220


def assemble(src, base, link=True):
    with tempfile.TemporaryDirectory() as t:
        t = pathlib.Path(t)
        (t / "a.s").write_text(src) if isinstance(src, str) else None
        s = t / "a.s" if isinstance(src, str) else src
        subprocess.run([TC / "tic6x-elf-as", "-march=c67x+", "-mlittle-endian", "-o", t / "a.o", s], check=True)
        if link:
            subprocess.run([TC / "tic6x-elf-ld", "-EL", f"-Ttext={base:#x}", "-e", "0", "-o", t / "a.elf", t / "a.o"], check=True,
                           stderr=subprocess.DEVNULL)
        d = (t / ("a.elf" if link else "a.o")).read_bytes()
    shoff, = struct.unpack_from("<I", d, 0x20)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", d, 0x2E)
    secs = [struct.unpack_from("<IIIIIIIIII", d, shoff + i * shentsize) for i in range(shnum)]
    st = secs[shstrndx]
    name = lambda o: d[st[4] + o:].split(b"\0")[0].decode()
    text = next(d[s[4]:s[4] + s[5]] for s in secs if name(s[0]) == ".text")
    syms = {}
    for s in secs:
        if s[1] == 2:
            sy = secs[s[6]]
            for i in range(s[5] // 16):
                nm, val = struct.unpack_from("<II", d, s[4] + 16 * i)
                syms[d[sy[4] + nm:].split(b"\0")[0].decode()] = val
    return text, syms


def disasm(code, base):
    with tempfile.NamedTemporaryFile(suffix=".bin") as f:
        f.write(code); f.flush()
        out = subprocess.run([OBJDUMP, "-D", "-z", "-b", "binary", "-m", "tic6x", "-EL", f"--adjust-vma={base:#x}", f.name],
                             capture_output=True, text=True, check=True).stdout
    return {int(l.split(":")[0], 16): l.split("\t", 2)[-1].strip() for l in out.splitlines() if ":\t" in l}


ROUTINE, RSYM = assemble(ROOT / "tools/dsp_sendlvl.s", SEC2_END)
assert RSYM["sl_entry"] == SEC2_END and len(ROUTINE) % 8 == 0
VARS = RSYM["sl_vars"]                                   # {L, g} EFX1, {L, g} EFX2 (floats, little-endian on the DSP)
TRAMP_CODE, _ = assemble(f"""
        .text
        mvkl    .s2     {SEC2_END:#x},b0
        mvkh    .s2     {SEC2_END:#x},b0
        b       .s2     b0
        nop     5
        .word   0, 0
""", TRAMP, link=False)                                     # absolute constants only: no relocation, so the object's bytes are final
assert len(TRAMP_CODE) >= SEC0 - TRAMP and not any(TRAMP_CODE[SEC0 - TRAMP:]), (len(TRAMP_CODE), TRAMP_CODE.hex())
TRAMP_CODE = TRAMP_CODE[:SEC0 - TRAMP]                  # the object pads .text to 32 bytes with zeros; 24 bytes fill the gap exactly
CALL_NEW = (((TRAMP - (CALL_SITE & ~0x1F)) // 4) << 7) | (CALL_OLD & 0x7F)
assert ((STAGE - (CALL_SITE & ~0x1F)) // 4) << 7 | (CALL_OLD & 0x7F) == CALL_OLD     # the encoding model reproduces Denon's word


def build():
    pk = P.Pkg()
    secs = {k: (s[1], len(pk.data[k])) for k, s in enumerate(pk.secs)}
    assert secs[2] == (0x81B00000, SEC2_END - 0x81B00000) and secs[5][0] + secs[5][1] == TRAMP and secs[0][0] == SEC0
    d8, base8 = pk.data[8], secs[8][0]
    o = CALL_SITE - base8
    assert struct.unpack_from("<I", d8, o)[0] == CALL_OLD
    struct.pack_into("<I", d8, o, CALL_NEW)
    pk.data[5] += TRAMP_CODE
    pk.data[2] += ROUTINE
    new, info = pk.repack(zop=(2, 5, 8), modified=(2, 5, 8))
    return pk, new, info


def check(pk, new):
    # unpack the new package independently and look at the three changed places
    img = bytearray(P.Pkg().img)
    img[P.P2_OFF:P.P2_END] = new
    q = P.Pkg(bytes(img))
    for k in range(q.count):
        if k not in (2, 5, 8):
            assert q.data[k] == P.Pkg().data[k], f"section {k} changed"
    assert q.secs[5][1] == 0x10034D30 and len(q.data[5]) == SEC0 - 0x10034D30
    assert bytes(q.data[2][-len(ROUTINE):]) == ROUTINE and len(q.data[2]) == SEC2_END - 0x81B00000 + len(ROUTINE)
    fp = CALL_SITE & ~0x1F                                # whole fetch packets (objdump decodes from a packet boundary)
    call = disasm(bytes(q.data[8][fp - q.secs[8][1]:fp - q.secs[8][1] + 32]), fp)[CALL_SITE]
    assert call == f"b .S2 {TRAMP:#x}", call
    d5 = disasm(bytes(q.data[5][-32:]), SEC0 - 32)
    tr = [d5[TRAMP + 4 * k] for k in range(6)]
    assert tr[4:] == ["nop 1", "nop 1"], tr
    assert tr[:4] == [f"mvk .S2 {(SEC2_END & 0xFFFF) - 0x10000 if SEC2_END & 0x8000 else SEC2_END & 0xFFFF},b0",
                      f"mvkh .S2 {SEC2_END & 0xFFFF0000},b0", "b .S2 b0", "nop 5"], tr
    diff = [i for i in range(len(q.data[8])) if q.data[8][i] != P.Pkg().data[8][i]]
    assert diff and set(diff) <= set(range(CALL_SITE - q.secs[8][1], CALL_SITE - q.secs[8][1] + 4)), diff   # only the call word
    return call, tr


if __name__ == "__main__":
    pk, new, info = build()
    call, tr = check(pk, new)
    print(f"routine {len(ROUTINE)} B @ {SEC2_END:#x} (vars {VARS:#x}); trampoline @ {TRAMP:#x}: {tr[:4]}; call site {CALL_SITE:#x}: {call}")
    print(f"package fits: slack {info['slack']} bytes; sizes {info['sizes']}")
    off, old, nw = P.diff_patch(P.Pkg().p2, new)
    out = ROOT / "patches/dsp/002-dsp-sendlvl.yaml"
    P.write_yaml(out, "dsp-sendlvl",
                 f"DSP package: zopfli recompression (replaces 001-dsp-zopfli) + per-unit EFX send level. Routine at {SEC2_END:#x} "
                 f"(sec 2), trampoline at {TRAMP:#x} (sec 5 +24 B), channel-strip call {CALL_SITE:#x} redirected. Send level L per unit at "
                 f"{VARS:#x} / {VARS + 8:#x} (1.0 = untouched). Slack {info['slack']} bytes.", off, old, nw)
    print("wrote", out, f"(flash {off:#x}..{off + len(old):#x})")
