# [LD] 이 파일에서 absorber는 제습기, regenerator는 재생기, solution tank는 공용 수용액탱크다.
# [LD] 기상자료를 정리하고 제습·재생 운전조건을 정한 뒤 각 계산 구간의 물질·에너지수지를 시간별로 집계한다.
from __future__ import annotations

import math
import csv
import gzip
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd

from backend.dong_numerical_loop import active_properties


# [SOLAR] 평판형과 진공관형의 집열 성능식을 구분한다. TES는 열매체의 열을 저장하는 축열조다.
CollectorType = Literal["flat_plate", "evacuated_tube"]


# [SOLAR] 집열면적은 m², 경사각은 수평면 기준 각도, 방위각은 정남향 기준 각도다. ground_reflectance는 지면 반사율이다.
@dataclass
class CollectorConfig:
    collector_type: CollectorType = "flat_plate"
    area_m2: float = 3.0
    tilt_deg: float = 30.0
    azimuth_from_south_deg: float = 0.0
    ground_reflectance: float = 0.20
    # [SOLAR] 평판형의 FR은 열제거계수, UL은 총괄열손실계수[W/(m²·K)], τα는 투과율과 흡수율의 곱이다.
    fr: float = 0.85
    ul_w_m2k: float = 5.5
    tau_alpha: float = 0.80
    eta0_evacuated: float = np.nan
    a1_evacuated: float = np.nan
    a2_evacuated: float = np.nan

    @classmethod
    def for_type(cls, collector_type: CollectorType) -> "CollectorConfig":
        # [SOLAR] 진공관형은 아래 η₀, a₁[W/(m²·K)], a₂[W/(m²·K²)]를 사용한다. 계수 값은 프로그램 설정값이다.
        if collector_type == "evacuated_tube":
            return cls(
                collector_type="evacuated_tube",
                fr=0.75,
                ul_w_m2k=1.5,
                tau_alpha=0.84,
                eta0_evacuated=0.65,
                a1_evacuated=1.00,
                a2_evacuated=0.005,
            )
        return cls()


# [LD] 실제 해석의 모듈 유량·형상·온도는 호출 시 전달된 config로 확인한다. 여기에는 공통 초기값을 둔다.
@dataclass
class SystemConfig:
    # [SOLAR] 시간별 축열 계산에 사용하는 물의 체적[L]과 초기·하한·상한 온도[°C]다. UA[W/K]와 주위 온도차로 열손실을 구한다.
    v_tes_l: float = 300.0
    t_tes_init_c: float = 42.0
    t_tes_min_c: float = 42.0
    t_tes_max_c: float = 95.0
    rho_w_kg_m3: float = 1000.0
    cp_w_j_kgk: float = 4190.0
    ua_tes_w_k: float = 2.0
    tes_insulation_k_w_mk: float = 0.023
    tes_insulation_thickness_m: float = 0.10  # Fixed commercial buffer-tank reference thickness.
    tes_tank_height_diameter_ratio: float = 2.0

    # [LD] 공용 수용액탱크의 초기 용액 질량[kg]과 체류시간[s]을 입력한다. 농도 ξ는 LiCl 질량분율로 0.38은 38 wt%다.
    m_solution_tank_init_kg: float = 400.0
    solution_tank_residence_time_s: float = 155.0
    t_solution_tank_init_c: float = 42.0
    xi_tank_init: float = 0.38
    xi_target: float = 0.38
    xi_regen_on: float = 0.375
    xi_aux_on: float = 0.364
    # [LD] 제습 정지와 재개 농도를 다르게 두어 잦은 전환을 줄인다. 두 값은 제어 기준이며 회귀식의 적용 하한과 구분한다.
    xi_abs_stop: float = 0.364
    xi_abs_restart: float = 0.366
    concentration_recovery_time_s: float = 3600.0
    ua_solution_tank_w_k: float = 2.0
    solution_tank_ambient_c: float | None = None  # None uses weather; website declares indoor assumption.

    # [LD] 설계 외기도입량[m³/h]은 밀도[kg/m³]를 이용해 질량유량으로 환산한다. 액기비 L/G는 용액과 건공기의 질량유량 비다.
    sa_abs_m3h: float = 1200.0
    rho_air_kg_m3: float = 1.2
    lg_ratio_abs: float = 1.0
    lg_auto_control: bool = True
    lg_ratio_min: float = 1.00
    lg_ratio_max: float = 3.00
    sa_reg_factor: float = 1.0
    lg_ratio_reg_design: float = 1.0
    reg_flow_control_by_tes: bool = True
    reg_flow_auto_control: bool = True
    reg_capacity_auto_size: bool = False  # Website opts in; legacy replay remains available.
    reg_fixed_lg: float = 1.2
    reg_vav_control: bool = False  # Website enables linked fan/pump control.
    reg_min_air_ratio: float = 1.0
    reg_max_air_ratio: float | None = None  # None: size the bank from load, not an arbitrary ratio.
    control_cache_enabled: bool = True  # Exact-state lookup; no state rounding.
    # [LD] 재생기 모델과 설계 모듈 수를 지정한다. reg_installed_modules는 동시에 가동할 수 있는 계산 모듈 수의 상한이다.
    reg_model: str = "dong-numerical"
    reg_installed_modules: int | None = None  # Explicit fixed design/scenario bank; not active count.
    # [LD] 물질전달단위수(NTU)는 별도로 전달한다. Dong 등의 실험값과 이를 바탕으로 추정한 계수를 구별한다.
    reg_dong_ntu: float | None = None  # Explicit system-module reference NTU, never a paper default.
    reg_dong_km_kg_da_m2_s: float | None = None
    reg_dong_wetted_fraction: float | None = None
    reg_dong_transfer_source: str | None = None
    # Retained SALDOP module geometry, not the Dong experimental rig.
    reg_packing_length_m: float = .40
    reg_packing_width_m: float = .35
    reg_packing_height_m: float = .55
    reg_packing_specific_area_m2_m3: float = 396.
    reg_dong_length_basis: str | None = None
    reg_dong_molar_basis: str | None = None
    reg_dong_cells: int = 15
    reg_fan_pressure_pa: float = 300.0  # Preliminary assumptions, not a fan curve.
    reg_fan_efficiency: float = 0.60
    reg_duct_velocity_m_s: float = 5.0

    d_outlet_m: float = 0.30
    fan_static_pressure_design_pa: float = 150.0
    # [LD] 제습기와 재생기 입구 용액의 설정온도[°C]다. 재생기 공급온도는 집열기 열매체 공급온도와 다르다.
    t_abs_in_target_c: float = 25.0
    t_reg_in_target_c: float = 59.4
    abs_temp_auto_control: bool = True
    reg_temp_auto_control: bool = False
    reg_temp_min_c: float = 48.5
    reg_temp_max_c: float = 59.4
    # [LD] 급기 절대습도 목표값에 허용 편차를 더해 제습 개시와 상한 초과시간 집계에 쓰는 기준[g/kgDA]을 정한다.
    target_supply_w_g_kg: float = 10.0
    target_humidity_tolerance_g_kg: float = 0.5
    eps_tes_reg_hx: float = 0.80
    eps_dec: float = 0.95
    eff_enthalpy: float = 0.70
    p_atm_kpa: float = 101.325
    dt_internal_s: float = 60.0
    sim_months: tuple[int, ...] = tuple(range(1, 13))
    operation_start_hour: int = 9
    operation_hours_per_day: int = 9

    # [LD] 모듈별 유량 한계는 kg/s 단위다. Park 등의 Table 6에 제시된 면적당 질량유량 범위는 별도로 확인한다.
    # Park et al. absorber regression data domain, applied per parallel module.
    abs_module_air_min_kg_s: float = 0.15
    abs_module_air_max_kg_s: float = 0.73
    abs_module_solution_min_kg_s: float = 0.63
    abs_module_solution_max_kg_s: float = 2.08

    # Retained SALDOP device constraints; NOT a universal Dong validity domain.
    reg_module_air_min_kg_s: float = 0.24
    reg_module_air_max_kg_s: float = 0.40
    reg_module_solution_min_kg_s: float = 0.26
    reg_module_solution_max_kg_s: float = 0.48


def safe_div(a: float, b: float) -> float:
    if pd.isna(a) or pd.isna(b) or abs(b) < 1e-12:
        return np.nan
    return a / b


# [LD] 기존 MATLAB의 보정 규칙이다. Park 등의 원 회귀식과 구분하며 예측값이 정확히 0.70이면 그대로 둔다.
def apply_absorber_outlier_control(effectiveness: float) -> float:
    """Reproduce the supplied MATLAB rule: values over 0.70 become 0.69."""
    if effectiveness > 0.70:
        return 0.69
    return effectiveness


# [LD] 시작 시각은 포함하고 종료 시각은 제외한다. 예를 들어 09시부터 9시간이면 09~17시의 자료를 사용한다.
def is_operation_hour(timestamp, config: SystemConfig) -> bool:
    if config.operation_hours_per_day >= 24:
        return True
    hour = pd.Timestamp(timestamp).hour
    end_hour = config.operation_start_hour + config.operation_hours_per_day
    return config.operation_start_hour <= hour < end_hour


# [LD] 환기 종료 직후 농도가 목표에 미달하면 탱크에 남은 수분을 방출하기 위해 재생 운전을 요청한다.
def should_start_post_schedule_recovery(
    previous_schedule_on: bool,
    schedule_on: bool,
    solution_xi: float,
    target_xi: float,
) -> bool:
    """Request a final regeneration cycle when the daily LD schedule ends."""
    return bool(
        previous_schedule_on
        and not schedule_on
        and solution_xi < target_xi - 1e-12
    )


# [LD] 모듈은 선행연구의 장치 유량에 맞춰 전체 처리풍량을 나누는 병렬 계산 단위다. 실제 설치 대수는 별도로 결정한다.
def required_parallel_modules(
    total_air_kg_s: float,
    total_solution_kg_s: float,
    air_min_kg_s: float,
    air_max_kg_s: float,
    solution_min_kg_s: float,
    solution_max_kg_s: float,
    component_name: str,
) -> int:
    if total_air_kg_s <= 0 or total_solution_kg_s <= 0:
        raise ValueError(f"{component_name} 전체 공기 및 용액 유량은 0보다 커야 합니다.")

    # The process-air duty determines the number of parallel contactors.  The
    # solution loop is recirculated independently and is clamped to the
    # correlation range after the module count has been selected.
    # [LD] 전체 건공기 질량유량을 모듈당 허용 최댓값으로 나누어 올림하면 최소 모듈 수가 된다. 하한도 만족하는지 확인한다.
    minimum_count = max(1, math.ceil(total_air_kg_s / air_max_kg_s - 1e-12))
    maximum_count = math.floor(total_air_kg_s / air_min_kg_s + 1e-12)
    if minimum_count > maximum_count:
        raise ValueError(
            f"{component_name} 처리풍량이 단일 모듈 최소 공기유량보다 작습니다. "
            f"전체 공기 {total_air_kg_s:.3f} kg/s 조건을 확인하세요."
        )
    return minimum_count


# [LD] 선정한 모듈 수에 모듈당 용액 유량의 하한과 상한을 곱해 총 용액 순환량[kg/s]의 허용 범위를 구한다.
def bounded_solution_flow(
    requested_solution_kg_s: float,
    module_count: int,
    solution_min_kg_s: float,
    solution_max_kg_s: float,
) -> float:
    """Keep each parallel module inside the empirical solution-flow domain."""
    return float(np.clip(
        requested_solution_kg_s,
        module_count * solution_min_kg_s,
        module_count * solution_max_kg_s,
    ))


# [LD] 액기비를 고정할 때 공기와 용액의 유량 제한을 동시에 만족하는 재생기 가동 모듈 수와 공급 유량을 찾는다.
def staged_regenerator_flow(
    requested_solution_kg_s: float,
    lg_ratio: float,
    installed_modules: int,
    config: SystemConfig,
) -> tuple[float, float, int]:
    if requested_solution_kg_s <= 0 or lg_ratio <= 0 or installed_modules <= 0:
        return 0.0, 0.0, 0

    per_module_solution_min = max(
        config.reg_module_solution_min_kg_s,
        config.reg_module_air_min_kg_s * lg_ratio,
    )
    per_module_solution_max = min(
        config.reg_module_solution_max_kg_s,
        config.reg_module_air_max_kg_s * lg_ratio,
    )
    if per_module_solution_min > per_module_solution_max:
        return 0.0, 0.0, 0

    best_solution_flow = 0.0
    best_active_modules = 0
    for module_count in range(1, installed_modules + 1):
        lower = module_count * per_module_solution_min
        upper = module_count * per_module_solution_max
        if lower <= requested_solution_kg_s <= upper:
            best_solution_flow = requested_solution_kg_s
            best_active_modules = module_count
            break
        deliverable = min(requested_solution_kg_s, upper)
        if deliverable >= lower and deliverable > best_solution_flow:
            best_solution_flow = deliverable
            best_active_modules = module_count

    if best_active_modules == 0:
        return 0.0, 0.0, 0
    return best_solution_flow, best_solution_flow / lg_ratio, best_active_modules


# [SOLAR] 태양 위치와 경사면 입사각 계산에 사용하는 각도[°]를 라디안으로 바꾼 뒤 삼각함수를 적용한다.
def sind(x):
    return np.sin(np.deg2rad(x))


def cosd(x):
    return np.cos(np.deg2rad(x))


# [LD] Buck 식으로 0°C 이상은 물, 그 미만은 얼음에 대한 포화 수증기압[kPa]을 구해 재생기와 같은 기준을 쓴다.
def saturation_pressure_kpa(tc):
    """Buck water/ice saturation, identical to the Dong air-state validator.

    R019: the previous Tetens conversion could put an RH=100% weather inlet
    above the solver's Buck saturation boundary. This is a property-basis fix,
    not a humidity clamp or a relaxation of the vapor-only model. Keep these
    coefficients in sync with dong_regenerator.py and dong_grid_kernel.c.
    """
    if np.ndim(tc) == 0:
        t = float(tc)
        return (0.61121 * math.exp((18.678 - t / 234.5) * t / (257.14 + t))
                if t >= 0.0 else
                0.61115 * math.exp((23.036 - t / 333.7) * t / (279.82 + t)))
    return np.where(tc >= 0.0,
        0.61121 * np.exp((18.678 - tc / 234.5) * tc / (257.14 + tc)),
        0.61115 * np.exp((23.036 - tc / 333.7) * tc / (279.82 + tc)))


# [LD] 건구온도와 상대습도[%]로 수증기 분압 pv[kPa]를 계산한다. 절대습도 w는 건공기 1 kg당 수증기 질량[kg/kgDA]이다.
def humidity_ratio_from_trh(tc, rh, p_atm_kpa=101.325):
    pws = saturation_pressure_kpa(tc)
    pv = (rh / 100.0) * pws
    pv = np.minimum(pv, 0.98 * p_atm_kpa)
    return 0.621945 * pv / (p_atm_kpa - pv)


# [LD] 습공기 비엔탈피[kJ/kgDA]는 건공기의 현열과 수증기의 엔탈피를 합산한다.
def moist_air_enthalpy(tc, w):
    return 1.006 * tc + w * (2501 + 1.86 * tc)


def rh_from_tw(tc, w, p_atm_kpa=101.325):
    pv = (w * p_atm_kpa) / (0.621945 + w)
    pws = saturation_pressure_kpa(tc)
    return np.clip(100 * pv / pws, 0, 100)


# [LD] 건공기 기준 비체적[m³/kgDA]에 질량유량[kg/s]을 곱해 시간당 체적유량으로 환산한다.
def dry_air_volume_flow_m3h(m_dot_dry_air, tc, w, p_atm_kpa=101.325):
    r_da = 0.287042
    v = r_da * (tc + 273.15) * (1 + 1.607858 * w) / p_atm_kpa
    return m_dot_dry_air * v * 3600


def latent_heat_vaporization_water_kjkg(tc):
    return max(2501 - 2.361 * tc, 0)


# [LD] 물성표가 활성화되면 농도와 온도로 용액 비엔탈피[kJ/kg]를 조회한다. 물성표가 없는 경로에서는 선형 근사식을 쓴다.
def solution_enthalpy(xi, t_c):
    props = active_properties.get()
    if props is not None:
        return props.enthalpy(xi, t_c)
    return 585.977 * xi + 2.7 * t_c - 181.659


# [LD] 같은 물성 기준으로 농도와 비엔탈피에서 용액온도[°C]를 역산한다. 탱크 갱신에도 이 관계를 사용한다.
def solution_temperature_from_h(h, xi):
    props = active_properties.get()
    if props is not None:
        return props.temperature(h, xi)
    return (h + 181.659 - 585.977 * xi) / 2.7


def cp_licl_solution_kjkgk(xi, t_c):
    return max(-2.379 * xi - 0.002 * t_c + 3.726, 0.1)


# [LD] 입·출구의 용액 비엔탈피 차[kJ/kg]에 순환량[kg/s]을 곱하면 가열부하[kW]다. 냉각에 해당하는 값은 제외한다.
def solution_heating_kw(flow_kg_s, xi, inlet_c, outlet_c):
    """Same enthalpy reference as the shared solution tank, positive heating."""
    return flow_kg_s * max(solution_enthalpy(xi, outlet_c) - solution_enthalpy(xi, inlet_c), 0.)


def calc_twb_stull(t_c, rh):
    return (
        t_c * np.arctan(0.151977 * np.sqrt(rh + 8.313659))
        + np.arctan(t_c + rh)
        - np.arctan(rh - 1.676331)
        + 0.00391838 * rh**1.5 * np.arctan(0.023101 * rh)
        - 4.686035
    )


# [LD] 제습기는 입구에서 출구를, 재생기는 출구에서 입구를 빼서 절대습도 변화의 부호를 맞춘다.
def accumulate_transfer(acc, w_in, w_out, w_eq, air_kg_s, on_seconds, regeneration):
    """Same-step contactor effectiveness, integrated using potential water mass.

    Do not clamp epsilon: >1 or negative is a model diagnostic, not a valid
    effectiveness. Off/zero-flow and non-positive driving force are not zero %.
    """
    if on_seconds <= 0 or air_kg_s <= 0:
        return
    sign = 1 if regeneration else -1
    potential = sign * (w_eq - w_in)
    actual = sign * (w_out - w_in)
    if not np.isfinite(potential) or not np.isfinite(actual) or potential <= 1e-9:
        acc["invalid_s"] += on_seconds
        return
    # [LD] 실제 수분 이동량과 평형 상태까지 가능한 수분 이동량[kg]을 각각 누적한다. 두 누적량의 비로 기간 유효도를 구한다.
    acc["actual"] += air_kg_s * on_seconds * actual
    acc["potential"] += air_kg_s * on_seconds * potential
    if actual / potential < -1e-9 or actual / potential > 1 + 1e-9:
        acc["outside_s"] += on_seconds


def empty_absorber_result():
    return {
        "w_eq": np.nan,
        "eff": np.nan,
        "T_air_out": np.nan,
        "w_air_out": np.nan,
        "m_water_absorb": 0.0,
        "m_sol_out": np.nan,
        "xi_out": np.nan,
        "h_sol_out": np.nan,
        "T_sol_out": np.nan,
    }


def empty_regenerator_result():
    return {
        "w_eq": np.nan,
        "eff": np.nan,
        "T_air_out": np.nan,
        "w_air_out": np.nan,
        "m_water_desorb": 0.0,
        "m_sol_out": np.nan,
        "xi_out": np.nan,
        "h_sol_out": np.nan,
        "T_sol_out": np.nan,
    }


# [LD] 제습기 한 모듈의 성능을 계산한다. 입구 공기 상태와 공용 수용액탱크에서 공급하는 용액의 온도·농도·유량을 사용한다.
def absorber_block(ta, rh, w_oa, h_oa, p_atm, m_dot_oa, m_dot_sol_in, t_sol_in, xi_in, eff_enthalpy):
    # LiCl equilibrium pressure for the absorber. Pure Python Gibbs calculation,
    # Patek & Klomfar (2008), Eq. (34). Inputs: mass fraction, degC. Result: kPa.
    # Retain the original humidity-ratio convention and the Park effectiveness fit.
    # [LD] 기존 제습용 증기압 다항식 대신 Pátek와 Klomfar(2008)의 식(34)로 현재 용액 농도와 온도에 따른 평형 수증기압을 구한다.
    from backend.licl_patek_klomfar import pressure_kpa
    p_sol = pressure_kpa(xi_in, t_sol_in)
    if not 0.0 < p_sol < p_atm:
        raise ValueError("Absorber equilibrium pressure outside the physical range")
    # [LD] 총압과 평형 수증기압은 모두 kPa다. 평형 절대습도[kg/kgDA] 계산에는 기존 환산계수 0.622를 유지한다.
    w_eq = 0.622 * p_sol / (p_atm - p_sol)

    # [LD] Park et al.(2016), Energy and Buildings 126, 식(7)과 Table 5. α₀은 상수항, α₁~α₆은 주효과, α₇~α₁₇은 교호항 계수다.
    alpha = [
        1.3906,
        -0.0473,
        -0.0045,
        0.0427,
        -0.5539,
        0.3870,
        -2.8714,
        -0.0016,
        0.0021,
        0.0048,
        -0.0051,
        0.0005,
        0.0006,
        -0.0018,
        -0.0016,
        0.0019,
        1.4589,
        -0.9721,
    ]
    # [LD] 모듈당 건공기·용액 질량유량[kg/s]을 충전재 내부 표면적 기준값 104 m²로 나눠 g/(m²·s)로 환산한다.
    # [LD] Table 6의 건공기와 용액 질량유속 범위는 각각 1.55~6.57, 6.01~19.85 g/(m²·s)다. 액기비 범위는 1.09~12.81이다.
    f_dot_oa_abs = m_dot_oa / 104 * 1000
    f_dot_sol_abs_in = m_dot_sol_in / 104 * 1000
    # [LD] 회귀식에는 공기 절대습도[g/kgDA], 공기·용액 온도[°C], 용액 농도[질량분율]를 입력한다.
    # [LD] Table 6의 공기 조건은 21.21~34.18°C, 8.92~22.37 g/kgDA이고 용액 조건은 9.44~32.55°C, 36.61~38.91 wt%다.
    # [LD] 입력이 이 범위를 벗어나면 외삽이 포함될 수 있다. 아래 유효도 보정은 해당 운전점의 실험 검증을 대신할 수 없다.
    w_oa_g = w_oa * 1000
    eff = (
        alpha[0]
        + alpha[1] * f_dot_oa_abs
        + alpha[2] * f_dot_sol_abs_in
        + alpha[3] * ta
        + alpha[4] * w_oa_g
        + alpha[5] * t_sol_in
        + alpha[6] * xi_in
        + alpha[7] * f_dot_oa_abs * f_dot_sol_abs_in
        + alpha[8] * f_dot_oa_abs * ta
        + alpha[9] * f_dot_oa_abs * w_oa_g
        + alpha[10] * f_dot_oa_abs * t_sol_in
        + alpha[11] * f_dot_sol_abs_in * w_oa_g
        + alpha[12] * f_dot_sol_abs_in * t_sol_in
        + alpha[13] * ta * w_oa_g
        + alpha[14] * ta * t_sol_in
        + alpha[15] * w_oa_g * t_sol_in
        + alpha[16] * w_oa_g * xi_in
        + alpha[17] * t_sol_in * xi_in
    )
    # [LD] 예측한 제습 유효도에 프로그램 보정을 적용한다. 출구 절대습도는 0 이상, 입구 절대습도 이하로 제한한다.
    eff = apply_absorber_outlier_control(eff)
    w_air_out = max(0, min(w_oa - eff * (w_oa - w_eq), w_oa))
    t_air_out = ta - eff * (ta - t_sol_in)
    # [LD] 단위시간당 수분 제거량[kg/s]은 건공기 질량유량과 절대습도 감소량의 곱이다. 흡수한 물만큼 용액 유량이 증가한다.
    m_water_absorb = max(m_dot_oa * (w_oa - w_air_out), 0)
    m_sol_out = m_dot_sol_in + m_water_absorb
    xi_out = xi_in * m_dot_sol_in / max(m_sol_out, 1e-9)
    xi_out = max(0.20, min(0.60, xi_out))
    h_air_out = moist_air_enthalpy(t_air_out, w_air_out)
    h_sol_in = solution_enthalpy(xi_in, t_sol_in)
    # [LD] 단열 접촉을 가정해 공기의 엔탈피 감소분을 용액에 더한다. 출구 LiCl 질량분율과 비엔탈피로 복귀 용액온도를 구한다.
    # Adiabatic contactor: the full air enthalpy change enters the solution.
    h_sol_out = (h_sol_in * m_dot_sol_in + (h_oa - h_air_out) * m_dot_oa) / max(
        m_sol_out, 1e-9
    )
    t_sol_out = solution_temperature_from_h(h_sol_out, xi_out)
    return {
        "w_eq": w_eq,
        "eff": eff,
        "T_air_out": t_air_out,
        "w_air_out": w_air_out,
        "m_water_absorb": m_water_absorb,
        "m_sol_out": m_sol_out,
        "xi_out": xi_out,
        "h_sol_out": h_sol_out,
        "T_sol_out": t_sol_out,
    }


# [LD] 병렬 모듈의 입구 상태는 같다고 보고 공기와 용액을 균등 배분한다. 각 모듈의 출구 상태도 동일하다.
def parallel_absorber_block(
    ta,
    rh,
    w_oa,
    h_oa,
    p_atm,
    total_air_kg_s,
    total_solution_kg_s,
    module_count,
    t_sol_in,
    xi_in,
    eff_enthalpy,
):
    module_result = absorber_block(
        ta,
        rh,
        w_oa,
        h_oa,
        p_atm,
        total_air_kg_s / module_count,
        total_solution_kg_s / module_count,
        t_sol_in,
        xi_in,
        eff_enthalpy,
    )
    # [LD] 수분 제거량과 용액 질량유량은 모듈 수만큼 합산한다. 온도·농도·절대습도는 한 모듈의 값을 유지한다.
    result = dict(module_result)
    result["m_water_absorb"] *= module_count
    result["m_sol_out"] *= module_count
    result["module_count"] = module_count
    return result


# [LD] 제습기 출구가 목표보다 건조할 때 외기의 일부를 우회시킨다. 전체 외기도입량과 용액 공급 유량은 유지한다.
def apply_absorber_target_control(
    result,
    target_w_kgkg,
    inlet_air_t_c,
    inlet_air_w_kgkg,
    inlet_air_h_kjkg,
    total_air_kg_s,
    total_solution_kg_s,
    solution_xi,
    solution_t_c,
    eff_enthalpy,
    p_atm=101.325,
    module_count=None,
    module_air_min_kg_s=.15,
    lg_ratio_max=3.,
):
    """Re-evaluate the contactor at actual flow, then mix dry-air enthalpy.

    Hold the selected solution flow and active modules fixed. Bypass cannot
    cross their minimum air flow or maximum L/G. If the target is unreachable
    within those limits, retain the closest feasible state and report it.
    """
    result = dict(result)
    raw_out_w = float(result["w_air_out"])
    # Preserve the contactor outlet before bypass mixing for mass-transfer diagnostics.
    result["contactor_w_air_out"] = raw_out_w
    if raw_out_w >= target_w_kgkg or inlet_air_w_kgkg <= target_w_kgkg:
        result["process_air_fraction"] = 1.0
        result['bypass_target_limited'] = False
        return result
    modules = module_count or result.get('module_count', 1)
    # [LD] 제습기 통과 비율의 하한은 모듈당 최소 공기 유량과 최대 액기비를 모두 만족해야 한다.
    minimum = min(1., max(modules*module_air_min_kg_s/total_air_kg_s,
                         total_solution_kg_s/(lg_ratio_max*total_air_kg_s)))

    # [LD] 통과 비율 f에 따라 충전층 통과 공기 유량이 달라지므로 제습 유효도와 출구 상태도 다시 계산한다.
    def at_fraction(f):
        contact = parallel_absorber_block(
            inlet_air_t_c, 0., inlet_air_w_kgkg, inlet_air_h_kjkg, p_atm,
            total_air_kg_s*f, total_solution_kg_s, modules, solution_t_c,
            solution_xi, eff_enthalpy)
        mixed = dict(contact)
        mixed['contactor_w_air_out'] = contact['w_air_out']
        mixed['process_air_fraction'] = f
        # [LD] 처리 공기와 우회 외기의 절대습도·비엔탈피를 건공기 질량유량으로 가중평균한 뒤 혼합 공기의 온도를 역산한다.
        mixed['w_air_out'] = f*contact['w_air_out']+(1-f)*inlet_air_w_kgkg
        h = f*moist_air_enthalpy(contact['T_air_out'], contact['w_air_out'])+(1-f)*inlet_air_h_kjkg
        mixed['T_air_out'] = (h-2501.*mixed['w_air_out'])/(1.006+1.86*mixed['w_air_out'])
        return mixed

    # [LD] 유효도 보정으로 결과가 불연속일 수 있어 먼저 구간을 탐색한다. 목표 양쪽의 점을 찾으면 이분법으로 통과 비율을 좁힌다.
    # Scan before bisection: the retained regression has a discontinuous legacy
    # effectiveness rule, so do not presume a globally monotone response.
    best = at_fraction(1.)
    previous_f, previous = 1., best
    for f in np.linspace(1., minimum, 17)[1:]:
        candidate = at_fraction(float(f))
        if abs(candidate['w_air_out']-target_w_kgkg) < abs(best['w_air_out']-target_w_kgkg):
            best = candidate
        if (candidate['w_air_out']-target_w_kgkg)*(previous['w_air_out']-target_w_kgkg) <= 0:
            lo, hi = float(f), previous_f
            low_error = candidate['w_air_out']-target_w_kgkg
            for _ in range(30):
                mid = (lo+hi)/2
                trial = at_fraction(mid)
                error = trial['w_air_out']-target_w_kgkg
                if abs(error) < abs(best['w_air_out']-target_w_kgkg): best = trial
                if abs(error) < 1e-11: break
                if error*low_error > 0: lo, low_error = mid, error
                else: hi = mid
            break
        previous_f, previous = float(f), candidate
    best['bypass_target_limited'] = abs(best['w_air_out']-target_w_kgkg) > 1e-7
    return best


# [LD] Lim 등의 제어 순서를 참고해 먼저 액기비를 조절하고 이어서 입구 용액온도를 낮춘다. 마지막에 우회 외기량을 조절한다.
def controlled_parallel_absorber_block(
    ta,
    rh,
    w_oa,
    h_oa,
    p_atm,
    total_air_kg_s,
    total_solution_kg_s,
    module_count,
    requested_solution_t_c,
    xi_in,
    eff_enthalpy,
    target_w_kgkg,
    auto_temperature_control=True,
    solution_t_min_c=20.0,
    solution_t_max_c=31.4,
    auto_lg_control=False,
    lg_ratio_min=1.00,
    lg_ratio_max=3.00,
):
    """Apply the Lim et al. cooling sequence, then use bypass as a safeguard.

    Automatic mode starts the absorber at L/G=1.0 and raises it in 0.1
    increments up to 3.0.  If the target is still missed, the absorber inlet
    solution setpoint is lowered in 0.5 °C increments down to 20 °C.
    """

    # [LD] 모듈당 용액 유량 0.63~2.08 kg/s와 전체 액기비 범위가 겹치는 구간에서 운전점을 평가한다.
    def evaluate(solution_t_c, solution_flow_kg_s=total_solution_kg_s):
        minimum = max(module_count * 0.63, lg_ratio_min * total_air_kg_s)
        maximum = min(module_count * 2.08, lg_ratio_max * total_air_kg_s)
        if minimum > maximum:
            raise ValueError("제습부 모듈 유량 범위와 L/G 범위를 동시에 만족할 수 없습니다.")
        solution_flow_kg_s = float(np.clip(solution_flow_kg_s, minimum, maximum))
        result = parallel_absorber_block(
            ta,
            rh,
            w_oa,
            h_oa,
            p_atm,
            total_air_kg_s,
            solution_flow_kg_s,
            module_count,
            solution_t_c,
            xi_in,
            eff_enthalpy,
        )
        result["ABS_SOL_IN_T_CONTROLLED_degC"] = float(solution_t_c)
        result["ABS_TEMP_CONTROL_ACTIVE"] = bool(auto_temperature_control)
        result["ABS_LG_CONTROLLED"] = float(solution_flow_kg_s / max(total_air_kg_s, 1e-9))
        result["ABS_LG_CONTROL_ACTIVE"] = bool(auto_lg_control)
        result["ABS_SOL_IN_mdot_kg_s"] = float(solution_flow_kg_s)
        return result

    requested_solution_t_c = float(np.clip(
        requested_solution_t_c,
        solution_t_min_c,
        solution_t_max_c,
    ))
    # [LD] 자동 제어에서는 설정온도를 유지한 채 L/G를 0.1씩 높여 제습기 출구 절대습도가 목표 이하가 되는 첫 조건을 찾는다.
    if auto_lg_control:
        lg_candidates = np.round(
            np.arange(float(lg_ratio_min), float(lg_ratio_max) + 0.050001, 0.1),
            2,
        )
        selected = evaluate(
            requested_solution_t_c,
            float(lg_candidates[-1]) * total_air_kg_s,
        )
        for lg_ratio in lg_candidates:
            candidate = evaluate(
                requested_solution_t_c,
                float(lg_ratio) * total_air_kg_s,
            )
            selected = candidate
            if float(candidate["w_air_out"]) <= target_w_kgkg:
                break
    elif not auto_temperature_control:
        selected = evaluate(requested_solution_t_c)
    else:
        # [LD] 액기비를 고정하고 온도만 자동 조절할 경우 양 끝 온도에서 도달 가능한 절대습도를 확인한 뒤 온도를 탐색한다.
        low_t = float(solution_t_min_c)
        high_t = float(solution_t_max_c)
        low_result = evaluate(low_t)
        high_result = evaluate(high_t)
        low_w = float(low_result["w_air_out"])
        high_w = float(high_result["w_air_out"])

        if low_w > target_w_kgkg:
            # Even the coldest permitted solution cannot reach the target.
            selected = low_result
        elif high_w < target_w_kgkg:
            # Even the warmest permitted solution over-dehumidifies; use it,
            # then apply the bypass safeguard below.
            selected = high_result
        else:
            selected = evaluate(requested_solution_t_c)
            for _ in range(18):
                mid_t = (low_t + high_t) / 2
                mid_result = evaluate(mid_t)
                if float(mid_result["w_air_out"]) < target_w_kgkg:
                    low_t = mid_t
                else:
                    high_t = mid_t
                selected = mid_result
            selected = evaluate(high_t)

    # L/G is the primary variable. At L/G=3, lower the absorber solution
    # setpoint in paper-specified 0.5 °C increments, no lower than 20 °C.
    # [LD] 액기비를 높여도 목표에 도달하지 못하면 용액 유량을 유지하고 입구 용액온도를 0.5 K씩 내린다. 하한은 최소 20°C다.
    if auto_lg_control and auto_temperature_control and float(selected["w_air_out"]) > target_w_kgkg + 1e-7:
        selected_solution_flow = float(selected["ABS_LG_CONTROLLED"] * total_air_kg_s)
        temperature_floor = max(20.0, float(solution_t_min_c))
        temperature_candidates = np.arange(
            requested_solution_t_c,
            temperature_floor - 0.250001,
            -0.5,
        )
        if not len(temperature_candidates) or temperature_candidates[-1] > temperature_floor + 1e-9:
            temperature_candidates = np.append(temperature_candidates, temperature_floor)
        for solution_t_c in temperature_candidates:
            candidate = evaluate(float(solution_t_c), selected_solution_flow)
            selected = candidate
            if float(candidate["w_air_out"]) <= target_w_kgkg:
                break

    controlled_t = float(selected["ABS_SOL_IN_T_CONTROLLED_degC"])
    controlled_solution_flow = float(selected["ABS_LG_CONTROLLED"] * total_air_kg_s)
    controlled = apply_absorber_target_control(
        selected,
        target_w_kgkg,
        ta,
        w_oa,
        h_oa,
        total_air_kg_s,
        controlled_solution_flow,
        xi_in,
        controlled_t,
        eff_enthalpy,
        p_atm=p_atm,
        module_count=module_count,
        lg_ratio_max=lg_ratio_max,
    )
    controlled["ABS_SOL_IN_T_CONTROLLED_degC"] = controlled_t
    controlled["ABS_TEMP_CONTROL_ACTIVE"] = bool(auto_temperature_control)
    # [LD] 우회 전에는 전체 외기량을, 우회 후에는 실제 충전층을 통과한 건공기 유량을 분모로 사용해 액기비를 기록한다.
    controlled["ABS_LG_BEFORE_BYPASS"] = float(selected["ABS_LG_CONTROLLED"])
    controlled["ABS_LG_CONTROLLED"] = controlled_solution_flow / (
        total_air_kg_s * controlled.get('process_air_fraction', 1.))
    controlled["ABS_LG_CONTROL_ACTIVE"] = bool(auto_lg_control)
    controlled["ABS_SOL_IN_mdot_kg_s"] = controlled_solution_flow
    return controlled


# [LD] 자동 온도 제어 모드에서는 탱크 농도와 제습 목표 충족 여부로 재생기 공급온도를 정한다. 실제 사용 여부는 모델에 따라 다르다.
def controlled_regenerator_solution_temperature(config, solution_xi, absorber_target_unmet):
    """Stage regeneration temperature inside the correlation's valid range.

    Automatic mode raises the setpoint as the tank concentration falls from
    its target toward the regeneration-on threshold. An unmet absorber target
    requests the user-configured upper setpoint immediately.
    """
    if not config.reg_temp_auto_control:
        return float(np.clip(
            config.t_reg_in_target_c,
            config.reg_temp_min_c,
            config.reg_temp_max_c,
        ))
    upper = float(np.clip(
        config.t_reg_in_target_c, config.reg_temp_min_c, config.reg_temp_max_c
    ))
    if absorber_target_unmet:
        return upper
    concentration_span = max(config.xi_target - config.xi_regen_on, 1e-9)
    depletion = float(np.clip(
        (config.xi_target - solution_xi) / concentration_span, 0.0, 1.0
    ))
    return float(config.reg_temp_min_c + depletion * (upper - config.reg_temp_min_c))


# [LD] 염 질량을 보존하면 목표 농도에서 물의 질량은 염 질량 × (1/목표 농도 − 1)이다. 이보다 많은 물의 질량을 debt[kg]로 둔다.
def regeneration_water_demand(salt_kg, water_kg, target_xi, absorption_kg_s,
                              recovery_time_s, dt_s):
    """Feed forward absorption; recover accumulated dilution over a finite time."""
    debt = max(water_kg - salt_kg * (1 / target_xi - 1), 0.0)
    # Finish a negligible recovery tail rather than running indefinitely.
    # [LD] 필요한 단위시간당 수분 방출량[kg/s]은 현재 수분 제거량[kg/s]과 누적된 초과 수분량을 회복시간[s]으로 나눈 값의 합이다.
    horizon = dt_s if debt <= 1e-5 * (salt_kg + water_kg) else max(recovery_time_s, dt_s)
    return max(absorption_kg_s + debt / horizon, 0.0)


# [LD] 가동 모듈 수별 공기 유량 범위와 송풍기 제어 범위의 공통 구간을 계산한다.
def regeneration_vav_domains(config, installed_modules):
    """Feasible ON flows inside the FIXED installed bank, never virtual modules."""
    module_min, module_max = regeneration_air_domain(config)
    absorber_air = config.sa_abs_m3h / 3600 * config.rho_air_kg_m3
    low = absorber_air * config.reg_min_air_ratio
    high = (installed_modules * module_max if config.reg_max_air_ratio is None
            else absorber_air * config.reg_max_air_ratio)
    domains = []
    for n in range(1, installed_modules + 1):
        a, b = max(low, n * module_min), min(high, n * module_max)
        if a <= b + 1e-12:
            domains.append((n, a, b))
    return domains


# [LD] 기존 변풍량 제어 경로다. 정해진 액기비에서 가동 모듈 수, 공기 유량, 운전시간 비율을 조절한다.
def controlled_vav_regeneration(config, ta, rh, w_oa, h_oa, modules, xi, requested):
    """Fan/pump VAV at fixed L/G; stage modules without violating per-module flow.

    Minimize feasible inlet temperature first, then total air flow. This is a
    proposed controller, not a new empirical fit. Low load below the minimum
    ON-state capacity uses duty cycling; it does not run below the ON flow floor.
    """
    domains = regeneration_vav_domains(config, modules)
    if not domains:
        raise ValueError("재생 VAV 풍량 범위와 설치 모듈의 실험 유량 범위가 겹치지 않습니다.")
    _, module_max = regeneration_air_domain(config)
    upper = min(config.reg_temp_max_c, max(config.reg_temp_min_c, config.t_reg_in_target_c))
    def rates(temp, concentration=xi):
        unit = regenerator_block(ta, rh, w_oa, h_oa, config.p_atm_kpa,
            module_max, module_max*config.reg_fixed_lg, temp, concentration,
            np.nan, config.eff_enthalpy)["m_water_desorb"]
        # The existing Liu correlation: n*(A/n)^.1649*(L/G*A/n)^.4818.
        def rate(n, air):
            return min(unit*n*(air/(n*module_max))**.6467, .8*air*config.reg_fixed_lg)
        return rate
    high_rate = rates(upper)
    maximum = max(high_rate(n,b) for n,a,b in domains)
    target_rate = rates(upper, config.xi_target)
    target_capacity = max(target_rate(n,b) for n,a,b in domains)
    temp = upper
    if config.reg_temp_auto_control and maximum >= requested:
        low, high = config.reg_temp_min_c, upper
        low_rate = rates(low)
        if max(low_rate(n,b) for n,a,b in domains) >= requested:
            high = low
        else:
            for _ in range(10):
                mid = (low+high)/2
                rate = rates(mid)
                if max(rate(n,b) for n,a,b in domains) >= requested: high=mid
                else: low=mid
        temp=high
    rate = rates(temp)
    candidates=[]
    for n,a,b in domains:
        cap=rate(n,b)
        air=min(b,max(a,b*(max(requested,0)/max(cap,1e-12))**(1/.6467)))
        candidates.append((n,air,rate(n,air)))
    feasible=[r for r in candidates if r[2]>=requested-1e-10]
    n,air,_=min(feasible,key=lambda r:(r[1],r[0])) if feasible else max(candidates,key=lambda r:r[2])
    result=parallel_regenerator_block(ta,rh,w_oa,h_oa,config.p_atm_kpa,
        air,air*config.reg_fixed_lg,n,temp,xi,np.nan,config.eff_enthalpy)
    result.update(controlled_air_kg_s=air,controlled_solution_kg_s=air*config.reg_fixed_lg,controlled_modules=n)
    capacity=result["m_water_desorb"]
    duty=min(max(requested,0)/capacity,1.) if capacity>0 else 0.
    return result,temp,duty,maximum,target_capacity


# [LD] 기존 재생기 제어에서는 요청한 수분 방출량과 가동 시 방출 가능한 양을 비교해 가동시간 비율을 0~1로 제한한다.
def controlled_regeneration(config, ta, rh, w_oa, h_oa, air_flow, solution_flow,
                            modules, xi, requested_kg_s):
    """Select temperature, then real run-time fraction at validated on-state flows.

    The correlation is never clipped to the requested water rate. All returned
    rates are instantaneous ON-state rates; the caller integrates the duty.
    """
    upper = float(np.clip(config.t_reg_in_target_c, config.reg_temp_min_c, config.reg_temp_max_c))

    if config.reg_vav_control and config.reg_capacity_auto_size:
        return controlled_vav_regeneration(config, ta, rh, w_oa, h_oa, modules, xi, requested_kg_s)

    if config.reg_capacity_auto_size:
        amin, amax = regeneration_air_domain(config)
        amin, amax = amin * modules, amax * modules
        def evaluate(t, air=amax, concentration=xi):
            return parallel_regenerator_block(ta, rh, w_oa, h_oa, config.p_atm_kpa,
                air, air * config.reg_fixed_lg, modules, t, concentration, np.nan, config.eff_enthalpy)
        maximum = evaluate(upper)
        target_capacity = evaluate(upper, concentration=config.xi_target)["m_water_desorb"]
        temperature = upper
        if config.reg_temp_auto_control and maximum["m_water_desorb"] >= requested_kg_s:
            low, high = config.reg_temp_min_c, upper
            if evaluate(low)["m_water_desorb"] >= requested_kg_s:
                high = low
            else:
                for _ in range(10):
                    mid = (low + high) / 2
                    if evaluate(mid)["m_water_desorb"] >= requested_kg_s:
                        high = mid
                    else:
                        low = mid
            temperature = high
        base = evaluate(temperature)["m_water_desorb"]
        # At fixed L/G both mass flows scale together: exponent 0.1649 + 0.4818.
        scale = min(max(requested_kg_s, 0) / max(base, 1e-12), 1.) ** (1 / .6467)
        air = float(np.clip(amax * scale, amin, amax))
        result = evaluate(temperature, air)
        result.update(controlled_air_kg_s=air, controlled_solution_kg_s=air * config.reg_fixed_lg)
        capacity = result["m_water_desorb"]
        duty = min(max(requested_kg_s, 0) / capacity, 1.) if capacity > 0 else 0.
        return result, temperature, duty, maximum["m_water_desorb"], target_capacity

    if config.reg_flow_auto_control:
        # Proposed controller, not a fitted correlation: independent on-state
        # air/solution flows within the existing per-module domain. Module count
        # stays fixed. Use lowest feasible temperature, then lowest solution flow
        # among three air-flow candidates (ties prefer lower air flow).
        amin, amax = modules * config.reg_module_air_min_kg_s, modules * config.reg_module_air_max_kg_s
        smin, smax = modules * config.reg_module_solution_min_kg_s, modules * config.reg_module_solution_max_kg_s
        def at(t, a=amax, s=smax, concentration=xi):
            return parallel_regenerator_block(ta, rh, w_oa, h_oa, config.p_atm_kpa,
                a, s, modules, t, concentration, np.nan, config.eff_enthalpy)
        maximum = at(upper)
        target_capacity = at(upper, concentration=config.xi_target)["m_water_desorb"]
        temperature = upper
        if config.reg_temp_auto_control:
            low = config.reg_temp_min_c
            if at(low)["m_water_desorb"] >= requested_kg_s:
                temperature = low
            elif maximum["m_water_desorb"] >= requested_kg_s:
                hi = upper
                for _ in range(10):
                    mid = (low + hi) / 2
                    if at(mid)["m_water_desorb"] >= requested_kg_s:
                        hi = mid
                    else:
                        low = mid
                temperature = hi
        candidates = []
        for air in (amin, (amin + amax) / 2, amax):
            base = at(temperature, air, smax)["m_water_desorb"]
            solution = float(np.clip(smax * (max(requested_kg_s, 0) / max(base, 1e-12)) ** (1 / .4818), smin, smax))
            result = at(temperature, air, solution)
            candidates.append((result, air, solution))
        feasible = [c for c in candidates if c[0]["m_water_desorb"] >= requested_kg_s - 1e-10]
        selected, air, solution = min(feasible, key=lambda c:(c[2], c[1])) if feasible else max(candidates, key=lambda c:c[0]["m_water_desorb"])
        selected["controlled_air_kg_s"] = air
        selected["controlled_solution_kg_s"] = solution
        capacity = selected["m_water_desorb"]
        return selected, temperature, min(max(requested_kg_s, 0) / capacity, 1.) if capacity > 0 else 0., maximum["m_water_desorb"], target_capacity

    def evaluate(temp, concentration=xi):
        return parallel_regenerator_block(ta, rh, w_oa, h_oa, config.p_atm_kpa,
            air_flow, solution_flow, modules, temp, concentration, np.nan, config.eff_enthalpy)

    maximum = evaluate(upper)
    target_capacity = evaluate(upper, config.xi_target)["m_water_desorb"]
    selected, temperature = maximum, upper
    if config.reg_temp_auto_control and requested_kg_s < maximum["m_water_desorb"]:
        lower = config.reg_temp_min_c
        low_result = evaluate(lower)
        if low_result["m_water_desorb"] >= requested_kg_s:
            selected, temperature = low_result, lower
        else:
            # Monotonic T^3.223 correlation within its prescribed domain.
            high = upper
            for _ in range(12):
                middle = (lower + high) / 2
                if evaluate(middle)["m_water_desorb"] < requested_kg_s:
                    lower = middle
                else:
                    high = middle
            temperature = high
            selected = evaluate(temperature)
    capacity = selected["m_water_desorb"]
    duty = min(max(requested_kg_s, 0.0) / capacity, 1.0) if capacity > 0 else 0.0
    return selected, temperature, duty, maximum["m_water_desorb"], target_capacity


# [LD] 기존 재생기 경험식을 유지한 부분이다. 웹의 dong-numerical 모델에서는 dong_numerical_loop.py의 교차류 해석을 사용한다.
def regenerator_block(
    ta,
    rh,
    w_oa,
    h_oa,
    p_atm,
    m_dot_oa_reg,
    m_dot_sol_in,
    t_sol_in,
    xi_in,
    m_water_absorb_ref,
    eff_enthalpy,
):
    # [LD] 기존 재생용 증기압 다항식은 Lim과 Jeong(2018)의 Table 2(b)와 같은 계수다. 제습기 입구 평형압 계산과 구별한다.
    a3, a4, a5 = 16.294, -0.8893, 0.01927
    b3, b4, b5 = 74.3, -1.8035, -0.01875
    c3, c4, c5 = -226.4, 7.49, -0.039
    p_sol = (a3 + a4 * t_sol_in + a5 * t_sol_in**2)
    p_sol += (b3 + b4 * t_sol_in + b5 * t_sol_in**2) * xi_in
    p_sol += (c3 + c4 * t_sol_in + c5 * t_sol_in**2) * xi_in**2
    p_sol = max(1e-6, min(p_sol, 0.98 * p_atm))
    w_eq = 0.622 * p_sol / (p_atm - p_sol)
    if (m_dot_sol_in <= 0) or (m_dot_oa_reg <= 0) or (w_eq <= w_oa):
        return {
            "w_eq": w_eq,
            "eff": 0.0,
            "T_air_out": ta,
            "w_air_out": w_oa,
            "m_water_desorb": 0.0,
            "m_sol_out": m_dot_sol_in,
            "xi_out": xi_in,
            "h_sol_out": solution_enthalpy(xi_in, t_sol_in),
            "T_sol_out": t_sol_in,
        }

    m_reg_g_s = (
        6.602e-8
        * max(m_dot_oa_reg, 1e-9) ** 0.1649
        * max(w_oa, 1e-9) ** (-0.4617)
        * max(m_dot_sol_in, 1e-9) ** 0.4818
        * max(t_sol_in, 1e-9) ** 3.223
        * max(xi_in, 1e-9) ** (-2.9341)
    )
    # [LD] 경험식으로 계산한 수분 방출량[g/s]을 kg/s로 환산하고 방출 후 용액 질량유량과 농도를 갱신한다.
    m_water_desorb = max(m_reg_g_s / 1000, 0)
    if np.isfinite(m_water_absorb_ref) and m_water_absorb_ref > 0:
        m_water_desorb = min(m_water_desorb, 1.2 * m_water_absorb_ref)
    m_water_desorb = min(m_water_desorb, 0.8 * m_dot_sol_in)
    m_sol_out = max(m_dot_sol_in - m_water_desorb, 1e-9)
    xi_out = max(0.20, min(0.60, xi_in * m_dot_sol_in / m_sol_out))
    w_air_out = w_oa + m_water_desorb / m_dot_oa_reg
    eff = max(0, min(1.0, safe_div(w_air_out - w_oa, w_eq - w_oa)))
    t_air_out = max(ta, min(ta + eff * (t_sol_in - ta), t_sol_in))
    h_air_out = moist_air_enthalpy(t_air_out, w_air_out)
    h_sol_in = solution_enthalpy(xi_in, t_sol_in)
    h_sol_out = (h_sol_in * m_dot_sol_in - (h_air_out - h_oa) * m_dot_oa_reg) / max(
        m_sol_out, 1e-9
    )
    t_sol_out = solution_temperature_from_h(h_sol_out, xi_out)
    return {
        "w_eq": w_eq,
        "eff": eff,
        "T_air_out": t_air_out,
        "w_air_out": w_air_out,
        "m_water_desorb": m_water_desorb,
        "m_sol_out": m_sol_out,
        "xi_out": xi_out,
        "h_sol_out": h_sol_out,
        "T_sol_out": t_sol_out,
    }


# [LD] 병렬 운전을 가정해 한 모듈에 배분한 유량으로 성능을 계산하고 가동 모듈 전체의 수분 방출량을 합산한다.
def parallel_regenerator_block(
    ta,
    rh,
    w_oa,
    h_oa,
    p_atm,
    total_air_kg_s,
    total_solution_kg_s,
    module_count,
    t_sol_in,
    xi_in,
    total_water_absorb_ref,
    eff_enthalpy,
):
    module_reference = total_water_absorb_ref
    if np.isfinite(total_water_absorb_ref):
        module_reference = total_water_absorb_ref / module_count
    module_result = regenerator_block(
        ta,
        rh,
        w_oa,
        h_oa,
        p_atm,
        total_air_kg_s / module_count,
        total_solution_kg_s / module_count,
        t_sol_in,
        xi_in,
        module_reference,
        eff_enthalpy,
    )
    result = dict(module_result)
    result["m_water_desorb"] *= module_count
    result["m_sol_out"] *= module_count
    result["module_count"] = module_count
    return result


# [LD] 고정한 액기비로 용액 유량 한계를 건공기 유량 한계로 바꿔 두 조건을 함께 만족하는 범위를 찾는다.
def regeneration_air_domain(config):
    """Intersection of air and solution domains for a fixed mass-based L/G."""
    if not np.isfinite(config.reg_fixed_lg) or config.reg_fixed_lg <= 0:
        raise ValueError("재생 L/G는 양수여야 합니다.")
    low = max(config.reg_module_air_min_kg_s, config.reg_module_solution_min_kg_s / config.reg_fixed_lg)
    high = min(config.reg_module_air_max_kg_s, config.reg_module_solution_max_kg_s / config.reg_fixed_lg)
    if low > high + 1e-12:
        raise ValueError("재생 L/G와 모듈당 공기·용액 유량 범위를 동시에 만족할 수 없습니다.")
    return low, high


# [LD] 기존 모델의 설계 모듈 수 계산이다. 제습이 필요한 시간마다 목표 농도에서의 수분 방출 능력과 요구량을 비교한다.
def size_regeneration_bank(weather, config, absorber_air_kg_s):
    """Size at TARGET concentration, before dilution/protection can hide the load.

    Each installed module retains the correlation's geometry and flow domain.
    No arbitrary airflow-ratio budget is used by the website. A finite ratio
    remains available only for explicit legacy/counterfactual model audits.
    Capacity is sized once; runtime VAV cannot add installed modules.
    """
    _, air_max = regeneration_air_domain(config)
    budget = (float("inf") if config.reg_max_air_ratio is None
              else absorber_air_kg_s * config.reg_max_air_ratio)
    max_modules = (None if config.reg_max_air_ratio is None else
                   math.ceil(budget / air_max - 1e-10) if config.reg_vav_control
                   else math.floor(budget / air_max + 1e-10))
    if max_modules is not None and max_modules < 1:
        raise ValueError("재생 외기유량 상한이 모듈 1대의 설계유량보다 작습니다. 상한을 늘려주세요.")
    required, impossible, worst_time, peak_load = 1, 0, "", 0.
    budget_limited_hours = 0
    temp = float(np.clip(config.t_reg_in_target_c, config.reg_temp_min_c, config.reg_temp_max_c))
    for row in weather.itertuples(index=False):
        if not is_operation_hour(row.time, config):
            continue
        w = humidity_ratio_from_trh(row.Ta_degC, row.RH_pct, config.p_atm_kpa)
        if w <= (config.target_supply_w_g_kg + config.target_humidity_tolerance_g_kg) / 1000:
            continue
        need = absorber_air_kg_s * max(w - config.target_supply_w_g_kg / 1000, 0)
        peak_load = max(peak_load, need)
        r = regenerator_block(row.Ta_degC, row.RH_pct, w, moist_air_enthalpy(row.Ta_degC,w),
            config.p_atm_kpa, air_max, air_max * config.reg_fixed_lg, temp, config.xi_target, np.nan, config.eff_enthalpy)
        capacity = r["m_water_desorb"]
        if config.reg_vav_control and max_modules is not None:
            domains = regeneration_vav_domains(config, max_modules)
            available = max((capacity * n * (b / (n * air_max)) ** .6467
                             for n, a, b in domains), default=0.)
            if need > available + 1e-10:
                budget_limited_hours += 1
        if capacity <= 1e-12:
            impossible += 1
            continue
        count = max(1, math.ceil(need / capacity - 1e-10))
        if count > required:
            required, worst_time = count, str(row.time)
    if config.reg_vav_control:
        # A small residual load must still support the minimum 1x fan flow.
        required = max(required, math.ceil(absorber_air_kg_s * config.reg_min_air_ratio / air_max - 1e-10))
    installed = required if max_modules is None else min(required, max_modules)
    design_air = min(installed * air_max, budget)
    return {"modules": installed, "requiredModules": required,
        "limited": (max_modules is not None and required > max_modules) or impossible > 0 or budget_limited_hours > 0,
        "budgetLimitedHours": budget_limited_hours, "zeroCapacityHours": impossible,
        "sizingTime": worst_time, "peakLoadKgH": peak_load * 3600,
        "designAirKgS": design_air, "designSolutionKgS": design_air * config.reg_fixed_lg,
        "airRatio": design_air / absorber_air_kg_s, "maxAirRatio": design_air / absorber_air_kg_s,
        "airRatioBudget": config.reg_max_air_ratio,
        "capacityBasis": "load-sized" if config.reg_max_air_ratio is None else "ratio-budget",
        "minAirRatio": config.reg_min_air_ratio if config.reg_vav_control else None}


# [LD] 계산 간격이 60초보다 짧아도 화면에 표시하는 기록은 분 단위로 묶는다. 질량과 열량은 합산하고 상태량은 별도로 집계한다.
def minute_trace_records(records):
    """Keep UI logs at 60 s while integrating a fast-turnover tank more finely."""
    groups = {}
    for record in records:
        groups.setdefault(record["time"][:16], []).append(record)
    output = []
    sums = {"absorbedKg", "desorbedKg", "regenHeatKWh"}
    ends = {"waterEndKg", "concentrationEnd", "tankTempEnd", "endSeconds"}
    starts = {"time", "waterStartKg", "concentrationStart", "tankTempStart", "startSeconds", "saltKg"}
    abs_fields = {"lg", "absTemp", "absSolutionFlow", "absAirOutTemp", "absSolutionOutTemp"}
    reg_fields = {"regTemp", "regAirFlow", "regSolutionFlow", "regAirOutTemp", "regSolutionOutTemp", "regModules", "regLg"}
    for group in groups.values():
        duration = sum(r["durationSeconds"] for r in group)
        merged = dict(group[0])
        for key in merged:
            if key in starts: continue
            if key in ends: merged[key] = group[-1][key]
            elif key in sums: merged[key] = sum(r[key] for r in group)
            elif key == "durationSeconds": merged[key] = duration
            elif key == "protection": merged[key] = any(r[key] for r in group)
            else:
                fraction = "absFraction" if key in abs_fields else "regFraction" if key in reg_fields else None
                weighted = [(r[key], r["durationSeconds"] * (r[fraction] if fraction else 1)) for r in group if r[key] is not None]
                total = sum(w for _,w in weighted)
                merged[key] = sum(v*w for v,w in weighted)/total if total else None
        output.append(merged)
    return output


# [SOLAR] ASOS의 기온과 상대습도 결측치는 보간한다. 수평면 전일사량은 1 MJ = 277.7778 Wh로 환산하고 결측치는 0으로 처리한다.
def read_asos_weather(filename: str | Path) -> pd.DataFrame:
    df = pd.read_csv(filename, sep="\t", encoding="cp949")
    df.columns = [str(c).strip() for c in df.columns]
    dt = pd.to_datetime(df["일시"].astype(str).str.strip(), errors="coerce")
    out = pd.DataFrame(
        {
            "time": dt,
            "Ta_degC": pd.to_numeric(df["기온(°C)"], errors="coerce").interpolate(),
            "RH_pct": pd.to_numeric(df["습도(%)"], errors="coerce").interpolate().clip(0, 100),
            "GHI_Wh_m2": pd.to_numeric(df["일사(MJ/m2)"], errors="coerce").fillna(0).clip(lower=0) * 277.7778,
        }
    )
    return out.dropna(subset=["time", "Ta_degC", "RH_pct", "GHI_Wh_m2"]).reset_index(drop=True)


# [SOLAR] EPW 또는 압축된 EPW의 LOCATION에서 위도·경도·표준시 시차를 읽는다. 이 경로는 시간당 한 개 자료를 전제로 한다.
def read_epw_weather(filename: str | Path) -> pd.DataFrame:
    opener = gzip.open if str(filename).lower().endswith('.gz') else open
    with opener(filename, 'rt', encoding='utf-8-sig') as stream:
        headers = [next(csv.reader([stream.readline()])) for _ in range(8)]
    location = headers[0]
    if len(location) < 10 or location[0] != 'LOCATION':
        raise ValueError('EPW LOCATION header is required; no implicit Seoul coordinates')
    site = dict(zip(('lat_deg', 'lon_deg', 'tz'), map(float, location[6:9])))
    if not (-90 <= site['lat_deg'] <= 90 and -180 <= site['lon_deg'] <= 180
            and -12 <= site['tz'] <= 14):
        raise ValueError('Invalid EPW latitude, longitude or time zone')
    if headers[7][0] != 'DATA PERIODS' or int(headers[7][2]) != 1:
        raise ValueError('Only hourly EPW records are supported')
    epw = pd.read_csv(filename, skiprows=8, header=None)
    # [SOLAR] 표준기상년의 월별 원 관측연도가 달라도 시간순으로 이어지게 월·일을 유지하고 평년인 2001년으로 정렬한다.
    # TMYx may use a different representative year for each month. Normalize it
    # to one non-leap year so timestep differences remain hourly at month edges.
    year = pd.Series(2001, index=epw.index)
    month = pd.to_numeric(epw.iloc[:, 1], errors="coerce")
    day = pd.to_numeric(epw.iloc[:, 2], errors="coerce")
    # [SOLAR] EPW의 시간 표기 1~24를 구간 시작 시각 0~23으로 바꾼다. 태양 위치는 각 시간의 중간 시각에 계산한다.
    hour = pd.to_numeric(epw.iloc[:, 3], errors="coerce").clip(1, 24) - 1
    time = pd.to_datetime(
        {"year": year, "month": month, "day": day, "hour": hour},
        errors="coerce",
    )
    out = pd.DataFrame(
        {
            "time": time,
            "Ta_degC": pd.to_numeric(epw.iloc[:, 6], errors="coerce"),
            "RH_pct": pd.to_numeric(epw.iloc[:, 8], errors="coerce").clip(0, 100),
            "GHI_Wh_m2": pd.to_numeric(epw.iloc[:, 13], errors="coerce").fillna(0).clip(lower=0),
        }
    )
    out = out.dropna(subset=["time", "Ta_degC", "RH_pct", "GHI_Wh_m2"]).reset_index(drop=True)
    out.attrs.update(solar_location=site, solar_location_source='EPW LOCATION header',
                     solar_midpoint_offset_hours=.5, record_duration_hours=1.)
    return out


def read_weather(filename: str | Path) -> pd.DataFrame:
    path = Path(filename)
    is_epw = path.name.lower().endswith((".epw", ".epw.gz"))
    return read_epw_weather(path) if is_epw else read_asos_weather(path)


# [SOLAR] Erbs 등의 시간별 상관식으로 수평면 전일사량을 산란 성분과 직달 성분으로 분리한다.
def decompose_ghi_erbs(time, ghi_wh_m2, lat_deg=37.5665, lon_deg=126.9780, tz=9,
                      midpoint_offset_hours=-.5):
    dt = pd.DatetimeIndex(time)
    n = dt.dayofyear.to_numpy()
    hour_mid = dt.hour.to_numpy() + dt.minute.to_numpy() / 60 + midpoint_offset_hours
    phi = np.deg2rad(lat_deg)
    # [SOLAR] 균시차[min]와 경도 보정으로 태양시를 구하고 시간각·적위·위도로 천정각의 코사인을 계산한다.
    b = np.deg2rad(360 * (n - 81) / 364)
    eot_min = 9.87 * np.sin(2 * b) - 7.53 * np.cos(b) - 1.5 * np.sin(b)
    solar_time = hour_mid + (4 * (lon_deg - 15 * tz) + eot_min) / 60
    omega = np.deg2rad(15 * (solar_time - 12))
    delta = np.deg2rad(23.45 * sind(360 * (284 + n) / 365))
    cos_zenith = np.sin(phi) * np.sin(delta) + np.cos(phi) * np.cos(delta) * np.cos(omega)
    cos_zenith = np.maximum(cos_zenith, 0)
    # [SOLAR] 지구와 태양 사이의 거리 변화를 반영해 대기권 밖 수평면 일사강도를 추정한다. 태양상수는 1,367 W/m²다.
    e0 = 1 + 0.033 * cosd(360 * n / 365)
    i0h = 1367 * e0 * cos_zenith
    i0h[cos_zenith <= 1e-6] = 0
    # [SOLAR] 한 시간의 수평면 전일사량과 같은 시간에 해당하는 대기권 밖 일사량의 비로 청명지수 kt를 구한다.
    kt = np.zeros_like(ghi_wh_m2, dtype=float)
    sun_up = i0h > 1e-6
    kt[sun_up] = ghi_wh_m2[sun_up] / i0h[sun_up]
    kt = np.clip(kt, 0, 1.2)
    # [SOLAR] 청명지수 0.22와 0.80을 경계로 산란일사 비율을 나누어 계산한다. 산란 성분은 전일사량을 넘지 않게 한다.
    diffuse_fraction = np.ones_like(kt)
    low = kt <= 0.22
    mid = (kt > 0.22) & (kt <= 0.80)
    high = kt > 0.80
    diffuse_fraction[low] = 1 - 0.09 * kt[low]
    diffuse_fraction[mid] = (
        0.9511
        - 0.1604 * kt[mid]
        + 4.388 * kt[mid] ** 2
        - 16.638 * kt[mid] ** 3
        + 12.336 * kt[mid] ** 4
    )
    diffuse_fraction[high] = 0.165
    diffuse_fraction = np.clip(diffuse_fraction, 0, 1)
    # [SOLAR] 수평면 산란일사량(DHI)을 뺀 직달 성분을 천정각의 코사인으로 나눠 법선면 직달일사량(DNI)을 구한다.
    dhi = ghi_wh_m2 * diffuse_fraction
    beam_horizontal = np.maximum(ghi_wh_m2 - dhi, 0)
    dni = np.zeros_like(ghi_wh_m2, dtype=float)
    dni[sun_up] = beam_horizontal[sun_up] / np.maximum(cos_zenith[sun_up], 1e-6)
    return np.maximum(dni, 0), dhi


# [SOLAR] 등방성 산란 가정으로 경사면 일사량을 구한다. 집열기 경사각 β와 정남향 기준 방위각 γ를 적용한다.
def tilted_irradiance_isotropic(
    time,
    ghi_wh_m2,
    dni_wh_m2,
    dhi_wh_m2,
    tilt_deg=30,
    azimuth_from_south_deg=0,
    ground_reflectance=0.20,
    lat_deg=37.5665,
    lon_deg=126.9780,
    tz=9,
    midpoint_offset_hours=-.5,
):
    dt = pd.DatetimeIndex(time)
    n = dt.dayofyear.to_numpy()
    hour_local = dt.hour.to_numpy() + dt.minute.to_numpy() / 60 + midpoint_offset_hours
    beta = np.deg2rad(tilt_deg)
    gamma = np.deg2rad(azimuth_from_south_deg)
    phi = np.deg2rad(lat_deg)
    b = np.deg2rad(360 * (n - 81) / 364)
    eot_min = 9.87 * np.sin(2 * b) - 7.53 * np.cos(b) - 1.5 * np.sin(b)
    solar_time = hour_local + (4 * (lon_deg - 15 * tz) + eot_min) / 60
    omega = np.deg2rad(15 * (solar_time - 12))
    delta = np.deg2rad(23.45 * sind(360 * (284 + n) / 365))
    cos_zenith = np.sin(phi) * np.sin(delta) + np.cos(phi) * np.cos(delta) * np.cos(omega)
    cos_zenith = np.maximum(cos_zenith, 0)
    # [SOLAR] 직달일사는 집열면에 투영하며 태양이 집열기 뒤에 있으면 입사각의 코사인을 0으로 둔다.
    cos_incidence = (
        np.sin(delta) * np.sin(phi) * np.cos(beta)
        - np.sin(delta) * np.cos(phi) * np.sin(beta) * np.cos(gamma)
        + np.cos(delta) * np.cos(phi) * np.cos(beta) * np.cos(omega)
        + np.cos(delta) * np.sin(phi) * np.sin(beta) * np.cos(gamma) * np.cos(omega)
        + np.cos(delta) * np.sin(beta) * np.sin(gamma) * np.sin(omega)
    )
    cos_incidence = np.maximum(cos_incidence, 0)
    # [SOLAR] 직달 성분에 하늘과 지면의 형상계수 (1±cosβ)/2로 환산한 산란일사와 지면 반사일사를 더한다.
    beam_tilt = dni_wh_m2 * cos_incidence
    diffuse_tilt = dhi_wh_m2 * (1 + np.cos(beta)) / 2
    ground_tilt = ghi_wh_m2 * ground_reflectance * (1 - np.cos(beta)) / 2
    return np.maximum(beam_tilt + diffuse_tilt + ground_tilt, 0)


# [SOLAR] 시간별 기상자료를 제습·재생 해석과 집열 해석에 함께 사용한다. 시간 중복과 역순 여부를 먼저 확인한다.
def prepare_weather(weather_file: str | Path, collector: CollectorConfig, config: SystemConfig) -> pd.DataFrame:
    weather = read_weather(weather_file)
    # Supported inputs contain one hour of radiation per record. A calendar
    # gap (missing hours or deselected months) is NOT an integration duration.
    if weather['time'].duplicated().any() or not weather['time'].is_monotonic_increasing:
        raise ValueError('Weather timestamps must be unique and increasing')
    weather['dt_h'] = float(weather.attrs.get('record_duration_hours', 1.))
    weather['dt_s'] = weather['dt_h'] * 3600
    # [SOLAR] 좌표가 포함된 EPW는 해당 지점을 사용한다. 위치 정보가 없는 기존 ASOS 입력의 기본 좌표는 서울이다.
    site = weather.attrs.get('solar_location', dict(lat_deg=37.5665, lon_deg=126.9780, tz=9))
    solar_args = dict(**site, midpoint_offset_hours=weather.attrs.get('solar_midpoint_offset_hours', -.5))
    weather.attrs.setdefault('solar_location', site)
    weather.attrs.setdefault('solar_location_source', 'legacy Seoul assumption for ASOS input')
    dni, dhi = decompose_ghi_erbs(weather["time"], weather["GHI_Wh_m2"].to_numpy(), **solar_args)
    it = tilted_irradiance_isotropic(
        weather["time"],
        weather["GHI_Wh_m2"].to_numpy(),
        dni,
        dhi,
        collector.tilt_deg,
        collector.azimuth_from_south_deg,
        collector.ground_reflectance,
        **solar_args,
    )
    weather["DNI_Wh_m2"] = dni
    weather["DHI_Wh_m2"] = dhi
    weather["IT_COLLECTOR_Wh_m2"] = it
    selected_months = tuple(dict.fromkeys(int(month) for month in config.sim_months))
    if not selected_months or any(month < 1 or month > 12 for month in selected_months):
        raise ValueError("시뮬레이션 월은 1~12월 중 하나 이상이어야 합니다.")
    mask = weather["time"].dt.month.isin(selected_months)
    weather = weather.loc[mask].reset_index(drop=True)
    if weather.empty:
        raise ValueError("선택한 월에 해당하는 기상 데이터가 없습니다.")
    # Selected periods advance simulated time only. No unobserved weather or
    # off-period tank evolution is fabricated between disjoint selections.
    weather['PERIOD_GAP_BEFORE'] = weather['time'].diff().dt.total_seconds().gt(3600)
    # [SOLAR] 경사면 일사량[Wh/m²]을 해당 자료의 지속시간[h]으로 나눠 평균 일사강도[W/m²]를 구한다.
    weather["GT_COLLECTOR_W_m2"] = weather["IT_COLLECTOR_Wh_m2"] / weather["dt_h"]
    return weather


# [SOLAR] 시간별 축열 해석에서는 현재 축열조 온도와 외기온도를 쓴다. 월별 열수지용 집열량은 server.py에서 별도로 산정한다.
def collector_output_w_m2(collector: CollectorConfig, gt_w_m2, t_tes_c, ta_c):
    s_abs = collector.tau_alpha * gt_w_m2
    # [SOLAR] 진공관형의 단위면적당 열생산율[W/m²]은 η₀G_T − a₁ΔT − a₂ΔT²이다. 여기서는 음의 온도차를 0으로 제한한다.
    if collector.collector_type == "evacuated_tube":
        if gt_w_m2 <= 1:
            return 0.0, s_abs, 0.0
        dt_collector = max(t_tes_c - ta_c, 0)
        eta = collector.eta0_evacuated
        eta -= collector.a1_evacuated * dt_collector / gt_w_m2
        eta -= collector.a2_evacuated * dt_collector**2 / gt_w_m2
        eta = max(eta, 0.0)
        return gt_w_m2 * eta, s_abs, eta
    # [SOLAR] 평판형에는 Duffie와 Beckman이 설명한 Hottel–Whillier 관계식 FR[(τα)G_T − ULΔT]를 적용한다.
    # [SOLAR] 두 형식 모두 일사강도 1 W/m² 이하 또는 계산한 열생산율이 음수일 때 집열량을 0으로 둔다.
    q_raw = collector.fr * (s_abs - collector.ul_w_m2k * (t_tes_c - ta_c))
    return max(q_raw, 0.0) if gt_w_m2 > 1 else 0.0, s_abs, np.nan


# [LD] 해석마다 재생 모델에 맞는 용액 물성표를 지정한다. 계산이 끝나면 이전 설정을 복원한다.
def run_simulation(weather_file, collector_type, config=None, collector=None,
                   trace_time=None, trace_times=None):
    """Context-local thermodynamics; never mutate process-global properties.

    Explicit old model names remain for offline historical comparisons only.
    The web simulation endpoints accept only Dong numerical operation.
    """
    from backend.dong_numerical_loop import MODEL, PROPERTIES, configure
    config = config or SystemConfig()
    properties = PROPERTIES if config.reg_model == MODEL else None
    if properties is not None:
        config = configure(config)
        properties.enthalpy(config.xi_tank_init, config.t_solution_tank_init_c)
    token = active_properties.set(properties)
    try:
        return _run_simulation(weather_file, collector_type, config, collector,
                               trace_time, trace_times)
    finally:
        active_properties.reset(token)


def _run_simulation(
    weather_file: str | Path,
    collector_type: CollectorType,
    config: SystemConfig | None = None,
    collector: CollectorConfig | None = None,
    trace_time: str | None = None,
    trace_times: list | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    config = config or SystemConfig()
    collector = collector or CollectorConfig.for_type(collector_type)
    weather = prepare_weather(weather_file, collector, config)
    hybrid = None
    # [LD] 웹 계산의 재생기 경로다. 교차류 격자의 국소 열·물질수지 및 모듈 운전 계산은 DongNumericalLoop를 참조한다.
    if config.reg_model == "dong-numerical":
        from backend.dong_numerical_loop import DongNumericalLoop
        hybrid = DongNumericalLoop(config)
    elif config.reg_model != "liu":
        if config.reg_model not in ("hybrid-upper-chung-dong-research", "dong-only-chung-research"):
            raise ValueError("Unknown regeneration model")
        if not config.reg_capacity_auto_size or not config.reg_vav_control:
            raise ValueError("Hybrid research loop requires load sizing and variable airflow")
        from backend.hybrid_loop import HybridLoop, DongLoop
        loop_type = DongLoop if config.reg_model == "dong-only-chung-research" else HybridLoop
        hybrid = loop_type(config)
    trace_stamp = pd.Timestamp(trace_time) if trace_time is not None else None
    trace_stamps = set(pd.Timestamp(t) for t in (trace_times or []))
    if trace_stamp is not None:
        trace_stamps.add(trace_stamp)
    trace_end = max(trace_stamps) if trace_stamps else None
    if trace_stamp is not None and not weather.time.eq(trace_stamp).any():
        raise ValueError("선택한 시점이 계산 기상 구간에 없습니다.")
    trace_steps = []

    # [LD] 외기도입량[m³/h]을 3,600으로 나누고 공기 밀도를 곱해 건공기 질량유량[kg/s]을 근사한다. 용액 질량유량은 L/G와 G의 곱이다.
    m_dot_oa_abs = config.sa_abs_m3h / 3600 * config.rho_air_kg_m3
    m_dot_sol_abs_cmd = config.lg_ratio_abs * m_dot_oa_abs
    m_dot_oa_reg = config.sa_abs_m3h / 3600 * config.sa_reg_factor * config.rho_air_kg_m3
    m_dot_sol_reg_design = config.lg_ratio_reg_design * m_dot_oa_reg
    abs_module_count = required_parallel_modules(
        m_dot_oa_abs,
        m_dot_sol_abs_cmd,
        config.abs_module_air_min_kg_s,
        config.abs_module_air_max_kg_s,
        config.abs_module_solution_min_kg_s,
        config.abs_module_solution_max_kg_s,
        "흡수기",
    )
    reg_module_count = 1 if config.reg_model == "dong-numerical" else required_parallel_modules(
        m_dot_oa_reg,
        m_dot_sol_reg_design,
        config.reg_module_air_min_kg_s,
        config.reg_module_air_max_kg_s,
        config.reg_module_solution_min_kg_s,
        config.reg_module_solution_max_kg_s,
        "재생기",
    )
    regeneration_design = None
    # [LD] 재생기 자동 설계에서는 모듈 수와 설계 유량을 모델별 절차로 결정한다. 실제 가동 모듈 수는 계산 구간마다 다시 정한다.
    if config.reg_capacity_auto_size:
        regeneration_design = (hybrid.size(weather, config, m_dot_oa_abs) if hybrid else
                               size_regeneration_bank(weather, config, m_dot_oa_abs))
        reg_module_count = regeneration_design["modules"]
        m_dot_oa_reg = regeneration_design["designAirKgS"]
        m_dot_sol_reg_design = regeneration_design["designSolutionKgS"]
    m_dot_sol_abs_cmd = bounded_solution_flow(
        m_dot_sol_abs_cmd,
        abs_module_count,
        config.abs_module_solution_min_kg_s,
        config.abs_module_solution_max_kg_s,
    )
    m_dot_sol_reg_design = bounded_solution_flow(
        m_dot_sol_reg_design,
        reg_module_count,
        config.reg_module_solution_min_kg_s,
        config.reg_module_solution_max_kg_s,
    )
    lg_ratio_abs_actual = m_dot_sol_abs_cmd / m_dot_oa_abs
    lg_ratio_reg_actual = m_dot_sol_reg_design / m_dot_oa_reg
    a_outlet = np.pi * config.d_outlet_m**2 / 4
    v_outlet = (config.sa_abs_m3h / 3600) / a_outlet

    # [LD] 제습기 용액 순환량[kg/s]과 체류시간[s]의 곱이 탱크 설정 질량보다 크면 그 값을 초기 용액 질량으로 채택한다.
    solution_tank_mass_kg = max(
        config.m_solution_tank_init_kg,
        m_dot_sol_abs_cmd * config.solution_tank_residence_time_s,
    )
    # [LD] 탱크 형상이 비슷하다고 가정해 열손실계수 UA를 질량비의 2/3승에 비례시킨다. 초기 질량을 염과 물로 나눠 저장한다.
    solution_tank_ua_w_k = config.ua_solution_tank_w_k * (
        solution_tank_mass_kg / config.m_solution_tank_init_kg
    ) ** (2 / 3)
    state_sol_m_salt = solution_tank_mass_kg * config.xi_tank_init
    state_sol_m_water = solution_tank_mass_kg * (1 - config.xi_tank_init)
    state_sol_t = config.t_solution_tank_init_c
    # [SOLAR] 축열조 물의 체적[L]을 m³로 바꿔 물의 질량[kg]을 구한다. LiCl을 담는 공용 수용액탱크와 독립된 상태량이다.
    state_tes_m = config.rho_w_kg_m3 * config.v_tes_l / 1000
    state_tes_t = config.t_tes_init_c
    integration_step_s = config.dt_internal_s
    if config.reg_capacity_auto_size:
        # Explicit mixed-tank balance must not exchange multiple inventories in
        # one step. Retain existing physical tank size; refine time, not volume.
        # [LD] 최대 농도에서 가능한 최소 용액 보유량과 두 장치의 최대 합산 순환량으로 안전한 계산 간격[s]을 정한다.
        min_inventory = solution_tank_mass_kg * config.xi_tank_init / max(config.xi_target, config.xi_tank_init)
        max_circulation = abs_module_count * config.abs_module_solution_max_kg_s + m_dot_sol_reg_design
        # [LD] 한 구간의 순환량을 최소 보유량의 50% 이하로 제한하는 수치 계산 규칙이다. 60초를 정수로 등분해 간격을 맞춘다.
        safe_step = min(config.dt_internal_s, .5 * min_inventory / max(max_circulation, 1e-9))
        integration_step_s = 60 / max(1, math.ceil(60 / safe_step))

    rows = []
    regen_cycle_active = False
    absorber_protection_active = False
    previous_schedule_on = False
    control_cache_hits = 0
    reg_module_on_seconds = {}
    # [LD] 한 시간 동안 외기의 건구온도와 상대습도를 고정하고 더 짧은 계산 구간마다 탱크의 온도와 농도를 갱신한다.
    for k, row in weather.iterrows():
        ta = float(row.Ta_degC)
        rh = float(row.RH_pct)
        w_oa = humidity_ratio_from_trh(ta, rh, config.p_atm_kpa)
        h_oa = moist_air_enthalpy(ta, w_oa)
        dt_s = float(row.dt_s)
        dt_h = float(row.dt_h)
        # [LD] n_sub는 한 시간의 계산 구간 수다. 질량유량의 적분에는 초, 가열부하의 적분에는 시간을 사용한다.
        n_sub = max(1, round(dt_s / integration_step_s))
        dt_sub_s = dt_s / n_sub
        dt_sub_h = dt_sub_s / 3600

        m_sol_start = state_sol_m_salt + state_sol_m_water
        xi_start = state_sol_m_salt / m_sol_start
        t_sol_start = state_sol_t
        t_tes_start = state_tes_t
        tes_avail_start = state_tes_m * config.cp_w_j_kgk * max(state_tes_t - config.t_tes_min_c, 0) / 3600 / 1000
        schedule_on = is_operation_hour(row.time, config)
        post_schedule_recovery = should_start_post_schedule_recovery(
            previous_schedule_on,
            schedule_on,
            xi_start,
            config.xi_target,
        )
        if post_schedule_recovery:
            regen_cycle_active = True
        # [LD] 목표 10.0 g/kgDA와 허용 편차 0.5 g/kgDA인 경우 환기 중 외기가 10.5 g/kgDA를 넘으면 제습을 요청한다.
        accepted_upper_w_kgkg = (
            config.target_supply_w_g_kg + config.target_humidity_tolerance_g_kg
        ) / 1000
        ld_needed_hour = schedule_on and w_oa > accepted_upper_w_kgkg
        # [LD] 목표까지 제거할 수분량과 허용 상한까지만 낮출 때 필요한 최소 수분량[kg/h]을 각각 구한다.
        target_moisture_removal_kg_h = (
            m_dot_oa_abs * max(w_oa - config.target_supply_w_g_kg / 1000, 0) * 3600
            if schedule_on
            else 0.0
        )
        acceptable_min_moisture_removal_kg_h = (
            m_dot_oa_abs * max(w_oa - accepted_upper_w_kgkg, 0) * 3600
            if schedule_on
            else 0.0
        )
        # [LD] 시간별로 수분량[kg], 에너지[kWh], 운전시간[s] 등을 0에서 누적한다. 탱크 상태는 직전 시간의 마지막 값을 유지한다.
        acc = {
            "abs_water": 0.0,
            "des_water": 0.0,
            "abs_cooling_kWh": 0.0,
            "reg_need_kWh": 0.0,
            "tes_kWh": 0.0,
            "aux_kWh": 0.0,
            "latent_kWh": 0.0,
            "reg_mdot_time": 0.0,
            "reg_air_mdot_time": 0.0,
            "reg_module_time": 0.0,
            "reg_temp_time": 0.0,
            "reg_active_time": 0.0,
            "reg_peak_modules": 0,
            "reg_peak_air": 0.,
            "reg_peak_solution": 0.,
            "reg_peak_rate": 0.,
            "xi_min": xi_start,
            "xi_max": xi_start,
            "tank_t_min": t_sol_start,
            "tank_t_max": t_sol_start,
            "abs_lg_time": 0.0,
            "abs_mdot_time": 0.0,
            "abs_temp_time": 0.0,
            "abs_heating_kWh": 0.0,
            "reg_cooling_kWh": 0.0,
            "hx_residual_kWh": 0.0,
            "abs_active_time": 0.0,
            "supply_enthalpy_time": h_oa * dt_s,
            "abs_process_fraction_time": 0.,
            "abs_bypass_limited_time": 0.,
            "incident_kWh": 0.0,
            "absorbed_kWh": 0.0,
            "collector_kWh": 0.0,
            "tes_loss_kWh": 0.0,
            "tes_dump_kWh": 0.0,
            "tes_net_kWh": 0.0,
            "res_tes_kWh": 0.0,
            "res_sol_kJ": 0.0,
            "reg_requested_water": 0.0,
            "reg_capacity_deficit_time": 0.0,
            "reg_target_capacity_margin": 0.0,
            "reg_target_capacity_deficit_time": 0.0,
            "abs_protection_time": 0.0,
            "dong_active_time": 0.0,
            "dong_heat_kWh": 0.0,
            "salt_residual_max_kg": 0.0,
            "water_residual_max_kg": 0.0,
            "contactor_energy_residual_max_kw": 0.0,
        }
        last_abs = empty_absorber_result()
        last_reg = empty_regenerator_result()
        transfer = {side: dict(actual=0.0, potential=0.0, invalid_s=0.0, outside_s=0.0)
                    for side in ("ABS", "REG")}
        hour_abs_on = False
        hour_reg_on = False
        hour_aux_on = False
        regen_reason = ""
        # [LD] 같은 시간 안에서 농도와 제어 입력이 정확히 일치할 때만 이전 구간의 계산을 재사용한다.
        # Weather and equipment settings are constant inside this hour. Reuse
        # only exactly identical concentration/demand states, never quantize them.
        abs_control_cache, reg_control_cache = {}, {}

        # [LD] 각 계산 구간이 시작될 때 염과 물의 질량으로 농도를 구하고 용액 질량과 비엔탈피의 곱으로 에너지[kJ]를 계산한다.
        for _ in range(n_sub):
            trace_before = {key: acc[key] for key in ("abs_water", "des_water", "abs_active_time", "reg_active_time", "reg_need_kWh")} if row.time in trace_stamps else None
            m_salt_0 = state_sol_m_salt
            m_water_0 = state_sol_m_water
            m_sol_0 = m_salt_0 + m_water_0
            xi_0 = m_salt_0 / m_sol_0
            t_sol_0 = state_sol_t
            h_sol_0 = solution_enthalpy(xi_0, t_sol_0)
            u_sol_0 = m_sol_0 * h_sol_0
            t_tes_0 = state_tes_t

            # [SOLAR] 단위면적당 열생산율[W/m²]에 집열면적을 곱해 총 집열 출력[W]을 구한다. 축열조와 외기의 온도차로 열손실을 계산한다.
            qu_w_m2, s_abs_w_m2, _eta = collector_output_w_m2(collector, float(row.GT_COLLECTOR_W_m2), t_tes_0, ta)
            qcollector_w = collector.area_m2 * qu_w_m2
            qincident_w = collector.area_m2 * float(row.GT_COLLECTOR_W_m2)
            qabsorbed_w = collector.area_m2 * s_abs_w_m2
            qloss_tes_w = config.ua_tes_w_k * (t_tes_0 - ta)

            # [LD] 농도에 따라 재생을 시작하거나 종료한다. 제습 중에는 탱크가 너무 희석되기 전에 수분을 방출하도록 재생을 함께 요청한다.
            if xi_0 <= config.xi_regen_on + 1e-12:
                regen_cycle_active = True
            elif xi_0 >= config.xi_target - 1e-12:
                regen_cycle_active = False

            # [LD] 제습 중지 농도 이하면 보호 상태로 전환하고 재개 농도 이상으로 회복하면 해제한다.
            if xi_0 <= config.xi_abs_stop + 1e-12:
                absorber_protection_active = True
            elif xi_0 >= min(config.xi_abs_restart, config.xi_target) - 1e-12:
                absorber_protection_active = False
            abs_on = ld_needed_hour and not absorber_protection_active
            # Start alongside absorption instead of waiting for the validity floor.
            regen_cycle_active = regen_cycle_active or abs_on
            regen_by_solar = regen_cycle_active and (
                (qcollector_w > 50) or (t_tes_0 > config.t_tes_min_c + 1)
            )
            # Lim et al. binary regeneration: remain off until the lower
            # concentration threshold, then stay on until the upper setpoint.
            regen_by_aux = regen_cycle_active
            reg_on_request = regen_by_solar or regen_by_aux

            abs_ret_m, abs_ret_xi, abs_ret_h = 0.0, xi_0, h_sol_0
            reg_ret_m, reg_ret_xi, reg_ret_h = 0.0, xi_0, h_sol_0
            m_abs_in = 0.0
            m_reg_in = 0.0
            m_reg_air_active = 0.0
            reg_active_modules = 0
            reg_solution_t_controlled = config.t_reg_in_target_c
            qreg_need_w = 0.0
            qtes_to_reg_w = 0.0
            qaux_w = 0.0
            reg_duty = 0.0

            # [LD] 제습기가 가동되면 현재 용액 농도에서 목표 급기 절대습도를 만족하도록 용액 유량, 온도와 우회 비율을 정한다.
            if abs_on:
                m_abs_in = m_dot_sol_abs_cmd
                abs_res = abs_control_cache.get(xi_0) if config.control_cache_enabled else None
                if abs_res is not None:
                    control_cache_hits += 1
                else:
                    abs_res = controlled_parallel_absorber_block(
                        ta, rh, w_oa, h_oa, config.p_atm_kpa,
                        m_dot_oa_abs, m_abs_in, abs_module_count,
                        config.t_abs_in_target_c, xi_0, config.eff_enthalpy,
                        config.target_supply_w_g_kg / 1000,
                        config.abs_temp_auto_control,
                        auto_lg_control=config.lg_auto_control,
                        lg_ratio_min=config.lg_ratio_min,
                        lg_ratio_max=config.lg_ratio_max,
                    )
                    if config.control_cache_enabled:
                        if len(abs_control_cache) >= 64: abs_control_cache.clear()
                        abs_control_cache[xi_0] = abs_res
                abs_solution_t_controlled = abs_res["ABS_SOL_IN_T_CONTROLLED_degC"]
                m_abs_in = abs_res["ABS_SOL_IN_mdot_kg_s"]
                # [LD] 현재 염 질량에서 정지 농도에 도달할 때까지 흡수 가능한 물의 질량[kg]으로 제습기 가동시간 비율을 제한한다.
                water_headroom = max(m_salt_0 * (1 / config.xi_abs_stop - 1) - m_water_0, 0.0)
                abs_duty = min(1.0, water_headroom / max(abs_res["m_water_absorb"] * dt_sub_s, 1e-12))
                accumulate_transfer(transfer["ABS"], w_oa,
                    abs_res.get("contactor_w_air_out", abs_res["w_air_out"]), abs_res["w_eq"],
                    m_dot_oa_abs * abs_res.get("process_air_fraction", 1.0), dt_sub_s * abs_duty, False)
                h_abs_in = solution_enthalpy(xi_0, abs_solution_t_controlled)
                m_abs_in *= abs_duty
                qcool_abs_w = m_abs_in * max(h_sol_0 - h_abs_in, 0) * 1000
                abs_ret_m, abs_ret_xi, abs_ret_h = abs_res["m_sol_out"] * abs_duty, abs_res["xi_out"], abs_res["h_sol_out"]
                abs_res = dict(abs_res)
                abs_res["m_water_absorb"] *= abs_duty
                # [LD] 단위시간당 수분 제거량에 가동시간 비율을 이미 곱했으므로 구간 길이[s]만 곱해 제거한 물의 질량[kg]을 더한다.
                acc["abs_water"] += abs_res["m_water_absorb"] * dt_sub_s
                acc["abs_cooling_kWh"] += qcool_abs_w * dt_sub_h / 1000
                acc["abs_heating_kWh"] += m_abs_in * max(h_abs_in - h_sol_0, 0) * dt_sub_h
                acc["abs_lg_time"] += abs_res["ABS_LG_CONTROLLED"] * dt_sub_s * abs_duty
                acc["abs_mdot_time"] += m_abs_in * dt_sub_s
                acc["abs_temp_time"] += abs_solution_t_controlled * dt_sub_s * abs_duty
                acc["abs_active_time"] += dt_sub_s * abs_duty
                acc['supply_enthalpy_time'] += (moist_air_enthalpy(
                    abs_res['T_air_out'], abs_res['w_air_out'])-h_oa)*dt_sub_s*abs_duty
                acc['abs_process_fraction_time'] += abs_res.get('process_air_fraction', 1.)*dt_sub_s*abs_duty
                acc['abs_bypass_limited_time'] += bool(abs_res.get('bypass_target_limited'))*dt_sub_s*abs_duty
                acc["abs_protection_time"] += (1 - abs_duty) * dt_sub_s
                last_abs = abs_res
                hour_abs_on = True
            elif ld_needed_hour:
                acc["abs_protection_time"] += dt_sub_s

            # [LD] 재생기에서 방출할 수분량을 정할 때 이번 구간의 제습량과 직전까지 누적된 탱크 희석량을 모두 반영한다.
            if reg_on_request:
                absorbed_rate = last_abs["m_water_absorb"] if abs_on else 0.0
                requested_reg_rate = regeneration_water_demand(
                    m_salt_0, m_water_0, config.xi_target, absorbed_rate,
                    config.concentration_recovery_time_s, dt_sub_s)
                reg_key = (xi_0, requested_reg_rate)
                reg_control = reg_control_cache.get(reg_key) if config.control_cache_enabled else None
                if reg_control is not None:
                    control_cache_hits += 1
                else:
                    reg_control = (hybrid.control if hybrid else controlled_regeneration)(
                        config, ta, rh, w_oa, h_oa, m_dot_oa_reg, m_dot_sol_reg_design,
                        reg_module_count, xi_0, requested_reg_rate)
                    if config.control_cache_enabled:
                        if len(reg_control_cache) >= 64: reg_control_cache.clear()
                        reg_control_cache[reg_key] = reg_control
                # [LD] 설계 모듈 수 안에서 재생기 운전조건과 가동시간 비율을 정하고 요청량보다 수분 방출 능력이 낮은 시간을 기록한다.
                reg_res, reg_solution_t_controlled, reg_duty, reg_capacity, target_capacity = reg_control
                selected_reg_air = reg_res.get("controlled_air_kg_s", m_dot_oa_reg)
                selected_reg_solution = reg_res.get("controlled_solution_kg_s", m_dot_sol_reg_design)
                acc["reg_requested_water"] += requested_reg_rate * dt_sub_s
                if requested_reg_rate > reg_capacity + 1e-9:
                    acc["reg_capacity_deficit_time"] += dt_sub_s
                acc["reg_target_capacity_margin"] += (target_capacity - absorbed_rate) * dt_sub_s
                if absorbed_rate > target_capacity + 1e-9:
                    acc["reg_target_capacity_deficit_time"] += dt_sub_s
                # Heating estimates and committed duty use the SAME enthalpy model.
                delta_h_reg = max(solution_enthalpy(xi_0, reg_solution_t_controlled) - h_sol_0, 0.)
                # [LD] 목표 농도를 넘지 않도록 탱크 내 초과 수분과 해당 구간의 수분 제거량을 더해 방출량 상한을 구한다.
                m_water_at_target = m_salt_0 * (1 / config.xi_target - 1)
                water_removable_to_target = max(m_water_0 - m_water_at_target, 0)
                if abs_on:
                    water_removable_to_target += last_abs["m_water_absorb"] * dt_sub_s
                m_desorb_cap_kg_s = water_removable_to_target / dt_sub_s

                # [SOLAR] 이 구간의 순집열 출력에 축열조 하한 온도까지 쓸 수 있는 저장 열량[J]을 구간 길이[s]로 나눈 값을 더한다.
                qtes_energy_limit_w = qcollector_w - qloss_tes_w
                qtes_energy_limit_w += state_tes_m * config.cp_w_j_kgk * max(t_tes_0 - config.t_tes_min_c, 0) / dt_sub_s
                qtes_energy_limit_w = max(qtes_energy_limit_w, 0)
                dt_reg_est = max(reg_solution_t_controlled - t_sol_0, 0)
                # [SOLAR] 열교환기 유효도로 축열조에서 가열 가능한 용액온도를 추정하되 재생기 공급온도를 넘지 않게 한다.
                t_after_tes_limit = t_sol_0 + config.eps_tes_reg_hx * max(t_tes_0 - t_sol_0, 0)
                t_after_tes_limit = min(t_after_tes_limit, reg_solution_t_controlled)
                m_reg_heat_limit = (
                    m_dot_sol_reg_design
                    if dt_reg_est <= 1e-9
                    else qtes_energy_limit_w / max(delta_h_reg * 1000, 1e-12)
                )
                if config.reg_flow_control_by_tes and not regen_by_aux:
                    if t_after_tes_limit < reg_solution_t_controlled - 1e-9:
                        m_reg_in = 0.0
                    else:
                        m_reg_in = min(m_dot_sol_reg_design, m_reg_heat_limit)
                else:
                    m_reg_in = selected_reg_solution
                if (config.reg_flow_auto_control or config.reg_capacity_auto_size) and m_reg_in > 0:
                    m_reg_air_active = selected_reg_air
                    reg_active_modules = int(reg_res.get("controlled_modules", reg_module_count))
                else:
                    m_reg_in, m_reg_air_active, reg_active_modules = staged_regenerator_flow(
                        m_reg_in, lg_ratio_reg_actual, reg_module_count, config)
                qreg_need_est_w = m_reg_in * delta_h_reg * 1000
                qtes_temp_limit_est_w = solution_heating_kw(m_reg_in, xi_0, t_sol_0, t_after_tes_limit) * 1000
                qtes_possible_est_w = min(qreg_need_est_w, qtes_energy_limit_w, qtes_temp_limit_est_w)
                if (m_desorb_cap_kg_s <= 1e-10) or (m_reg_in <= 1e-10) or reg_duty <= 0:
                    reg_on_request = False
                    m_reg_in = 0.0
                elif regen_by_aux:
                    qreg_need_w = qreg_need_est_w
                elif qtes_possible_est_w >= qreg_need_est_w - 1e-9:
                    qreg_need_w = qreg_need_est_w
                else:
                    reg_on_request = False
                    m_reg_in = 0.0

            # [LD] 선정된 재생기 유량에서 출구 상태와 단위시간당 수분 방출량을 다시 계산한다.
            if reg_on_request:
                if hybrid:
                    reg_res = hybrid.evaluate(ta, w_oa, m_reg_air_active, m_reg_in,
                                              reg_active_modules, reg_solution_t_controlled, xi_0)
                else:
                    reg_res = parallel_regenerator_block(
                    ta,
                    rh,
                    w_oa,
                    h_oa,
                    config.p_atm_kpa,
                    m_reg_air_active,
                    m_reg_in,
                    reg_active_modules,
                    reg_solution_t_controlled,
                    xi_0,
                    np.nan,
                    config.eff_enthalpy,
                )
                if hybrid and reg_res["m_water_desorb"] <= 0:
                    raise ValueError("Hybrid controller attempted to commit a non-regenerating state")
                # [LD] 가동시간 비율은 1, 요구량을 방출 능력으로 나눈 비, 농도 회복 한계량을 방출 능력으로 나눈 비 중 최솟값이다.
                reg_duty = min(1.0, requested_reg_rate / max(reg_res["m_water_desorb"], 1e-12),
                               m_desorb_cap_kg_s / max(reg_res["m_water_desorb"], 1e-12))
                # [LD] 공용 수용액탱크에서 나온 용액을 재생기 공급온도까지 가열하는 데 필요한 부하를 kW에서 W로 바꾼다.
                qreg_need_w = solution_heating_kw(m_reg_in, xi_0, t_sol_0, reg_solution_t_controlled) * 1000
                t_after_tes_actual = t_sol_0 + config.eps_tes_reg_hx * max(t_tes_0 - t_sol_0, 0)
                t_after_tes_actual = min(t_after_tes_actual, reg_solution_t_controlled)
                qtes_temp_limit_w = solution_heating_kw(m_reg_in, xi_0, t_sol_0, t_after_tes_actual) * 1000
                # [SOLAR] 축열조가 공급할 수 있는 열은 가열부하, 가용 열량, 열교환기 온도 조건으로 제한된다. 부족분은 보조열원이 담당한다.
                qtes_possible_w = min(qreg_need_w, qtes_energy_limit_w, qtes_temp_limit_w)
                if regen_by_aux:
                    qtes_to_reg_w = qtes_possible_w
                    qaux_w = max(qreg_need_w - qtes_to_reg_w, 0)
                elif qtes_possible_w >= qreg_need_w - 1e-9:
                    qtes_to_reg_w = qreg_need_w
                    qaux_w = 0.0
                else:
                    reg_on_request = False
                    m_reg_in = 0.0
                    qreg_need_w = qtes_to_reg_w = qaux_w = 0.0

            if reg_on_request:
                reg_ret_m, reg_ret_xi, reg_ret_h = reg_res["m_sol_out"] * reg_duty, reg_res["xi_out"], reg_res["h_sol_out"]
                acc['reg_peak_modules']=max(acc['reg_peak_modules'],reg_active_modules)
                acc['reg_peak_air']=max(acc['reg_peak_air'],m_reg_air_active)
                acc['reg_peak_solution']=max(acc['reg_peak_solution'],m_reg_in)
                acc['reg_peak_rate']=max(acc['reg_peak_rate'],reg_res['m_water_desorb'])
                reg_module_on_seconds[reg_active_modules]=reg_module_on_seconds.get(reg_active_modules,0.)+dt_sub_s*reg_duty
                accumulate_transfer(transfer["REG"], w_oa, reg_res["w_air_out"], reg_res["w_eq"],
                    m_reg_air_active, dt_sub_s * reg_duty, True)
                # [LD] 실제 가동시간 비율을 유량과 열량 계산에 동일하게 반영한다. 구간 평균값과 가동 중 순간값을 구분한다.
                # Average actual ON duration consistently for water, circulation and heat.
                m_reg_in *= reg_duty
                m_reg_air_active *= reg_duty
                qreg_need_w *= reg_duty
                qtes_to_reg_w *= reg_duty
                qaux_w *= reg_duty
                qlatent_w = reg_res["m_water_desorb"] * reg_duty * latent_heat_vaporization_water_kjkg(reg_solution_t_controlled) * 1000
                # [LD] 수분 방출량은 kg/s에 실제 가동시간[s]을 곱해 kg으로, 재생열 수요는 구간 평균 부하[W]에 구간 길이[h]를 곱해 kWh로 환산한다.
                acc["des_water"] += reg_res["m_water_desorb"] * reg_duty * dt_sub_s
                acc["reg_need_kWh"] += qreg_need_w * dt_sub_h / 1000
                acc["reg_cooling_kWh"] += m_reg_in * max(h_sol_0 - solution_enthalpy(xi_0, reg_solution_t_controlled), 0) * dt_sub_h
                acc["hx_residual_kWh"] += (qreg_need_w - qtes_to_reg_w - qaux_w) * dt_sub_h / 1000
                acc["tes_kWh"] += qtes_to_reg_w * dt_sub_h / 1000
                acc["aux_kWh"] += qaux_w * dt_sub_h / 1000
                acc["latent_kWh"] += qlatent_w * dt_sub_h / 1000
                acc["reg_mdot_time"] += m_reg_in * dt_sub_s
                acc["reg_air_mdot_time"] += m_reg_air_active * dt_sub_s
                acc["reg_module_time"] += reg_active_modules * dt_sub_s * reg_duty
                acc["reg_temp_time"] += reg_solution_t_controlled * dt_sub_s * reg_duty
                acc["reg_active_time"] += dt_sub_s * reg_duty
                if hybrid and hybrid.selected(ta,w_oa):
                    acc["dong_active_time"] += dt_sub_s * reg_duty
                    acc["dong_heat_kWh"] += qreg_need_w * dt_sub_h / 1000
                    acc["contactor_energy_residual_max_kw"] = max(
                        acc["contactor_energy_residual_max_kw"],
                        abs(reg_res.get("energy_balance_residual_kw",0.)))
                last_reg = reg_res
                hour_reg_on = True
                hour_aux_on = hour_aux_on or (qaux_w > 1e-6)
                regen_reason = regen_reason or (
                    "post_schedule_recovery"
                    if post_schedule_recovery
                    else "absorption_feedforward_concentration_recovery"
                )

            # [LD] 공용 수용액탱크로 복귀하는 두 용액과 각 장치로 보내는 혼합 용액의 염·물 질량유량[kg/s]을 따로 계산한다.
            m_salt_in = abs_ret_m * abs_ret_xi + reg_ret_m * reg_ret_xi
            m_water_in = abs_ret_m * (1 - abs_ret_xi) + reg_ret_m * (1 - reg_ret_xi)
            m_salt_out = (m_abs_in + m_reg_in) * xi_0
            m_water_out = (m_abs_in + m_reg_in) * (1 - xi_0)
            if hybrid and (m_salt_0+(m_salt_in-m_salt_out)*dt_sub_s<=0 or
                           m_water_0+(m_water_in-m_water_out)*dt_sub_s<=0):
                raise ValueError("Nonpositive mixed-tank inventory; no clipping permitted in hybrid run")
            # [LD] 구간 시작 질량에 순유입 질량유량과 구간 길이의 곱을 더한다. 염 질량은 일정하고 물의 질량 변화는 수분 제거량과 방출량의 차이다.
            m_salt_next = max(m_salt_0 + (m_salt_in - m_salt_out) * dt_sub_s, 1e-9)
            m_water_next = max(m_water_0 + (m_water_in - m_water_out) * dt_sub_s, 1e-9)
            absorbed_now=last_abs['m_water_absorb'] if abs_on else 0.
            desorbed_now=reg_res['m_water_desorb']*reg_duty if reg_on_request else 0.
            acc['salt_residual_max_kg']=max(acc['salt_residual_max_kg'],abs(m_salt_next-m_salt_0))
            acc['water_residual_max_kg']=max(acc['water_residual_max_kg'],
                abs(m_water_next-m_water_0-(absorbed_now-desorbed_now)*dt_sub_s))
            # [LD] 유입·유출 엔탈피 차이[kW]에 구간 길이[s]를 곱해 탱크 에너지[kJ]를 갱신하고 주위로의 열손실을 차감한다.
            u_expected = u_sol_0 + (abs_ret_m * abs_ret_h + reg_ret_m * reg_ret_h - (m_abs_in + m_reg_in) * h_sol_0) * dt_sub_s
            ambient = ta if config.solution_tank_ambient_c is None else config.solution_tank_ambient_c
            qloss_sol_kj = solution_tank_ua_w_k * (t_sol_0 - ambient) * dt_sub_s / 1000
            # [LD] 완전 혼합을 가정해 갱신된 염 질량을 전체 용액 질량으로 나눈다. 이 농도와 비엔탈피로 다음 구간의 탱크 온도를 구한다.
            m_sol_next = m_salt_next + m_water_next
            xi_next = m_salt_next / m_sol_next
            h_next = (u_expected - qloss_sol_kj) / m_sol_next
            t_sol_next = solution_temperature_from_h(h_next, xi_next)
            state_sol_m_salt, state_sol_m_water, state_sol_t = m_salt_next, m_water_next, t_sol_next
            acc['xi_min']=min(acc['xi_min'],xi_next)
            acc['xi_max']=max(acc['xi_max'],xi_next)
            acc['tank_t_min']=min(acc['tank_t_min'],t_sol_next)
            acc['tank_t_max']=max(acc['tank_t_max'],t_sol_next)
            # [LD] 상세 기록을 요청한 시간에만 구간별 물질수지, 운전시간 비율과 가열량을 저장한다.
            if trace_before is not None:
                absorbed = acc["abs_water"] - trace_before["abs_water"]
                desorbed = acc["des_water"] - trace_before["des_water"]
                abs_fraction = (acc["abs_active_time"] - trace_before["abs_active_time"]) / dt_sub_s
                reg_fraction = (acc["reg_active_time"] - trace_before["reg_active_time"]) / dt_sub_s
                trace_steps.append({
                    "time": str(row.time + pd.Timedelta(seconds=_ * dt_sub_s)),
                    "outdoorTemp": ta, "outdoorHumidity": w_oa * 1000,
                    "irradiance": float(row.GT_COLLECTOR_W_m2),
                    "startSeconds": _ * dt_sub_s, "endSeconds": (_ + 1) * dt_sub_s,
                    "durationSeconds": dt_sub_s,
                    "concentrationStart": xi_0 * 100, "concentrationEnd": xi_next * 100,
                    "saltKg": m_salt_next, "waterStartKg": m_water_0, "waterEndKg": m_water_next,
                    "absorbedKg": absorbed, "desorbedKg": desorbed,
                    "supplyHumidity": max(w_oa - absorbed / max(dt_sub_s * m_dot_oa_abs, 1e-9), 0) * 1000,
                    "absFraction": abs_fraction, "regFraction": reg_fraction,
                    "lg": last_abs.get("ABS_LG_CONTROLLED") if abs_fraction > 0 else None,
                    "absTemp": last_abs.get("ABS_SOL_IN_T_CONTROLLED_degC") if abs_fraction > 0 else None,
                    "regTemp": reg_solution_t_controlled if reg_fraction > 0 else None,
                    "tankTempStart": t_sol_0, "tankTempEnd": t_sol_next,
                    "absAirFlow": (m_dot_oa_abs * last_abs.get('process_air_fraction', 1.)
                                   if abs_fraction > 0 else None),
                    "absOutdoorAirFlow": m_dot_oa_abs,
                    "absSolutionFlow": m_abs_in / abs_fraction if abs_fraction > 0 else None,
                    "regAirFlow": m_reg_air_active / reg_fraction if reg_fraction > 0 else None,
                    "regSolutionFlow": m_reg_in / reg_fraction if reg_fraction > 0 else None,
                    "regLg": lg_ratio_reg_actual if reg_fraction > 0 else None,
                    "regModules": reg_active_modules if reg_fraction > 0 else None,
                    "absAirInTemp": ta, "regAirInTemp": ta,
                    "absAirOutTemp": last_abs["T_air_out"] if abs_fraction > 0 else None,
                    "regAirOutTemp": last_reg["T_air_out"] if reg_fraction > 0 else None,
                    "absSolutionOutTemp": last_abs["T_sol_out"] if abs_fraction > 0 else None,
                    "regSolutionOutTemp": last_reg["T_sol_out"] if reg_fraction > 0 else None,
                    "heatBalanceResidualKW": (qreg_need_w-qtes_to_reg_w-qaux_w)/1000,
                    "regenHeatKWh": acc["reg_need_kWh"] - trace_before["reg_need_kWh"],
                    "protection": bool(ld_needed_hour and abs_fraction < 1 - 1e-9),
                })
            acc["res_sol_kJ"] += m_sol_next * solution_enthalpy(xi_next, t_sol_next) - (u_expected - qloss_sol_kj)

            # [SOLAR] 축열조 순유입 열량은 집열량에서 재생기에 공급한 열량과 열손실을 뺀 값이다. 물의 열용량으로 나눠 온도를 갱신한다.
            qnet_tes_w = qcollector_w - qtes_to_reg_w - qloss_tes_w
            t_tes_raw = t_tes_0 + qnet_tes_w * dt_sub_s / (state_tes_m * config.cp_w_j_kgk)
            qdump_kwh_sub = 0.0
            # [SOLAR] 최고 저장온도를 넘는 열은 잉여열로 따로 집계한다. 물의 열용량[J/K]과 온도차[K]의 곱을 3,600,000으로 나누면 kWh다.
            if t_tes_raw > config.t_tes_max_c:
                t_tes_next = config.t_tes_max_c
                qdump_kwh_sub = state_tes_m * config.cp_w_j_kgk * (t_tes_raw - config.t_tes_max_c) / 3600 / 1000
            else:
                t_tes_next = t_tes_raw
            du_tes_kwh = state_tes_m * config.cp_w_j_kgk * (t_tes_next - t_tes_0) / 3600 / 1000
            qcollector_kwh = qcollector_w * dt_sub_h / 1000
            qloss_tes_kwh = qloss_tes_w * dt_sub_h / 1000
            qtes_kwh = qtes_to_reg_w * dt_sub_h / 1000
            # [SOLAR] 저장 열량의 변화와 집열·방열·열손실·잉여열의 합을 대조해 축열조 에너지수지 잔차를 기록한다.
            res_tes_kwh = du_tes_kwh - (qcollector_kwh - qtes_kwh - qloss_tes_kwh - qdump_kwh_sub)
            state_tes_t = t_tes_next
            acc["collector_kWh"] += qcollector_kwh
            acc["tes_loss_kWh"] += qloss_tes_kwh
            acc["tes_dump_kWh"] += qdump_kwh_sub
            acc["tes_net_kWh"] += du_tes_kwh
            acc["res_tes_kWh"] += res_tes_kwh
            acc["incident_kWh"] += qincident_w * dt_sub_h / 1000
            acc["absorbed_kWh"] += qabsorbed_w * dt_sub_h / 1000

        supply_t = ta
        supply_rh = rh
        supply_w = w_oa
        supply_h = h_oa
        # [LD] 시간평균 급기 절대습도는 한 시간의 총수분 제거량을 전체 도입 건공기 질량으로 나눈 뒤 외기 절대습도에서 빼서 구한다.
        if hour_abs_on:
            # Use the water removed over every internal substep, not only the
            # final substep outlet, for the hourly delivered humidity.
            hourly_water_removed_kg_s = acc["abs_water"] / max(dt_s, 1e-9)
            supply_w = max(w_oa - hourly_water_removed_kg_s / max(m_dot_oa_abs, 1e-9), 0.0)
            supply_h = acc['supply_enthalpy_time']/dt_s
            supply_t = (supply_h-2501.*supply_w)/(1.006+1.86*supply_w)
            supply_rh = rh_from_tw(supply_t, supply_w, config.p_atm_kpa)

        m_sol_end = state_sol_m_salt + state_sol_m_water
        rows.append(
            {
                "step": k + 1,
                "time": row.time,
                "dt_h": dt_h,
                "Ta_degC": ta,
                "RH_pct": rh,
                "GHI_Wh_m2": row.GHI_Wh_m2,
                "DNI_Wh_m2": row.DNI_Wh_m2,
                "DHI_Wh_m2": row.DHI_Wh_m2,
                "IT_COLLECTOR_Wh_m2": row.IT_COLLECTOR_Wh_m2,
                "GT_COLLECTOR_W_m2": row.GT_COLLECTOR_W_m2,
                "mode": 1 if hour_abs_on else (2 if hour_reg_on else 3),
                "ABS_ON": hour_abs_on,
                "REG_ON": hour_reg_on,
                "ABS_DUTY_FRACTION": acc["abs_active_time"] / dt_s,
                "REG_DUTY_FRACTION": acc["reg_active_time"] / dt_s,
                "REG_DONG_HOURS": acc["dong_active_time"] / 3600,
                "REG_DONG_HEAT_kWh": acc["dong_heat_kWh"],
                "REG_MODEL": ("dong-numerical" if config.reg_model == "dong-numerical" else
                              "dong-grid-adaptation" if hybrid and hybrid.selected(ta,w_oa) else "liu-2011"),
                "TANK_SALT_RESIDUAL_MAX_kg": acc['salt_residual_max_kg'],
                "TANK_WATER_RESIDUAL_MAX_kg": acc['water_residual_max_kg'],
                "REG_ENERGY_RESIDUAL_MAX_kW": acc['contactor_energy_residual_max_kw'],
                **{f"{side}_TRANSFER_{key}": value for side, values in transfer.items() for key, value in values.items()},
                "ABS_PROTECTION_HOURS": acc["abs_protection_time"] / 3600,
                "REG_CAPACITY_DEFICIT_HOURS": acc["reg_capacity_deficit_time"] / 3600,
                "REG_TARGET_CAPACITY_DEFICIT_HOURS": acc["reg_target_capacity_deficit_time"] / 3600,
                "REG_REQUESTED_WATER_kg_h": acc["reg_requested_water"] / dt_h,
                "REG_TARGET_CAPACITY_MARGIN_kg_h": acc["reg_target_capacity_margin"] / dt_h,
                "AUX_ON": hour_aux_on,
                "LD_NEED": ld_needed_hour,
                "SCHEDULE_ON": schedule_on,
                "REGEN_REASON": regen_reason,
                "OA_w_kgkg": w_oa,
                "OA_h_kJkg": h_oa,
                "ABS_AIR_IN_m3_h": config.sa_abs_m3h,
                "ABS_MODULE_COUNT": abs_module_count,
                "ABS_MODULE_AIR_mdot_kg_s": m_dot_oa_abs / abs_module_count,
                "ABS_MODULE_SOL_mdot_kg_s": m_dot_sol_abs_cmd / abs_module_count,
                "TANK_T_START_degC": t_sol_start,
                "TANK_xi_START": xi_start,
                "TANK_T_NEXT_degC": state_sol_t,
                "TANK_xi_NEXT": state_sol_m_salt / m_sol_end,
                "TANK_xi_SUBSTEP_MIN": acc['xi_min'],
                "TANK_xi_SUBSTEP_MAX": acc['xi_max'],
                "TANK_T_SUBSTEP_MIN_degC": acc['tank_t_min'],
                "TANK_T_SUBSTEP_MAX_degC": acc['tank_t_max'],
                "TANK_Msol_NEXT_kg": m_sol_end,
                # [LD] 시간별 수분 제거량과 수분 방출량[kg/h]의 차이는 탱크 내 물의 질량 변화와 연결된다.
                "ABS_WATER_ABSORB_kg_h": acc["abs_water"] / dt_s * 3600,
                "TARGET_MOISTURE_REMOVAL_kg_h": target_moisture_removal_kg_h,
                "ACCEPTABLE_MIN_MOISTURE_REMOVAL_kg_h": acceptable_min_moisture_removal_kg_h,
                "REG_WATER_DESORB_kg_h": acc["des_water"] / dt_s * 3600,
                "WATER_GAP_kg_h": (acc["abs_water"] - acc["des_water"]) / dt_s * 3600,
                "ABS_AIR_OUT_T_degC": supply_t,
                "ABS_AIR_OUT_w_kgkg": supply_w,
                "ABS_AIR_OUT_h_kJkg": supply_h,
                "ABS_AIR_OUT_RH_pct": supply_rh,
                "ABS_DELTA_w_g_kg": (w_oa - supply_w) * 1000,
                "ABS_PROCESS_AIR_FRACTION": acc['abs_process_fraction_time']/dt_s,
                "ABS_BYPASS_LIMITED_HOURS": acc['abs_bypass_limited_time']/3600,
                "ABS_SOL_IN_T_CONTROLLED_degC": last_abs.get("ABS_SOL_IN_T_CONTROLLED_degC", np.nan),
                "ABS_TEMP_CONTROL_ACTIVE": last_abs.get("ABS_TEMP_CONTROL_ACTIVE", False),
                "ABS_LG_CONTROL_ACTIVE": last_abs.get("ABS_LG_CONTROL_ACTIVE", False),
                # Flow-log L/G is a ratio of integrated actual contact flows.
                # [LD] 충전층을 통과한 용액과 건공기의 누적 질량비와 가동 중 순간 액기비의 시간평균을 따로 기록한다.
                # Keep the separate time-mean of instantaneous L/G explicit.
                "ABS_LG_CONTROLLED": safe_div(acc["abs_mdot_time"], m_dot_oa_abs*acc['abs_process_fraction_time']),
                "ABS_LG_ON_TIME_MEAN": safe_div(acc["abs_lg_time"], acc["abs_active_time"]),
                "ABS_AIR_IN_mdot_ON_kg_s": safe_div(m_dot_oa_abs*acc['abs_process_fraction_time'], acc['abs_active_time']),
                "ABS_SOL_IN_mdot_kg_s": acc["abs_mdot_time"] / dt_s,
                "ABS_SOL_IN_T_MEAN_degC": safe_div(acc["abs_temp_time"], acc["abs_active_time"]) if acc["abs_active_time"] > 0 else np.nan,
                "ABS_AIR_OUT_m3_h": dry_air_volume_flow_m3h(m_dot_oa_abs, supply_t, supply_w, config.p_atm_kpa),
                "ABS_SOL_OUT_T_degC": last_abs["T_sol_out"],
                "ABS_SOL_OUT_xi": last_abs["xi_out"],
                "REG_SOL_OUT_T_degC": last_reg["T_sol_out"],
                "REG_SOL_OUT_xi": last_reg["xi_out"],
                "REG_SOL_IN_mdot_kg_s": acc["reg_mdot_time"] / dt_s,
                "REG_AIR_IN_mdot_kg_s": acc["reg_air_mdot_time"] / dt_s,
                "REG_ACTIVE_MODULE_COUNT": acc["reg_module_time"] / dt_s,
                "REG_INSTALLED_MODULE_COUNT": reg_module_count,
                "REG_ACTIVE_MODULE_COUNT_PEAK": acc['reg_peak_modules'],
                "REG_AIR_ON_PEAK_kg_s": acc['reg_peak_air'],
                "REG_SOL_ON_PEAK_kg_s": acc['reg_peak_solution'],
                "REG_RATE_ON_PEAK_kg_s": acc['reg_peak_rate'],
                "REG_ACTIVE_MODULE_COUNT_ON_MEAN": safe_div(acc["reg_module_time"], acc["reg_active_time"]),
                "REG_AIR_IN_mdot_ON_kg_s": safe_div(acc["reg_air_mdot_time"], acc["reg_active_time"]),
                "REG_SOL_IN_mdot_ON_kg_s": safe_div(acc["reg_mdot_time"], acc["reg_active_time"]),
                "REG_MODULE_AIR_ON_MEAN_kg_s": safe_div(acc["reg_air_mdot_time"], acc["reg_module_time"]),
                "REG_MODULE_SOL_ON_MEAN_kg_s": safe_div(acc["reg_mdot_time"], acc["reg_module_time"]),
                "REG_SOL_IN_T_CONTROLLED_degC": safe_div(
                    acc["reg_temp_time"], acc["reg_active_time"]
                ) if acc["reg_active_time"] > 0 else np.nan,
                "REG_SOL_IN_LG": safe_div(acc["reg_mdot_time"], acc["reg_air_mdot_time"]),
                "REG_AIR_OUT_T_degC": last_reg["T_air_out"],
                "REG_AIR_OUT_w_kgkg": last_reg["w_air_out"],
                "SUPPLY_AIR_T_degC": supply_t,
                "SUPPLY_AIR_RH_pct": supply_rh,
                "SUPPLY_AIR_w_kgkg": supply_w,
                "SUPPLY_AIR_h_kJkg": supply_h,
                "ABS_SOLUTION_COOLING_kWh": acc["abs_cooling_kWh"],
                "ABS_SOLUTION_HEATING_kWh": acc["abs_heating_kWh"],
                "REG_SOLUTION_COOLING_kWh": acc["reg_cooling_kWh"],
                "REG_HX_BALANCE_RESIDUAL_kWh": acc["hx_residual_kWh"],
                # [LD] REG_HX_HEAT_NEED_kWh는 월별 집열면적 산정에 쓰는 시간별 재생열 수요다. 증발잠열이나 보조열원 공급량과 구분한다.
                "REG_HX_HEAT_NEED_kWh": acc["reg_need_kWh"],
                "REG_HX_HEAT_FROM_TES_kWh": acc["tes_kWh"],
                "REG_HX_HEAT_FROM_AUX_kWh": acc["aux_kWh"],
                "REG_LATENT_LOAD_kWh": acc["latent_kWh"],
                # [SOLAR] 집열면 입사량, 흡수량, 열손실을 반영한 열생산량을 구분하여 집계한다.
                "COLLECTOR_INCIDENT_TOTAL_kWh": acc["incident_kWh"],
                "COLLECTOR_ABSORBED_TOTAL_kWh": acc["absorbed_kWh"],
                "COLLECTOR_QU_TOTAL_kWh": acc["collector_kWh"],
                "COLLECTOR_EFF_INCIDENT": safe_div(acc["collector_kWh"], acc["incident_kWh"]),
                "COLLECTOR_EFF_ABSORBED": safe_div(acc["collector_kWh"], acc["absorbed_kWh"]),
                "TES_LOSS_kWh": acc["tes_loss_kWh"],
                "TES_DUMP_kWh": acc["tes_dump_kWh"],
                "TES_T_START_degC": t_tes_start,
                "TES_T_NEXT_degC": state_tes_t,
                "TES_AVAILABLE_START_kWh": tes_avail_start,
                "TES_AVAILABLE_NEXT_kWh": state_tes_m * config.cp_w_j_kgk * max(state_tes_t - config.t_tes_min_c, 0) / 3600 / 1000,
                "TES_ENERGY_IN_COLLECTOR_kWh": acc["collector_kWh"],
                "TES_ENERGY_OUT_REGEN_kWh": acc["tes_kWh"],
                "TES_ENERGY_OUT_LOSS_kWh": acc["tes_loss_kWh"],
                "TES_ENERGY_DUMP_kWh": acc["tes_dump_kWh"],
                "TES_NET_kWh": acc["tes_net_kWh"],
                "RES_TES_kWh": acc["res_tes_kWh"],
                "RES_SOLTANK_kJ": acc["res_sol_kJ"],
            }
        )
        previous_schedule_on = schedule_on
        if trace_end == row.time:
            break

    result = pd.DataFrame(rows)
    result.attrs["substep_trace"] = minute_trace_records(trace_steps) if config.reg_capacity_auto_size else trace_steps
    result.attrs["regeneration_design"] = regeneration_design
    result.attrs["control_cache_hits"] = control_cache_hits
    result.attrs['reg_active_module_on_hours'] = {str(n):seconds/3600 for n,seconds in reg_module_on_seconds.items()}
    if hybrid:
        result.attrs['regenerator_model_provenance']=hybrid.provenance
        result.attrs['regenerator_grid_calls']=hybrid.grid_calls
        if config.reg_model == "dong-numerical":
            result.attrs['regenerator_calibration'] = hybrid.calibration
            result.attrs['solution_tank_ambient_c'] = config.solution_tank_ambient_c
            result.attrs['regenerator_rejected_candidates'] = hybrid.rejected_candidates
    summary = build_summary(
        result,
        config,
        collector,
        m_dot_oa_abs,
        m_dot_oa_reg,
        m_dot_sol_abs_cmd,
        m_dot_sol_reg_design,
        abs_module_count,
        reg_module_count,
        a_outlet,
        v_outlet,
    )
    if regeneration_design:
        design_flow = m_dot_oa_reg / config.rho_air_kg_m3
        for key, value in regeneration_design.items():
            summary["REG_DESIGN_" + key] = value
        summary["REG_DESIGN_airM3h"] = design_flow * 3600
        summary["REG_DESIGN_ductAreaM2"] = design_flow / config.reg_duct_velocity_m_s
        summary["REG_DESIGN_fanKW"] = design_flow * config.reg_fan_pressure_pa / config.reg_fan_efficiency / 1000
        summary["LD_integration_step_s"] = integration_step_s
    summary['regeneration_model']=config.reg_model
    summary['REG_DONG_HOURS']=result.REG_DONG_HOURS.sum()
    summary['REG_DONG_HEAT_kWh']=result.REG_DONG_HEAT_kWh.sum()
    summary['max_salt_residual_kg']=result.TANK_SALT_RESIDUAL_MAX_kg.max()
    summary['max_water_residual_kg']=result.TANK_WATER_RESIDUAL_MAX_kg.max()
    summary['max_reg_energy_residual_kw']=result.REG_ENERGY_RESIDUAL_MAX_kW.max()
    return result, summary


# [LD] 해석 기간의 시간별 계산 결과에서 운전시간, 재생열 수요, 급기 절대습도 상한 초과시간과 수지 잔차를 정리한다.
def build_summary(
    result,
    config,
    collector,
    m_dot_oa_abs,
    m_dot_oa_reg,
    m_dot_sol_abs_cmd,
    m_dot_sol_reg_design,
    abs_module_count,
    reg_module_count,
    a_outlet,
    v_outlet,
):
    abs_on = result["ABS_ON"].astype(bool)
    reg_on = result["REG_ON"].astype(bool)
    summary = {
        "collector_type": collector.collector_type,
        "SA_abs_m3h": config.sa_abs_m3h,
        "SA_abs_m3s": config.sa_abs_m3h / 3600,
        "m_dot_oa_abs_kg_s": m_dot_oa_abs,
        "ABS_module_count": abs_module_count,
        "ABS_module_air_kg_s": m_dot_oa_abs / abs_module_count,
        "ABS_module_solution_kg_s": m_dot_sol_abs_cmd / abs_module_count,
        "LG_ratio_abs": m_dot_sol_abs_cmd / m_dot_oa_abs,
        "LG_control_mode": "auto" if config.lg_auto_control else "fixed",
        "LG_control_mean": result.loc[abs_on, "ABS_LG_CONTROLLED"].mean(),
        "LG_control_min": result.loc[abs_on, "ABS_LG_CONTROLLED"].min(),
        "LG_control_max": result.loc[abs_on, "ABS_LG_CONTROLLED"].max(),
        "SA_reg_factor": config.sa_reg_factor,
        "SA_reg_m3h": m_dot_oa_reg / config.rho_air_kg_m3 * 3600,
        "LG_ratio_reg_design": m_dot_sol_reg_design / m_dot_oa_reg,
        "REG_module_count": reg_module_count,
        "REG_module_air_design_kg_s": m_dot_oa_reg / reg_module_count,
        "REG_module_solution_design_kg_s": m_dot_sol_reg_design / reg_module_count,
        "REG_active_modules_mean": result.loc[reg_on, "REG_ACTIVE_MODULE_COUNT"].mean(),
        "REG_mdot_actual_mean_kg_s": result.loc[reg_on, "REG_SOL_IN_mdot_kg_s"].mean(),
        "REG_LG_actual_mean": result.loc[reg_on, "REG_SOL_IN_LG"].mean(),
        "D_outlet_m": config.d_outlet_m,
        "A_outlet_m2": a_outlet,
        "v_outlet_m_s": v_outlet,
        "fan_static_pressure_design_Pa": config.fan_static_pressure_design_pa,
        "T_abs_in_target": config.t_abs_in_target_c,
        "T_reg_in_target": config.t_reg_in_target_c,
        "REG_temperature_mode": "auto" if config.reg_temp_auto_control else "fixed",
        "REG_solution_in_control_mean_degC": result.loc[reg_on, "REG_SOL_IN_T_CONTROLLED_degC"].mean(),
        "REG_solution_in_control_min_degC": result.loc[reg_on, "REG_SOL_IN_T_CONTROLLED_degC"].min(),
        "REG_solution_in_control_max_degC": result.loc[reg_on, "REG_SOL_IN_T_CONTROLLED_degC"].max(),
        "T_sol_tank_init": config.t_solution_tank_init_c,
        "xi_tank_init": config.xi_tank_init,
        "xi_regen_on": config.xi_regen_on,
        "xi_aux_on": config.xi_aux_on,
        "xi_abs_stop": config.xi_abs_stop,
        "ABS_ON_hours": int(abs_on.sum()),
        "REG_ON_hours": int(reg_on.sum()),
        "AUX_ON_hours": int(result["AUX_ON"].sum()),
        "ABSORB_total_kg": (result["ABS_WATER_ABSORB_kg_h"] * result["dt_h"]).sum(skipna=True),
        "DESORB_total_kg": (result["REG_WATER_DESORB_kg_h"] * result["dt_h"]).sum(skipna=True),
        "min_tank_xi": result["TANK_xi_NEXT"].min(skipna=True),
        "end_tank_xi": result["TANK_xi_NEXT"].iloc[-1],
        # [SOLAR] 기간 집열효율은 총 열생산량을 같은 기간의 집열면 입사량 합계로 나눈 값이다.
        "COLLECTOR_INCIDENT_total_kWh": result["COLLECTOR_INCIDENT_TOTAL_kWh"].sum(skipna=True),
        "COLLECTOR_ABSORBED_total_kWh": result["COLLECTOR_ABSORBED_TOTAL_kWh"].sum(skipna=True),
        "collector_total_kWh": result["COLLECTOR_QU_TOTAL_kWh"].sum(skipna=True),
        "collector_eff_incident_annual": safe_div(result["COLLECTOR_QU_TOTAL_kWh"].sum(skipna=True), result["COLLECTOR_INCIDENT_TOTAL_kWh"].sum(skipna=True)),
        "time_start": result["time"].min(),
        "time_end": result["time"].max(),
        "n_hours": len(result),
        "operation_hours_per_day": config.operation_hours_per_day,
        "scheduled_hours": int(result["SCHEDULE_ON"].sum()),
        # [LD] 재생열 수요, 축열조 공급량, 보조열원 공급량을 각각 합산해 전체 열수지를 확인한다.
        "REG_HX_NEED_total_kWh": result["REG_HX_HEAT_NEED_kWh"].sum(skipna=True),
        "TES_TO_REG_total_kWh": result["REG_HX_HEAT_FROM_TES_kWh"].sum(skipna=True),
        "AUX_TO_REG_total_kWh": result["REG_HX_HEAT_FROM_AUX_kWh"].sum(skipna=True),
        "max_abs_RES_TES_kWh": result["RES_TES_kWh"].abs().max(skipna=True),
        "max_abs_RES_SOLTANK_kJ": result["RES_SOLTANK_kJ"].abs().max(skipna=True),
        "ABSORB_mean_kg_h_when_on": result.loc[abs_on, "ABS_WATER_ABSORB_kg_h"].mean(),
        "ABS_mean_delta_w_g_kg_when_on": result.loc[abs_on, "ABS_DELTA_w_g_kg"].mean(),
        "ABS_air_out_mean_m3h_when_on": result.loc[abs_on, "ABS_AIR_OUT_m3_h"].mean(),
        "ABS_air_out_mean_T_degC_when_on": result.loc[abs_on, "ABS_AIR_OUT_T_degC"].mean(),
        "ABS_air_out_mean_RH_pct_when_on": result.loc[abs_on, "ABS_AIR_OUT_RH_pct"].mean(),
        "ABS_solution_in_control_mean_degC": result.loc[abs_on, "ABS_SOL_IN_T_CONTROLLED_degC"].mean(),
        "ABS_solution_in_control_min_degC": result.loc[abs_on, "ABS_SOL_IN_T_CONTROLLED_degC"].min(),
        "ABS_solution_in_control_max_degC": result.loc[abs_on, "ABS_SOL_IN_T_CONTROLLED_degC"].max(),
        "ABS_bypass_hours": int((abs_on & (result["ABS_PROCESS_AIR_FRACTION"] < 1 - 1e-9)).sum()),
        "SUPPLY_mean_T_LD_degC": result.loc[abs_on, "SUPPLY_AIR_T_degC"].mean(),
        "SUPPLY_mean_RH_LD_pct": result.loc[abs_on, "SUPPLY_AIR_RH_pct"].mean(),
        # [LD] 이 요약 항목에서는 제습기가 가동된 시간 중 급기 절대습도[g/kgDA]가 허용 상한을 초과한 시간[h]을 합산한다.
        "TARGET_HUMIDITY_UNMET_hours": (
            result.loc[
                abs_on
                & (
                    result["SUPPLY_AIR_w_kgkg"] * 1000
                    > config.target_supply_w_g_kg + config.target_humidity_tolerance_g_kg + 1e-9
                ),
                "dt_h",
            ].sum()
        ),
    }
    return pd.DataFrame([summary])


def write_outputs(result: pd.DataFrame, summary: pd.DataFrame, outfile: str | Path) -> None:
    outfile = Path(outfile)
    outfile.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(outfile) as writer:
        result.to_excel(writer, sheet_name="01_MAIN_DEBUG", index=False)
        summary.to_excel(writer, sheet_name="99_SUMMARY", index=False)
