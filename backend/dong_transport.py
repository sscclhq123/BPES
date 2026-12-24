"""Traceable transport primitives for the Dong cross-flow adaptation.

These are NOT a calibrated CELdek model. In particular, Rocha (1996) eq. 5
returns a GAS-FILM velocity coefficient, not an overall humidity-ratio-based
coefficient. No implicit equality between those coefficients is used here.
All lengths are metres, flows kg/s, pressure elsewhere in the engine is kPa.
"""
from __future__ import annotations

from dataclasses import dataclass
import math


def _positive(name: str, value: float) -> None:
    if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be finite and positive")


@dataclass(frozen=True)
class DongReferencePacking:
    """Dong (2019), Table 2; nominal surface, NOT measured wetted area.

    The reported mean effective area (325 m2/m3) belongs to the experiment,
    and is intentionally not substituted for 360 without an explicit choice.
    Packing corrugation side, void fraction, and liquid holdup are NOT inferred
    from the pad's external dimensions or from the program's duct diameter.
    """
    length_m: float = .700
    width_m: float = .350
    height_m: float = .350
    geometric_area_m2_m3: float = 360.
    material: str = "CELdek 7090-15"
    source: str = "Dong et al. (2019), Table 2; doi:10.1016/j.ijrefrig.2019.03.037"

    def __post_init__(self):
        for name in ("length_m", "width_m", "height_m", "geometric_area_m2_m3"):
            _positive(name, getattr(self, name))

    @property
    def volume_m3(self) -> float:
        return self.length_m * self.width_m * self.height_m

    @property
    def geometric_contact_area_m2(self) -> float:
        return self.geometric_area_m2_m3 * self.volume_m3


@dataclass(frozen=True)
class GasFilmTransfer:
    reynolds: float
    schmidt: float
    sherwood: float
    gas_film_coefficient_m_s: float
    characteristic_length_m: float


def rocha_gas_film_transfer(*, corrugation_side_m: float,
                           gas_effective_velocity_m_s: float,
                           liquid_effective_velocity_m_s: float,
                           gas_density_kg_m3: float,
                           gas_dynamic_viscosity_pa_s: float,
                           gas_diffusivity_m2_s: float) -> GasFilmTransfer:
    """Rocha, Bravo & Fair (1996), eq. 5, not eq. 1's older fit.

    Re=(Uge+ULe)*rho*S/mu; Sc=mu/(rho*D); Sh=.054*Re**.8*Sc**.33.
    S is the corrugation SIDE, not a duct/hydraulic diameter. Uge/ULe must be
    supplied from a justified hydraulic model. Their sum is the cited model's
    expression, not a universal relative velocity law for cross-flow contactors.
    Source validation: structured metal distillation packings, not CELdek LiCl.
    """
    values = locals().copy()
    for name, value in values.items():
        _positive(name, value)
    re = ((gas_effective_velocity_m_s + liquid_effective_velocity_m_s)
          * gas_density_kg_m3 * corrugation_side_m / gas_dynamic_viscosity_pa_s)
    sc = gas_dynamic_viscosity_pa_s / (gas_density_kg_m3 * gas_diffusivity_m2_s)
    sh = .054 * re**.8 * sc**.33
    kg = sh * gas_diffusivity_m2_s / corrugation_side_m
    for name, value in (("Re", re), ("Sc", sc), ("Sh", sh), ("gas-film coefficient", kg)):
        _positive(name, value)
    return GasFilmTransfer(re, sc, sh, kg, corrugation_side_m)


@dataclass(frozen=True)
class HumidityRatioConductance:
    """Overall coefficient already expressed on Dong's humidity-ratio basis.

    water_flux = K_m * (w_eq - w_air), hence K_m units kg_DA/(m2 s).
    Obtain K_m from an independently justified overall resistance/property
    model or calibration. A molar, partial-pressure, or gas-film coefficient
    cannot be placed in this field without a documented basis conversion.
    """
    overall_coefficient_kg_da_m2_s: float
    effective_area_m2_m3: float
    volume_m3: float
    provenance: str

    def __post_init__(self):
        for name in ("overall_coefficient_kg_da_m2_s", "effective_area_m2_m3", "volume_m3"):
            _positive(name, getattr(self, name))
        if not isinstance(self.provenance, str) or not self.provenance.strip():
            raise ValueError("Overall coefficient and area provenance are required")

    @property
    def km_a_v_kg_s(self) -> float:
        value = self.overall_coefficient_kg_da_m2_s * self.effective_area_m2_m3 * self.volume_m3
        _positive("K_m*a*V", value)
        return value

    def ntu(self, dry_air_flow_kg_s: float) -> float:
        _positive("ON-state per-module dry-air flow", dry_air_flow_kg_s)
        value = self.km_a_v_kg_s / dry_air_flow_kg_s
        _positive("NTU_m", value)
        return value


@dataclass(frozen=True)
class StateDependentMassTransfer:
    """Re-evaluate transport at every candidate's actual inlet state/flows.

    The callback must return HumidityRatioConductance, so a bare gas-film value
    cannot accidentally masquerade as an overall Dong coefficient.
    """
    conductance_at_state: object
    provenance: str

    def __post_init__(self):
        if not callable(self.conductance_at_state):
            raise TypeError("A state-dependent overall conductance evaluator is required")
        if not isinstance(self.provenance, str) or not self.provenance.strip():
            raise ValueError("Transport closure provenance is required")

    def evaluate(self, inlet):
        inlet.validate()
        conductance = self.conductance_at_state(inlet)
        if not isinstance(conductance, HumidityRatioConductance):
            raise TypeError("Return HumidityRatioConductance, not a gas-film coefficient or bare NTU")
        return conductance.ntu(inlet.air_flow_kg_s), conductance

    def __call__(self, inlet) -> float:
        return self.evaluate(inlet)[0]
