// Offline demo, 48 kHz stereo float. usage: rev MODE in.f32 out.f32  (MODE: stock hall shimmer freeze)
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#define FS 48000
#define N 65536
#define M (N-1)
typedef struct{float d[N];int w;}Dl;
static void put(Dl*l,float x){l->d[l->w&M]=x;l->w++;}
static float at(Dl*l,int n){return l->d[(l->w-n)&M];}          // n>=1: sample written n writes ago
static float hrm(Dl*l,float t){int i=(int)t;float f=t-i,a=at(l,i-1),b=at(l,i),c=at(l,i+1),d=at(l,i+2);
 float c1=.5f*(c-a),c2=a-2.5f*b+2*c-.5f*d,c3=.5f*(d-a)+1.5f*(b-c);return((c3*f+c2)*f+c1)*f+b;}
typedef struct{float b0,b1,b2,a1,a2,x1,x2,y1,y2;}Bq;
static void hp(Bq*q,float f,float Q){float w=2*M_PI*f/FS,c=cosf(w),a=sinf(w)/(2*Q),n=1+a;memset(q,0,sizeof*q);q->b0=q->b2=(1+c)/2/n;q->b1=-(1+c)/n;q->a1=-2*c/n;q->a2=(1-a)/n;}
static float bq(Bq*q,float x){float y=q->b0*x+q->b1*q->x1+q->b2*q->x2-q->a1*q->y1-q->a2*q->y2;q->x2=q->x1;q->x1=x;q->y2=q->y1;q->y1=y;return y;}
static int ms(float m){return(int)(m*FS/1000+.5f);}
// ---- model of the stock reverb, read from DSP 0x1002BC60 (one channel; L and R are identical and separate)
typedef struct{Dl l0,l1,c[4];float lo1,b1,lo2,b2;}St;
static float stock(St*s,float x,float t){
 static const float A[5]={50,57.04,67.16,87.35,103.31},wa[5]={.2,.1,.3,.2,.6},B[5]={100,103.02,111.1,119.18,131.18},wb[5]={.05,.1,.2,.4,.8},C[4]={40.5,46.5,56.5,70.5};
 float f1=2*sinf(M_PI*3000/FS),f2=2*sinf(M_PI*100/FS),d1=fminf(2,2/f1-f1/2),d2=2;
 s->lo1+=f1*s->b1;float h=x-d1*s->b1-s->lo1;s->b1+=f1*h;s->lo2+=f2*s->b2;float y=s->lo1-d2*s->b2-s->lo2;s->b2+=f2*y;
 float a=0,b=0,o=0;float w=y+.17f*at(&s->l0,ms(52.5))+.15f*at(&s->l0,ms(60.5));
 for(int i=0;i<5;i++)a+=wa[i]*at(&s->l0,ms(A[i]));
 for(int i=0;i<5;i++)b+=wb[i]*at(&s->l1,ms(B[i]));
 put(&s->l0,w);put(&s->l1,a);
 for(int i=0;i<4;i++){float g=-expf((i<2?-200:-250)/t),v=b+g*at(&s->c[i],ms(C[i]));put(&s->c[i],v);o+=v;}
 return .5f*a+.2f*o;}
// ---- new reverb
static Dl L[8],pre[2],ap[2][4],ps;static float lp[8],lfo[8],inlp[2],hs;static Bq h1[2],h2[2],hsh,hs2;
static void hall(float xl,float xr,float*ol,float*or,float rt,float damp,float shim,int frz,float ing){
 static const int D[8]={1487,1777,2081,2411,2777,3163,3547,3943},AP[2][4]={{229,173,613,449},{241,181,599,461}};
 static const float G[4]={.75,.75,.625,.625},R[8]={.31,.43,.37,.53,.29,.47,.41,.59};
 float in[2]={xl,xr},v[8];static float sh;static float ph;
 for(int c=0;c<2;c++){float x=bq(&h2[c],bq(&h1[c],in[c]));inlp[c]+=.72f*(x-inlp[c]);put(&pre[c],inlp[c]*ing+sh*shim);x=at(&pre[c],ms(12));
  for(int k=0;k<4;k++){float z=at(&ap[c][k],AP[c][k]),u=x-G[k]*z;put(&ap[c][k],u);x=z+G[k]*u;}in[c]=x;}
 for(int i=0;i<8;i++){lfo[i]+=R[i]/FS;if(lfo[i]>=1)lfo[i]-=1;float z=hrm(&L[i],D[i]+9*sinf(2*M_PI*lfo[i]+i));
  if(!frz){lp[i]+=damp*(z-lp[i]);z=lp[i]*powf(10,-3.f*D[i]/(FS*rt));}else lp[i]=z;v[i]=z;}
 float l=v[0]-v[2]+v[4]-v[6],r=v[1]-v[3]+v[5]-v[7];*ol=.38f*l;*or=.38f*r;
 for(int s=1;s<8;s*=2)for(int i=0;i<8;i++)if(!(i&s)){float a=v[i],b=v[i+s];v[i]=a+b;v[i+s]=a-b;}
 for(int i=0;i<8;i++)put(&L[i],v[i]*.35355339f+((i&1)?in[1]:in[0])*((i&2)?-.5f:.5f));
 if(shim>0){put(&ps,.5f*(l+r));const int W=4096;ph+=1.f/W;if(ph>=1)ph-=1;float p2=ph+.5f;if(p2>=1)p2-=1;      // octave up: two heads, the delay shrinks 1 sample per sample
  float a=hrm(&ps,4+W*(1-ph)),b=hrm(&ps,4+W*(1-p2)),wa=sinf(M_PI*ph),wb=sinf(M_PI*p2);float s=bq(&hsh,a*wa*wa+b*wb*wb);hs+=.45f*(s-hs);sh=hs;}}
int main(int c,char**v){FILE*f=fopen(v[2],"rb"),*o=fopen(v[3],"wb");static St s[2];float x[2];long n=0;int m=v[1][0];
 for(int i=0;i<2;i++){hp(&h1[i],150,.541f);hp(&h2[i],150,1.307f);}hp(&hsh,300,.707f);
 while(fread(x,4,2,f)==2){float y[2];double t=(double)n/FS;
  if(!strcmp(v[1],"stock")){y[0]=stock(&s[0],x[0],1000);y[1]=stock(&s[1],x[1],1000);}
  else if(!strcmp(v[1],"hall"))hall(x[0],x[1],y,y+1,2.4,.55,0,0,1);
  else if(!strcmp(v[1],"shimmer"))hall(x[0],x[1],y,y+1,3.5,.6,.5,0,1);
  else{int z=t>4.0&&t<12.0;hall(x[0],x[1],y,y+1,2.4,.55,0,z,z?0:1);}
  fwrite(y,4,2,o);n++;}
 return 0;}
