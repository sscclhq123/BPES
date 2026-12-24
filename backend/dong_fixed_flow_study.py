"""R009: Dong geometry, fixed per-module flows, five solution temperatures.

This is an explicit research profile feeding the existing shared-tank engine,
not a new rate correlation, a production default or a validated device design.
The caller MUST supply an estimated NTU and its source. Installed count is
fixed for each run; only active count and duty change within that run.
"""
from dataclasses import asdict, replace
import hashlib
import json
import math
from pathlib import Path

from backend.dong_paper_reference import (
    PACKING_DIMENSIONS_M, GEOMETRIC_SPECIFIC_AREA_M2_M3,
    MEAN_EFFECTIVE_SPECIFIC_AREA_M2_M3, EFFECTIVE_AREA_M2,
    NOMINAL_AIR_FLOW_KG_S, NOMINAL_SOLUTION_FLOW_KG_S,
)

PROFILE = 'R009-dong-fixed-flow-lg1-ideal-heat-50-70-v1'
TEMPERATURES_C = (50., 55., 60., 65., 70.)
SOURCE_FILES = ('dong_fixed_flow_study.py', 'dong_paper_reference.py',
    'dong_numerical_loop.py', 'dong_regenerator.py', 'dong_native.py',
    'dong_grid_kernel.c', 'licl_patek_klomfar.py', 'solar_ld_engine.py',
    'automatic_regenerator_design.py')


def build_scenarios(base, *, ntu, source, installed_modules=None, cells=15):
    """Copy, never mutate, the base building/tank/absorber configuration.

    Reported mean effective area is a nominal assumption, not a wetting law.
    Air mass is explicitly interpreted as dry-air mass in this research profile.
    The existing ideal-heater/auxiliary branch supplies demand; TES is not
    relabeled as an unlimited, temperature-validated solar supply.
    """
    if isinstance(cells, bool) or not isinstance(cells, int) or not 15 <= cells <= 120:
        raise ValueError('Dong grid must be an integer from 15 to 120')
    if isinstance(ntu, bool) or not isinstance(ntu, (int, float)) or not math.isfinite(ntu) or not 0 < ntu <= cells:
        raise ValueError('Supply an explicit positive estimated NTU; there is no default')
    if not isinstance(source, str) or not source.strip():
        raise ValueError('An estimated NTU source is required')
    if installed_modules is not None and (isinstance(installed_modules, bool)
            or not isinstance(installed_modules, int) or installed_modules < 1):
        raise ValueError('Installed count must be a positive integer or None for preliminary sizing')
    if not 0.364 < base.xi_target <= 0.39 or not 0.364 < base.xi_tank_init <= 0.39:
        raise ValueError('Retained Park/shared-tank concentration must be above .364 and at most .39')
    if not math.isfinite(base.concentration_recovery_time_s) or base.concentration_recovery_time_s <= 0:
        raise ValueError('Positive concentration recovery setting required')
    flow = NOMINAL_AIR_FLOW_KG_S
    provenance = f'{PROFILE}; ESTIMATED NTU, NOT measured design; {source.strip()}'
    common = dict(
        reg_model='dong-numerical', reg_dong_ntu=float(ntu),
        reg_dong_km_kg_da_m2_s=None, reg_dong_wetted_fraction=None,
        reg_dong_transfer_source=provenance, reg_dong_cells=cells,
        reg_packing_length_m=PACKING_DIMENSIONS_M[0],
        reg_packing_width_m=PACKING_DIMENSIONS_M[1],
        reg_packing_height_m=PACKING_DIMENSIONS_M[2],
        reg_packing_specific_area_m2_m3=GEOMETRIC_SPECIFIC_AREA_M2_M3,
        reg_module_air_min_kg_s=flow, reg_module_air_max_kg_s=flow,
        reg_module_solution_min_kg_s=NOMINAL_SOLUTION_FLOW_KG_S,
        reg_module_solution_max_kg_s=NOMINAL_SOLUTION_FLOW_KG_S,
        reg_fixed_lg=1., lg_ratio_reg_design=1.,
        reg_installed_modules=installed_modules, reg_capacity_auto_size=True,
        reg_flow_auto_control=True, reg_vav_control=True,
        # Existing controller uses this route for staging. Equal min/max bounds
        # leave exactly ONE on-state flow; this is NOT a variable-speed fan.
        reg_min_air_ratio=0., reg_max_air_ratio=None,
        reg_temp_auto_control=False, reg_temp_min_c=50., reg_temp_max_c=70.,
        reg_flow_control_by_tes=False, ua_tes_w_k=0.,
        t_tes_init_c=base.t_tes_min_c,
    )
    return tuple(replace(base, **common, t_reg_in_target_c=t) for t in TEMPERATURES_C)


def scenario_metadata(config):
    """Human/machine-readable basis, including constraints that remain unknown."""
    return dict(profile=PROFILE, deviceValidated=False, scenario='estimated',
        solutionSupplyC=config.t_reg_in_target_c, ntu=config.reg_dong_ntu,
        ntuSource=config.reg_dong_transfer_source, cells=config.reg_dong_cells,
        moduleAirKgDaS=NOMINAL_AIR_FLOW_KG_S,
        moduleSolutionKgS=NOMINAL_SOLUTION_FLOW_KG_S, massLG=1.,
        dimensionsM=list(PACKING_DIMENSIONS_M),
        geometricSpecificAreaM2M3=GEOMETRIC_SPECIFIC_AREA_M2_M3,
        nominalEffectiveSpecificAreaM2M3=MEAN_EFFECTIVE_SPECIFIC_AREA_M2_M3,
        nominalEffectiveAreaM2=EFFECTIVE_AREA_M2,
        areaBasis='Reported MEAN effective area; nominal flow reconstruction, NOT a flow-dependent wetting law',
        airBasis='Nominal paper air mass interpreted as kg dry air/s; assumption retained',
        transferBasis='Explicit NTU at fixed nominal flows; Km and wetted area NOT separately identified',
        control='Fixed per-module on-state flows; integer active modules plus time duty; no energy optimum',
        heatSource='Ideal external heater supplies required solution temperature AND heat; not proven TES supply',
        solarTesValidated=False, collectorSizingPerformed=False, tesSizingPerformed=False,
        limitations=[
            'NTU is an estimate; humidity fit does not validate outlet temperatures or heat demand',
            'Shared-tank concentration and weather may depart from the Dong experiment',
            'Le=1, adiabatic contactor, PK property approximation retained',
            'No guarantee of positive regeneration at every 50-70 C condition',
            'Fan/pump curves, wetting, crystallization and real heat-source capacity not validated',
        ])


def research_key(config, weather):
    """Separate identity; this study never writes published web caches/catalogs."""
    sources = {n: hashlib.sha256(Path(__file__).with_name(n).read_bytes()).hexdigest()
               for n in SOURCE_FILES}
    payload = dict(profile=PROFILE, sources=sources, config=asdict(config),
        weatherCsvSha256=hashlib.sha256(weather.to_csv(index=False).encode()).hexdigest())
    key = hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=True).encode()).hexdigest()
    return key, sources


def check_weather(weather):
    """A contiguous window may be a diagnostic, but not an annual validation."""
    if len(weather) == 0 or not weather.time.is_monotonic_increasing or weather.time.duplicated().any():
        raise ValueError('Weather must be nonempty, sorted and without duplicate times')
    if not weather.time.diff().dropna().dt.total_seconds().eq(3600.).all():
        raise ValueError('Research weather must have consecutive hourly timestamps')
    if not weather.dt_h.eq(1.).all() or not weather.dt_s.eq(3600.).all():
        raise ValueError('Hourly durations must match consecutive timestamps')


def run_case(weather, config, collector):
    """Run a frozen installed bank through the actual Park-Dong-common-tank loop.

    Explicit prepared-weather injection follows the existing offline audit
    pattern. It is isolated to this function and never changes server behavior.
    Automatic N is preliminary, not an annual-verified or optimal design.
    """
    import time
    import numpy as np
    from unittest.mock import patch
    from backend import solar_ld_engine as engine
    from backend.automatic_regenerator_design import preliminary_design

    check_weather(weather)
    started = time.perf_counter()
    config = replace(config)  # no mutation of caller state
    # The only solar collector in a load-only study has zero collection area.
    load_collector = replace(collector, area_m2=0.)
    meta = scenario_metadata(config)
    design = (preliminary_design(weather, config) if config.reg_installed_modules is None
              else dict(installedModules=config.reg_installed_modules,
                        preliminaryOnly=True, method='explicit-fixed-bank-sensitivity',
                        noPositiveCapacityTimes=[]))
    meta.update(preliminaryDesign=design, evaluatedHours=len(weather),
        fullYearInput=(len(weather) in (8760, 8784) and weather.time.iloc[0].month == 1
                       and weather.time.iloc[0].day == 1 and weather.time.iloc[0].hour == 0
                       and weather.time.iloc[-1].month == 12 and weather.time.iloc[-1].day == 31
                       and weather.time.iloc[-1].hour == 23),
        annualValidated=False, start=str(weather.time.iloc[0]), end=str(weather.time.iloc[-1]),
        initialState='Fresh common-tank initialization at window start; no unreported warm-up')
    if design['installedModules'] is None:
        key, sources = research_key(config, weather)
        meta.update(status='preliminary-infeasible',
            reason='No positive target-concentration capacity in at least one demand hour; no fictitious modules added',
            researchKey=key, sourceHashes=sources, elapsedSeconds=time.perf_counter()-started)
        return meta, None, None
    config = replace(config, reg_installed_modules=design['installedModules'])
    key, sources = research_key(config, weather)
    with patch.object(engine, 'prepare_weather', return_value=weather.copy()), \
         patch.object(engine, 'regenerator_block', side_effect=AssertionError('Liu fallback forbidden')):
        result, summary = engine.run_simulation('prepared-R009-weather', collector.collector_type,
                                                config=config, collector=load_collector)
    if len(result) != len(weather) or not result.REG_INSTALLED_MODULE_COUNT.eq(config.reg_installed_modules).all():
        raise AssertionError('Full window/fixed installed bank invariant failed')
    active = result.REG_ACTIVE_MODULE_COUNT > 0
    for name, expected in (('REG_MODULE_AIR_ON_MEAN_kg_s', NOMINAL_AIR_FLOW_KG_S),
                           ('REG_MODULE_SOL_ON_MEAN_kg_s', NOMINAL_SOLUTION_FLOW_KG_S),
                           ('REG_SOL_IN_LG', 1.),
                           ('REG_SOL_IN_T_CONTROLLED_degC', config.t_reg_in_target_c)):
        if not np.allclose(result.loc[active, name], expected, rtol=0, atol=1e-8):
            raise AssertionError(f'Fixed-flow/temperature invariant failed: {name}')
    if (result.REG_ACTIVE_MODULE_COUNT_PEAK > config.reg_installed_modules).any():
        raise AssertionError('Active module count exceeds installed bank')
    if not result.REG_MODEL.eq('dong-numerical').all():
        raise AssertionError('Non-Dong regenerator path used')
    if not np.allclose(result.REG_HX_HEAT_FROM_TES_kWh, 0., rtol=0, atol=1e-9):
        raise AssertionError('Load-only study must not claim TES supply')
    if not np.allclose(result.REG_HX_HEAT_NEED_kWh, result.REG_HX_HEAT_FROM_AUX_kWh,
                       rtol=0, atol=1e-8):
        raise AssertionError('Ideal heater did not supply the calculated heating demand')
    # Reporting only: NTU already contains contact area. Never multiply transfer
    # by this area again. Mean counts include OFF duration; peak counts do not.
    result['REG_NOMINAL_EFFECTIVE_AREA_TIME_MEAN_m2'] = result.REG_ACTIVE_MODULE_COUNT * EFFECTIVE_AREA_M2
    result['REG_NOMINAL_EFFECTIVE_AREA_ON_PEAK_m2'] = result.REG_ACTIVE_MODULE_COUNT_PEAK * EFFECTIVE_AREA_M2
    result['REG_REFERENCE_NTU_ESTIMATED'] = config.reg_dong_ntu
    residuals = dict(waterKg=float(result.TANK_WATER_RESIDUAL_MAX_kg.abs().max()),
        saltKg=float(result.TANK_SALT_RESIDUAL_MAX_kg.abs().max()),
        tankEnergyKJ=float(result.RES_SOLTANK_kJ.abs().max()),
        contactorEnergyKW=float(result.REG_ENERGY_RESIDUAL_MAX_kW.abs().max()))
    if not (residuals['waterKg'] < 1e-8 and residuals['saltKg'] < 1e-8
            and residuals['tankEnergyKJ'] < 1e-6 and residuals['contactorEnergyKW'] < 1e-8):
        raise AssertionError(f'Conservation residuals exceeded thresholds: {residuals}')
    unmet = result.SCHEDULE_ON & (result.SUPPLY_AIR_w_kgkg * 1000 >
                                 config.target_supply_w_g_kg + config.target_humidity_tolerance_g_kg + 1e-9)
    metrics = dict(hours=len(result), integratedHours=float(result.dt_h.sum()),
        installedModules=config.reg_installed_modules,
        activeModulesPeak=int(result.REG_ACTIVE_MODULE_COUNT_PEAK.max()),
        activeModuleOnHours=result.attrs['reg_active_module_on_hours'],
        airOnPeakKgS=float(result.REG_AIR_ON_PEAK_kg_s.max()),
        airHourlyAveragePeakKgS=float(result.REG_AIR_IN_mdot_kg_s.max()),
        solutionOnPeakKgS=float(result.REG_SOL_ON_PEAK_kg_s.max()),
        absorbedKg=float((result.ABS_WATER_ABSORB_kg_h * result.dt_h).sum()),
        regeneratedKg=float((result.REG_WATER_DESORB_kg_h * result.dt_h).sum()),
        heatingKWh=float(result.REG_HX_HEAT_NEED_kWh.sum()),
        coolingKWh=float(result.ABS_SOLUTION_COOLING_kWh.sum()),
        tesHeatKWh=float(result.REG_HX_HEAT_FROM_TES_kWh.sum()),
        concentrationMin=float(result.TANK_xi_SUBSTEP_MIN.min()),
        concentrationMax=float(result.TANK_xi_SUBSTEP_MAX.max()),
        tankMinC=float(result.TANK_T_SUBSTEP_MIN_degC.min()),
        tankMaxC=float(result.TANK_T_SUBSTEP_MAX_degC.max()),
        humidityUnmetHours=float(result.loc[unmet, 'dt_h'].sum()),
        capacityDeficitHours=float(result.REG_CAPACITY_DEFICIT_HOURS.sum()),
        concentrationProtectionHours=float(result.ABS_PROTECTION_HOURS.sum()),
        gridCalls=result.attrs['regenerator_grid_calls'], residuals=residuals)
    meta.update(status='loop-complete-not-design-validated', config=asdict(config),
        collector=asdict(load_collector), researchKey=key, sourceHashes=sources,
        metrics=metrics, elapsedSeconds=time.perf_counter()-started)
    result.attrs['R009_research_profile'] = meta
    return meta, result, summary


def main():
    import argparse
    from backend import server, solar_ld_engine as engine
    from backend.default_load_cache import default_payload
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--city', choices=('seoul_epw', 'manila_tmy'), required=True)
    parser.add_argument('--ntu', type=float, required=True)
    parser.add_argument('--ntu-source', required=True)
    parser.add_argument('--modules', type=int, help='Fixed bank sensitivity; omit for preliminary per-temperature sizing')
    parser.add_argument('--cells', type=int, default=15)
    parser.add_argument('--start', help='Optional YYYY-MM-DD start of a diagnostic window')
    parser.add_argument('--hours', type=int, help='Consecutive diagnostic hours; not annual validation')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    if bool(args.start) != (args.hours is not None) or (args.hours is not None and args.hours <= 0):
        parser.error('--start and a positive --hours must be supplied together')
    path = Path(args.output)
    if path.exists():
        parser.error('Output already exists; preserve earlier evidence')
    payload = default_payload(args.city, 'office_medium')
    kind, collector, base = server.build_configs(payload)
    configs = build_scenarios(base, ntu=args.ntu, source=args.ntu_source,
                              installed_modules=args.modules, cells=args.cells)
    weather_path = server.resolve_weather_file(payload)
    weather = engine.prepare_weather(weather_path, collector, base)
    check_weather(weather)
    available = dict(hours=len(weather), start=str(weather.time.iloc[0]),
                     end=str(weather.time.iloc[-1]), attributes=weather.attrs,
                     sha256=hashlib.sha256(weather_path.read_bytes()).hexdigest())
    if args.start:
        import pandas as pd
        start = pd.Timestamp(args.start)
        weather = weather[(weather.time >= start) &
                          (weather.time < start + pd.Timedelta(hours=args.hours))].reset_index(drop=True)
        if len(weather) != args.hours:
            parser.error('Requested contiguous window is not present in the weather file')
    check_weather(weather)
    path.mkdir(parents=True, exist_ok=False)
    records = []
    for config in configs:
        print(f'START {args.city} {config.t_reg_in_target_c:g}C {len(weather)}h', flush=True)
        record, result, summary = run_case(weather, config, collector)
        record.update(city=args.city, building='office_medium', availableWeather=available)
        stem = f'{config.t_reg_in_target_c:g}C'
        if result is not None:
            result.to_csv(path / f'{stem}-hourly.csv', index=False)
            summary.to_csv(path / f'{stem}-summary.csv', index=False)
        (path / f'{stem}.json').write_text(json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
        records.append(record)
        (path / 'comparison.json').write_text(json.dumps(dict(profile=PROFILE,
            completed=len(records), planned=len(configs), cases=records,
            status='complete' if len(records) == len(configs) else 'running',
            publishedToWeb=False, annualValidated=False), ensure_ascii=False, indent=2, allow_nan=False) + '\n')
        print('DONE', stem, record['status'], record.get('metrics', {}).get('installedModules'), flush=True)


if __name__ == '__main__':
    main()
