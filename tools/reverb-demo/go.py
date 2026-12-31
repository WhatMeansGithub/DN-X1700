import sys; sys.path.insert(0,__import__('os').path.dirname(__import__('os').path.abspath(__file__)))
from mk import *
import os
out='/mnt/project-files/reverb-demo/'; os.makedirs(out,exist_ok=True)
def save(name,y):
    y=y*(.89/np.abs(y).max()); y.astype('<f4').tofile('t.f32')
    subprocess.run(['ffmpeg','-v','error','-y','-f','f32le','-ar','48000','-ac','2','-i','t.f32','-b:a','320k',out+name],check=True)
    print(name,round(len(y)/FS,1),'s rms',round(20*np.log10(rms(y)),1))
full=dry(8,12.5)
def lev(w,x,db=-9): return w*rms(x[:8*FS])/rms(w[:8*FS])*10**(db/20)
A=full+lev(run('stock',full),full); B=full+lev(run('hall',full),full)
save('1-dry.mp3',full); save('2-stock-reverb.mp3',A); save('3-new-reverb.mp3',B)
chord=dry(8,16,'s'); save('4-shimmer.mp3',chord+lev(run('shimmer',chord),chord,-3))
fc=dry(4,16,'s'); w=run('freeze',fc)
lv=[round(20*np.log10(rms(w[t*FS:(t+1)*FS])+1e-12),1) for t in range(16)]; print('freeze wet dB per second',lv)
dr=dry(12,16,'kc'); dr[:4*FS]=0
save('5-freeze.mp3',fc+dr*.6+w*rms(fc[:4*FS])/rms(w[5*FS:11*FS])*.8)
# stability + low end
n=rng.standard_normal((60*FS,2))*.1; n[20*FS:]=0
for m in('hall','shimmer'):
    w=run(m,n); print(m,'dB at 5,15,19,22,30,59s',[round(20*np.log10(rms(w[t*FS:(t+1)*FS])+1e-12),1) for t in(5,15,19,22,30,59)],'finite',np.isfinite(w).all())
def low(w): 
    S=np.abs(np.fft.rfft(w[:,0]))**2; f=np.fft.rfftfreq(len(w),1/FS); return round(10*np.log10(S[(f>30)&(f<100)].sum()/S.sum()),1)
print('share of tail energy 30-100Hz, stock/new',low(run('stock',full)),low(run('hall',full)))
