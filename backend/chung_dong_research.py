"""EXPERIMENTAL coupling for local sensitivity studies, never public defaults.

Unvalidated transfer: Chung countercurrent dehumidifier -> Dong crossflow pad.
Geometry and coefficient-basis alternatives are REQUIRED choices. This is not
the Dong paper's calibrated NTU and cannot certify regeneration performance.
"""
from dataclasses import dataclass
import math

from .chung_transfer import structured_packing_mass_transfer
from .dong_regenerator import solve_crossflow_regenerator
from .solar_ld_engine import solution_enthalpy, solution_temperature_from_h


def equilibrium_humidity(x, t, pressure):
    # Same pressure polynomial as the current engine, but reject invalid states
    # rather than silently clipping the property in a conservation calculation.
    ps=(16.294-.8893*t+.01927*t*t)+(74.3-1.8035*t-.01875*t*t)*x+(-226.4+7.49*t-.039*t*t)*x*x
    if not math.isfinite(ps) or not 0 < ps < pressure:
        raise ValueError('Current engine LiCl pressure polynomial outside physical domain')
    return .622*ps/(pressure-ps)


@dataclass(frozen=True)
class ResearchClosure:
    reynolds_length_basis: str  # source-column or equal-area-column
    molar_flux_basis: str       # linear or logmean-stefan
    packing_basis: str = 'liu-2011-regenerator'

    def __post_init__(self):
        if self.reynolds_length_basis not in ('source-column','equal-area-column'):
            raise ValueError('Explicit Reynolds length interpretation required')
        if self.molar_flux_basis not in ('linear','logmean-stefan'):
            raise ValueError('Explicit molar-flux interpretation required')
        if self.packing_basis not in ('liu-2011-regenerator','lim-2023','legacy-mixed'):
            raise ValueError('Unknown packing provenance')

    def geometry(self):
        """Keep geometry separate from the numerical method's author.

        Liu 2011 Table 3: H=.55 L=.40 W=.35, a=396. Channel 7.85mm
        comes from Liu 2007 p550 for the 396 m2/m3 Celdek family: an explicit
        SAME-PACKING assumption, not a dimension measured in Liu 2011.
        Lim 2023 Table 2: B=9mm Y=5mm S=6.72mm. Equivalent channel diameter
        is Al-Farayedhi 2002 Eq3, not Chung's different packing's 7.2mm.
        Neither rectangular Reynolds-length mapping is experimentally validated.
        """
        if self.packing_basis=='liu-2011-regenerator':
            return dict(length_m=.4,width_m=.35,height_m=.55,area_m2_m3=396.,
                        channel_diameter_m=.00785,area_multiplier=1.,
                        channel_source='Liu 2007 p550; same-396m2/m3-packing assumption for Liu 2011')
        if self.packing_basis=='lim-2023':
            diameter=.009*.005*(1/(2*.00672)+1/(2*.00672+.009))
            return dict(length_m=.7,width_m=.35,height_m=.35,area_m2_m3=360.,
                        channel_diameter_m=diameter,area_multiplier=1.,
                        channel_source='Lim 2023 Table2 + Al-Farayedhi 2002 Eq3')
        return dict(length_m=.7,width_m=.35,height_m=.35,area_m2_m3=360.,
                    channel_diameter_m=.0072,area_multiplier=360/410,
                    channel_source='ARCHIVED V2 mixed Dong/Chung geometry; comparison only')

    def transfer(self, inlet):
        inlet.validate()
        g=self.geometry()
        length,width,height=g['length_m'],g['width_m'],g['height_m']
        air_face=width*height
        liquid_face=length*width
        volume=length*width*height
        deq=g['channel_diameter_m']
        dc=.1524 if self.reynolds_length_basis=='source-column' else math.sqrt(4*air_face/math.pi)
        t=inlet.air_temperature_c+273.15
        w=inlet.air_humidity_kg_kg
        rho=inlet.pressure_kpa*1000*(1+w)/(287.055*t*(1+w/.621945))
        mu=1.458e-6*t**1.5/(t+110.4)
        # Analyst temperature/pressure scaling; not claimed as Chung original.
        diffusivity=2.6e-5*(t/298.15)**1.75*(101.325/inlet.pressure_kpa)
        kg=structured_packing_mass_transfer(column_diameter_m=dc,
            channel_equivalent_diameter_m=deq,
            gas_mass_flux_kg_m2_s=inlet.air_flow_kg_s*(1+w)/air_face,
            liquid_mass_flux_kg_m2_s=inlet.solution_flow_kg_s/liquid_face,
            salt_mass_fraction=inlet.solution_mass_fraction,
            gas_density_kg_m3=rho,gas_viscosity_pa_s=mu,water_in_air_diffusivity_m2_s=diffusivity)
        weq=equilibrium_humidity(inlet.solution_mass_fraction,inlet.solution_temperature_c,inlet.pressure_kpa)
        c=18.01528/28.96546
        y=w/(c+w); yeq=weq/(c+weq)
        # Exact secant conversion dy/dw; finite at equilibrium, no delta division.
        derivative=c/((c+w)*(c+weq))
        beta=1.
        if self.molar_flux_basis=='logmean-stefan':
            a,b=1-y,1-yeq
            beta=a if abs(a-b)<1e-10 else (a-b)/math.log(a/b)
        # Chung Eq10 already predicts volumetric KGA*a using channel geometry.
        # No additional arbitrary 360/410 area correction in the revised model.
        # Retain the old multiplier ONLY for an explicitly archived comparison.
        volumetric=kg.kga_kmol_m3_s_per_mole_fraction*g['area_multiplier']
        humidity_conductance=18.01528*volumetric*derivative/beta
        ntu=humidity_conductance*volume/inlet.air_flow_kg_s
        return dict(ntu=ntu,kga=volumetric,reynolds=kg.reynolds,schmidt=kg.schmidt,
            mass_flux_ratio=kg.liquid_to_gas_mass_flux_ratio,stefan_factor=beta,
            volume_m3=volume,reynolds_length_m=dc,channel_diameter_m=deq,
            packing_basis=self.packing_basis,geometry=g)

    def solve(self,inlet,cells=15):
        transfer=self.transfer(inlet)
        r=solve_crossflow_regenerator(air_mass_flow_kg_s=inlet.air_flow_kg_s,
            air_temperature_c=inlet.air_temperature_c,air_humidity_ratio=inlet.air_humidity_kg_kg,
            solution_mass_flow_kg_s=inlet.solution_flow_kg_s,
            solution_temperature_c=inlet.solution_temperature_c,
            solution_mass_fraction=inlet.solution_mass_fraction,ntu_m=transfer['ntu'],
            equilibrium_humidity=equilibrium_humidity,solution_enthalpy=solution_enthalpy,
            solution_temperature_from_h=solution_temperature_from_h,
            pressure_kpa=inlet.pressure_kpa,air_cells=cells,solution_cells=cells)
        return r,transfer
