"""Fumo & Goswami (2002), Eq.15, separate LiCl pressure fits.

doi:10.1016/S0038-092X(02)00013-0, p355. NOT Liu regeneration rate.
T in Celsius and X in kg_LiCl/kg_solution. The polynomial numerical output
is interpreted as kPa (consistent with aqueous vapor pressures); the paper's
nomenclature lists Pa, an unresolved unit-label discrepancy documented here.
The two fits are process-specific. This module does not silently switch fits
or claim a rectangular validation domain that the paper does not supply.
"""
import math

COEFFICIENTS = {
    "dehumidification": ((4.58208,-.159174,.0072594),
                        (-18.3816,.5661,-.019314),(21.312,-.666,.01332)),
    "regeneration": ((16.294,-.8893,.01927),
                     (74.3,-1.8035,-.01875),(-226.4,7.49,-.039)),
}


def polynomial_pressure_kpa(w,t_c,*,process):
    if process not in COEFFICIENTS:
        raise ValueError("Explicit dehumidification/regeneration process required")
    if not math.isfinite(w) or not math.isfinite(t_c) or not 0<=w<1:
        raise ValueError("Finite Celsius temperature and mass fraction required")
    a,b,c=COEFFICIENTS[process]
    def quadratic(v):return v[0]+v[1]*t_c+v[2]*t_c*t_c
    # Raw result retained for audit; no clipping of invalid extrapolated states.
    return quadratic(a)+w*quadratic(b)+w*w*quadratic(c)


def equilibrium_humidity(w,t_c,total_pressure_kpa,*,process):
    p=polynomial_pressure_kpa(w,t_c,process=process)
    if not math.isfinite(total_pressure_kpa) or not 0<p<total_pressure_kpa:
        raise ValueError("Fumo pressure outside physical domain")
    # Independent pure-water check prevents high-temperature fit use at 20 C.
    from .licl_patek_klomfar import equilibrium_pressure_pa
    saturation=equilibrium_pressure_pa(t_c+273.15,0.)/1000
    if p>saturation*(1+1e-6):
        raise ValueError("Fumo LiCl pressure exceeds pure-water saturation; invalid extrapolation")
    a,b,c=COEFFICIENTS[process]
    dpdt=(a[1]+2*a[2]*t_c)+w*(b[1]+2*b[2]*t_c)+w*w*(c[1]+2*c[2]*t_c)
    if dpdt <= 0:
        raise ValueError("Fumo pressure decreases with temperature; invalid extrapolation")
    return .622*p/(total_pressure_kpa-p)
