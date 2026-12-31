"""Second crusher demo (Denny: the first sweep loses the highs and phases). A = bits only; B = bits + mild rate, dry highs kept."""
from crush import *
x=dry(16,16); x=x*.7/np.abs(x).max()
k=np.r_[np.zeros(FS),np.linspace(0,1,7*FS),np.linspace(1,0,7*FS),np.zeros(FS)]
def hp1(x,f):
    import math
    c=1-math.exp(-2*math.pi*f/FS); y=np.empty_like(x)
    for ch in (0,1):
        lo=0.; o=[]
        for v in x[:,ch].tolist(): lo+=c*(v-lo); o.append(v-lo)
        y[:,ch]=o
    return y
A=crush(x,48000,16-13*k**.5)
r=48000*(8000/48000)**k
B=crush(x,r,16-12.5*k**.5)+hp1(x,4000)*np.clip(k*2,0,1)[:,None]*.9
old=crush(x,48000*(1500/48000)**k,16-12*k**.6)
def band(y,a,b):
    S=np.fft.rfft(y[:,0]*np.hanning(len(y))); f=np.fft.rfftfreq(len(y),1/FS); return 10*np.log10((np.abs(S[(f>=a)&(f<b)])**2).sum()+1e-9)
s=slice(7*FS,int(8.94*FS))
for n,y in (('old',old),('A',A),('B',B)): print(n,'at the peak, dB vs dry 30-120/120-1k/1-5k/5-16k',[round(float(band(y[s],a,b)-band(x[s],a,b)),1) for a,b in((30,120),(120,1000),(1000,5000),(5000,16000))])
save('4-sweep-bits-only.mp3',A,x); save('5-sweep-highs-kept.mp3',B,x)
