"""Explicit, opt-in Liu/Dong dispatch for model development.

This module is opt-in through the API, never its default. A Dong evaluator must include an
explicitly sourced transfer closure and property model; the dispatcher never
invents NTU, fits the requested load, or falls back to extrapolated Liu output
when the numerical model is missing/fails. See Dong (2019), section 4.3.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

if __package__:
    from .solar_ld_engine import regenerator_block
    from .dong_regenerator import solve_crossflow_regenerator
    from .dong_transport import StateDependentMassTransfer
else:  # Legacy server imports backend modules as top-level modules.
    from solar_ld_engine import regenerator_block
    from dong_regenerator import solve_crossflow_regenerator
    from dong_transport import StateDependentMassTransfer


# Liu et al. (2011), Table 3, LiCl regeneration, 56 experiments.
# These are observed marginal ranges, NOT proof that every Cartesian combination
# was tested. All flow bounds are per contactor, never whole-bank totals.
LIU_REGENERATION_BOUNDS = {
    "air_temperature_c": (30.3, 36.6),
    "air_humidity_kg_kg": (0.0105, 0.0220),
    "air_flow_kg_s": (0.24, 0.40),
    "solution_flow_kg_s": (0.26, 0.48),
    "solution_temperature_c": (48.5, 59.4),
    "solution_mass_fraction": (0.237, 0.407),
}
LIU_OUTDOOR_VARIABLES = ("air_temperature_c", "air_humidity_kg_kg")


@dataclass(frozen=True)
class RegeneratorInlet:
    air_temperature_c: float
    air_humidity_kg_kg: float
    air_flow_kg_s: float
    solution_flow_kg_s: float
    solution_temperature_c: float
    solution_mass_fraction: float
    pressure_kpa: float = 101.325

    def validate(self):
        for name, value in vars(self).items():
            if not math.isfinite(value):
                raise ValueError(f"Non-finite regenerator input: {name}")
        if self.pressure_kpa <= 0:
            raise ValueError("Regenerator pressure must be positive")
        if self.air_temperature_c <= -273.15 or self.solution_temperature_c <= -273.15:
            raise ValueError("Temperature must exceed absolute zero")
        if self.air_humidity_kg_kg < 0:
            raise ValueError("Humidity ratio must be non-negative")
        if self.air_flow_kg_s <= 0 or self.solution_flow_kg_s <= 0:
            raise ValueError("An ON-state contactor requires positive inlet flows")
        if not 0 < self.solution_mass_fraction < 1:
            raise ValueError("Solution mass fraction must be between zero and one")


class MissingDongCalibrationError(ValueError):
    """Production must not replace this with an arbitrary NTU/default efficiency."""


@dataclass(frozen=True)
class FixedMassTransferConductance:
    """User-selected closure: hold K_m * a * V constant PER CONTACTOR.

    NTU = (K_m * a * V) / dry-air mass flow. Changes in solution flow still
    enter every grid cell's mass/energy balances, but do not change K_m here.
    This is an explicit SALDDP modeling assumption, not a measured variable-
    flow relationship from Dong. There is no assumed numerical calibration.
    """
    km_a_v_kg_s: float
    provenance: str

    def __post_init__(self):
        if (isinstance(self.km_a_v_kg_s, bool)
                or not math.isfinite(self.km_a_v_kg_s)
                or self.km_a_v_kg_s <= 0):
            raise ValueError("Per-module K_m*a*V must be finite and positive")
        if not isinstance(self.provenance, str) or not self.provenance.strip():
            raise MissingDongCalibrationError("고정 K_m*a*V 값의 출처 또는 보정 근거가 필요합니다.")

    @classmethod
    def from_reference(cls, *, ntu_reference: float,
                       air_reference_kg_s: float, provenance: str):
        """Convert an explicitly supplied reference NTU/flow to fixed K_m*a*V.

        ``air_reference_kg_s`` is one module's actual ON-state dry-air flow,
        never a whole-bank flow or an hourly duty-averaged flow.
        """
        for name, value in (("reference NTU", ntu_reference),
                            ("reference air flow", air_reference_kg_s)):
            if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        return cls(ntu_reference * air_reference_kg_s, provenance)

    def __call__(self, inlet: RegeneratorInlet) -> float:
        inlet.validate()
        ntu = self.km_a_v_kg_s / inlet.air_flow_kg_s
        if not math.isfinite(ntu):
            raise ValueError("Non-finite NTU at the specified air flow")
        return ntu


@dataclass(frozen=True)
class DongModel:
    """Explicit caller-provided constitutive inputs for one contactor.

    ``ntu_at_state`` is evaluated at each candidate's actual ON-state flows. It
    must not use the controller's requested water-removal rate as a fit target.
    There are intentionally no default NTU, flow exponents, or LiCl properties.
    ``provenance`` should identify geometry, calibration, property source, and
    whether these are measured, literature values, or provisional assumptions.
    """
    ntu_at_state: Callable[[RegeneratorInlet], float]
    equilibrium_humidity: Callable[[float, float, float], float]
    solution_enthalpy: Callable[[float, float], float]
    solution_temperature_from_h: Callable[[float, float], float]
    provenance: str
    air_cells: int = 15
    solution_cells: int = 15

    def __call__(self, inlet: RegeneratorInlet) -> dict:
        inlet.validate()
        if not self.provenance or not self.provenance.strip():
            raise MissingDongCalibrationError("Dong 모델의 NTU·물성 출처가 필요합니다.")
        if not callable(self.ntu_at_state):
            raise MissingDongCalibrationError("운전조건별 NTU 평가 함수가 필요합니다.")
        transport = None
        if isinstance(self.ntu_at_state, StateDependentMassTransfer):
            ntu, transport = self.ntu_at_state.evaluate(inlet)
        else:
            ntu = self.ntu_at_state(inlet)
        r = solve_crossflow_regenerator(
            air_mass_flow_kg_s=inlet.air_flow_kg_s,
            air_temperature_c=inlet.air_temperature_c,
            air_humidity_ratio=inlet.air_humidity_kg_kg,
            solution_mass_flow_kg_s=inlet.solution_flow_kg_s,
            solution_temperature_c=inlet.solution_temperature_c,
            solution_mass_fraction=inlet.solution_mass_fraction,
            ntu_m=ntu,
            equilibrium_humidity=self.equilibrium_humidity,
            solution_enthalpy=self.solution_enthalpy,
            solution_temperature_from_h=self.solution_temperature_from_h,
            pressure_kpa=inlet.pressure_kpa,
            air_cells=self.air_cells,
            solution_cells=self.solution_cells,
        )
        result = {
            "w_eq": r.inlet_equilibrium_humidity_ratio,
            "eff": r.mass_transfer_effectiveness,
            "T_air_out": r.air_outlet_temperature_c,
            "w_air_out": r.air_outlet_humidity_ratio,
            "m_water_desorb": r.water_transfer_kg_s,
            "m_sol_out": r.solution_outlet_mass_flow_kg_s,
            "xi_out": r.solution_outlet_mass_fraction,
            "h_sol_out": r.solution_outlet_enthalpy_kj_kg,
            "T_sol_out": r.solution_outlet_temperature_c,
            "ntu_m": r.ntu_m,
            "water_balance_residual_kg_s": r.water_balance_residual_kg_s,
            "salt_balance_residual_kg_s": r.salt_balance_residual_kg_s,
            "energy_balance_residual_kw": r.energy_balance_residual_kw,
            "grid": (r.air_cells, r.solution_cells),
        }
        if isinstance(self.ntu_at_state, FixedMassTransferConductance):
            result["transfer_closure"] = {
                "law": "fixed-km-a-v-per-module",
                "km_a_v_kg_s": self.ntu_at_state.km_a_v_kg_s,
                "provenance": self.ntu_at_state.provenance,
                "assumption": "K_m, effective area and module volume are fixed; NTU varies inversely with ON-state dry-air flow",
            }
        elif transport is not None:
            result["transfer_closure"] = {
                "law": "state-dependent-overall-humidity-ratio-conductance",
                "km_kg_da_m2_s": transport.overall_coefficient_kg_da_m2_s,
                "effective_area_m2_m3": transport.effective_area_m2_m3,
                "volume_m3": transport.volume_m3,
                "km_a_v_kg_s": transport.km_a_v_kg_s,
                "provenance": transport.provenance,
                "closure_provenance": self.ntu_at_state.provenance,
            }
        return result


def liu_range_violations(inlet: RegeneratorInlet) -> tuple[str, ...]:
    """Audit all six marginal ranges, independently of model-switch policy.

    Exact range endpoints remain Liu. Tiny conversion roundoff at an endpoint is
    tolerated (1e-12 absolute); this is not a physical expansion of the domain.
    """
    inlet.validate()
    return tuple(
        name for name, (lower, upper) in LIU_REGENERATION_BOUNDS.items()
        if not lower - 1e-12 <= getattr(inlet, name) <= upper + 1e-12
    )


def hybrid_regenerator_block(
    inlet: RegeneratorInlet,
    *,
    dong_evaluator: DongModel | None = None,
    dong_provenance: str | None = None,
    switch_basis: str = "outdoor",
) -> dict:
    """Switch outside Liu outdoor T/w bounds, retaining every range diagnostic.

    The evaluator is supplied by the caller because NTU(flow, geometry) and
    solution properties are scientific inputs, not controller tuning knobs.
    Returned ``eff_raw`` is never clipped; range violations are retained.
    ``all-inputs`` is an explicit alternative policy for model-development
    audits. Outdoor-only routing must not be called full-domain validation.
    ``dong-only`` bypasses all Liu switching conditions and evaluates the grid
    at every inlet. Liu ranges remain reference diagnostics, not Dong validity.
    """
    if switch_basis not in ("outdoor", "outdoor-upper", "all-inputs", "dong-only"):
        raise ValueError("switch_basis must be outdoor, outdoor-upper, all-inputs or dong-only")
    violations = liu_range_violations(inlet)
    triggers = (violations if switch_basis == "all-inputs" else
                tuple(name for name in violations if name in LIU_OUTDOOR_VARIABLES))
    if switch_basis == "outdoor-upper":
        triggers = tuple(name for name in LIU_OUTDOOR_VARIABLES
                         if getattr(inlet, name) > LIU_REGENERATION_BOUNDS[name][1] + 1e-12)
    if switch_basis == "dong-only":
        # Liu ranges are comparison diagnostics only, never routing criteria.
        triggers = ()
    if switch_basis == "dong-only" or triggers:
        if dong_evaluator is not None and not isinstance(dong_evaluator, DongModel):
            raise TypeError("Dong evaluator must be a DongModel with the conservative grid solver")
        if isinstance(dong_evaluator, DongModel) and dong_provenance is None:
            dong_provenance = dong_evaluator.provenance
        if dong_evaluator is None or not dong_provenance or not dong_provenance.strip():
            raise MissingDongCalibrationError(
                "Dong 계산에는 출처가 명시된 NTU/전달계수 및 물성 모델이 필요합니다. "
                "미설정 상태에서 Liu 외삽값으로 대체하지 않습니다."
            )
        result = dict(dong_evaluator(inlet))
        model = "dong-grid-adaptation"
        provenance = dong_provenance
    else:
        ta, w = inlet.air_temperature_c, inlet.air_humidity_kg_kg
        h = 1.006 * ta + w * (2501.0 + 1.86 * ta)
        result = regenerator_block(
            ta, math.nan, w, h, inlet.pressure_kpa,
            inlet.air_flow_kg_s, inlet.solution_flow_kg_s,
            inlet.solution_temperature_c, inlet.solution_mass_fraction,
            math.nan, 0.7,  # Legacy signature; regenerator does not use eff_enthalpy.
        )
        model = "liu-2011"
        provenance = "Liu et al. 2011 Eq. 8; Table 3 LiCl regeneration"
    for key in ("w_eq", "w_air_out", "T_air_out", "m_water_desorb", "m_sol_out", "xi_out", "h_sol_out", "T_sol_out"):
        if key not in result or not math.isfinite(float(result[key])):
            raise ValueError(f"Invalid {model} output: {key}")
    if result["m_sol_out"] <= 0 or not 0 < result["xi_out"] < 1:
        raise ValueError(f"Invalid {model} outlet solution state")
    potential = float(result["w_eq"]) - inlet.air_humidity_kg_kg
    epsilon = ((float(result["w_air_out"]) - inlet.air_humidity_kg_kg) / potential
               if potential > 1e-9 else math.nan)
    result.update(
        eff_raw=epsilon,
        effectiveness_valid=math.isfinite(epsilon) and -1e-9 <= epsilon <= 1 + 1e-9,
        model=model,
        model_provenance=provenance,
        liu_range_violations=violations,
        model_switch_basis=switch_basis,
        model_switch_triggers=triggers,
        liu_extrapolated=model == "liu-2011" and bool(violations),
    )
    return result


def parallel_hybrid_regenerator_block(
    bank_inlet: RegeneratorInlet,
    module_count: int,
    *,
    dong_evaluator: DongModel | None = None,
    switch_basis: str = "outdoor",
) -> dict:
    """Identical parallel modules, with equal split of actual ON-state flows.

    Here the inlet's two mass flows are BANK TOTALS. Split them before checking
    Liu bounds or evaluating NTU. Do not divide already duty-averaged flows.
    Intensive outlet states/NTU stay unchanged; extensive rates sum across the
    modules. This helper does not add installed modules or choose a duty cycle.
    """
    if isinstance(module_count, bool) or not isinstance(module_count, int) or module_count < 1:
        raise ValueError("Active module count must be a positive integer")
    bank_inlet.validate()
    from dataclasses import replace
    module_inlet = replace(
        bank_inlet,
        air_flow_kg_s=bank_inlet.air_flow_kg_s / module_count,
        solution_flow_kg_s=bank_inlet.solution_flow_kg_s / module_count,
    )
    result = dict(hybrid_regenerator_block(module_inlet, dong_evaluator=dong_evaluator,
                                           switch_basis=switch_basis))
    for key in ("m_water_desorb", "m_sol_out", "water_balance_residual_kg_s",
                "salt_balance_residual_kg_s", "energy_balance_residual_kw"):
        if key in result:
            result[key] *= module_count
    result.update(
        module_count=module_count,
        module_air_kg_s=module_inlet.air_flow_kg_s,
        module_solution_kg_s=module_inlet.solution_flow_kg_s,
    )
    return result
