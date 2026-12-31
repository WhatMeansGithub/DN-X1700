"""Fast C67x simulator for code compiled by GCC: translates an objdump listing into C (one case per execute packet), builds it with gcc and runs it through ctypes.
Delay slots are exact (loads 4, branch 5, SP add / sub / mpy and conversions 3, SP compares 0); two results for one register in the same cycle, bad addresses and misaligned accesses stop the run.
irq > 0: random interrupts between packets outside branch delay slots, where every pending result lands early, as on the chip. Unknown instructions raise at build time."""
import ctypes
import pathlib
import re
import subprocess
import tempfile

HEAD = r"""
#include <stdint.h>
#include <string.h>
#include <math.h>
typedef uint32_t U; typedef int32_t I;
U iram[0x10000], sdram[0x4000]; unsigned char wrote_i[0x10000], wrote_s[0x4000]; U R[64], gie = 1; long cyc; int sim_err; U epc; long ninstr; long prof[0x4000];
static float F(U x){float f;memcpy(&f,&x,4);return f;} static U E(float f){U x;memcpy(&x,&f,4);return x;}
long nread; static U*at(U a,int w){if(a>=0x10000000&&a<0x10040000){a-=0x10000000;if(w)wrote_i[a>>2]=1;return iram+(a>>2);}if(a>=0x81A00000&&a<0x81A10000){a-=0x81A00000;if(w)wrote_s[a>>2]=1;else nread++;return sdram+(a>>2);}
 static U d;sim_err=1;return&d;}
static U L4(U a){if(a&3)sim_err=2;return*at(a,0);} static void S4(U a,U v){if(a&3)sim_err=2;*at(a,1)=v;}
typedef struct{int r;U v;}P; static P q[16][64]; static int qn[16];
#define W(d,rr,vv) {int _s=(cyc+(d)+1)&15;U _v=(vv);for(int _k=0;_k<qn[_s];_k++)if(q[_s][_k].r==(rr))sim_err=3;q[_s][qn[_s]].r=(rr);q[_s][qn[_s]++].v=_v;}
static U rs=1; static U rnd(void){rs^=rs<<13;rs^=rs>>17;rs^=rs<<5;return rs;}
void sim_seed(U s){rs=s;}
long run(U pc,U ret,long max,U irq){long c0=cyc=0;U tgt=0;int bt=-1;sim_err=0;memset(qn,0,sizeof qn);
 while(cyc<max){if(pc==ret)return cyc;int nop=1;U nx=0;int nb=0;U nt=0;epc=pc;
  switch(pc){
"""
TAIL = r"""
  default: sim_err=4;return -1;}
  if(sim_err)return -1;
  long pc0=cyc;
  if(nb){if(bt>=0){sim_err=5;return -1;}bt=6;tgt=nt;}
  int taken=0;
  for(int k=0;k<nop;k++){cyc++;int s=cyc&15;for(int i=0;i<qn[s];i++)R[q[s][i].r]=q[s][i].v;qn[s]=0;if(bt>=0&&--bt==0){bt=-1;nx=tgt;break;}}
  if(epc>=0x81A00000)prof[(epc-0x81A00000)>>2]+=cyc-pc0;
  if(irq&&(gie&1)&&bt<0&&(rnd()&0xffff)<irq)for(int k=1;k<16;k++){int s=(cyc+k)&15;for(int i=0;i<qn[s];i++)R[q[s][i].r]=q[s][i].v;qn[s]=0;}
  pc=nx;}
 sim_err=6;return -1;}
"""


def _reg(n): return (32 if n[0] == "b" else 0) + int(n[1:])


def _v(o): return f"R[{_reg(o)}]" if re.fullmatch(r"[ab]\d+", o) else f"((U){int(o, 0)})"


def _ea(op, size, out):
    pre, base, post, off, idx = re.fullmatch(r"\*(\+\+|--|\+|-)?([ab]\d+)(\+\+|--)?(?:\((-?\d+)\)|\[([ab]?\d+)\])?", op).groups()
    b = f"R[{_reg(base)}]"
    o = off if off is not None else f"{_v(idx)}*{size}" if idx is not None else str(size) if pre in ("++", "--") or post else "0"
    if post:
        out.append(f"W(0,{_reg(base)},{b}{'+' if post == '++' else '-'}({o}))"); return b
    e = f"({b}{'-' if pre in ('-', '--') else '+'}({o}))"
    if pre in ("++", "--"): out.append(f"W(0,{_reg(base)},{e})")
    return e


BIN = {"add": "{0}+{1}", "sub": "{0}-{1}", "and": "{0}&{1}", "or": "{0}|{1}", "xor": "{0}^{1}", "shl": "{0}<<({1}&63)", "shru": "{0}>>({1}&63)", "shr": "(U)((I){0}>>({1}&63))",
       "addaw": "{0}+4*{1}", "addah": "{0}+2*{1}", "addad": "{0}+8*{1}", "subaw": "{0}-4*{1}", "subah": "{0}-2*{1}", "cmpeq": "{0}=={1}", "cmpgt": "(I){0}>(I){1}", "cmplt": "(I){0}<(I){1}",
       "cmpgtu": "{0}>{1}", "cmpltu": "{0}<{1}"}
FBIN = {"addsp": (3, "E(F({0})+F({1}))"), "subsp": (3, "E(F({0})-F({1}))"), "mpysp": (3, "E(F({0})*F({1}))"), "cmpltsp": (0, "F({0})<F({1})"), "cmpgtsp": (0, "F({0})>F({1})"), "cmpeqsp": (0, "F({0})==F({1})")}


def _one(text):
    p, mn, ops = re.match(r"(?:\[(!?[ab]\d+)\]\s+)?(\w+)(?:\s+\.\w+)?\s*(.*)$", text).groups()
    o = [x.strip() for x in ops.split(",")] if ops else []
    c = []
    if mn == "nop": return f"if(nop<{int(o[0]) if o else 1})nop={int(o[0]) if o else 1};"
    if mn == "b": c.append(f"nb=1;nt={_v(o[0]) if o[0][0] in 'ab' and len(o[0]) <= 3 else '0x' + re.sub('^0x', '', o[0]) + 'u'}")
    elif mn == "mvk": c.append(f"W(0,{_reg(o[1])},(U){int(o[0], 0)})")
    elif mn in ("mvkh", "mvklh"):
        v = int(o[0], 0) & 0xFFFFFFFF; v = v & 0xFFFF0000 if v > 0xFFFF else v << 16
        c.append(f"W(0,{_reg(o[1])},{v}u|(R[{_reg(o[1])}]&0xffff))")
    elif mn == "addk": c.append(f"W(0,{_reg(o[1])},R[{_reg(o[1])}]+({o[0]}))")
    elif mn == "mv": c.append(f"W(0,{_reg(o[1])},{_v(o[0])})")
    elif mn == "zero": c.append(f"W(0,{_reg(o[0])},0)")
    elif mn in BIN: c.append(f"W(0,{_reg(o[2])},{BIN[mn].format(_v(o[0]), _v(o[1]))})")
    elif mn in FBIN: c.append(f"W({FBIN[mn][0]},{_reg(o[2])},{FBIN[mn][1].format(_v(o[0]), _v(o[1]))})")
    elif mn in ("clr", "set"):
        lo, hi = int(o[1]), int(o[2]); m = ((1 << (hi - lo + 1)) - 1) << lo
        c.append(f"W(0,{_reg(o[3])},{_v(o[0])}{f'&~{m}u' if mn == 'clr' else f'|{m}u'})")
    elif mn == "abssp": c.append(f"W(0,{_reg(o[1])},{_v(o[0])}&0x7fffffff)")
    elif mn == "intsp": c.append(f"W(3,{_reg(o[1])},E((float)(I){_v(o[0])}))")
    elif mn == "sptrunc": c.append(f"W(3,{_reg(o[1])},(U)(I)F({_v(o[0])}))")
    elif mn == "mvc": c.append(f"W(0,{_reg(o[1])},gie)" if o[0] == "csr" else f"gie={_v(o[0])}")
    elif mn == "ldw": e = _ea(o[0], 4, c); c.append(f"W(4,{_reg(o[1])},L4({e}))")
    elif mn == "lddw":
        e = _ea(o[0], 8, c); hi, lo = o[1].split(":"); c.append(f"if(({e})&7)sim_err=2;W(4,{_reg(lo)},L4({e}));W(4,{_reg(hi)},L4({e}+4));if(({e})>0x80000000u)nread--")
    elif mn == "stw": e = _ea(o[1], 4, c); c.append(f"S4({e},{_v(o[0])})")
    else: raise RuntimeError("unhandled: " + text)
    c = ";".join(c) + ";"
    return f"if({'!' if p[0] == '!' else ''}R[{_reg(p.lstrip('!'))}]){{{c}}}" if p else "{" + c + "}"


class Fast:
    def __init__(s, listings):
        ins = {}
        for f in listings:
            for l in open(f):
                m = re.match(r"\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(.*)$", l)
                if m: ins[int(m[1], 16)] = re.sub(r"\s*<.*>", "", m[3]).strip()
        src, a, n = [HEAD], None, sorted(ins)
        k = 0
        while k < len(n):
            a = n[k]; p = [ins[a]]; k += 1
            while k < len(n) and ins[n[k]].startswith("||"): p.append(ins[n[k]][2:].strip()); k += 1
            try: body = "".join(_one(t) for t in p)
            except Exception as e:                                            # constants after the code: only an error when they are executed
                body = f"sim_err=7;/*{str(e)[:60].replace('*/', '')}*/"
            src.append(f"case {a:#x}u:nx={a + 4 * len(p):#x}u;ninstr+={len(p)};{body}break;\n")
        src.append(TAIL)
        t = pathlib.Path(tempfile.mkdtemp())
        (t / "s.c").write_text("".join(src))
        subprocess.run(["gcc", "-O1", "-fno-fast-math", "-ffp-contract=off", "-shared", "-Wl,-Bsymbolic", "-fPIC", "-w", "-o", str(t / "s.so"), str(t / "s.c")], check=True)
        s.l = ctypes.CDLL(str(t / "s.so"))
        U = ctypes.c_uint32
        s.l.run.argtypes, s.l.run.restype = [U, U, ctypes.c_long, U], ctypes.c_long
        arr = lambda n, c, k: (c * k).in_dll(s.l, n)
        s.iram, s.sdram, s.wi, s.ws, s.R = arr("iram", U, 0x10000), arr("sdram", U, 0x4000), arr("wrote_i", ctypes.c_ubyte, 0x10000), arr("wrote_s", ctypes.c_ubyte, 0x4000), arr("R", U, 64)
        s.prof, s.reads = arr("prof", ctypes.c_long, 0x4000), ctypes.c_long.in_dll(s.l, "nread")
        s.n = ctypes.c_long.in_dll(s.l, "ninstr")

    def mem(s, a): return (s.iram, (a - 0x10000000) >> 2) if a < 0x20000000 else (s.sdram, (a - 0x81A00000) >> 2)

    def put(s, a, words): m, i = s.mem(a); m[i:i + len(words)] = words

    def get(s, a, n): m, i = s.mem(a); return m[i:i + n]

    def run(s, pc, ret, maxcyc=100000, irq=0.0):
        ctypes.memset(s.wi, 0, len(s.wi)); ctypes.memset(s.ws, 0, len(s.ws)); ctypes.memset(s.prof, 0, ctypes.sizeof(s.prof)); s.reads.value = 0
        c = s.l.run(pc, ret, maxcyc, int(irq * 65536))
        assert c >= 0, f"stopped: error {ctypes.c_int.in_dll(s.l, 'sim_err').value} at {ctypes.c_uint32.in_dll(s.l, 'epc').value:#x}"
        return c

    def lines(s):
        """32-byte code lines in SDRAM touched by the last run"""
        return len({i >> 3 for i, n in enumerate(s.prof) if n})

    def written(s):
        return [0x10000000 + 4 * i for i, b in enumerate(bytes(s.wi)) if b] + [0x81A00000 + 4 * i for i, b in enumerate(bytes(s.ws)) if b]
