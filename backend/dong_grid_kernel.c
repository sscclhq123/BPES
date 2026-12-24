/* Exact scalar translation of dong_regenerator.py for the PK interpolation table.
 * C99, double precision, no fast-math, no state/epsilon clipping. No new closure.
 * See Dong2019 Eqs19-23 and the reference Python solver for model assumptions.
 */
#include <math.h>
#define NT 255
#define NX 501
#define MAXGRID 120

static double hv(const double *h, int i, int j, double f) {
    return (1-f)*h[i*NT+j]+f*h[(i+1)*NT+j];
}
static int row(double x, int *i, double *f) {
    if (!isfinite(x) || x<=0 || x>.5) return 2;
    *i=(int)floor(x*1000); if (*i>=500) *i=499;
    *f=x*1000-*i; return 0;
}
static int val(const double *a, const double *ts, double x, double t, double *v) {
    int i,j; double f,g;
    if (row(x,&i,&f) || !isfinite(t) || t<0 || t>126.85) return 2;
    j=(int)floor(t*2); if(j>253) j=253;
    g=(t-ts[j])/(ts[j+1]-ts[j]);
    *v=(1-g)*hv(a,i,j,f)+g*hv(a,i,j+1,f); return 0;
}
static int inv(const double *h, const double *ts, double x, double v, double *t) {
    int i,lo=0,hi=254; double f,a,b;
    if(row(x,&i,&f) || !isfinite(v)) return 2;
    if(v<hv(h,i,lo,f) || v>hv(h,i,hi,f)) return 2;
    while(hi-lo>1) {int m=(lo+hi)/2; if(hv(h,i,m,f)>v) hi=m; else lo=m;}
    a=hv(h,i,lo,f); b=hv(h,i,hi,f);
    *t=ts[lo]+(v-a)/(b-a)*(ts[hi]-ts[lo]); return 0;
}
static double hair(double t,double w) {return 1.006*t+w*(2501+1.86*t);}
static int air(double t,double w,double p) {
    double ps=t>=0 ? .61121*exp((18.678-t/234.5)*t/(257.14+t))
                           : .61115*exp((23.036-t/333.7)*t/(279.82+t));
    if(!isfinite(t)||!isfinite(w)||w<0||t<=-273.15) return 3;
    return ps<p && w>.621945*ps/(p-ps)+1e-10 ? 1 : 0;
}
/* Input: Ta,w,G,Ts,x,L,p,NTU. Outputs documented in dong_native.py. */
int saldop_dong(const double *a, int m, int n, const double *h,
                const double *pv, const double *ts, double *out) {
    double ta=a[0],w=a[1],g=a[2],t=a[3],x=a[4],l=a[5],p=a[6],ntu=a[7];
    double sf[MAXGRID],sh[MAXGRID],sx[MAXGRID];
    double ha0=hair(ta,w),hs0,ps,we0,gl=g/n,ll=l/m,salt=ll*x,k=ntu/m;
    double sumw=0,sumh=0,suml=0,sumsalt=0,sumenergy=0,rw=0,rs=0,re=0;
    if(m<1||m>MAXGRID||n<1||n>MAXGRID||g<=0||l<=0||p<=0||ntu<0||ntu>m) return 3;
    for(int i=0;i<8;i++) if(!isfinite(a[i])) return 3;
    int err=air(ta,w,p); if(err) return err;
    if(val(h,ts,x,t,&hs0)||val(pv,ts,x,t,&ps)||ps<=0||ps>=p) return 2;
    we0=.621945*ps/(p-ps); if((err=air(t,we0,p))) return err;
    for(int i=0;i<m;i++){sf[i]=ll;sh[i]=hs0;sx[i]=x;}
    for(int j=0;j<n;j++) {
        double wa=w,ha=ha0;
        for(int i=0;i<m;i++) {
            double ti,pr,eq,wn,hn,tn,dw,dh,ln,xn,hsn,tcheck;
            if(inv(h,ts,sx[i],sh[i],&ti)||val(pv,ts,sx[i],ti,&pr)||pr<=0||pr>=p) return 2;
            eq=.621945*pr/(p-pr); if((err=air(ti,eq,p))) return err;
            wn=wa+k*(eq-wa);hn=ha+k*(hair(ti,eq)-ha);
            tn=(hn-2501*wn)/(1.006+1.86*wn); if((err=air(tn,wn,p))) return err;
            dw=gl*(wn-wa);dh=gl*(hn-ha);ln=sf[i]-dw;
            if(!isfinite(ln)||ln<=salt) return 3;
            xn=salt/ln;hsn=(sf[i]*sh[i]-dh)/ln;
            if(inv(h,ts,xn,hsn,&tcheck)) return 2;
            rw=fmax(rw,fabs(sf[i]-ln-dw));rs=fmax(rs,fabs(sf[i]*sx[i]-ln*xn));
            re=fmax(re,fabs(sf[i]*sh[i]-ln*hsn-dh));
            sf[i]=ln;sh[i]=hsn;sx[i]=xn;wa=wn;ha=hn;
        }
        sumw+=wa;sumh+=ha;
    }
    double wo=sumw/n,ho=sumh/n,to=(ho-2501*wo)/(1.006+1.86*wo);
    if((err=air(to,wo,p))) return err;
    for(int i=0;i<m;i++){suml+=sf[i];sumsalt+=sf[i]*sx[i];sumenergy+=sf[i]*sh[i];}
    double xo=sumsalt/suml,hso=sumenergy/suml,tso,transfer=g*(wo-w),heat=g*(ho-ha0);
    if(inv(h,ts,xo,hso,&tso)) return 2;
    out[0]=to;out[1]=wo;out[2]=ho;out[3]=tso;out[4]=xo;out[5]=suml;out[6]=hso;
    out[7]=transfer;out[8]=heat;out[9]=we0;out[10]=fabs(we0-w)>1e-12?(wo-w)/(we0-w):NAN;
    out[11]=(l-suml)-transfer;out[12]=l*x-sumsalt;out[13]=(l*hs0-sumenergy)-heat;
    out[14]=rw;out[15]=rs;out[16]=re;
    return 0;
}
