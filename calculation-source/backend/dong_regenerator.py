# [LD] Dong et al.(2019) 식(19)~(23)에 따른 한 모듈의 교차류 계산이다. 시간 간격에 따른 공용 수용액탱크의 변화는 외부에서 계산한다.
"""Conservative crossflow contactor discretization following Dong et al. (2019).

Source: International Journal of Refrigeration 101, 155-166,
doi:10.1016/j.ijrefrig.2019.03.037, equations (19)-(23), Lewis number = 1.

This module implements the *numerical balances*, not a calibrated Dong device.
NTU and LiCl properties are explicit caller inputs: no fitted NTU, temperature
range extension, or variable-flow transfer-coefficient law is invented here.
The source used EES properties and experimentally fitted NTU. Supplying different
properties is a model adaptation, not exact reproduction of its predictions.

Units: kg/s dry air and solution; kg water/kg dry air; LiCl mass fraction;
degrees C; kPa; kJ/kg dry air or solution; kW for energy rates.
"""

from dataclasses import dataclass
from math import exp, fsum, isfinite
from typing import Callable, Optional


class DongModelError(ValueError):
    """Invalid input, property evaluation, or nonphysical computed state."""


# [LD] 공기 비엔탈피는 건공기 1 kg, 용액 비엔탈피는 용액 1 kg 기준이다. 용액 농도는 LiCl 질량분율이다.
@dataclass(frozen=True)
class DongRegeneratorResult:
    air_outlet_temperature_c: float
    air_outlet_humidity_ratio: float
    air_outlet_enthalpy_kj_kg_da: float
    solution_outlet_temperature_c: float
    solution_outlet_mass_fraction: float
    solution_outlet_mass_flow_kg_s: float
    solution_outlet_enthalpy_kj_kg: float
    water_transfer_kg_s: float
    air_energy_gain_kw: float
    inlet_equilibrium_humidity_ratio: float
    mass_transfer_effectiveness: Optional[float]
    water_balance_residual_kg_s: float
    salt_balance_residual_kg_s: float
    energy_balance_residual_kw: float
    max_cell_water_residual_kg_s: float
    max_cell_salt_residual_kg_s: float
    max_cell_energy_residual_kw: float
    ntu_m: float
    air_cells: int
    solution_cells: int
    diagnostics: Optional[dict] = None


def _finite(name, value):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise DongModelError(f"{name} must be a finite number") from exc
    if not isfinite(value):
        raise DongModelError(f"{name} must be finite")
    return value


def _temperature(name, value):
    value = _finite(name, value)
    if value <= -273.15:
        raise DongModelError(f"{name} must exceed absolute zero")
    return value


# [LD] 습공기 비엔탈피(kJ/kgDA)를 건구온도(°C)와 절대습도(kg/kgDA)로 계산한다. 다음 함수는 같은 식으로 건구온도를 역산한다.
def moist_air_enthalpy_kj_kg_da(temperature_c, humidity_ratio):
    """Conventional moist-air enthalpy, with temperature relative to 0 C."""
    return 1.006 * temperature_c + humidity_ratio * (2501.0 + 1.86 * temperature_c)


def moist_air_temperature_c(enthalpy_kj_kg_da, humidity_ratio):
    return (enthalpy_kj_kg_da - 2501.0 * humidity_ratio) / (1.006 + 1.86 * humidity_ratio)


# [LD] 공기 중 응축 여부를 확인할 때는 Buck 식으로 물 또는 얼음의 포화 수증기압(kPa)을 구한다.
# [LD] 용액과 평형인 공기의 절대습도는 별도의 LiCl 물성식에서 구한다.
def saturation_humidity_ratio(temperature_c, pressure_kpa):
    """Buck saturation pressure used only to reject supersaturated air states.

    No condensed-water phase is included in the Dong balances implemented here.
    This check is not an empirical validity-domain assertion for LiCl properties.
    """
    t = _temperature("air temperature", temperature_c)
    try:
        if t >= 0.0:
            ps = 0.61121 * exp((18.678 - t / 234.5) * t / (257.14 + t))
        else:
            ps = 0.61115 * exp((23.036 - t / 333.7) * t / (279.82 + t))
    except (OverflowError, ZeroDivisionError) as exc:
        raise DongModelError("saturation property evaluation failed") from exc
    if not isfinite(ps) or ps < 0.0:
        raise DongModelError("invalid saturation pressure")
    return float("inf") if ps >= pressure_kpa else 0.621945 * ps / (pressure_kpa - ps)


def _air_state(temperature_c, humidity_ratio, pressure_kpa, location):
    _temperature(f"{location} air temperature", temperature_c)
    w = _finite(f"{location} humidity ratio", humidity_ratio)
    if w < 0.0:
        raise DongModelError(f"negative humidity ratio at {location}")
    # [LD] 이 수지식은 응축수의 질량과 에너지를 포함하지 않는다. 과포화 시 해당 계산 위치를 알리고 중단한다.
    if w > saturation_humidity_ratio(temperature_c, pressure_kpa) + 1e-10:
        raise DongModelError(f"supersaturated air at {location}; condensation is not modeled")


# [LD] 모듈 입구의 유량과 열역학적 상태, 물질전달단위수 및 용액 물성 함수를 받아 출구 상태를 계산한다.
def solve_crossflow_regenerator(
    *,
    air_mass_flow_kg_s: float,
    air_temperature_c: float,
    air_humidity_ratio: float,
    solution_mass_flow_kg_s: float,
    solution_temperature_c: float,
    solution_mass_fraction: float,
    ntu_m: float,
    equilibrium_humidity: Callable[[float, float, float], float],
    solution_enthalpy: Callable[[float, float], float],
    solution_temperature_from_h: Callable[[float, float], float],
    pressure_kpa: float = 101.325,
    air_cells: int = 15,
    solution_cells: int = 15,
    capture_diagnostics: bool = False,
) -> DongRegeneratorResult:
    """March a uniform-inlet, adiabatic crossflow grid with no state clipping.

    M=air_cells is the horizontal air direction; N=solution_cells is the downward
    solution direction. Air enters every row at the left boundary, solution every
    column at the top. Physical lane flows are ma/N and ms/M. This is algebraically
    equivalent to the N/M factor in Dong Eq. (19)-(20), without treating each lane
    as carrying the total device flow.

    Eq. (22)-(23) use forward differences with NTU/M. Require NTU/M <= 1 so the
    explicit air update does not overshoot its local equilibrium purely because
    of cell size. Grid convergence still needs to be checked for each use case.
    Signed transfer is retained: unsuitable inlet conditions may cause absorption
    in this nominal regenerator. No positive-regeneration clamp is applied.

    Callback signatures are equilibrium_humidity(xi, T, p),
    solution_enthalpy(xi, T), solution_temperature_from_h(h, xi).
    The two solution-property callbacks must be consistent inverses and their
    energy reference must be compatible with the moist-air enthalpy convention.
    ntu_m is REQUIRED; zero is the legitimate no-transfer limiting case.
    """
    # [LD] ma와 ms는 각각 건공기 및 용액 질량유량(kg/s), w는 공기 절대습도(kg/kgDA), xi는 LiCl 질량분율이다.
    ma = _finite("air_mass_flow_kg_s", air_mass_flow_kg_s)
    ms = _finite("solution_mass_flow_kg_s", solution_mass_flow_kg_s)
    p = _finite("pressure_kpa", pressure_kpa)
    ntu = _finite("ntu_m", ntu_m)
    ta = _temperature("air_temperature_c", air_temperature_c)
    ts = _temperature("solution_temperature_c", solution_temperature_c)
    w = _finite("air_humidity_ratio", air_humidity_ratio)
    xi = _finite("solution_mass_fraction", solution_mass_fraction)
    if ma <= 0.0 or ms <= 0.0 or p <= 0.0:
        raise DongModelError("air flow, solution flow, and pressure must be positive")
    if not 0.0 < xi < 1.0:
        raise DongModelError("solution mass fraction must be between zero and one")
    if ntu < 0.0:
        raise DongModelError("ntu_m must be nonnegative")
    for name, cells in (("air_cells", air_cells), ("solution_cells", solution_cells)):
        if isinstance(cells, bool) or not isinstance(cells, int) or cells < 1:
            raise DongModelError(f"{name} must be a positive integer")
    if air_cells * solution_cells > 1_000_000:
        raise DongModelError("grid exceeds the one-million-cell safety limit")
    # [LD] 전진차분에서 NTU_m/M이 1을 초과하면 수치 계산만으로도 평형점을 지나칠 수 있어 격자 수를 확인한다.
    if ntu > air_cells:
        raise DongModelError("NTU/air_cells exceeds one; refine the explicit grid")
    if not all(callable(fn) for fn in (equilibrium_humidity, solution_enthalpy, solution_temperature_from_h)):
        raise DongModelError("all three solution property callbacks are required")
    _air_state(ta, w, p, "inlet")

    def property_value(name, fn, *args):
        try:
            return _finite(name, fn(*args))
        except DongModelError:
            raise
        except Exception as exc:
            raise DongModelError(f"{name} property callback failed: {exc}") from exc

    # [LD] 현재 용액의 농도와 온도에서 평형 절대습도를 구하고 물리적으로 가능한 공기 상태인지 확인한다.
    def eq_humidity(x, t, location):
        value = property_value("equilibrium humidity", equilibrium_humidity, x, t, p)
        _air_state(t, value, p, f"{location} solution equilibrium")
        return value

    # [LD] 열수지로 얻은 비엔탈피에서 용액온도를 역산한 뒤 같은 물성식에 다시 넣어 두 함수의 일관성을 확인한다.
    def solution_t(h, x, location):
        temperature = _temperature(location, property_value("solution inverse enthalpy", solution_temperature_from_h, h, x))
        reconstructed = property_value("solution enthalpy", solution_enthalpy, x, temperature)
        if abs(reconstructed - h) > 1e-7 * max(1.0, abs(h)):
            raise DongModelError(f"inconsistent solution enthalpy/inverse callbacks at {location}")
        return temperature

    h_air_in = moist_air_enthalpy_kj_kg_da(ta, w)
    h_sol_in = property_value("solution inlet enthalpy", solution_enthalpy, xi, ts)
    recovered_ts = solution_t(h_sol_in, xi, "inlet")
    if abs(recovered_ts - ts) > 1e-7 * max(1.0, abs(ts)):
        raise DongModelError("inconsistent solution inlet enthalpy inverse")
    # [LD] 입구 용액과 평형인 절대습도는 모듈 전체의 재생 유효도를 구할 때 기준으로 사용한다.
    weq_in = eq_humidity(xi, ts, "inlet")
    # [LD] 가로 M칸, 세로 N칸인 격자에서 공기는 N개 행으로, 용액은 M개 열로 나뉜다. 용액에 녹은 LiCl은 공기로 이동하지 않는다.
    lane_ma = ma / solution_cells
    lane_ms = ms / air_cells
    lane_salt = lane_ms * xi
    sol_flows = [lane_ms] * air_cells
    sol_enthalpies = [h_sol_in] * air_cells
    sol_fractions = [xi] * air_cells
    air_out_w = []
    air_out_h = []
    water_residual = salt_residual = energy_residual = 0.0
    step_ntu = ntu / air_cells
    evaporation = reabsorption = 0.
    negative_cells = 0
    min_drive,max_drive=float('inf'),-float('inf')

    # [LD] 각 행 왼쪽에서 동일한 공기가 들어오고 각 열 위쪽에서 용액이 내려온다. 같은 열의 직전 행 출구가 이번 행의 용액 입구이다.
    for j in range(solution_cells):
        wa, ha = w, h_air_in
        for i in range(air_cells):
            location = f"cell ({i + 1}, {j + 1})"
            ms0, hs0, x0 = sol_flows[i], sol_enthalpies[i], sol_fractions[i]
            # [LD] 용액의 현재 농도와 온도에 따라 셀마다 공기의 평형 절대습도와 평형 비엔탈피를 다시 구한다.
            ts0 = solution_t(hs0, x0, location)
            weq = eq_humidity(x0, ts0, location)
            heq = moist_air_enthalpy_kj_kg_da(ts0, weq)
            # [LD] Lewis 수를 1로 두어 절대습도와 비엔탈피 모두 평형값과의 차에 NTU_m/M을 곱한 만큼 변하도록 한다.
            wa1 = wa + step_ntu * (weq - wa)
            ha1 = ha + step_ntu * (heq - ha)
            ta1 = moist_air_temperature_c(ha1, wa1)
            _air_state(ta1, wa1, p, location)
            # [LD] 공기의 절대습도 증가량과 건공기 질량유량의 곱이 수분 방출량(kg/s)이다. 음수이면 용액이 수분을 흡수한다.
            transferred_water = lane_ma * (wa1 - wa)
            if capture_diagnostics:
                evaporation += max(transferred_water,0.)
                reabsorption += max(-transferred_water,0.)
                negative_cells += transferred_water < 0
                min_drive=min(min_drive,weq-wa)
                max_drive=max(max_drive,weq-wa)
            # [LD] 공기가 얻은 열량률(kW)은 건공기 질량유량과 비엔탈피 증가량의 곱이다. 단열 가정에 따라 용액이 그만큼의 에너지를 잃는다.
            transferred_heat = lane_ma * (ha1 - ha)
            ms1 = ms0 - transferred_water
            if not isfinite(ms1) or ms1 <= lane_salt:
                raise DongModelError(f"solution water exhausted at {location}; refine grid/check inputs")
            # [LD] LiCl 질량유량 보존으로 출구 농도를, 공기와 용액 사이의 에너지수지로 출구 용액 비엔탈피를 정한다.
            x1 = lane_salt / ms1
            hs1 = (ms0 * hs0 - transferred_heat) / ms1
            solution_t(hs1, x1, f"{location} outlet")
            # [LD] 각 셀의 수분·염·에너지 수지에서 절댓값이 가장 큰 잔차를 기록한다. 수지 일치만으로 실험값과의 일치가 보장되지는 않는다.
            water_residual = max(water_residual, abs((ms0 - ms1) - transferred_water))
            salt_residual = max(salt_residual, abs(ms0 * x0 - ms1 * x1))
            energy_residual = max(energy_residual, abs((ms0 * hs0 - ms1 * hs1) - transferred_heat))
            # [LD] 용액 출구 상태는 다음 행에서, 공기 출구 상태는 오른쪽 셀에서 사용한다.
            sol_flows[i], sol_enthalpies[i], sol_fractions[i] = ms1, hs1, x1
            wa, ha = wa1, ha1
        air_out_w.append(wa)
        air_out_h.append(ha)

    # [LD] 각 행의 건공기 질량유량이 같아 출구 절대습도와 비엔탈피는 산술평균한다. 혼합 온도는 평균한 두 값에서 역산한다.
    # Air lanes carry equal dry-air flow. Solution lanes do not have equal outlet
    # mass after moisture transfer: mix their enthalpy and salt by mass, never T.
    w_out = fsum(air_out_w) / solution_cells
    ha_out = fsum(air_out_h) / solution_cells
    ta_out = moist_air_temperature_c(ha_out, w_out)
    _air_state(ta_out, w_out, p, "mixed outlet")
    # [LD] 용액은 수분 이동으로 열마다 출구 질량유량이 다르다. 전체 염 질량유량과 엔탈피 유량을 각각 총 용액 질량유량으로 나눈다.
    ms_out = fsum(sol_flows)
    salt_out = fsum(m * x for m, x in zip(sol_flows, sol_fractions))
    sol_energy_out = fsum(m * h for m, h in zip(sol_flows, sol_enthalpies))
    x_out = salt_out / ms_out
    hs_out = sol_energy_out / ms_out
    ts_out = solution_t(hs_out, x_out, "mixed outlet")
    # [LD] 한 모듈의 순 수분 방출량(kg/s)과 공기의 엔탈피 유량 증가량(kW)을 구한다. 후자는 용액 가열기에서 요구되는 재생열과 구별한다.
    transfer = ma * (w_out - w)
    air_heat = ma * (ha_out - h_air_in)
    # [LD] 재생 유효도는 실제 절대습도 증가량을 입구 용액과 평형일 때 가능한 증가량으로 나눈 값이다.
    # [LD] 구현상 분모의 절댓값이 10⁻¹² 이하일 때만 미정으로 둔다. 양의 구동력 조건에서 해석하는지 결과 사용 단계에서 확인해야 한다.
    potential = weq_in - w
    return DongRegeneratorResult(
        air_outlet_temperature_c=ta_out,
        air_outlet_humidity_ratio=w_out,
        air_outlet_enthalpy_kj_kg_da=ha_out,
        solution_outlet_temperature_c=ts_out,
        solution_outlet_mass_fraction=x_out,
        solution_outlet_mass_flow_kg_s=ms_out,
        solution_outlet_enthalpy_kj_kg=hs_out,
        water_transfer_kg_s=transfer,
        air_energy_gain_kw=air_heat,
        inlet_equilibrium_humidity_ratio=weq_in,
        mass_transfer_effectiveness=(w_out - w) / potential if abs(potential) > 1e-12 else None,
        # [LD] 수분 및 염 잔차는 kg/s, 에너지 잔차는 kW이다. 모듈 전체의 수지와 개별 셀의 최대 잔차를 구분한다.
        water_balance_residual_kg_s=(ms - ms_out) - transfer,
        salt_balance_residual_kg_s=ms * xi - salt_out,
        energy_balance_residual_kw=(ms * h_sol_in - sol_energy_out) - air_heat,
        max_cell_water_residual_kg_s=water_residual,
        max_cell_salt_residual_kg_s=salt_residual,
        max_cell_energy_residual_kw=energy_residual,
        ntu_m=ntu,
        air_cells=air_cells,
        solution_cells=solution_cells,
        # [LD] 선택적으로 방출과 재흡수를 나눠 집계한다. 셀 일부에서 재흡수가 발생해도 모듈 전체의 순 수분 방출량은 양수일 수 있다.
        diagnostics=(dict(gross_evaporation_kg_s=evaporation,
                          gross_reabsorption_kg_s=reabsorption,
                          negative_transfer_cells=negative_cells,
                          total_cells=air_cells*solution_cells,
                          minimum_local_driving_humidity_kgkg=min_drive,
                          maximum_local_driving_humidity_kgkg=max_drive,
                          outlet_solution_temperature_min_c=min(solution_t(h,x,'diagnostic') for h,x in zip(sol_enthalpies,sol_fractions)),
                          outlet_solution_temperature_max_c=max(solution_t(h,x,'diagnostic') for h,x in zip(sol_enthalpies,sol_fractions)))
                     if capture_diagnostics else None),
    )
