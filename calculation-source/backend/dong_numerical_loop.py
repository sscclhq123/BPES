# [LD] 이 파일은 교차류 재생기 한 모듈의 계산을 연간 해석에 연결한다. 단일 격자 수지는 dong_regenerator.py에 있다.
# [LD] 물성표, 문헌 자료에 의한 계수 추정, 설계조건별 운전 제어의 순서로 읽으면 된다.
"""Dong (2019) crossflow regenerator, without Liu/Chung rate closures.

DOI 10.1016/j.ijrefrig.2019.03.037, Eqs.19-23, Le=1. The governing equations
are separate from system geometry, flow limits and transfer closure. Paper-plot
calibration below is an offline diagnostic and NEVER an operating default.
"""
from contextvars import ContextVar
from dataclasses import replace
from functools import lru_cache
import math

import numpy as np

from backend import licl_patek_klomfar as pk
from backend.dong_paper_reference import NOMINAL_AIR_FLOW_KG_S, EFFECTIVE_AREA_M2
from backend.dong_regenerator import solve_crossflow_regenerator, DongModelError

MODEL = "dong-numerical"
active_properties = ContextVar("dong_solution_properties", default=None)


# [LD] 각 격자에서 용액의 비엔탈피와 평형 수증기압을 조회하도록 Pátek·Klomfar 물성식의 계산값을 표로 만든다.
# [LD] 농도 x는 이 클래스에서 LiCl 질량분율이다. 물성식 내부의 몰분율 x와 구별한다.
class TabulatedProperties:
    """Piecewise-linear PK properties with a matching, exact table inverse.

    Lazy concentration rows avoid expensive Gibbs iterations in every grid cell.
    No extrapolation: 0..50 wt%, 0..126.85 C. This is not a crystallization test.
    Table accuracy must be compared with direct PK, separately from mesh error.
    """
    # [LD] 온도 간격은 0.5 K이고 마지막 구간만 126.5~126.85 °C이다. 질량분율 간격 0.001은 0.1 %p에 해당한다.
    temperatures = np.append(np.arange(0., 126.5 + .01, .5), 126.85)
    concentration_step = .001

    @staticmethod
    @lru_cache(maxsize=502)
    def row(index):
        # [LD] 필요한 농도 행만 계산한다. h는 kJ/kg(용액), p는 kPa이다. 온도에 따라 h가 증가해야 온도를 역산할 수 있다.
        x = index / 1000
        ts = TabulatedProperties.temperatures
        h = np.array([pk.enthalpy_kj_kg(x, float(t)) for t in ts])
        p = np.array([pk.pressure_kpa(x, float(t)) for t in ts])
        if not np.all(np.diff(h) > 0):
            raise ValueError("Nonmonotone PK enthalpy table")
        return h, p

    def rows(self, x):
        if not math.isfinite(x) or not 0 < x <= .5:
            raise ValueError("Dong LiCl properties require 0 < mass fraction <= 0.5")
        f = x * 1000
        low = min(int(math.floor(f)), 499)
        return self.row(low), self.row(low+1), f-low

    # [LD] 두 농도 행에서 각각 온도에 대해 선형 보간한 다음 농도 방향으로 보간한다. 표 밖의 상태는 계산하지 않는다.
    def value(self, x, t, column):
        if not math.isfinite(t) or not 0 <= t <= 126.85:
            raise ValueError("Dong LiCl properties require 0..126.85 C; no silent extrapolation")
        a,b,f = self.rows(x)
        return float((1-f)*np.interp(t,self.temperatures,a[column])
                     + f*np.interp(t,self.temperatures,b[column]))

    def enthalpy(self, x, t):
        return self.value(x,t,0)

    # [LD] 주어진 농도에서 같은 표의 h와 T를 거꾸로 조회하여 열수지로 갱신된 용액의 온도(°C)를 얻는다.
    def temperature(self, h, x):
        a,b,f = self.rows(x)
        hs = (1-f)*a[0]+f*b[0]
        if not math.isfinite(h) or not hs[0] <= h <= hs[-1]:
            raise ValueError("Tank/solution enthalpy outside PK temperature domain")
        return float(np.interp(h,hs,self.temperatures))

    # [LD] 용액과 평형인 공기의 절대습도(kg/kgDA)를 구한다. 공기의 전압 p와 용액의 평형 수증기압 vapor는 모두 kPa이다.
    def equilibrium(self,x,t,p):
        vapor = self.value(x,t,1)
        if not 0 < vapor < p:
            raise ValueError("Invalid LiCl equilibrium pressure")
        return .621945*vapor/(p-vapor)


PROPERTIES = TabulatedProperties()

# [LD] Dong et al.(2019)의 Fig. 10(a)~(c)에서 읽은 실험 기호의 근삿값이다. 각 시험의 원시 측정기록은 제공되지 않았다.
# [LD] PLOT_W_OUT은 kg/kgDA 단위이며 60 °C의 0.0236은 기존 판독값이다. 그림에서 읽는 위치에 따라 차이가 생길 수 있다.
# Fig.10(b), experimental triangles, read approximately to 0.1 g/kgDA.
# Table1 nominal inlet means are used because raw per-test inlet records are
# unavailable. Inlet uncertainty +/-1.4 g/kgDA exceeds plot reading precision.
# These are NOT fabricated raw measurements or an author-published NTU.
PLOT_T_C = (50.,60.,70.,80.,90.)
PLOT_W_OUT = (.0212,.0236,.0262,.0300,.0363)
PLOT_AIR_OUT_C = (37.6,38.2,39.4,41.5,43.2)
PLOT_SOLUTION_OUT_C = (46.4,53.2,57.0,61.7,65.4)
CALIBRATION_SOURCE = "Dong2019 Fig10(b) approximate digitization + Table1 nominal inlets"


# [LD] 문헌 시험조건을 재구성한다. 두 유체의 기준 질량유량은 각각 1.8 g/(m²·s)에 유효 접촉면적을 곱해 kg/s로 바꾼 값이다.
# [LD] dong_paper_reference.py에서 충전층 체적 0.70 × 0.35 × 0.35 m³과 평균 유효 비표면적 325 m²/m³을 사용한다.
def solve_unit(ta,w,temp,xi,ntu,cells,p=101.325):
    return solve_crossflow_regenerator(
        air_temperature_c=ta,air_humidity_ratio=w,
        air_mass_flow_kg_s=NOMINAL_AIR_FLOW_KG_S,
        solution_temperature_c=temp,solution_mass_fraction=xi,
        solution_mass_flow_kg_s=NOMINAL_AIR_FLOW_KG_S,
        pressure_kpa=p,ntu_m=ntu,air_cells=cells,solution_cells=cells,
        equilibrium_humidity=PROPERTIES.equilibrium,
        solution_enthalpy=PROPERTIES.enthalpy,
        solution_temperature_from_h=PROPERTIES.temperature,
    )


# [LD] 재생기 물질전달단위수 NTU_m을 추정하는 별도 계산이다. 기본 격자는 15 × 15이고 연간 계산의 격자는 별도로 지정한다.
@lru_cache(maxsize=8)
def calibration(cells=15):
    """Fit 50/70/90 C; reserve 60/80 C for humidity checks. Le remains one.

    Global scan plus golden-section local refinement; not fitted to the system
    load or to an intended effectiveness. Temperature outputs are never fitted.
    """
    # [LD] 50·70·90 °C의 출구 절대습도만 보정에 사용한다. 60·80 °C는 같은 장치에서 보정에 쓰지 않은 두 비교점이다.
    # [LD] Table 1의 대표 입구조건은 공기 31.9 °C, 절대습도 21.0 g/kgDA, 용액 농도 34.9 wt%이다.
    train=(0,2,4)
    def predictions(ntu):
        return [solve_unit(31.9,.021,t,.349,ntu,cells) for t in PLOT_T_C]
    # [LD] 계산값과 그림 판독값의 차를 g/kgDA로 환산한 뒤 세 온도에서의 평균제곱오차를 목적함수로 삼는다.
    def loss(ntu):
        return sum((1000*(solve_unit(31.9,.021,PLOT_T_C[i],.349,ntu,cells)
                           .air_outlet_humidity_ratio-PLOT_W_OUT[i]))**2 for i in train)/3
    # [LD] 먼저 33개 후보를 비교하고 최솟값 양쪽의 구간에서 황금분할 탐색으로 NTU_m을 정한다.
    xs=np.linspace(.005,2.,33)
    ys=[loss(float(x)) for x in xs]
    k=int(np.argmin(ys))
    if k in (0,len(xs)-1):
        raise ValueError("Dong plot NTU fit lies at search boundary; review required")
    lo,hi=float(xs[k-1]),float(xs[k+1])
    phi=(math.sqrt(5)-1)/2
    a,b=hi-phi*(hi-lo),lo+phi*(hi-lo)
    fa,fb=loss(a),loss(b)
    for _ in range(24):
        if fa<fb:
            hi,b,fb=b,a,fa
            a=hi-phi*(hi-lo);fa=loss(a)
        else:
            lo,a,fa=a,b,fb
            b=lo+phi*(hi-lo);fb=loss(b)
    ntu=(lo+hi)/2
    pred=predictions(ntu)
    # [LD] 잔차의 부호는 계산값에서 그림 판독값을 뺀 것이다. 이 비교로 다른 농도나 연간 시스템의 성능을 검증할 수는 없다.
    return dict(ntu=ntu,cells=cells,source=CALIBRATION_SOURCE,
        dataKind="digitized-figure-with-nominal-inlets",validated=False,
        trainingTemperaturesC=[50,70,90],holdoutTemperaturesC=[60,80],
        inletHumidityUncertaintyGKg=1.4,
        humidityResidualGKg=[1000*(v.air_outlet_humidity_ratio-w) for v,w in zip(pred,PLOT_W_OUT)],
        airTemperatureResidualC=[v.air_outlet_temperature_c-t for v,t in zip(pred,PLOT_AIR_OUT_C)],
        solutionTemperatureResidualC=[v.solution_outlet_temperature_c-t for v,t in zip(pred,PLOT_SOLUTION_OUT_C)])


def configure(config):
    """Select the numerical controller without replacing the physical device.

    Existing bounds describe the retained device/design, NOT the Dong test rig
    and NOT a claim that the entire numerical model is experimentally validated.
    """
    return replace(config,reg_capacity_auto_size=True,reg_flow_auto_control=True,
                   reg_vav_control=True,lg_ratio_reg_design=config.reg_fixed_lg)


# [LD] 여기서 모듈은 동일한 입구조건을 갖는 병렬 계산 단위이다. 모듈 수를 실제 장비 설치 대수로 해석하지 않는다.
class DongNumericalLoop:
    selected = staticmethod(lambda ta,w: True)

    def __init__(self, config):
        self.config=configure(config)
        if config.reg_installed_modules is not None and (
                isinstance(config.reg_installed_modules,bool)
                or not isinstance(config.reg_installed_modules,int)
                or config.reg_installed_modules < 1):
            raise ValueError('Installed Dong modules must be a positive integer')
        if (isinstance(config.reg_dong_cells,bool)
                or not isinstance(config.reg_dong_cells,int)
                or not 15 <= config.reg_dong_cells <= 120):
            raise ValueError("Dong grid must be an integer in 15..120")
        # [LD] 모듈당 건공기 질량유량 G(kg/s)와 액기비 L/G로 용액 질량유량 L(kg/s)을 정한다.
        from backend.solar_ld_engine import regeneration_air_domain
        self.air_min,self.nominal_air=regeneration_air_domain(self.config)
        self.nominal_solution=self.nominal_air*config.reg_fixed_lg
        # [LD] 충전층 체적(m³)과 기하학적 비표면적(m²/m³)의 곱은 충전재의 기하학적 표면적(m²)이다.
        dimensions=(config.reg_packing_length_m,config.reg_packing_width_m,config.reg_packing_height_m)
        if not all(math.isfinite(v) and v>0 for v in (*dimensions,config.reg_packing_specific_area_m2_m3)):
            raise ValueError('System packing dimensions and specific area must be positive')
        self.geometric_area=math.prod(dimensions)*config.reg_packing_specific_area_m2_m3
        if not 0 <= config.reg_temp_min_c <= config.reg_temp_max_c <= 126.85:
            raise ValueError('System temperature limits must be within the selected PK property domain')
        # [LD] 전달계수 K_m을 제공하면 젖은 면적과 곱하고, 기준 NTU_m을 제공하면 기준 건공기 질량유량과 곱한다.
        # [LD] 두 경로 모두 K_m A의 단위는 kgDA/s이다. 운전 중 이 값을 일정하게 두면 NTU_m = K_m A/G가 된다.
        km=config.reg_dong_km_kg_da_m2_s
        if config.reg_dong_ntu is not None and km is not None:
            raise ValueError('Specify system NTU or overall Km, not both')
        self.effective_area=None
        if km is not None:
            wet=config.reg_dong_wetted_fraction
            if (not math.isfinite(km) or km<=0 or wet is None
                    or not math.isfinite(wet) or not 0<wet<=1
                    or not isinstance(config.reg_dong_transfer_source,str)
                    or not config.reg_dong_transfer_source.strip()):
                raise ValueError('Overall Km requires positive value, wetted fraction (0,1], and source')
            self.effective_area=self.geometric_area*wet
            self.conductance=km*self.effective_area
            source=config.reg_dong_transfer_source
        elif config.reg_dong_ntu is not None:
            self.conductance=config.reg_dong_ntu*self.nominal_air
            source=config.reg_dong_transfer_source or 'explicit system reference NTU input'
        else:
            raise ValueError('우리 재생 모듈의 전달계수 입력이 필요합니다: dongKm + dongWettedFraction + dongTransferSource 또는 시스템 기준 dongNTU. Dong 실험장치의 NTU를 자동 대입하지 않습니다.')
        self.ntu=self.conductance/self.nominal_air
        if not math.isfinite(self.ntu) or not 0 < self.ntu <= config.reg_dong_cells:
            raise ValueError('System reference NTU must be positive and <= grid cells')
        # [LD] 실제 입력 출처는 appliedSource로 확인한다. dong_study_catalog.py의 논문 계산에는 그림으로 추정한 0.155187과 30 × 30 격자를 지정한다.
        # [LD] 아래 기본 설명의 자동 대입 금지는 호출자가 추정한 NTU_m을 직접 지정할 수 있다는 점과 구분해야 한다.
        self.calibration=dict(validated=False,appliedNTU=self.ntu,appliedCells=config.reg_dong_cells,
            appliedSource=source,dataKind='explicit-system-transfer-input',
            referenceAirKgS=self.nominal_air,referenceSolutionKgS=self.nominal_solution,
            packingDimensionsM=list(dimensions),geometricAreaM2=self.geometric_area,
            effectiveAreaM2=self.effective_area,conductanceKgS=self.conductance,
            flowLaw='constant supplied Km*A across flow; no unprovided state-dependence inferred')
        self.provenance=(f'Dong2019 Eqs19-23; Le=1; SALDOP module dimensions={dimensions}; '
            f'Gref={self.nominal_air},Lref={self.nominal_solution}kg/s; '
            f'Km*A={self.conductance}kg/s; source={source}; '
            f'PK2008 Gibbs VLE/enthalpy table; grid={config.reg_dong_cells}; '
            'constant supplied conductance assumption; no paper-plot NTU or Liu/Chung fallback')
        self.grid_calls=0
        self.rejected_candidates=0
        self._cached=lru_cache(maxsize=8192)(self._unit_uncached)

    # [LD] 동일한 입력조건으로 한 모듈을 해석한다. 가속 계산을 이용할 수 없을 때에는 파이썬 격자 수지식을 사용한다.
    def _unit_uncached(self,ta,w,temp,xi,air,solution):
        self.grid_calls+=1
        try:
            from backend.dong_native import solve
            v=solve(ta,w,air,temp,xi,solution,self.config.p_atm_kpa,
                    self.conductance/air,self.config.reg_dong_cells)
            if v is None:
                v=solve_crossflow_regenerator(air_temperature_c=ta,air_humidity_ratio=w,
                air_mass_flow_kg_s=air,solution_mass_flow_kg_s=solution,
                solution_temperature_c=temp,solution_mass_fraction=xi,
                pressure_kpa=self.config.p_atm_kpa,ntu_m=self.conductance/air,
                air_cells=self.config.reg_dong_cells,solution_cells=self.config.reg_dong_cells,
                equilibrium_humidity=PROPERTIES.equilibrium,
                solution_enthalpy=PROPERTIES.enthalpy,
                solution_temperature_from_h=PROPERTIES.temperature)
        # [LD] 과포화 상태에서는 응축수 수지를 풀 수 없어 해당 후보를 제외한다. 물성 계산 등 다른 오류는 그대로 보고한다.
        except DongModelError as error:
            if 'supersaturated air' not in str(error):
                raise  # Property/coding errors must not masquerade as insufficient capacity.
            self.rejected_candidates+=1
            return dict(modelValid=False,rejectionReason=str(error))
        # [LD] m_water_desorb는 한 모듈의 단위시간당 순 수분 방출량(kg/s)이다. 열수지 잔차의 단위는 kW이다.
        return dict(w_eq=v.inlet_equilibrium_humidity_ratio,eff=v.mass_transfer_effectiveness,
            T_air_out=v.air_outlet_temperature_c,w_air_out=v.air_outlet_humidity_ratio,
            m_water_desorb=v.water_transfer_kg_s,m_sol_out=v.solution_outlet_mass_flow_kg_s,
            xi_out=v.solution_outlet_mass_fraction,h_sol_out=v.solution_outlet_enthalpy_kj_kg,
            T_sol_out=v.solution_outlet_temperature_c,model=MODEL,ntu=self.conductance/air,
            water_balance_residual_kg_s=v.water_balance_residual_kg_s,
            salt_balance_residual_kg_s=v.salt_balance_residual_kg_s,
            energy_balance_residual_kw=v.energy_balance_residual_kw)

    def _unit(self,ta,w,temp,xi,air=None,solution=None):
        # Normalize only roundoff in the mass fraction, not weather or setpoints.
        # Error <=5e-14 fraction; avoid repeated grids for numerically equal tanks.
        return self._cached(float(ta),float(w),float(temp),round(float(xi),13),
                            self.nominal_air if air is None else float(air),
                            self.nominal_solution if solution is None else float(solution))

    # [LD] 가동 중인 모듈에 두 유체를 균등 배분한 뒤 한 모듈의 입·출구 상태를 계산한다.
    def evaluate(self,ta,w,air,solution,modules,temp,xi):
        if modules<1 or int(modules)!=modules:
            raise ValueError("Positive integer active Dong modules required")
        g,l=air/modules,solution/modules
        c=self.config
        if not (c.reg_module_air_min_kg_s-1e-12<=g<=c.reg_module_air_max_kg_s+1e-12
                and c.reg_module_solution_min_kg_s-1e-12<=l<=c.reg_module_solution_max_kg_s+1e-12):
            raise ValueError('Requested flow exceeds the configured system module limits')
        r=dict(self._unit(ta,w,temp,xi,g,l))
        if r.get('modelValid') is False:
            raise DongModelError(r['rejectionReason'])
        # [LD] 질량유량과 수지 잔차만 모듈 수에 비례한다. 온도, 절대습도, 농도 및 재생 유효도는 공통값을 유지한다.
        for key in ('m_water_desorb','m_sol_out','water_balance_residual_kg_s',
                    'salt_balance_residual_kg_s','energy_balance_residual_kw'):
            r[key]*=modules
        r.update(controlled_air_kg_s=air,controlled_solution_kg_s=solution,
                 controlled_modules=modules,module_count=modules,
                 module_air_kg_s=g,module_solution_kg_s=l,
                 total_geometric_area_m2=modules*self.geometric_area,
                 total_effective_area_m2=(None if self.effective_area is None else modules*self.effective_area))
        return r

    def upper(self,c):
        t=c.reg_temp_max_c if c.reg_temp_auto_control else c.t_reg_in_target_c
        if not c.reg_temp_min_c <= t <= c.reg_temp_max_c:
            raise ValueError('Supply solution temperature exceeds the configured system limits')
        return t

    # [LD] 가변 온도 설정에서는 상한부터 2 K씩 낮추며 가능한 조건을 찾는다. 공급온도를 고정한 경우에는 그 값만 평가한다.
    def admissible_temperature(self,c,ta,w,xi):
        upper=self.upper(c)
        candidates=[upper]
        if c.reg_temp_auto_control:
            candidates += list(np.arange(upper-2.,c.reg_temp_min_c-1e-9,-2.))
            if candidates[-1] != c.reg_temp_min_c:candidates.append(c.reg_temp_min_c)
        # The adiabatic, vapor-only paper model cannot represent condensate.
        # Reject such a candidate; never clamp its RH or switch rate models.
        for t in candidates:
            r=self._unit(ta,w,float(t),xi)
            if r.get('modelValid') is not False and r['m_water_desorb']>0:
                return float(t),r
        return upper,None

    # [LD] 이 경로는 지정한 모듈 수를 사용하거나 운전시간별 필요 모듈 수를 산정한다. 초기 농도 회복을 고려하는 예비 설계 절차는 automatic_regenerator_design.py에 있다.
    def size(self,weather,c,absorber_air):
        # Local import avoids an engine import cycle.
        from backend.solar_ld_engine import is_operation_hour,humidity_ratio_from_trh
        if c.reg_installed_modules is not None:
            installed=c.reg_installed_modules
            flow=installed*self.nominal_air
            return dict(modules=installed,requiredModules=None,limited=None,
                zeroCapacityHours=None,budgetLimitedHours=None,sizingTime=None,
                peakLoadKgH=None,designAirKgS=flow,designSolutionKgS=flow*c.reg_fixed_lg,
                airRatio=flow/absorber_air,maxAirRatio=flow/absorber_air,
                airRatioBudget=None,minAirRatio=0.,capacityBasis=MODEL,
                sizingMode='fixed-user-scenario',modelProvenance=self.provenance)
        needed=1;impossible=0;peak=0.;worst=''
        for row in weather.itertuples(index=False):
            if not is_operation_hour(row.time,c):continue
            w=humidity_ratio_from_trh(row.Ta_degC,row.RH_pct,c.p_atm_kpa)
            # [LD] 제습 작동 여부는 목표 급기 절대습도에 허용 편차를 더한 상한으로 정한다. 필요한 수분 제거량은 목표값과의 차로 계산한다.
            if w<=(c.target_supply_w_g_kg+c.target_humidity_tolerance_g_kg)/1000:continue
            demand=absorber_air*max(w-c.target_supply_w_g_kg/1000,0.)
            peak=max(peak,demand)
            _,unit=self.admissible_temperature(c,row.Ta_degC,w,c.xi_target)
            cap=unit['m_water_desorb'] if unit is not None else 0.
            # [LD] 순 수분 방출량이 양수가 아닌 시간은 별도로 집계한다. 양수인 시간 중 필요 모듈 수가 최대인 시점을 저장한다.
            if cap<=1e-12:
                impossible+=1;continue
            n=math.ceil(demand/cap)
            if n>needed:needed,worst=n,str(row.time)
        installed=needed
        # [LD] 재생용 외기량에 상한이 지정된 경우 이 유량 안에서 동시에 가동할 수 있는 정수 모듈 수를 구한다.
        if c.reg_max_air_ratio is not None:
            budget_modules=absorber_air*c.reg_max_air_ratio/self.nominal_air
            # E.g. 1200 m3/h * 1.2 / 3600 yields 0.39999999999999997.
            # Snap only numerical roundoff at an integer; retain real deficits.
            nearest=round(budget_modules)
            if math.isclose(budget_modules,nearest,rel_tol=0.,abs_tol=1e-12):
                budget_modules=nearest
            allowed=math.floor(budget_modules)
            if allowed < 1:
                raise ValueError("Dong airflow budget is below one fixed-flow module")
            installed=min(installed,allowed)
        flow=installed*self.nominal_air
        return dict(modules=installed,requiredModules=needed,limited=bool(impossible or installed<needed),
            zeroCapacityHours=impossible,budgetLimitedHours=0,sizingTime=worst,
            peakLoadKgH=peak*3600,designAirKgS=flow,designSolutionKgS=flow*c.reg_fixed_lg,
            airRatio=flow/absorber_air,maxAirRatio=flow/absorber_air,
            airRatioBudget=c.reg_max_air_ratio,minAirRatio=0.,capacityBasis=MODEL,
            modelProvenance=self.provenance)

    # [LD] 운전 후보는 공급온도와 모듈당 유량의 조합이다. 유량의 상·하한이 같고 공급온도가 고정되면 후보는 한 가지로 줄어든다.
    def candidates(self,c,ta,w,xi):
        """Finite staging/VAV search, NOT fan/pump/heater energy optimization.

        Three equally spaced air-flow settings in retained device bounds; L/G
        links solution flow. Constant supplied Km*A is an explicit assumption.
        Temperature is escalated only if flow/staging cannot meet the request.
        """
        temps=([c.reg_temp_min_c,(c.reg_temp_min_c+self.upper(c))/2,self.upper(c)]
               if c.reg_temp_auto_control else [self.upper(c)])
        flows=sorted(set([self.air_min,(self.air_min+self.nominal_air)/2,self.nominal_air]))
        out=[]
        for t in sorted(set(temps)):
            for g in flows:
                r=self._unit(ta,w,t,xi,g,g*c.reg_fixed_lg)
                # [LD] 과포화 등으로 모델이 적용되지 않는 후보와 순 수분 방출량이 10⁻¹² kg/s 이하인 후보는 모두 목록에서 제외한다.
                if r.get('modelValid') is not False and r['m_water_desorb']>1e-12:
                    out.append((t,g,r))
        return out

    # [LD] requested는 이번 계산 구간에 요구되는 단위시간당 수분 방출량(kg/s), modules는 동시에 가동할 수 있는 모듈 수의 상한이다.
    def control(self,c,ta,rh,w,h,air,solution,modules,xi,requested):
        if modules<1 or int(modules)!=modules:
            raise ValueError('Installed bank must be a positive integer')
        candidates=self.candidates(c,ta,w,xi)
        temp=self.upper(c)
        if not candidates or requested<=0:
            # OFF state, explicitly no committed contactor transfer/flow.
            off=dict(w_eq=w,eff=None,T_air_out=ta,w_air_out=w,m_water_desorb=0.,
                m_sol_out=0.,xi_out=xi,h_sol_out=PROPERTIES.enthalpy(xi,temp),
                T_sol_out=temp,model=MODEL,modelValid=False,
                rejectionReason='No positive, vapor-only Dong operating candidate',
                controlled_air_kg_s=0.,controlled_solution_kg_s=0.,controlled_modules=0)
            return off,temp,0.,0.,0.
        # [LD] 현재 농도와 재생 목표 농도에서 각각 전체 모듈의 최대 수분 방출량(kg/s)을 계산한다.
        capacity=modules*max(r['m_water_desorb'] for _,_,r in candidates)
        target_candidates=self.candidates(c,ta,w,c.xi_target)
        target=modules*max((r['m_water_desorb'] for _,_,r in target_candidates),default=0.)
        choices=[]
        for t,g,unit in candidates:
            # [LD] 필요량을 한 모듈의 수분 방출량으로 나누어 올림한다. 정수 경계의 미세한 반올림 오차를 줄이기 위해 10⁻¹²을 뺀다.
            n=max(1,math.ceil(requested/unit['m_water_desorb']-1e-12))
            if n<=modules:choices.append((t,n,n*g,g))
        if choices:
            # First achievable temperature; then fewest ON modules, then airflow.
            # [LD] 요구량을 만족하는 조합 중 공급온도, 가동 모듈 수, 총 건공기 질량유량이 낮은 순서로 선택한다.
            temp,n,flow,g=min(choices)
        else:
            # [LD] 요구량을 충족할 조합이 없으면 한 모듈의 방출량이 가장 큰 조건에서 설계 모듈을 모두 가동한다.
            temp,g,unit=max(candidates,key=lambda entry:entry[2]['m_water_desorb'])
            n=modules;flow=n*g
        r=self.evaluate(ta,w,flow,flow*c.reg_fixed_lg,n,temp,xi)
        rate=r['m_water_desorb']
        # [LD] 가동시간 비율 duty에 계산 구간의 길이(s)를 곱하면 실제 운전시간(s)이 된다. 최대값은 1이다.
        duty=min(max(0.,requested)/rate,1.) if rate>0 else 0.
        return r,temp,duty,capacity,target
