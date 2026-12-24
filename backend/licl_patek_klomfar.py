"""LiCl/H2O Gibbs formulation: Patek & Klomfar (2008).

doi:10.1016/j.ijrefrig.2007.05.003; Tables 1,8; Eqs. 13,17-26,34,37-41.
Molar API: kelvin, pascal, mole fraction, J/mol. Mass API: Celsius,
LiCl mass fraction, kJ/kg solution. No empirical regeneration rate is used.

The supplied PDF prints M_LiCl=0.04932 kg/mol. This conflicts with NIST's
42.394 g/mol (CAS 7447-41-8); mass conversion explicitly uses 0.042394.
Table 3/9 checks are molar and independent of this correction.
The formulation is for VLE. No crystallization boundary or compressed-liquid
validation is provided here. Domain checks are not a solubility guarantee.
"""
from dataclasses import dataclass
from functools import lru_cache
import math

R = 8.31451
TC = 647.096
PC = 22.064e6
MW = .018015268
MS = .042394  # https://webbook.nist.gov/cgi/cbook.cgi?ID=7447-41-8
T_MIN = 273.15
T_MAX = 400.0

# Table 1: (n, m, a), starting at index 2; indices 0/1 separate.
LIQUID = ((1,0,-9.18938),(0,0,-83.3307),(-1,0,184.228),
          (-2,0,-170.534),(-3,0,105.457),(-4,0,-29.4856),
          (1,1,.196926),(0,1,-.868008),(-1,1,2.25497),
          (-2,1,-2.60177),(-3,1,1.17349))
VAPOR = ((1,0,6.68909),(0,0,-8.78439),(-3,0,-.0518911),
         (6,1,-.625248),(7,1,.507144),(8,1,-.124364),(15,3,-.449013))
# Table 8: (n, m, k, a). Composition term is (x/(1-x))**(k/2).
SOLUTION = ((0,0,0,12.0915),(1,0,0,-7.05750),(2,0,0,1.87439),
            (3,0,0,-.173372),(0,1,0,-.577828),(1,1,0,.652315),
            (2,1,0,-.145691),(0,0,1,-10.1324),(1,0,2,28.6194),
            (2,0,3,-31.6725),(0,0,4,-37.8901),(2,0,4,52.9680),
            (3,0,6,3.37911),(2,0,7,-98.9664),(0,0,10,601.495),
            (0,0,11,-671.921),(2,0,11,342.347),(2,0,12,-290.822),
            (1,1,1,-.134713),(2,1,1,.0868565),(0,1,2,1.08902),
            (1,1,2,-.820282),(2,1,2,.126456))


def _finite(name, value):
    if isinstance(value, bool) or not math.isfinite(value):
        raise ValueError(f"{name} must be finite")


def _state(t, p, x=0.):
    for name,value in (("temperature",t),("pressure",p),("mole fraction",x)):
        _finite(name,value)
    if not T_MIN <= t <= T_MAX or not 0 <= x <= .3:
        raise ValueError("Patek-Klomfar supported range: 273.15-400 K, 0<=x<=0.3")
    if not 0 < p <= 250000:
        raise ValueError("Pressure must be positive and <=250 kPa for this VLE implementation")


@dataclass(frozen=True)
class MolarState:
    gibbs_j_mol: float
    enthalpy_j_mol: float
    entropy_j_mol_k: float
    cp_j_mol_k: float
    volume_m3_mol: float
    chemical_water_j_mol: float
    chemical_salt_j_mol: float | None = None
    dilution_enthalpy_j_mol: float = 0.
    osmotic_coefficient: float = 1.
    log_activity_coefficient: float = 0.

    @property
    def density_mol_m3(self):
        return 1 / self.volume_m3_mol


def water_molar(t, p, phase="liquid"):
    _state(t,p)
    if phase not in ("liquid","vapor"):
        raise ValueError("phase must be liquid or vapor")
    terms,a0,a1 = (LIQUID,0.,58.8137) if phase == "liquid" else (VAPOR,1.,3.98432)
    tau,pi = TC/t,p/PC
    values=[(n,m,a*tau**n*pi**m) for n,m,a in terms]
    g=R*t*(a0*math.log(pi)+a1*math.log(tau)+math.fsum(v for n,m,v in values))
    h=R*t*(a1+math.fsum(n*v for n,m,v in values))
    s=R*(-a0*math.log(pi)+a1*(1-math.log(tau))+math.fsum((n-1)*v for n,m,v in values))
    cp=R*(a1-math.fsum(n*(n-1)*v for n,m,v in values))
    volume=R*t/p*(a0+math.fsum(m*v for n,m,v in values))
    return MolarState(g,h,s,cp,volume,g)


def solution_molar(t, p, x):
    _state(t,p,x)
    water=water_molar(t,p)
    if x == 0:
        return water
    tau,pi,z = TC/t,p/PC,math.sqrt(x/(1-x))
    values=[(n,m,k,a*tau**n*pi**m*z**k) for n,m,k,a in SOLUTION]
    total=math.fsum(v for n,m,k,v in values)
    sum_n=math.fsum(n*v for n,m,k,v in values)
    sum_k=math.fsum(k/2*v for n,m,k,v in values)
    ideal=math.log(x/(1-x))
    g=(1-x)*water.gibbs_j_mol+x*R*t*(2*(ideal-1)+total)
    h=(1-x)*water.enthalpy_j_mol+x*R*t*sum_n
    s=(1-x)*water.entropy_j_mol_k-x*R*(2*(ideal-1)-math.fsum((n-1)*v for n,m,k,v in values))
    cp=(1-x)*water.cp_j_mol_k-x*R*math.fsum(n*(n-1)*v for n,m,k,v in values)
    volume=(1-x)*water.volume_m3_mol+x*R*t/p*math.fsum(m*v for n,m,k,v in values)
    muw=water.chemical_water_j_mol-R*t*x/(1-x)*(2+sum_k)
    mus=R*t*(math.fsum(v for n,m,k,v in values if k==0)+2*ideal
             +math.fsum((1+k/2)*v for n,m,k,v in values if k>0))
    dilution=-R*t*x/(1-x)*math.fsum(n*k/2*v for n,m,k,v in values)
    log_gamma=.5*math.fsum((1+k/2)*v for n,m,k,v in values if k>0)
    return MolarState(g,h,s,cp,volume,muw,mus,dilution,1+.5*sum_k,log_gamma)


@lru_cache(maxsize=32768)
def equilibrium_pressure_pa(t, x):
    """Eq.34 fixed-point iteration; checks chemical-potential equality."""
    _state(t,1000.,x)
    p=1000.
    for _ in range(100):
        liquid=solution_molar(t,p,x)
        vapor=water_molar(t,p,"vapor")
        log_next=math.log(p)+(liquid.chemical_water_j_mol-vapor.chemical_water_j_mol)/(R*t)
        next_p=math.exp(log_next)
        _state(t,next_p,x)
        if abs(next_p-p) < 1e-8*max(1.,p):
            return next_p
        p=next_p
    raise ValueError("LiCl vapor-liquid equilibrium pressure did not converge")


def mass_to_mole_fraction(w):
    _finite("mass fraction",w)
    if not 0 <= w <= .5:
        raise ValueError("LiCl mass fraction must be in [0,0.5]; no extrapolation")
    return (w/MS)/(w/MS+(1-w)/MW)


def mole_to_mass_fraction(x):
    _finite("mole fraction",x)
    if not 0 <= x <= .3:
        raise ValueError("LiCl mole fraction must be in [0,0.3]")
    return x*MS/(x*MS+(1-x)*MW)


@lru_cache(maxsize=32768)
def _mass_state(w, t_c):
    _finite("temperature",t_c)
    x=mass_to_mole_fraction(w)
    t=t_c+273.15
    p=equilibrium_pressure_pa(t,x)
    return solution_molar(t,p,x),x*MS+(1-x)*MW,p


def enthalpy_kj_kg(w,t_c):
    state,molar_mass,p=_mass_state(w,t_c)
    return state.enthalpy_j_mol/molar_mass/1000


def cp_kj_kg_k(w,t_c):
    """Isobaric heat capacity, not the total derivative along the VLE curve."""
    state,molar_mass,p=_mass_state(w,t_c)
    return state.cp_j_mol_k/molar_mass/1000


def density_kg_m3(w,t_c):
    state,molar_mass,p=_mass_state(w,t_c)
    return molar_mass/state.volume_m3_mol


def pressure_kpa(w,t_c):
    return _mass_state(w,t_c)[2]/1000


def equilibrium_humidity(w,t_c,total_pressure_kpa):
    _finite("total pressure",total_pressure_kpa)
    p=pressure_kpa(w,t_c)
    if not 0 < p < total_pressure_kpa:
        raise ValueError("Equilibrium vapor pressure must be below total pressure")
    return .621945*p/(total_pressure_kpa-p)


def temperature_from_enthalpy(h,w):
    """Invert the same VLE enthalpy, never use the legacy linear inverse."""
    _finite("enthalpy",h)
    low,high=T_MIN-273.15,T_MAX-273.15
    hl,hh=enthalpy_kj_kg(w,low),enthalpy_kj_kg(w,high)
    if not hl <= h <= hh:
        raise ValueError("Enthalpy requires temperature outside the supported range")
    t=low+(high-low)*(h-hl)/(hh-hl)
    for _ in range(40):
        error=enthalpy_kj_kg(w,t)-h
        if abs(error) <= 1e-9:
            return t
        if error>0:high=t
        else:low=t
        candidate=t-error/cp_kj_kg_k(w,t)
        t=candidate if low<candidate<high else (low+high)/2
    raise ValueError("LiCl inverse enthalpy did not converge")
