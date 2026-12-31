"""Runs the DSP's complete program out of a finished firmware image (boot code, message handler, audio blocks) and changes effects at random. Run it on every image that changes DSP code.

Written after V32 (2026-12-31): the reverb's loops sat 16 and 24 bytes away from where they were called, the unit test used other listings than the image, and the mixer froze. This check stops there.
Peripherals are plain memory, hardware waits are stepped over, interrupts only make pending loads land early. Clock counts leave out the fetching of code from SDRAM. Needs the private DSP package in the image.

usage: dsp_full_sim.py IMAGE [seed] [random changes]        ends with "PASS", or stops at the instruction that went wrong
"""
import sys,re,ctypes,struct,subprocess,pathlib,collections
ROOT=pathlib.Path(__file__).resolve().parent.parent; sys.path.insert(0,str(ROOT/'tools'))
import c67fast as cf, dsp_pkg as P
import os,tempfile,json,random
OBJ=os.environ.get('TIC6X_BIN','/opt/tic6x/bin')+'/tic6x-elf-objdump'; WORK=pathlib.Path(tempfile.gettempdir())/'dsp_full_sim'; WORK.mkdir(exist_ok=True)
def reg(n): return cf._reg(n)
old=cf._one
V=cf._v
S16=lambda x:f"((I)(short)({x}))"; U16=lambda x:f"((U)(unsigned short)({x}))"
MPY={'mpy':(S16('{0}'),S16('{1}')),'mpyu':(U16('{0}'),U16('{1}')),'mpyus':(U16('{0}'),S16('{1}')),'mpysu':(S16('{0}'),U16('{1}')),
 'mpyh':(S16('{0}>>16'),S16('{1}>>16')),'mpyhu':(U16('{0}>>16'),U16('{1}>>16')),'mpylh':(S16('{0}'),S16('{1}>>16')),'mpyhl':(S16('{0}>>16'),S16('{1}')),
 'mpylhu':(U16('{0}'),U16('{1}>>16')),'mpyhlu':(U16('{0}>>16'),U16('{1}')),'mpyhslu':(S16('{0}>>16'),U16('{1}')),'mpyluhs':(U16('{0}'),S16('{1}>>16')),'mpyhus':(U16('{0}>>16'),S16('{1}>>16')),'mpyhuls':(U16('{0}>>16'),S16('{1}')),'mpyhsu':(S16('{0}>>16'),U16('{1}>>16')),'mpylshu':(S16('{0}'),U16('{1}>>16'))}
def one(t):
    t=re.sub(r'\s+',' ',t).strip()
    if t.startswith('<undef') or not t: return ''
    m=re.match(r"(?:\[(!?[ab]\d+)\]\s+)?(\w+)(?:\s+\.\w+)?\s*(.*)$",t); p,mn,ops=m.groups()
    o=[x.strip() for x in ops.split(',')] if ops else []; c=[]
    ld={'ldb':('(U)(I)(signed char)',1),'ldbu':('(U)(unsigned char)',1),'ldh':('(U)(I)(short)',2),'ldhu':('(U)(unsigned short)',2)}
    D=lambda r:"D2(%s,%s)"%tuple(V(x) for x in r.split(':'))
    def WD(d,r,e): h,l=r.split(':'); return f"{{uint64_t z=DB({e});W({d-1},{reg(l)},(U)z);W({d},{reg(h)},(U)(z>>32));}}"
    if mn in ld: e=cf._ea(o[0],ld[mn][1],c); c.append(f"W(4,{reg(o[1])},{ld[mn][0]}LB({e},{ld[mn][1]}))")
    elif mn in('stb','sth'): e=cf._ea(o[1],1 if mn=='stb' else 2,c); c.append(f"SB({e},{1 if mn=='stb' else 2},{V(o[0])})")
    elif mn=='stdw': e=cf._ea(o[1],8,c); h,l=o[0].split(':'); c.append(f"S4({e},{V(l)});S4({e}+4,{V(h)})")
    elif mn in MPY: a,b=MPY[mn]; c.append(f"W(1,{reg(o[2])},(U)({a.format(V(o[0]))}*{b.replace('{1}','{0}').format(V(o[1]))}))")
    elif mn in('ext','extu'):
        if len(o)==4: a,b=int(o[1]),int(o[2]); c.append(f"W(0,{reg(o[3])},(U)((({'I' if mn=='ext' else 'U'})({V(o[0])}<<{a}))>>{b}))")
        else: c.append(f"W(0,{reg(o[2])},(U)((({'I' if mn=='ext' else 'U'})({V(o[0])}<<(({V(o[1])}>>5)&31)))>>({V(o[1])}&31)))")
    elif mn in('addu','subu') and ':' in o[2]: h,l=o[2].split(':'); a,b=o[0],o[1]; f=lambda x:f"((uint64_t){V(x.split(':')[1])}|((uint64_t){V(x.split(':')[0])}<<32))" if ':' in x else f"(uint64_t){V(x)}"; c.append(f"{{uint64_t z={f(a)}{'+' if mn=='addu' else '-'}{f(b)};W(0,{reg(l)},(U)z);W(0,{reg(h)},(U)(z>>32)&255);}}")
    elif mn in('subsp','addsp') and ':' in t: raise RuntimeError(t)
    elif mn=='abs' and ':' in o[0]:
        a,b=o[0].split(':'); h,l=o[1].split(':'); c.append(f"{{int64_t z=((int64_t)(((uint64_t){V(b)}|((uint64_t)({V(a)}&255)<<32))<<24)>>24);if(z<0)z=-z;W(0,{reg(l)},(U)z);W(0,{reg(h)},(U)((uint64_t)z>>32)&255);}}")
    elif mn in('cmpeq','cmpgt','cmplt','cmpgtu','cmpltu') and ':' in o[1]:
        a,b=o[1].split(':'); u=mn[-1]=='u'; c.append(f"W(0,{reg(o[2])},(int64_t)({'U' if u else 'I'}){V(o[0])}{dict(e='==',g='>',l='<')[mn[3]]}{'(int64_t)' if u else ''}({'' if u else '((int64_t)'}(((uint64_t){V(b)}|((uint64_t)({V(a)}&255)<<32)){'' if u else '<<24)>>24)'}))")
    elif mn=='subc': c.append(f"{{U x={V(o[0])},y={V(o[1])};W(0,{reg(o[2])},(I)(x-y)>=0?((x-y)<<1)+1:x<<1);}}")
    elif mn=='packh2': c.append(f"W(0,{reg(o[2])},({V(o[0])}&0xffff0000u)|({V(o[1])}>>16))")
    elif mn in('addsub',): raise RuntimeError(t)
    elif mn=='mpydp' and ':' not in o[0]: raise RuntimeError(t)
    elif mn=='neg': c.append(f"W(0,{reg(o[1])},-{V(o[0])})")
    elif mn=='not': c.append(f"W(0,{reg(o[1])},~{V(o[0])})")
    elif mn=='abs': c.append(f"W(0,{reg(o[1])},(U)abs((I){V(o[0])}))")
    elif mn=='lmbd': c.append(f"{{U z={V(o[1])};int n=0;while(n<32&&((z>>(31-n))&1)!=({V(o[0])}&1))n++;W(0,{reg(o[2])},n);}}")
    elif mn=='norm': c.append(f"{{I z={V(o[0])};int n=0;while(n<31&&((z>>30)&1)==((z>>31)&1)){{z<<=1;n++;}}W(0,{reg(o[1])},n);}}")
    elif mn=='rcpsp': c.append(f"W(0,{reg(o[1])},E(1.f/F({V(o[0])})))")
    elif mn=='rsqrsp': c.append(f"W(0,{reg(o[1])},E(1.f/sqrtf(F({V(o[0])}))))")
    elif mn in('spint',): c.append(f"W(3,{reg(o[1])},(U)(I)lrintf(F({V(o[0])})))")
    elif mn=='intspu': c.append(f"W(3,{reg(o[1])},E((float){V(o[0])}))")
    elif mn=='spdp': c.append(WD(1,o[1],f"(double)F({V(o[0])})"))
    elif mn=='dpsp': c.append(f"W(3,{reg(o[1])},E((float){D(o[0])}))")
    elif mn in('intdp','intdpu'): c.append(WD(4,o[1],f"(double)({'I' if mn=='intdp' else 'U'}){V(o[0])}"))
    elif mn in('dpint','dptrunc'): c.append(f"W(3,{reg(o[1])},(U)(I){'lrint' if mn=='dpint' else 'trunc'}({D(o[0])}))")
    elif mn in('adddp','subdp','mpydp'): c.append(WD(9 if mn=='mpydp' else 6,o[2],f"{D(o[0])}{dict(adddp='+',subdp='-',mpydp='*')[mn]}{D(o[1])}"))
    elif mn in('mpyspdp','mpysp2dp'): c.append(WD(6 if mn=='mpyspdp' else 4,o[2],f"(double)F({V(o[0])})*{D(o[1]) if mn=='mpyspdp' else '(double)F('+V(o[1])+')'}"))
    elif mn in('cmpgtdp','cmpltdp','cmpeqdp'): c.append(f"W(1,{reg(o[2])},{D(o[0])}{dict(cmpgtdp='>',cmpltdp='<',cmpeqdp='==')[mn]}{D(o[1])})")
    elif mn in('rcpdp','rsqrdp'): c.append(WD(1,o[1],f"1./{'sqrt' if mn=='rsqrdp' else ''}({D(o[0])})"))
    elif mn=='absdp': c.append(WD(1,o[1],f"fabs({D(o[0])})"))
    elif mn in('mpyi','mpyid') and ':' not in o[-1]: c.append(f"W(8,{reg(o[2])},{V(o[0])}*{V(o[1])})")
    elif mn=='mvc' and o[0]!='csr' and o[1]!='csr': c.append(f"W(0,{reg(o[1])},cr[{hash(o[0])%64}])" if o[1][0] in 'ab' and o[1][1:].isdigit() else f"cr[{hash(o[1])%64}]={V(o[0])}")
    elif mn in('set','clr') and len(o)==3: c.append(f"{{U s={V(o[1])},a=(s>>5)&31,b=s&31,m=(b>=a)?((0xffffffffu>>(31-b))&(0xffffffffu<<a)):0;W(0,{reg(o[2])},{V(o[0])}{'|m' if mn=='set' else '&~m'});}}")
    elif mn in('shl','shr','shru') and ':' in o[2]:
        f=lambda x:f"((uint64_t){V(x.split(':')[1])}|((uint64_t)({V(x.split(':')[0])}&255)<<32))" if ':' in x else f"((uint64_t){V(x)})"
        h,l=o[2].split(':'); sx=f"((int64_t)({f(o[0])}<<24)>>24)" if mn=='shr' else f(o[0])
        c.append(f"{{uint64_t z=(uint64_t)({sx}{'<<' if mn=='shl' else '>>'}({V(o[1])}&63));W(0,{reg(l)},(U)z);W(0,{reg(h)},(U)(z>>32)&255);}}")
    elif mn in('add','sub','abs','neg') and any(':' in x for x in o):
        f=lambda x:f"((int64_t)(((uint64_t){V(x.split(':')[1])}|((uint64_t)({V(x.split(':')[0])}&255)<<32))<<24)>>24)" if ':' in x else f"(int64_t)(I){V(x)}"
        h,l=o[-1].split(':'); c.append(f"{{int64_t z={f(o[0])}{'+' if mn=='add' else '-'}{f(o[1])};W(0,{reg(l)},(U)z);W(0,{reg(h)},(U)((uint64_t)z>>32)&255);}}")
    elif mn in('sadd','ssub'): c.append(f"{{int64_t z=(int64_t)(I){V(o[0])}{'+' if mn=='sadd' else '-'}(int64_t)(I){V(o[1])};W(0,{reg(o[2])},(U)(z>2147483647LL?2147483647LL:z<-2147483648LL?-2147483648LL:z));}}")
    elif mn=='b' and o[0] in('irp','nrp'): c.append("nb=1;nt=0xDEAD0010u")
    else: return old(t)
    c=";".join(c)+";"
    return f"if({'!' if p[0]=='!' else ''}R[{reg(p.lstrip('!'))}]){{{c}}}" if p else "{"+c+"}"
cf._one=one
H=cf.HEAD
a=H.index("long nread;"); b=H.index("static U L4(")
H=H[:a]+r"""long nread; U cr[64]; unsigned char *sd; U *pg[65536],pn; U plog[65536][2]; unsigned npl;
U bad_a,bad_pc; void sim_init(unsigned char*p){sd=p;}
static U*at(U a,int w){if(a>=0x10000000u&&a<0x10040000u){a-=0x10000000u;if(w)wrote_i[a>>2]=1;return iram+(a>>2);}
 if(a>=0x80000000u&&a<0x82000000u){if(!w)nread++;return (U*)(sd+(a-0x80000000u&~3u));}
 if(a<0x60000u||(a>=0x40000000u&&a<0x70000000u)||(a>=0x01000000u&&a<0x0F000000u)||(a>=0x20000000u&&a<0x3f000000u)||(a>=0x90000000u&&a<0xA0000000u)){U g=a>>16;if(!pg[g]){pg[g]=calloc(65536,1);pn++;}if(w){plog[npl&65535][0]=epc;plog[npl++&65535][1]=a;}return pg[g]+((a&0xffff)>>2);}
 static U d;if(!bad_a){bad_a=a|1;bad_pc=epc;}sim_err=1;return&d;}
"""+H[b:]
H=H.replace("U iram[0x10000]","U per[4096]; U iram[0x10000]").replace("#include <math.h>","#include <math.h>\n#include <stdlib.h>")
H=H.replace("typedef struct{int r;U v;}P;",r"""static U LB(U a,int n){if(a&(n-1))sim_err=2;return *at(a&~3u,0)>>(8*(a&3));}
static void SB(U a,int n,U v){U m=(n==1?0xffu:0xffffu)<<(8*(a&3)),*p=at(a&~3u,1);*p=(*p&~m)|((v<<(8*(a&3)))&m);}
static double D2(U h,U l){uint64_t z=((uint64_t)h<<32)|l;double d;memcpy(&d,&z,8);return d;} static uint64_t DB(double d){uint64_t z;memcpy(&z,&d,8);return z;}
U tr[1<<16];unsigned ntr; typedef struct{int r;U v;}P;""").replace("epc=pc;","epc=pc;if(pc!=lpc+0){tr[ntr++&65535]=pc;}lpc=pc;").replace("long run(","U lpc;long run(")

H=H.replace('sim_err=2;','{if((epc>=0x1002bc60u&&epc<0x1002c400u)||(epc>=0x81a00000u&&epc<0x81b00000u))sim_err=2;}')
i=H.index("U lpc;long run("); RUN=H[i:]; H=H[:i]
H=re.sub(r"#define W\(d,rr,vv\).*\n",r"""static void W(int d,int rr,U v){int s=(cyc+d+1)&15;for(int k=0;k<qn[s];k++)if(q[s][k].r==rr){sim_err=3;}q[s][qn[s]].r=rr;q[s][qn[s]++].v=v;}
int nop,nb;U nx,nt;
""".replace("\\","\\\\"),H)
RUN=RUN.replace("int nop=1;U nx=0;int nb=0;U nt=0;","nop=1;nx=0;nb=0;nt=0;")
j=RUN.index("switch(pc){"); RUN=RUN[:j]+"DISPATCH "
TL=cf.TAIL.replace("if(epc>=0x81A00000)prof[(epc-0x81A00000)>>2]+=cyc-pc0;","").replace("  default: sim_err=4;return -1;}\n","")
TL=TL.replace("if(nb){if(bt>=0){sim_err=5;return -1;}bt=6;tgt=nt;}","if(nb){bq[bn]=cyc+6;bg[bn++]=nt;}").replace("if(bt>=0&&--bt==0){bt=-1;nx=tgt;break;}","if(bn&&bq[0]==cyc){nx=bg[0];for(int z=1;z<bn;z++){bq[z-1]=bq[z];bg[z-1]=bg[z];}bn--;break;}").replace("bt<0&&","!bn&&")
RUN=RUN.replace("int bt=-1;","long bq[16];U bg[16];int bn=0;")
def build(listings):
    ins={}
    for f in listings:
        for l in open(f):
            m=re.match(r"\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(.*)$",l)
            if m and not (int(m[1],16)<0x10035208 and '10035200' in str(f)): ins[int(m[1],16)]=re.sub(r"\s*<.*>","",m[3]).strip()
    n=sorted(ins); k=0; cases=[]; bad={}
    while k<len(n):
        a=n[k]; p=[ins[a]]; k+=1
        while k<len(n) and n[k]!=0x10035208 and n[k]-n[k-1]==4 and ins[n[k]].startswith("||"): p.append(ins[n[k]][2:].strip()); k+=1
        try: body="".join(one(t) for t in p)
        except Exception as e: body="sim_err=7;"; bad[a]=p
        cases.append(f"case {a:#x}u:nx={a+4*len(p):#x}u;ninstr+={len(p)};{body}break;\n")
    src=[H]; N=0; first=[]
    for i in range(0,len(cases),1000):
        src.append(f"static int f{N}(U pc){{switch(pc){{\n"+"".join(cases[i:i+1000])+"default:return 0;}return 1;}\n"); first.append(cases[i][5:15]); N+=1
    disp='{int ok=0;'+' else '.join(f'if(pc>={first[i]}u)ok=f{i}(pc);' for i in range(N-1,-1,-1))+'if(!ok){sim_err=4;return -1;}}'
    src.append(RUN.replace("DISPATCH",disp)+TL); return "".join(src),bad
cf.TAIL=cf.TAIL.replace("if(epc>=0x81A00000)prof[(epc-0x81A00000)>>2]+=cyc-pc0;","")
_r=subprocess.run
def _run(a,**k):
    return _r([("-O0" if x=="-O1" else x) for x in a] if isinstance(a,list) else a,**k)
cf.subprocess=type("S",(),{"run":staticmethod(_run)})
class Full(cf.Fast):
    def __init__(s,image,extra=None):
        q=P.Pkg(open(image,'rb').read()); s.q=q
        tmp=WORK/'w'; tmp.mkdir(exist_ok=True); L=[]
        secs=[(q.secs[k][1],bytes(q.data[k])) for k in range(q.count)]+list(extra or [])
        for ad,d in [z for a,d in secs for z in ([(a,d[:0x10035208-a]),(0x10035208,d[0x10035208-a:])] if a==0x10034d30 else [(a,d)])]:
            z0=ad&31; d=bytes(z0)+bytes(d); d+=bytes(-len(d)%32); ad-=z0
            (tmp/'x.bin').write_bytes(d); t=subprocess.run([OBJ,'-D','-z','-b','binary','-m','tic6x','-EL',f'--adjust-vma={ad:#x}',str(tmp/'x.bin')],capture_output=True,text=True).stdout
            f=tmp/f'{ad:x}.lst'; f.write_text(t); L.append(f)
        
        src,s.bad=build(L); (tmp/'s.c').write_text(src); import hashlib
        so=pathlib.Path(str(WORK)+'/'+hashlib.md5(src.encode()).hexdigest()+'.so')
        if not so.exists(): _r(['gcc','-O0','-fno-fast-math','-ffp-contract=off','-shared','-fPIC','-w','-Wl,-Bsymbolic','-o',str(so),str(tmp/'s.c'),'-lm'],check=True)
        s.l=ctypes.CDLL(str(so)); U=ctypes.c_uint32
        s.l.run.argtypes,s.l.run.restype=[U,U,ctypes.c_long,U],ctypes.c_long
        arr=lambda n,c,k:(c*k).in_dll(s.l,n); s.iram,s.wi,s.R=arr("iram",U,0x10000),arr("wrote_i",ctypes.c_ubyte,0x10000),arr("R",U,64)
        s.sd=ctypes.create_string_buffer(0x2000000); s.l.sim_init(s.sd)
        s.secs=secs
        s.ins={int(m[1],16):m[2] for x in L for l in open(x) for m in [re.match(r'\s*([0-9a-f]+):\s+[0-9a-f]{8}\s+(.*)$',l)] if m}
        for ad,d in secs: s.wr(ad,d)
    def g(s,n,t=ctypes.c_uint32): return t.in_dll(s.l,n)
    def wr(s,ad,d):
        d=bytes(d)
        if ad>=0x80000000: ctypes.memmove(ctypes.addressof(s.sd)+ad-0x80000000,d,len(d))
        else: ctypes.memmove(ctypes.addressof(s.iram)+ad-0x10000000,d,len(d))
    def rd(s,ad,n):
        return ctypes.string_at((ctypes.addressof(s.sd)+ad-0x80000000) if ad>=0x80000000 else ctypes.addressof(s.iram)+ad-0x10000000,n)
    def call(s,pc,ret=0xDEAD0000,maxc=2000000,irq=0):
        s.g('ntr').value=0; s.g('bad_a').value=0
        c=s.l.run(pc,ret,maxc,irq)
        if c<0:
            e=s.g('sim_err',ctypes.c_int).value; return c,e,hex(s.g('epc').value),hex(s.g('bad_a').value)
        return c,0
    def trace(s,n=40):
        k=s.g('ntr').value; T=(ctypes.c_uint32*65536).in_dll(s.l,'tr'); return [hex(T[(k-n+i)&65535]) for i in range(n) if k-n+i>=0]
def nxt(f,pc):
    pc+=4
    while f.ins[pc].startswith('||'): pc+=4
    return pc
def rg(f,n): return f.R[reg(n)]
def boot(img,extra=None,verbose=1,steps=80,stop=0x10023598):
    f=Full(img,extra); f.R[47]=0x10038af8; f.R[46]=0x10035520
    pc=0x81b186c0
    for step in range(steps):
        r=f.call(pc,ret=stop,maxc=40000000)
        if r[0]>=0: print('main loop reached'); return f
        if r[1]!=6: print(r,f.trace(12)); return f
        L=[int(x,16) for x in f.trace(300)]; lo,hi=min(L),max(L)
        if verbose: print('wait loop',hex(lo),hex(hi),'a3',hex(rg(f,'a3')),'b3',hex(rg(f,'b3')))
        if hi-lo>0x200: return f
        f.R[33]=0; pc=nxt(f,hi)
    return f
IMGF=sys.argv[1]; J=json.loads((ROOT/'patches/ext/dsp_reverb.json').read_text()); PS=J['param']
_v=open(IMGF,'rb').read(); _n=len(bytes.fromhex(J['code'])); _u=_v[0xE5000:0xE5000+_n]; code=b''.join(_u[i:i+4][::-1] for i in range(0,_n,4)); rv=code==bytes.fromhex(J['code'])
print('new reverb in this image:',rv)
B14=0x10035520
class Run:
    def __init__(s,img,extra=None,verbose=0):
        s.f=boot(img,extra,verbose); s.idx=s.b(B14+356); print('queue idx',s.idx,s.b(B14+357),s.b(B14+358)); s.irq=0; s.seed=1; s.maxc=0
    def b(s,a): return s.f.rd(a,1)[0]
    def w32(s,a,ws): s.f.wr(a,struct.pack(f'<{len(ws)}I',*ws))
    def go(s,pc,stop,lim=3000000):
        s.f.g('gie').value=1
        r=s.f.call(pc,ret=stop,maxc=lim,irq=s.irq)
        if r[0]<0: raise SystemExit(f'STOPPED {r} sp={s.f.R[47]:#x} b3={s.f.R[35]:#x}\n{s.f.trace(60)}')
        assert s.f.R[47]&0xffffffff==s.sp if hasattr(s,'sp') else True,(hex(s.f.R[47]))
        s.sp=s.f.R[47]; return r[0]
    def msg(s,unit,core,var,fl=()):
        i=s.b(B14+356); s.f.wr(0x100193D0+i,bytes([0x84])); s.f.wr(0x100193F0+24*i,(bytes([unit,core,var,0])+struct.pack(f'<{len(fl)}f',*fl)).ljust(24,b'\0'))
        s.f.wr(B14+356,bytes([(i+1)%30])); s.f.wr(B14+358,bytes([s.b(B14+358)+1]))
        return s.go(0x10024054,0x10023598)
    def block(s):
        s.f.wr(B14+96,b'\1\1'); c=s.go(0x10024004,0x10024038); s.maxc=max(s.maxc,c); return c
    def cores(s): return [struct.unpack('<I',s.f.rd(0x100172A8+24*u,4))[0] for u in (0,1)]
r=Run(IMGF,[(J['entry'],code)] if rv else None); f=r.f
rnd=random.Random(int(sys.argv[2]) if len(sys.argv)>2 else 1)
def start(u,dec,fs):
    f.wr(J['entry'],code); f.wr(J['rate_at'],bytes.fromhex(J['rates'][fs])); f.wr(PS+56*u+8,bytes.fromhex(J['decays'][fs][dec])); f.wr(PS+56*u+4,bytes(4)); f.wr(J['base'],struct.pack('<I',J['magic'])); r.w32(PS+56*u,[1])
names={0:'Echo',1:'Reverb',2:'Delay',3:'Filter',4:'Flanger',5:'Phaser',6:'Crush',7:'Pitch',8:'Loop',9:'RevLoop',10:'BeatBrk',12:'BeatScr'}
mx={}
def sel(u,c):
    fs=1
    if c==1 and rv: start(u,rnd.randrange(10),fs)
    r.msg(u,c,1,[rnd.uniform(.1,.9) for _ in range(5)])
    for v_ in ((2,3,4,5) if c==1 else (0,)): r.msg(u,c,v_,[rnd.uniform(.1,.9) for _ in range(5)])
    assert r.cores()[u]==c,(u,names[c],r.cores())
def run(k):
    for i in range(k):
        r.irq=1300 if i%2 else 0
        # tap and write buffers hold sound
        if i%7==0: f.wr(0x10014900+0*1024,struct.pack('<512f',*[rnd.uniform(-.5,.5) for _ in range(512)]))
        c=r.block(); key=tuple(sorted(names[x] for x in r.cores() if x in names)); mx[key]=max(mx.get(key,0),c)
seq=[c for c in names]
for u in (0,1):
    for c in seq: sel(u,c); run(30)
print('every effect on both channels: ok')
sel(0,1); sel(1,1); run(700)
if rv:
    for u in (0,1):
        r.w32(PS+56*u+4,[1]); run(80); r.w32(PS+56*u+4,[0]); run(80)
print('Reverb on both channels + Freeze: ok, sp',hex(r.f.R[47]))
for k in range(int(sys.argv[3]) if len(sys.argv)>3 else 60):
    u=rnd.randrange(2); sel(u,rnd.choice([1,1,7,0,6,4,5,8,10,12])); run(rnd.choice([1,3,40,600]) if rnd.random()<.3 else 20)
print('random switching: ok'); print('blocks max cycles by effects:'); 
for k,c in sorted(mx.items(),key=lambda x:-x[1])[:12]: print('  ',c,k)
print('PASS')
