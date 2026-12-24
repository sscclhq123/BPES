"""Dong (2019) reference experiment and constant-NTU calibration workflow.

Independent of solar_ld_engine, Liu regression, and Chung transfer correlations.
Dong section 4.3 fits a constant NTU to measured outlet humidity with Le=1;
it does NOT publish a universal variable-flow or variable-weather NTU law.
No paper-calibrated numerical NTU or EES property values are bundled here.

The bounded least-squares search below is our reproducible fitting procedure,
not a claim about the optimizer used by the authors. Its result is calibration,
not independent validation. All solution property callbacks must be supplied.
"""
from dataclasses import dataclass
import math
from typing import Callable

from .dong_regenerator import DongModelError, solve_crossflow_regenerator


PAPER_DOI = "10.1016/j.ijrefrig.2019.03.037"
PACKING_DIMENSIONS_M = (.700, .350, .350)
GEOMETRIC_SPECIFIC_AREA_M2_M3 = 360.0
MEAN_EFFECTIVE_SPECIFIC_AREA_M2_M3 = 325.0
EFFECTIVE_AREA_M2 = math.prod(PACKING_DIMENSIONS_M) * MEAN_EFFECTIVE_SPECIFIC_AREA_M2_M3
# Table 1 and Eqs. (2)-(3): normalized by effective CONTACT area, not face area.
# This is a nominal reconstruction using the reported MEAN effective area.
NOMINAL_AIR_FLOW_KG_S = .0018 * EFFECTIVE_AREA_M2
NOMINAL_SOLUTION_FLOW_KG_S = .0018 * EFFECTIVE_AREA_M2
PAPER_GRID_CELLS = 15


def _finite(name, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")


@dataclass(frozen=True)
class SolutionProperties:
    """Explicit properties; a source label alone does not validate callbacks.

    Dong used EES LiCl properties (Patek-Klomfar). Do not silently substitute
    legacy pressure polynomials or linear enthalpy. Document the water enthalpy
    reference before coupling these callbacks to the moist-air energy balance.
    """
    equilibrium_humidity: Callable
    solution_enthalpy: Callable
    solution_temperature_from_h: Callable
    source: str
    enthalpy_reference: str

    def __post_init__(self):
        if not all(callable(f) for f in (self.equilibrium_humidity,
                                        self.solution_enthalpy,
                                        self.solution_temperature_from_h)):
            raise ValueError("All three property callbacks are required")
        if not self.source.strip() or not self.enthalpy_reference.strip():
            raise ValueError("Property source and enthalpy reference are required")


def literature_properties(*, equilibrium_model):
    """Explicit source choice: Dong cites Fumo pressure and EES properties.

    Both options use Patek-Klomfar enthalpy and its own inverse. The consistent
    Gibbs VLE option is distinct from reproducing Fumo Eq.15. Neither silently
    substitutes for the other outside its physical domain. Generic solver moist
    air enthalpy remains a conventional approximation, not an EES exact replica.
    """
    from . import licl_patek_klomfar as pk
    if equilibrium_model == "patek-klomfar-vle":
        equilibrium = pk.equilibrium_humidity
        pressure_source = "Patek-Klomfar (2008) Eqs.18,34"
    elif equilibrium_model == "fumo-regeneration":
        from .licl_fumo_goswami import equilibrium_humidity
        def equilibrium(w,t,p):
            return equilibrium_humidity(w,t,p,process="regeneration")
        pressure_source = "Fumo-Goswami (2002) Eq.15 regeneration; numeric pressure interpreted as kPa"
    else:
        raise ValueError("Choose patek-klomfar-vle or fumo-regeneration explicitly")
    return SolutionProperties(
        equilibrium, pk.enthalpy_kj_kg, pk.temperature_from_enthalpy,
        pressure_source + "; enthalpy: Patek-Klomfar Eq.20; NIST LiCl molar mass 0.042394 kg/mol",
        "Patek-Klomfar solution reference: w=0.3,T=273.15 K approximately h=0; "
        "water: IAPWS95 reference; conventional moist-air approximation retained",
    )


@dataclass(frozen=True)
class Inlet:
    air_temperature_c: float
    air_humidity_ratio: float
    air_mass_flow_kg_s: float
    solution_temperature_c: float
    solution_mass_fraction: float
    solution_mass_flow_kg_s: float
    pressure_kpa: float = 101.325

    def __post_init__(self):
        for name, value in vars(self).items():
            _finite(name, value)
        if min(self.air_mass_flow_kg_s, self.solution_mass_flow_kg_s, self.pressure_kpa) <= 0:
            raise ValueError("ON-state flows and pressure must be positive")
        if not 0 < self.solution_mass_fraction < 1 or self.air_humidity_ratio < 0:
            raise ValueError("Invalid mass fraction or humidity ratio")

    def reference_departures(self):
        """Reported marginal experimental conditions, NOT universal model limits."""
        checks = {
            "air_temperature_c": (31.5, 32.3),
            "air_humidity_ratio": (.0196, .0224),
            "solution_temperature_c": (50., 90.),
            "solution_mass_fraction": (.3478, .3502),
            "air_mass_flow_kg_s": ((.0018 - .0000002) * EFFECTIVE_AREA_M2,
                                  (.0018 + .0000002) * EFFECTIVE_AREA_M2),
            "solution_mass_flow_kg_s": ((.0018 - .0000002) * EFFECTIVE_AREA_M2,
                                       (.0018 + .0000002) * EFFECTIVE_AREA_M2),
        }
        return tuple(k for k, (lo, hi) in checks.items()
                     if not lo - 1e-12 <= getattr(self, k) <= hi + 1e-12)


@dataclass(frozen=True)
class Measurement:
    inlet: Inlet
    outlet_humidity_ratio: float
    source: str
    # Distinguishes original data, approximate plot readings and numerical tests.
    data_kind: str

    def __post_init__(self):
        _finite("measured outlet humidity", self.outlet_humidity_ratio)
        if self.outlet_humidity_ratio < 0 or not self.source.strip():
            raise ValueError("Nonnegative measured humidity and source are required")
        if self.data_kind not in ("raw-experiment", "digitized-figure", "synthetic-test"):
            raise ValueError("Declare the measurement data kind")


def evaluate(inlet, *, ntu_m, properties, cells=PAPER_GRID_CELLS,
             allow_reference_departure=False):
    """Le=1, uniform constant NTU, crossflow balances Eqs. (19)-(23).

    A departure must be explicit. This flag does not validate extrapolation.
    Changing grid resolution requires rechecking the fitted NTU and outputs.
    No variable-flow NTU rescaling or ideal duty-based capacity fit is applied.
    """
    departures = inlet.reference_departures()
    if departures and not allow_reference_departure:
        raise ValueError("Outside Dong reference experiment: " + ", ".join(departures))
    if not isinstance(properties, SolutionProperties):
        raise ValueError("Explicit solution properties are required; no default/fallback")
    return solve_crossflow_regenerator(
        **vars(inlet), ntu_m=ntu_m,
        equilibrium_humidity=properties.equilibrium_humidity,
        solution_enthalpy=properties.solution_enthalpy,
        solution_temperature_from_h=properties.solution_temperature_from_h,
        air_cells=cells, solution_cells=cells,
    )


@dataclass(frozen=True)
class Calibration:
    ntu_m: float
    rmse_g_kg_da: float
    residuals_g_kg_da: tuple
    cells: int
    ntu_search_bounds: tuple
    measurement_sources: tuple
    data_kinds: tuple
    property_source: str
    enthalpy_reference: str
    reference_departures: tuple
    alternative_minima: tuple
    boundary_optimum: bool

    @property
    def requires_review(self):
        return (self.boundary_optimum or bool(self.alternative_minima)
                or bool(self.reference_departures)
                or any(k != "raw-experiment" for k in self.data_kinds))


def calibrate_constant_ntu(measurements, *, properties, ntu_bounds,
                           cells=PAPER_GRID_CELLS, scan_intervals=64,
                           allow_reference_departure=False):
    """Fit ONE NTU across inlet-temperature tests, not one NTU per target load.

    Search all sampled local minima because outlet humidity need not be
    monotonic in NTU. Alternative minima and boundary solutions remain visible.
    A fit with small residuals still needs holdout T/w/concentration validation.
    """
    points = tuple(measurements)
    if len(points) < 3 or len({p.inlet.solution_temperature_c for p in points}) < 3:
        raise ValueError("At least three distinct solution-temperature measurements are required")
    if isinstance(cells, bool) or not isinstance(cells, int) or cells < 1:
        raise ValueError("cells must be a positive integer")
    if isinstance(scan_intervals, bool) or not isinstance(scan_intervals, int) or scan_intervals < 8:
        raise ValueError("scan_intervals must be an integer >= 8")
    lo, hi = ntu_bounds
    _finite("NTU lower bound", lo)
    _finite("NTU upper bound", hi)
    if not 0 <= lo < hi <= cells:
        raise ValueError("Require 0 <= NTU lower < upper <= grid cells")
    # Preflight must raise for missing properties or undeclared extrapolation.
    for point in points:
        evaluate(point.inlet, ntu_m=lo, properties=properties, cells=cells,
                 allow_reference_departure=allow_reference_departure)

    def residuals(ntu):
        return tuple(1000 * (evaluate(
            p.inlet, ntu_m=ntu, properties=properties, cells=cells,
            allow_reference_departure=allow_reference_departure,
        ).air_outlet_humidity_ratio - p.outlet_humidity_ratio) for p in points)

    def objective(ntu):
        try:
            r = residuals(ntu)
            return math.fsum(v * v for v in r) / len(r)
        except DongModelError:
            return math.inf  # Invalid grid state is not replaced by another model.

    xs = [lo + (hi - lo) * i / scan_intervals for i in range(scan_intervals + 1)]
    ys = [objective(x) for x in xs]
    finite = [y for y in ys if math.isfinite(y)]
    if len(finite) < 3 or max(finite) - min(finite) < 1e-14:
        raise ValueError("NTU is not identifiable in the specified search interval")
    candidates = [(ys[0], lo), (ys[-1], hi)]
    phi = (math.sqrt(5) - 1) / 2
    for i in range(1, scan_intervals):
        if not math.isfinite(ys[i]) or ys[i] > ys[i-1] or ys[i] > ys[i+1]:
            continue
        a, b = xs[i-1], xs[i+1]
        c, d = b - phi * (b-a), a + phi * (b-a)
        fc, fd = objective(c), objective(d)
        for _ in range(48):
            if fc < fd:
                b, d, fd = d, c, fc
                c = b - phi * (b-a)
                fc = objective(c)
            else:
                a, c, fc = c, d, fd
                d = a + phi * (b-a)
                fd = objective(d)
        x = (a+b) / 2
        candidates.append((objective(x), x))
    candidates = sorted((y, x) for y, x in candidates if math.isfinite(y))
    if not candidates:
        raise ValueError("No physical NTU candidate found")
    best, ntu = candidates[0]
    alternatives = tuple((x, math.sqrt(y)) for y, x in candidates[1:]
                         if lo < x < hi and abs(x-ntu) > 1e-5)
    departures = tuple(sorted({d for p in points for d in p.inlet.reference_departures()}))
    return Calibration(
        ntu, math.sqrt(best), residuals(ntu), cells, (lo, hi),
        tuple(p.source for p in points), tuple(p.data_kind for p in points),
        properties.source, properties.enthalpy_reference, departures,
        alternatives, abs(ntu-lo) < 1e-7 or abs(ntu-hi) < 1e-7,
    )
