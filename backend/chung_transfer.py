"""Chung, Ghosh & Hines (1996), eq. 10, SI transcription only.

Source: doi:10.1021/ie940652u, pp. 193, 196-197. Validated by the authors
for countercurrent LiCl dehumidification, not Dong cross-flow regeneration.
Not imported by the public simulation engine. No assumed fluid properties.
"""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class ChungTransferResult:
    reynolds: float
    schmidt: float
    liquid_to_gas_mass_flux_ratio: float
    kga_kmol_m3_s_per_mole_fraction: float


def structured_packing_mass_transfer(*, column_diameter_m: float,
        channel_equivalent_diameter_m: float, gas_mass_flux_kg_m2_s: float,
        liquid_mass_flux_kg_m2_s: float, salt_mass_fraction: float,
        gas_density_kg_m3: float, gas_viscosity_pa_s: float,
        water_in_air_diffusivity_m2_s: float,
        water_molar_mass_kg_kmol: float = 18.01528) -> ChungTransferResult:
    """Return K_GA*a, NOT K_m and NOT a bare gas-film velocity coefficient.

    G' and L' are superficial MASS FLUXES, not total bank mass flows. The
    paper names G' air mass velocity; the caller must document flow-reference
    and dry/moist-gas conventions rather than silently switching between them.
    Reynolds length is d_c as PRINTED in nomenclature, not d_eq. d_eq appears
    separately squared in eq. 10. a is already included in the output.
    Bulk-flow/basis conversion to Dong's humidity ratio is a separate task.
    """
    for name, value in locals().copy().items():
        if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be finite and positive")
    if salt_mass_fraction >= 1:
        raise ValueError("Salt fraction must be strictly between 0 and 1 (not wt%)")
    re = column_diameter_m * gas_mass_flux_kg_m2_s / gas_viscosity_pa_s
    sc = gas_viscosity_pa_s / (water_in_air_diffusivity_m2_s * gas_density_kg_m3)
    ratio = liquid_mass_flux_kg_m2_s / gas_mass_flux_kg_m2_s
    dimensionless = 2.25e-4 * (1-salt_mass_fraction)**-.75 * ratio**.10 * sc**.333 * re
    kga = (dimensionless * water_in_air_diffusivity_m2_s * gas_density_kg_m3
           / (water_molar_mass_kg_kmol * channel_equivalent_diameter_m**2))
    if not all(math.isfinite(v) and v > 0 for v in (re, sc, ratio, kga)):
        raise ValueError("Non-finite transfer calculation")
    return ChungTransferResult(re, sc, ratio, kga)
