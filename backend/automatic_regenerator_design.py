"""R005 design-stage sizing. A fixed bank is verified by a complete annual loop.

This is not a global minimum or an energy optimum. Transfer inputs are explicitly
estimated scenarios. An infeasible driving force is not repaired by adding units.
"""
import math
import json
from dataclasses import replace
from pathlib import Path
from backend.dong_numerical_loop import DongNumericalLoop
from backend.solar_ld_engine import (humidity_ratio_from_trh, is_operation_hour,
                                     required_parallel_modules, bounded_solution_flow)

METHOD = 'R005-annual-verified-auto-sizing-v1'
SCENARIOS = (.1, .2, .4)
TRANSFER_SOURCE = 'R005 automatic sizing; user-approved ESTIMATED NTU; constant Km*A; NOT measured design'


def preliminary_design(weather, config):
    """Peak scheduled moisture demand at target concentration; no extra margin.

    The same finite flow/temperature candidates as the operating controller are
    used. Recovery of an initially diluted tank is included over the configured
    recovery time. Subsequent tank dynamics must be checked in the annual loop.
    """
    loop = DongNumericalLoop(config)
    air = config.sa_abs_m3h * config.rho_air_kg_m3 / 3600
    if config.concentration_recovery_time_s <= 0:
        raise ValueError('Positive recovery time required')
    # Match the common-tank initialization in the actual loop, including the
    # absorber residence-time inventory (not merely the nominal 400 kg input).
    solution = air * config.lg_ratio_abs
    modules = required_parallel_modules(air, solution,
        config.abs_module_air_min_kg_s, config.abs_module_air_max_kg_s,
        config.abs_module_solution_min_kg_s, config.abs_module_solution_max_kg_s, '흡수기')
    solution = bounded_solution_flow(solution, modules,
        config.abs_module_solution_min_kg_s, config.abs_module_solution_max_kg_s)
    inventory = max(config.m_solution_tank_init_kg, solution * config.solution_tank_residence_time_s)
    salt = inventory * config.xi_tank_init
    excess = (inventory - salt / config.xi_target) if config.xi_tank_init < config.xi_target else 0.
    recovery = excess / config.concentration_recovery_time_s
    needed, worst, impossible = 1, None, []
    for row in weather.itertuples(index=False):
        if not is_operation_hour(row.time, config):
            continue
        w = humidity_ratio_from_trh(row.Ta_degC, row.RH_pct, config.p_atm_kpa)
        if w <= (config.target_supply_w_g_kg + config.target_humidity_tolerance_g_kg)/1000 and recovery == 0:
            continue
        demand = air * max(w-config.target_supply_w_g_kg/1000, 0.) + recovery
        candidates = loop.candidates(config, row.Ta_degC, w, config.xi_target)
        capacity = max((r['m_water_desorb'] for _, _, r in candidates), default=0.)
        if capacity <= 1e-12:
            impossible.append(str(row.time))
            continue
        n = max(1, math.ceil(demand/capacity))
        if n > needed:
            needed = n
            worst = dict(time=str(row.time), requiredKgH=demand*3600,
                         moduleCapacityKgH=capacity*3600)
    return dict(method=METHOD, installedModules=None if impossible else needed,
                preliminaryOnly=True, limitingCondition=worst,
                noPositiveCapacityTimes=impossible, recoverySeconds=config.concentration_recovery_time_s,
                extraDesignMargin=0, globalMinimumProven=False)


def annual_acceptance(metrics):
    """No rounding of nonzero protection/shortage hours to 'pass'."""
    required = ('hours','integratedHours','capacityDeficitHours','protectionHours',
                'waterResidualKg','saltResidualKg','energyResidualKJ','contactorResidualKW')
    if any(k not in metrics or not math.isfinite(float(metrics[k])) for k in required):
        return False
    return (metrics['hours'] == 8760 and metrics['integratedHours'] == 8760
            and metrics['capacityDeficitHours'] == 0 and metrics['protectionHours'] == 0
            and abs(metrics['waterResidualKg']) < 1e-8
            and abs(metrics['saltResidualKg']) < 1e-8
            and abs(metrics['energyResidualKJ']) < 1e-6
            and abs(metrics['contactorResidualKW']) < 1e-8)


def published_designs(payload, catalog_path=None):
    """Return only exact-input, current-physics design evidence; never guess N."""
    from backend import server
    from backend.default_load_cache import signature
    server.require_dong_request(payload)
    path=Path(catalog_path) if catalog_path else Path(__file__).with_name('automatic_design_catalog.json')
    if not path.is_file():
        raise ValueError('자동 대수 설계의 연간 검증이 아직 완료되지 않았습니다. 임의 대수를 대신 적용하지 않습니다.')
    catalog=json.loads(path.read_text())
    if catalog.get('method') != METHOD:
        raise ValueError('자동 대수 설계 기록 버전이 일치하지 않습니다.')
    city=payload.get('weatherDataset','seoul_epw')
    cases=[c for c in catalog['cases'] if c['city']==city]
    if len(cases)!=3 or {c['ntu'] for c in cases}!=set(SCENARIOS):
        raise ValueError('현재 자동 설계 검토 자료는 서울·마닐라 중형 오피스의 연간 조건입니다. 이 지역은 추가 연간 계산이 필요합니다.')
    outputs=[]
    for case in sorted(cases,key=lambda c:c['ntu']):
        # The input fingerprint includes the supplied control settings and weather.
        # Failed/infeasible scenarios use N=1 for fingerprinting only, never for design.
        request=dict(payload,dongNTU=case['ntu'],regenInstalledModules=case.get('installedModules') or 1,
                     dongTransferSource=TRANSFER_SOURCE)
        if 'analysisPeriod' in request:
            request['analysisPeriodMode']='annual' if request['analysisPeriod']=='annual' else 'custom'
        kind,col,cfg=server.build_configs(request)
        cfg=replace(cfg,reg_flow_control_by_tes=False,t_tes_init_c=cfg.t_tes_min_c,ua_tes_w_k=0.)
        key=signature(server.resolve_weather_file(request),kind,cfg,replace(col,area_m2=0.))
        if key!=case['inputKey']:
            raise ValueError('입력이 자동 설계 검토 조건과 다릅니다. 서울·마닐라 / 중형 오피스 / 연간 / 기존 운전조건 외 입력은 별도의 전체 연간 계산이 필요합니다. 다른 대수를 대신 넣지 않습니다.')
        passed=case['status']=='verified' and annual_acceptance(case.get('metrics',{}))
        outputs.append(dict(case,selectable=passed,deviceValidated=False,
                            scenario='estimated',globalMinimumProven=False))
    return dict(method=METHOD,city=city,cases=outputs,recoverySeconds=3600,
                criteria='연간 재생 용량 부족 0시간 및 농도 보호 정지 0시간',
                status='complete',deviceValidated=False)
