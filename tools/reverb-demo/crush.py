"""Bit crusher demo: fractional sample-and-hold (rate) + rounding (bits), same loop as go.py. Run in a dir holding ./rev."""
import sys,os; sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
from mk import *
out='/mnt/project-files/crusher-demo/'; os.makedirs(out,exist_ok=True)
def crush(x,rate,bits):
    n=len(x); rate=np.broadcast_to(rate,n); bits=np.broadcast_to(bits,n)
    ph=np.floor(np.cumsum(rate/FS)); tick=np.r_[True,np.diff(ph)>0]
    held=x[np.maximum.accumulate(np.where(tick,np.arange(n),0))]
    q=2.0**(bits-1)[:,None]; return np.round(held*q)/q
def save(name,y,ref):
    y=y*rms(ref)/rms(y); y=y*min(1,.95/np.abs(y).max()); y.astype('<f4').tofile('t.f32')
    subprocess.run(['ffmpeg','-v','error','-y','-f','f32le','-ar','48000','-ac','2','-i','t.f32','-b:a','320k',out+name],check=True)
    print(name,'rms',round(20*np.log10(rms(y)),1),'peak',round(np.abs(y).max(),2))
if __name__=='__main__':
    x=dry(16,16); x=x*.7/np.abs(x).max(); s=x[:8*FS]
    save('1-light.mp3',crush(s,24000,10),s)
    save('2-heavy.mp3',crush(s,6000,5),s)
    k=np.r_[np.zeros(FS),np.linspace(0,1,7*FS),np.linspace(1,0,7*FS),np.zeros(FS)]   # knob: clean -> destroyed -> clean
    save('3-knob-sweep.mp3',crush(x,48000*(1500/48000)**k,16-12*k**.6),x)
    t=np.arange(FS)/FS; sn=np.stack([.5*np.sin(2*np.pi*1000*t)]*2,1); c=crush(sn,6000,5)
    print('levels used',len(np.unique(c)),'hold changes/s',(np.diff(c[:,0])!=0).sum(),'clean setting error',np.abs(crush(x,48000,16)-x).max())
