# [LD] 시간별 필요 수분 제거량과 재생기 한 모듈의 단위시간당 수분 방출량을 비교하여 병렬 계산에 필요한 설계 모듈 수를 산정한다.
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

# [LD] 아래 세 NTU_m 값은 이 파일의 published_designs가 조회하는 별도 자료의 식별용이다. 논문 계산의 전달계수는 실제 호출 설정에서 확인한다.
METHOD = 'R005-annual-verified-auto-sizing-v1'
SCENARIOS = (.1, .2, .4)
TRANSFER_SOURCE = 'R005 automatic sizing; user-approved ESTIMATED NTU; constant Km*A; NOT measured design'


# [LD] 제습기와 재생기는 서로 다른 유량 조건으로 모듈을 구성한다. 여기서 구하는 재생기 수는 연간 해석에 사용할 첫 추정값이다.
def preliminary_design(weather, config):
    """Peak scheduled moisture demand at target concentration; no extra margin.

    The same finite flow/temperature candidates as the operating controller are
    used. Recovery of an initially diluted tank is included over the configured
    recovery time. Subsequent tank dynamics must be checked in the annual loop.
    """
    loop = DongNumericalLoop(config)
    # [LD] 설계 외기도입량(m³/h)에 공기 밀도(kg/m³)를 곱하고 3,600으로 나누어 건공기 질량유량(kg/s)을 근사한다.
    air = config.sa_abs_m3h * config.rho_air_kg_m3 / 3600
    if config.concentration_recovery_time_s <= 0:
        raise ValueError('Positive recovery time required')
    # Match the common-tank initialization in the actual loop, including the
    # absorber residence-time inventory (not merely the nominal 400 kg input).
    # [LD] 먼저 제습기의 기준 액기비로 용액 질량유량을 정하고 모듈별 공기·용액 유량 제한을 적용한다.
    solution = air * config.lg_ratio_abs
    modules = required_parallel_modules(air, solution,
        config.abs_module_air_min_kg_s, config.abs_module_air_max_kg_s,
        config.abs_module_solution_min_kg_s, config.abs_module_solution_max_kg_s, '흡수기')
    solution = bounded_solution_flow(solution, modules,
        config.abs_module_solution_min_kg_s, config.abs_module_solution_max_kg_s)
    # [LD] 초기 수용액 질량(kg)은 설정값과 용액 질량유량(kg/s)에 체류시간(s)을 곱한 값 중 큰 값이다.
    inventory = max(config.m_solution_tank_init_kg, solution * config.solution_tank_residence_time_s)
    # [LD] LiCl 질량을 재생 목표 농도(질량분율)로 나누면 목표 농도일 때의 용액 질량이 된다. 초기 농도가 더 낮을 때의 차이가 제거할 수분량(kg)이다.
    salt = inventory * config.xi_tank_init
    excess = (inventory - salt / config.xi_target) if config.xi_tank_init < config.xi_target else 0.
    # [LD] 회복시간(s)으로 나누어 필요한 추가 수분 방출량(kg/s)을 얻는다. 초기 농도와 목표 농도가 같으면 이 항은 0이다.
    recovery = excess / config.concentration_recovery_time_s
    needed, worst, impossible = 1, None, []
    # [LD] 각 지역의 기상자료에서 환기 운전시간만 조사한다. 이 단계에서는 탱크의 상태 변화를 시간 순서대로 적분하지 않는다.
    for row in weather.itertuples(index=False):
        if not is_operation_hour(row.time, config):
            continue
        # [LD] 건구온도(°C), 상대습도(%), 대기압(kPa)으로 외기 절대습도(kg/kgDA)를 구한다. 목표와 허용 편차는 g/kgDA이므로 1,000으로 나눈다.
        w = humidity_ratio_from_trh(row.Ta_degC, row.RH_pct, config.p_atm_kpa)
        if w <= (config.target_supply_w_g_kg + config.target_humidity_tolerance_g_kg)/1000 and recovery == 0:
            continue
        # [LD] 제습이 필요한 시간의 수분 제거 요구량은 건공기 질량유량과 외기·목표 급기 절대습도 차의 곱이다. 여기에 농도 회복분을 더한다.
        demand = air * max(w-config.target_supply_w_g_kg/1000, 0.) + recovery
        # [LD] 목표 농도에서 재생기 한 모듈의 운전 후보를 평가한다. 같은 외기에서도 공급온도와 유량에 따라 수분 방출량이 달라진다.
        candidates = loop.candidates(config, row.Ta_degC, w, config.xi_target)
        capacity = max((r['m_water_desorb'] for _, _, r in candidates), default=0.)
        # [LD] 수분 방출량이 양수인 후보가 없으면 시각을 기록한다. 과포화가 발생해 계산할 수 없는 경우도 있어 이 목록만으로 원인을 판정할 수 없다.
        if capacity <= 1e-12:
            impossible.append(str(row.time))
            continue
        # [LD] 요구량과 모듈당 수분 방출량은 모두 kg/s이다. 그 비를 올림한 시간별 필요 모듈 수 중 최댓값을 채택한다.
        n = max(1, math.ceil(demand/capacity))
        if n > needed:
            needed = n
            # [LD] 기록에 남기는 값은 3,600을 곱한 kg/h이다. 모듈 수를 결정한 시각이 연간 수분 제거 요구량이 가장 큰 시각과 다를 수 있다.
            worst = dict(time=str(row.time), requiredKgH=demand*3600,
                         moduleCapacityKgH=capacity*3600)
    # [LD] 한 시간이라도 유효한 후보가 없으면 설계 모듈 수는 미정이다. 유효한 경우에도 연간 운전 중 부족이 발생하는지 다시 확인한다.
    return dict(method=METHOD, installedModules=None if impossible else needed,
                preliminaryOnly=True, limitingCondition=worst,
                noPositiveCapacityTimes=impossible, recoverySeconds=config.concentration_recovery_time_s,
                extraDesignMargin=0, globalMinimumProven=False)


# [LD] 해석한 시간, 용량 부족, 농도 보호 정지 및 수지 잔차를 확인하는 계산상 판정이다. 실측 검증이나 급기 절대습도 상한 충족 여부는 별도로 판단한다.
def annual_acceptance(metrics):
    """No rounding of nonzero protection/shortage hours to 'pass'."""
    required = ('hours','integratedHours','capacityDeficitHours','protectionHours',
                'waterResidualKg','saltResidualKg','energyResidualKJ','contactorResidualKW')
    if any(k not in metrics or not math.isfinite(float(metrics[k])) for k in required):
        return False
    # [LD] 평년 8,760시간을 대상으로 한다. 수분·염 잔차는 kg, 에너지 잔차는 kJ, 접촉기 열수지 잔차는 kW 단위로 각각 비교한다.
    return (metrics['hours'] == 8760 and metrics['integratedHours'] == 8760
            and metrics['capacityDeficitHours'] == 0 and metrics['protectionHours'] == 0
            and abs(metrics['waterResidualKg']) < 1e-8
            and abs(metrics['saltResidualKg']) < 1e-8
            and abs(metrics['energyResidualKJ']) < 1e-6
            and abs(metrics['contactorResidualKW']) < 1e-8)


# [LD] 이 조회 함수는 입력조건이 일치하는 별도 설계 기록만 반환한다. 예비 모듈 수를 구하는 함수와 실행 경로가 다르다.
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
        # [LD] 모듈 수가 정해지지 않은 경우의 1은 입력 일치 여부를 확인하기 위한 임시값이다. 설계안으로 채택하지 않는다.
        request=dict(payload,dongNTU=case['ntu'],regenInstalledModules=case.get('installedModules') or 1,
                     dongTransferSource=TRANSFER_SOURCE)
        if 'analysisPeriod' in request:
            request['analysisPeriodMode']='annual' if request['analysisPeriod']=='annual' else 'custom'
        kind,col,cfg=server.build_configs(request)
        # [LD] 연간 부하 해석 조건과 비교하기 위해 집열면적을 0으로 두고 기상자료와 설정값을 함께 대조한다.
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
