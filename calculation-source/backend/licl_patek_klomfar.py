# [LD] Pátek와 Klomfar(2008)의 LiCl 수용액 기액평형 물성식이다. 용액의 온도와 조성에 따라 평형 수증기압과 비엔탈피를 계산한다.
# [LD] 외부 호출에서는 용액온도(°C)와 LiCl 질량분율을 입력한다. 몰 기준의 내부 계산에서는 K, Pa, 몰분율을 사용한다.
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

# [LD] R은 기체상수[J/(mol·K)], TC와 PC는 물의 임계온도(K)와 임계압력(Pa)이다. MW와 MS는 물과 LiCl의 몰질량(kg/mol)이다.
R = 8.31451
TC = 647.096
PC = 22.064e6
MW = .018015268
# [LD] 질량분율과 몰분율을 환산할 때에는 아래 NIST 자료의 LiCl 몰질량 42.394 g/mol을 적용한다.
MS = .042394  # https://webbook.nist.gov/cgi/cbook.cgi?ID=7447-41-8
T_MIN = 273.15
T_MAX = 400.0

# [LD] 문헌 Table 1에 제시된 물의 액상 및 기상 계수이다. 지수 n, m과 계수 a를 한 묶음으로 저장한다.
# Table 1: (n, m, a), starting at index 2; indices 0/1 separate.
LIQUID = ((1,0,-9.18938),(0,0,-83.3307),(-1,0,184.228),
          (-2,0,-170.534),(-3,0,105.457),(-4,0,-29.4856),
          (1,1,.196926),(0,1,-.868008),(-1,1,2.25497),
          (-2,1,-2.60177),(-3,1,1.17349))
VAPOR = ((1,0,6.68909),(0,0,-8.78439),(-3,0,-.0518911),
         (6,1,-.625248),(7,1,.507144),(8,1,-.124364),(15,3,-.449013))
# [LD] Table 8의 용액 항은 온도와 압력 외에 LiCl 몰분율 x에 따라 달라진다. 조성 항의 지수는 k/2이다.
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


# [LD] 함수의 입력 한계를 확인한다. 이 조건을 만족하는 것만으로 용액의 결정화 여부를 판단할 수 없다.
def _state(t, p, x=0.):
    for name,value in (("temperature",t),("pressure",p),("mole fraction",x)):
        _finite(name,value)
    if not T_MIN <= t <= T_MAX or not 0 <= x <= .3:
        raise ValueError("Patek-Klomfar supported range: 273.15-400 K, 0<=x<=0.3")
    if not 0 < p <= 250000:
        raise ValueError("Pressure must be positive and <=250 kPa for this VLE implementation")


# [LD] 각 열역학량은 몰 기준으로 저장한다. 아래 질량 기준 함수에서 혼합물의 몰질량으로 환산한다.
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


# [LD] 물의 상에 따라 계수를 선택하고 τ = TC/T, π = p/PC를 사용한다. 깁스 자유에너지와 그 미분으로 열역학량을 구한다.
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


# [LD] 용액의 몰 기준 열역학량을 계산한다. x가 0이면 순수한 물의 액상 물성을 사용한다.
def solution_molar(t, p, x):
    _state(t,p,x)
    water=water_molar(t,p)
    if x == 0:
        return water
    # [LD] z는 염과 물의 몰수 비의 제곱근이다. 계수표의 z 거듭제곱과 온도·압력 항을 함께 합산한다.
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
    # [LD] muw는 용액 중 물의 화학퍼텐셜(J/mol)이다. 기액평형에서는 이 값이 수증기 중 물의 화학퍼텐셜과 같다.
    muw=water.chemical_water_j_mol-R*t*x/(1-x)*(2+sum_k)
    mus=R*t*(math.fsum(v for n,m,k,v in values if k==0)+2*ideal
             +math.fsum((1+k/2)*v for n,m,k,v in values if k>0))
    dilution=-R*t*x/(1-x)*math.fsum(n*k/2*v for n,m,k,v in values)
    log_gamma=.5*math.fsum((1+k/2)*v for n,m,k,v in values if k>0)
    return MolarState(g,h,s,cp,volume,muw,mus,dilution,1+.5*sum_k,log_gamma)


# [LD] 동일한 온도와 몰분율에서 구한 평형압력은 재사용한다. 온도나 농도가 달라지면 해당 상태의 압력을 다시 구한다.
@lru_cache(maxsize=32768)
def equilibrium_pressure_pa(t, x):
    """Eq.34 fixed-point iteration; checks chemical-potential equality."""
    # [LD] 초깃값 1,000 Pa에서 반복계산을 시작한다. 실제 평형 수증기압은 아래 수렴조건을 만족하는 압력이다.
    _state(t,1000.,x)
    p=1000.
    for _ in range(100):
        liquid=solution_molar(t,p,x)
        vapor=water_molar(t,p,"vapor")
        # [LD] 문헌 식(34)에 따라 두 상에서 물의 화학퍼텐셜 차를 RT로 나누어 압력의 자연로그를 갱신한다.
        log_next=math.log(p)+(liquid.chemical_water_j_mol-vapor.chemical_water_j_mol)/(R*t)
        next_p=math.exp(log_next)
        _state(t,next_p,x)
        # [LD] 연속한 두 압력값의 차를 기준으로 수렴을 판정한다. 100회 이내에 수렴하지 않으면 오류를 알린다.
        if abs(next_p-p) < 1e-8*max(1.,p):
            return next_p
        p=next_p
    raise ValueError("LiCl vapor-liquid equilibrium pressure did not converge")


# [LD] 여기서 w는 용액의 LiCl 질량분율이다. 공기 절대습도 기호와 구별한다. 예를 들어 38 wt%의 입력값은 0.38이다.
def mass_to_mole_fraction(w):
    _finite("mass fraction",w)
    if not 0 <= w <= .5:
        raise ValueError("LiCl mass fraction must be in [0,0.5]; no extrapolation")
    # [LD] 용액 1 kg을 기준으로 LiCl 몰수를 물과 LiCl의 총 몰수로 나누어 몰분율을 구한다.
    return (w/MS)/(w/MS+(1-w)/MW)


def mole_to_mass_fraction(x):
    _finite("mole fraction",x)
    if not 0 <= x <= .3:
        raise ValueError("LiCl mole fraction must be in [0,0.3]")
    return x*MS/(x*MS+(1-x)*MW)


# [LD] 질량분율과 섭씨온도를 몰분율과 절대온도로 바꾸고 해당 평형압력에서 용액의 물성을 계산한다.
@lru_cache(maxsize=32768)
def _mass_state(w, t_c):
    _finite("temperature",t_c)
    x=mass_to_mole_fraction(w)
    t=t_c+273.15
    p=equilibrium_pressure_pa(t,x)
    return solution_molar(t,p,x),x*MS+(1-x)*MW,p


# [LD] 몰 비엔탈피(J/mol)를 혼합물 몰질량(kg/mol)으로 나눈 뒤 1,000으로 나누면 용액 비엔탈피(kJ/kg)이다.
def enthalpy_kj_kg(w,t_c):
    state,molar_mass,p=_mass_state(w,t_c)
    return state.enthalpy_j_mol/molar_mass/1000


# [LD] 정압비열의 단위는 kJ/(kg·K)이다. 기액평형을 유지하며 온도와 압력이 함께 변할 때의 비엔탈피 변화율과 구별한다.
def cp_kj_kg_k(w,t_c):
    """Isobaric heat capacity, not the total derivative along the VLE curve."""
    state,molar_mass,p=_mass_state(w,t_c)
    return state.cp_j_mol_k/molar_mass/1000


def density_kg_m3(w,t_c):
    state,molar_mass,p=_mass_state(w,t_c)
    return molar_mass/state.volume_m3_mol


# [LD] 내부 압력 단위인 Pa에서 외조기 해석의 압력 단위인 kPa로 환산한다.
def pressure_kpa(w,t_c):
    return _mass_state(w,t_c)[2]/1000


# [LD] 공기의 전압과 용액의 평형 수증기압은 모두 kPa이다. 평형 절대습도는 수증기 질량을 건공기 질량으로 나눈 값(kg/kgDA)이다.
def equilibrium_humidity(w,t_c,total_pressure_kpa):
    _finite("total pressure",total_pressure_kpa)
    p=pressure_kpa(w,t_c)
    if not 0 < p < total_pressure_kpa:
        raise ValueError("Equilibrium vapor pressure must be below total pressure")
    return .621945*p/(total_pressure_kpa-p)


# [LD] 주어진 용액 비엔탈피(kJ/kg)와 LiCl 질량분율로 용액온도(°C)를 역산한다. 앞에서 사용한 물성식으로 값이 일치하는지 확인한다.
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
        # [LD] 정압비열을 이용해 다음 온도를 추정한다. 추정값이 허용 구간을 벗어나면 그 구간의 중간값을 사용한다.
        candidate=t-error/cp_kj_kg_k(w,t)
        t=candidate if low<candidate<high else (low+high)/2
    raise ValueError("LiCl inverse enthalpy did not converge")
