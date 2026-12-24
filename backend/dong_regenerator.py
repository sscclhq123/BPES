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


def moist_air_enthalpy_kj_kg_da(temperature_c, humidity_ratio):
    """Conventional moist-air enthalpy, with temperature relative to 0 C."""
    return 1.006 * temperature_c + humidity_ratio * (2501.0 + 1.86 * temperature_c)


def moist_air_temperature_c(enthalpy_kj_kg_da, humidity_ratio):
    return (enthalpy_kj_kg_da - 2501.0 * humidity_ratio) / (1.006 + 1.86 * humidity_ratio)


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
    if w > saturation_humidity_ratio(temperature_c, pressure_kpa) + 1e-10:
        raise DongModelError(f"supersaturated air at {location}; condensation is not modeled")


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

    def eq_humidity(x, t, location):
        value = property_value("equilibrium humidity", equilibrium_humidity, x, t, p)
        _air_state(t, value, p, f"{location} solution equilibrium")
        return value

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
    weq_in = eq_humidity(xi, ts, "inlet")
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

    for j in range(solution_cells):
        wa, ha = w, h_air_in
        for i in range(air_cells):
            location = f"cell ({i + 1}, {j + 1})"
            ms0, hs0, x0 = sol_flows[i], sol_enthalpies[i], sol_fractions[i]
            ts0 = solution_t(hs0, x0, location)
            weq = eq_humidity(x0, ts0, location)
            heq = moist_air_enthalpy_kj_kg_da(ts0, weq)
            wa1 = wa + step_ntu * (weq - wa)
            ha1 = ha + step_ntu * (heq - ha)
            ta1 = moist_air_temperature_c(ha1, wa1)
            _air_state(ta1, wa1, p, location)
            transferred_water = lane_ma * (wa1 - wa)
            if capture_diagnostics:
                evaporation += max(transferred_water,0.)
                reabsorption += max(-transferred_water,0.)
                negative_cells += transferred_water < 0
                min_drive=min(min_drive,weq-wa)
                max_drive=max(max_drive,weq-wa)
            transferred_heat = lane_ma * (ha1 - ha)
            ms1 = ms0 - transferred_water
            if not isfinite(ms1) or ms1 <= lane_salt:
                raise DongModelError(f"solution water exhausted at {location}; refine grid/check inputs")
            x1 = lane_salt / ms1
            hs1 = (ms0 * hs0 - transferred_heat) / ms1
            solution_t(hs1, x1, f"{location} outlet")
            water_residual = max(water_residual, abs((ms0 - ms1) - transferred_water))
            salt_residual = max(salt_residual, abs(ms0 * x0 - ms1 * x1))
            energy_residual = max(energy_residual, abs((ms0 * hs0 - ms1 * hs1) - transferred_heat))
            sol_flows[i], sol_enthalpies[i], sol_fractions[i] = ms1, hs1, x1
            wa, ha = wa1, ha1
        air_out_w.append(wa)
        air_out_h.append(ha)

    # Air lanes carry equal dry-air flow. Solution lanes do not have equal outlet
    # mass after moisture transfer: mix their enthalpy and salt by mass, never T.
    w_out = fsum(air_out_w) / solution_cells
    ha_out = fsum(air_out_h) / solution_cells
    ta_out = moist_air_temperature_c(ha_out, w_out)
    _air_state(ta_out, w_out, p, "mixed outlet")
    ms_out = fsum(sol_flows)
    salt_out = fsum(m * x for m, x in zip(sol_flows, sol_fractions))
    sol_energy_out = fsum(m * h for m, h in zip(sol_flows, sol_enthalpies))
    x_out = salt_out / ms_out
    hs_out = sol_energy_out / ms_out
    ts_out = solution_t(hs_out, x_out, "mixed outlet")
    transfer = ma * (w_out - w)
    air_heat = ma * (ha_out - h_air_in)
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
        water_balance_residual_kg_s=(ms - ms_out) - transfer,
        salt_balance_residual_kg_s=ms * xi - salt_out,
        energy_balance_residual_kw=(ms * h_sol_in - sol_energy_out) - air_heat,
        max_cell_water_residual_kg_s=water_residual,
        max_cell_salt_residual_kg_s=salt_residual,
        max_cell_energy_residual_kw=energy_residual,
        ntu_m=ntu,
        air_cells=air_cells,
        solution_cells=solution_cells,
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
