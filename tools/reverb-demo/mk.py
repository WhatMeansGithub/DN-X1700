import numpy as np,subprocess,sys
FS=48000; rng=np.random.default_rng(1)
def dry(sec,total,parts='kcs'):
    n=int(total*FS); y=np.zeros((n,2)); beat=60/124
    def add(t,s):
        i=int(t*FS); 
        if i<n: y[i:i+len(s)]+= (s if s.ndim==2 else np.stack([s,s],1))[:n-i]
    t=np.arange(int(.35*FS))/FS
    kick=.8*np.sin(2*np.pi*(48*t+ (150/35)*(1-np.exp(-35*t))))*np.exp(-9*t)
    clap=.35*np.diff(rng.standard_normal(len(t)+1))*np.exp(-28*t)*.6
    ts=np.arange(int(.28*FS))/FS; stab=np.zeros((len(ts),2))
    for k,f in enumerate((220,261.63,329.63,392)):
        for d,p in ((-.4,.3),(.4,.7)):
            s=sum(np.sin(2*np.pi*(f+d)*h*ts)/h*np.exp(-h*4*ts) for h in range(1,24)); stab+=np.outer(s,[1-p,p])
    stab*=.16*np.exp(-9*ts)[:,None]
    b=0
    while b*beat<sec:
        if 'k' in parts: add(b*beat,kick)
        if 'c' in parts and b%2==1: add(b*beat,clap)
        if 's' in parts and b%4==2: add((b+.5)*beat,stab); 
        if 's' in parts and b%8==5: add((b+.75)*beat,stab*.8)
        b+=1
    return y
def run(mode,x):
    x.astype('<f4').tofile('i.f32'); subprocess.run(['./rev',mode,'i.f32','o.f32'],check=True); return np.fromfile('o.f32','<f4').reshape(-1,2).astype(float)
def rms(a): return np.sqrt((a**2).mean())
if __name__=='__main__':
    imp=np.zeros((4*FS,2)); imp[0]=1
    for m in ('stock','hall','shimmer'):
        h=run(m,imp)[:,0]; e=np.cumsum(h[::-1]**2)[::-1]; db=10*np.log10(e/e[0]+1e-15)
        H=np.abs(np.fft.rfft(h[int(.3*FS):int(1.3*FS)]*np.hanning(FS)))**2; b=H[300:3000]
        full=np.abs(np.fft.rfft(h,FS*4))**2; F=lambda a,c:10*np.log10(full[a*4:c*4].mean())
        seg=h[int(.2*FS):int(.25*FS)]; dens=(np.abs(seg)>seg.std()).mean()/.3173
        print(m,'t60',np.argmax(db<-60)/FS,'peak/mean dB in tail',round(10*np.log10(b.max()/b.mean()),1),'echo density',round(dens,2),'band dB 30-60/100-140/300-1k/4k-8k',[round(F(a,c)-F(300,1000),1) for a,c in ((30,60),(100,140),(300,1000),(4000,8000))],'max',np.abs(h).max())
