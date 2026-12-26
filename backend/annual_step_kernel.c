/* One weather hour of solar_ld_engine._run_simulation, for the load-only study:
 * zero collector area, no TES heat, fixed on-state regenerator flows.
 * Same statements in the same order as the Python loop; C99, no fast-math.
 * Absorber and regenerator operating points come from Python (abs/reg tables,
 * exact keys). Returns 0 done, 1 absorber point missing, 2 regenerator point
 * missing, 3 property domain, 4 nonpositive inventory, 5 non-regenerating state.
 */
#include <math.h>
#define NT 255
enum {SALT,WATER,TEMP,CYCLE,PROTECT,STEP,KEYXI,KEYREQ,ABSI,REGI,AUXON,ABSDUTY,NSTATE};
enum {DT,DTH,NSUB,NEEDED,WOA,HOA,AIR,XION,XITARGET,XISTOP,XIRESTART,RECOVERY,UA,AMBIENT,NCONST};
enum {AXI,AT,AFLOW,AABSORB,AWCONT,AWEQ,AFRAC,AMOUT,AXOUT,AHOUT,ALG,ATAIR,AWAIR,ALIMIT,NABS};
enum {RXI,RREQ,RDUTY,RCAP,RTARGET,RT,RAIR,RFLOW,RMOD,RDESORB,RMOUT,RXOUT,RHOUT,RWAIR,RWEQ,RENERGY,NREG};
enum {ABS_WATER,DES_WATER,ABS_COOL,REG_NEED,AUX,LATENT,REG_MDOT,REG_AIR,REG_MOD,REG_TEMP,REG_ACTIVE,
      PEAK_MOD,PEAK_AIR,PEAK_SOL,PEAK_RATE,XMIN,XMAX,TMIN,TMAX,ABS_LG,ABS_MDOT,ABS_TEMP,ABS_HEAT,REG_COOL,
      HX_RES,ABS_ACTIVE,SUPPLY_H,ABS_FRAC,ABS_LIMIT,RES_SOL,REQ_WATER,DEFICIT,MARGIN,TARGET_DEFICIT,
      PROTECTION,DONG_ACTIVE,DONG_HEAT,SALT_RES,WATER_RES,ENERGY_RES,
      A_ACT,A_POT,A_INV,A_OUT,R_ACT,R_POT,R_INV,R_OUT,NACC};

static double mx(double a,double b){return b>a?b:a;}  /* Python max/min order */
static double mn(double a,double b){return b<a?b:a;}

typedef struct {const double *a,*b; double x,f; int ready;} Rows;
static int rows(Rows *r,const double *h,double x){
    if(r->ready && r->x==x) return 0;
    if(!isfinite(x)||!(0<x&&x<=.5)) return 3;
    double f=x*1000; int low=(int)floor(f); if(low>499) low=499;
    r->a=h+low*NT; r->b=h+(low+1)*NT; r->f=f-low; r->x=x; r->ready=1; return 0;
}
static int enthalpy(Rows *r,const double *h,const double *ts,double x,double t,double *out){
    double left,right; int j;
    if(rows(r,h,x)||!(0<=t&&t<=126.85)) return 3;
    j=(int)(t*2); if(j>253) j=253;
    if(t>=ts[NT-1]){left=r->a[NT-1];right=r->b[NT-1];}
    else if(t==ts[j]){left=r->a[j];right=r->b[j];}
    else {double dt=ts[j+1]-ts[j],d=t-ts[j];
        left=(r->a[j+1]-r->a[j])/dt*d+r->a[j]; right=(r->b[j+1]-r->b[j])/dt*d+r->b[j];}
    *out=(1-r->f)*left+r->f*right; return 0;
}
static int temperature(Rows *r,const double *h,const double *ts,double v,double x,double *out){
    int lo=0,hi=NT-1; double g,f,h0,h1;
    if(rows(r,h,x)) return 3;
    f=r->f; g=1-f;
#define HV(j) (g*r->a[j]+f*r->b[j])
    if(!(HV(0)<=v&&v<=HV(NT-1))) return 3;
    if(v==HV(NT-1)){*out=ts[NT-1];return 0;}
    while(hi-lo>1){int m=(lo+hi)/2; if(HV(m)<=v) lo=m; else hi=m;}
    h0=HV(lo); if(v==h0){*out=ts[lo];return 0;}
    h1=HV(lo+1); *out=(ts[lo+1]-ts[lo])/(h1-h0)*(v-h0)+ts[lo]; return 0;
#undef HV
}
static void transfer(double *acc,double win,double wout,double weq,double air,double sec,double sign){
    double pot,act;
    if(sec<=0||air<=0) return;
    pot=sign*(weq-win); act=sign*(wout-win);
    if(!isfinite(pot)||!isfinite(act)||pot<=1e-9){acc[2]+=sec;return;}
    acc[0]+=air*sec*act; acc[1]+=air*sec*pot;
    if(act/pot<-1e-9||act/pot>1+1e-9) acc[3]+=sec;
}

int saldop_hour(double *s,const double *c,const double *h,const double *ts,
                const double *atab,int na,const double *rtab,int nr,double *onsec,double *acc){
    const double dt=c[DT],dth=c[DTH]; const int n=(int)c[NSUB];
    double salt=s[SALT],water=s[WATER],temp=s[TEMP]; int cycle=s[CYCLE]!=0,protect=s[PROTECT]!=0;
    int k=(int)s[STEP],ai=(int)s[ABSI],ri=(int)s[REGI],code=0; Rows r={0};
    for(;k<n;k++){
        /* Look up both operating points before changing any state or total. */
        double mass=salt+water,xi=salt/mass,h0,u0,absorbed=0,req=0,aduty=0,rduty=0,debt;
        double mabs=0,mreg=0,am=0,ah=h0=0,ax=xi,rm=0,rh=0,rx=xi; const double *a=0,*g=0; int abson,cyc=cycle,pro=protect,regon;
        if(enthalpy(&r,h,ts,xi,temp,&h0)){code=3;break;}
        ah=h0; rh=h0; u0=mass*h0;
        if(xi<=c[XION]+1e-12) cyc=1; else if(xi>=c[XITARGET]-1e-12) cyc=0;
        if(xi<=c[XISTOP]+1e-12) pro=1; else if(xi>=mn(c[XIRESTART],c[XITARGET])-1e-12) pro=0;
        abson=c[NEEDED]!=0&&!pro; cyc=cyc||abson;
        if(abson){
            if(!(ai>=0&&ai<na&&atab[ai*NABS+AXI]==xi)) for(ai=na-1;ai>=0&&atab[ai*NABS+AXI]!=xi;ai--);
            if(ai<0){s[KEYXI]=xi;code=1;break;}
            a=atab+ai*NABS;
            aduty=mn(1.,mx(salt*(1/c[XISTOP]-1)-water,0.)/mx(a[AABSORB]*dt,1e-12));
            absorbed=a[AABSORB]*aduty;
        }
        if(cyc){
            debt=mx(water-salt*(1/c[XITARGET]-1),0.);
            req=mx(absorbed+debt/(debt<=1e-5*(salt+water)?dt:mx(c[RECOVERY],dt)),0.);
            if(!(ri>=0&&ri<nr&&rtab[ri*NREG+RXI]==xi&&rtab[ri*NREG+RREQ]==req))
                for(ri=nr-1;ri>=0&&!(rtab[ri*NREG+RXI]==xi&&rtab[ri*NREG+RREQ]==req);ri--);
            if(ri<0){s[KEYXI]=xi;s[KEYREQ]=req;code=2;break;}
            g=rtab+ri*NREG;
        }
        cycle=cyc; protect=pro;
        if(abson){
            double hin,sec=dt*aduty;
            transfer(acc+A_ACT,c[WOA],a[AWCONT],a[AWEQ],c[AIR]*a[AFRAC],sec,-1);
            if(enthalpy(&r,h,ts,xi,a[AT],&hin)){code=3;break;}
            mabs=a[AFLOW]*aduty;
            am=a[AMOUT]*aduty; ax=a[AXOUT]; ah=a[AHOUT];
            acc[ABS_WATER]+=absorbed*dt;
            acc[ABS_COOL]+=mabs*mx(h0-hin,0)*1000*dth/1000;
            acc[ABS_HEAT]+=mabs*mx(hin-h0,0)*dth;
            acc[ABS_LG]+=a[ALG]*dt*aduty; acc[ABS_MDOT]+=mabs*dt;
            acc[ABS_TEMP]+=a[AT]*dt*aduty; acc[ABS_ACTIVE]+=dt*aduty;
            acc[SUPPLY_H]+=(1.006*a[ATAIR]+a[AWAIR]*(2501+1.86*a[ATAIR])-c[HOA])*dt*aduty;
            acc[ABS_FRAC]+=a[AFRAC]*dt*aduty; acc[ABS_LIMIT]+=a[ALIMIT]*dt*aduty;
            acc[PROTECTION]+=(1-aduty)*dt; s[ABSDUTY]=aduty; s[ABSI]=ai;
        } else if(c[NEEDED]!=0) acc[PROTECTION]+=dt;
        regon=cycle;
        if(regon){
            double hreg,cap;
            acc[REQ_WATER]+=req*dt;
            if(req>g[RCAP]+1e-9) acc[DEFICIT]+=dt;
            acc[MARGIN]+=(g[RTARGET]-absorbed)*dt;
            if(absorbed>g[RTARGET]+1e-9) acc[TARGET_DEFICIT]+=dt;
            if(enthalpy(&r,h,ts,xi,g[RT],&hreg)){code=3;break;}
            cap=mx(water-salt*(1/c[XITARGET]-1),0); if(abson) cap+=absorbed*dt; cap=cap/dt;
            if(cap<=1e-10||g[RFLOW]<=1e-10||g[RDUTY]<=0) regon=0;
            else {
                double need,air,mod=g[RMOD],d=g[RDESORB],aux;
                if(d<=0){code=5;break;}
                rduty=mn(mn(1.,req/mx(d,1e-12)),cap/mx(d,1e-12));
                mreg=g[RFLOW]; air=g[RAIR]; need=mreg*mx(hreg-h0,0.)*1000; aux=mx(need-0.,0);
                rm=g[RMOUT]*rduty; rx=g[RXOUT]; rh=g[RHOUT];
                acc[PEAK_MOD]=mx(acc[PEAK_MOD],mod); acc[PEAK_AIR]=mx(acc[PEAK_AIR],air);
                acc[PEAK_SOL]=mx(acc[PEAK_SOL],mreg); acc[PEAK_RATE]=mx(acc[PEAK_RATE],d);
                onsec[(int)mod]+=dt*rduty;
                transfer(acc+R_ACT,c[WOA],g[RWAIR],g[RWEQ],air,dt*rduty,1);
                mreg*=rduty; air*=rduty; need*=rduty; aux*=rduty;
                acc[DES_WATER]+=d*rduty*dt; acc[REG_NEED]+=need*dth/1000;
                acc[REG_COOL]+=mreg*mx(h0-hreg,0)*dth;
                acc[HX_RES]+=(need-0.-aux)*dth/1000; acc[AUX]+=aux*dth/1000;
                acc[LATENT]+=d*rduty*mx(2501-2.361*g[RT],0)*1000*dth/1000;
                acc[REG_MDOT]+=mreg*dt; acc[REG_AIR]+=air*dt; acc[REG_MOD]+=mod*dt*rduty;
                acc[REG_TEMP]+=g[RT]*dt*rduty; acc[REG_ACTIVE]+=dt*rduty;
                acc[DONG_ACTIVE]+=dt*rduty; acc[DONG_HEAT]+=need*dth/1000;
                acc[ENERGY_RES]=mx(acc[ENERGY_RES],fabs(g[RENERGY]));
                if(aux>1e-6) s[AUXON]=1; s[REGI]=ri;
            }
        }
        {
            double sin=am*ax+rm*rx,win=am*(1-ax)+rm*(1-rx),sout=(mabs+mreg)*xi,wout=(mabs+mreg)*(1-xi);
            double salt1,water1,gone=regon?g[RDESORB]*rduty:0.,u,loss,mass1,xi1,h1,t1,hc;
            if(salt+(sin-sout)*dt<=0||water+(win-wout)*dt<=0){code=4;break;}
            salt1=mx(salt+(sin-sout)*dt,1e-9); water1=mx(water+(win-wout)*dt,1e-9);
            acc[SALT_RES]=mx(acc[SALT_RES],fabs(salt1-salt));
            acc[WATER_RES]=mx(acc[WATER_RES],fabs(water1-water-(absorbed-gone)*dt));
            u=u0+(am*ah+rm*rh-(mabs+mreg)*h0)*dt;
            loss=c[UA]*(temp-c[AMBIENT])*dt/1000;
            mass1=salt1+water1; xi1=salt1/mass1; h1=(u-loss)/mass1;
            if(temperature(&r,h,ts,h1,xi1,&t1)||enthalpy(&r,h,ts,xi1,t1,&hc)){code=3;break;}
            salt=salt1; water=water1; temp=t1;
            acc[XMIN]=mn(acc[XMIN],xi1); acc[XMAX]=mx(acc[XMAX],xi1);
            acc[TMIN]=mn(acc[TMIN],t1); acc[TMAX]=mx(acc[TMAX],t1);
            acc[RES_SOL]+=mass1*hc-(u-loss);
        }
    }
    s[SALT]=salt; s[WATER]=water; s[TEMP]=temp; s[CYCLE]=cycle; s[PROTECT]=protect; s[STEP]=k;
    return code;
}