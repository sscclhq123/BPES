"""Annual LD analysis on request for inputs outside the 702 stored designs.

Same steps as scripts/recalculate_annual.py: preliminary module count, full
8760 h loop, larger count if regeneration capacity was short, solar sizing.
One request makes at least one annual run for ONE supply temperature. If the
count must grow and time is short, the browser asks again with that count.
"""
from collections import OrderedDict
from dataclasses import asdict, replace
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import threading
import time

from backend import annual_kernel, dong_study_catalog as catalog, fast_annual, server, solar_ld_engine as engine
from backend import dong_solar_bridge as bridge
from backend.automatic_regenerator_design import preliminary_design
from backend.default_load_cache import PRESETS, default_payload
from backend.dong_fixed_flow_study import build_scenarios, check_weather, run_case
from backend.weather_file import to_epw

LIMIT_S = 255.   # vercel.json allows 300 s, including start-up and the response
MAX_TRIALS = 20
# run_case temporarily replaces engine functions, so runs must not overlap.
RUN = threading.Lock()
DONE = OrderedDict()
DESIGN_INPUTS = ('airflow', 'operationHours', 'targetAbsHumidity', 'targetHumidityTolerance',
                 'solutionConcentration', 'lgRatio', 'absSolutionTemp')


def finite(payload, name, low, high, label):
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{label}을(를) {low:g}~{high:g} 사이로 입력하세요.')
    return value


def configuration(payload):
    """The stored designs' own settings, with only the user's inputs replaced."""
    finite(payload, 'airflow', 1, 1e6, '처리풍량(m³/h)')
    if payload.get('operationHours') not in (9, 12, 24):
        raise ValueError('운전시간은 9, 12, 24시간 중에서 선택하세요.')
    finite(payload, 'targetAbsHumidity', 1, 30, '목표 급기 절대습도(g/kgDA)')
    finite(payload, 'targetHumidityTolerance', 0, 3, '허용상한 여유(g/kgDA)')
    finite(payload, 'solutionConcentration', 36.4, 39, '용액 농도(wt%)')
    finite(payload, 'lgRatio', 1, 3, '제습 액기비')
    finite(payload, 'absSolutionTemp', 20, 31.4, '제습기 입구 용액온도(°C)')
    temperature = finite(payload, 'regenTemp', 50, 70, '재생기 공급온도(°C)')
    inputs = default_payload('seoul_epw', 'office_medium')
    inputs.update({name: payload[name] for name in DESIGN_INPUTS})
    for name in ('lgMode', 'absTempMode'):
        if payload.get(name, 'auto') not in ('auto', 'fixed'):
            raise ValueError('제습기 운전조건을 다시 선택하세요.')
        inputs[name] = payload.get(name, 'auto')
    _, collector, base = server.build_configs(inputs)
    cfg = replace(build_scenarios(base, ntu=catalog.NTU, source=catalog.NTU_SOURCE, cells=30)[0],
                  t_reg_in_target_c=float(temperature))
    return cfg, replace(collector, area_m2=0.)


def read_weather(payload, cfg, collector):
    if payload.get('weatherMode') != 'upload':
        city = payload.get('weatherDataset')
        if city not in server.WEATHER_DATASETS:
            raise ValueError('지원하는 지역을 선택하세요.')
        weather = engine.prepare_weather(server.resolve_weather_file({'weatherDataset': city}), collector, cfg)
    else:
        content = to_epw(payload.get('weatherFile'))
        with tempfile.TemporaryDirectory(prefix='saldop-weather-') as folder:
            path = Path(folder) / 'user.epw'
            path.write_text(content, encoding='utf-8')
            weather = engine.prepare_weather(path, collector, cfg)
    if len(weather) != 8760:
        raise ValueError(f'1년(8760시간) 자료가 필요합니다. 현재 {len(weather)}시간입니다.')
    check_weather(weather)
    return weather


def stored_record(payload):
    """Months only select reported results; the stored loop is the full year."""
    if payload.get('weatherMode', 'standard') != 'standard':
        return None
    if f"{payload.get('buildingUse')}_{payload.get('buildingSize')}" not in PRESETS:
        return None
    request = dict(payload, studyAcknowledged=True, analysisPeriod='annual',
                   analysisPeriodMode='annual', simulationMonths=list(range(1, 13)))
    if payload.get('buildingInputMode') == 'custom':
        return None
    record = catalog.lookup(request)
    return record if record['status'] in ('complete', 'infeasible') else None


def next_count(data, count):
    """Same growth rule as scripts/recalculate_annual.py."""
    limited = data[data.REG_CAPACITY_DEFICIT_HOURS > 0]
    capacity = limited.REG_RATE_ON_PEAK_kg_s * 3600
    if limited.empty or (capacity <= 1e-8).any():
        raise ValueError('이 조건에서는 수용액의 목표 농도를 1년 동안 유지하지 못했습니다. 재생기 공급온도나 목표 습도를 바꿔 주세요.')
    ratio = float((limited.REG_REQUESTED_WATER_kg_h / capacity).max())
    proposed = max(count + 1, math.ceil(count * ratio) + 1)
    if proposed > 2 * count:
        raise ValueError('필요한 재생기 모듈 수가 수렴하지 않습니다. 입력조건을 확인하세요.')
    return proposed


def remember(key, value):
    DONE[key] = value
    DONE.move_to_end(key)
    while len(DONE) > 4:
        DONE.popitem(last=False)


def annual_load(payload, started, limit):
    cfg, collector = configuration(payload)
    weather = read_weather(payload, cfg, collector)
    identity = dict(config=asdict(cfg), sources=catalog.source_hashes(),
                    weather=hashlib.sha256(weather.to_csv(index=False).encode()).hexdigest())
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    if key in DONE:
        return dict(DONE[key], status='complete', key=key)
    design = preliminary_design(weather, cfg)
    count = design['installedModules']
    if count is None:
        return dict(status='infeasible', reason=f"제습이 필요한 {len(design['noPositiveCapacityTimes'])}시간에 이 온도로는 수용액을 재생할 수 없습니다.")
    asked = payload.get('installedModules')
    if asked is not None:
        if isinstance(asked, bool) or not isinstance(asked, int) or not count <= asked <= 1000 * count:
            raise ValueError('이어서 계산할 모듈 수가 올바르지 않습니다. 처음부터 다시 계산하세요.')
        count = asked
    for trial in range(MAX_TRIALS):
        begun = time.monotonic()
        hourly = fast_annual.hourly(weather, None if limit is None else started + limit)
        record, data, summary = run_case(hourly, replace(cfg, reg_installed_modules=count), collector)
        metrics, _ = catalog.summarize(record, data, summary)
        if metrics['capacityGatePass']:
            done = dict(data=data, summary=summary, metrics=metrics, cfg=replace(cfg, reg_installed_modules=count))
            remember(key, done)
            return dict(done, status='complete', key=key)
        count = next_count(data, count)
        elapsed = time.monotonic() - begun
        if limit is not None and time.monotonic() + 1.15 * elapsed > started + limit:
            return dict(status='continue', installedModules=count)
    raise ValueError('재생기 모듈 수가 수렴하지 않았습니다. 입력조건을 확인하세요.')


def selected_months(payload, data):
    if payload.get('analysisPeriod', 'annual') == 'annual':
        return data
    months = server.selected_simulation_months(dict(payload, analysisPeriodMode='custom'))
    chosen = data[data.time.dt.month.isin(months)].reset_index(drop=True)
    chosen.attrs = dict(data.attrs)
    return chosen


def solve(payload):
    """Return complete, infeasible, continue or busy for one temperature."""
    started = time.monotonic()
    limit = LIMIT_S if os.environ.get('VERCEL') else None
    if payload.get('studyProfile') != catalog.PROFILE:
        raise ValueError('화면을 새로 고친 뒤 다시 계산하세요.')
    finite(payload, 'buildingArea', 0, 1e8, '건축면적(m²)')
    fast_annual.install()
    annual_kernel.install()
    record = stored_record(payload)
    if record is not None and record['status'] == 'infeasible':
        return dict(status='infeasible', reason=record.get('reason') or '이 온도에서는 수용액을 재생할 수 없는 시간이 있습니다.')
    if record is not None:
        kind, collector, cfg, data, summary, _ = bridge.load_for_solar(
            dict(payload, analysisPeriod='annual', analysisPeriodMode='annual', simulationMonths=list(range(1, 13))))
        key, metrics = record['inputKey'], record['metrics']
    else:
        if not RUN.acquire(timeout=1):
            return dict(status='busy')
        try:
            load = annual_load(payload, started, limit)
        finally:
            RUN.release()
        if load['status'] != 'complete':
            return load
        key, data, summary, cfg, metrics = (load[n] for n in ('key', 'data', 'summary', 'cfg', 'metrics'))
        kind, collector = bridge.solar_collector(payload)
        cfg = replace(cfg, t_tes_min_c=payload['tesReturnTemp'], t_tes_max_c=payload['tesSupplyTemp'])
    token = bridge.REQUEST_LOAD.set((kind, collector, cfg, selected_months(payload, data), summary, dict(inputKey=key)))
    try:
        result = server._simulate_uncached(payload)
    finally:
        bridge.REQUEST_LOAD.reset(token)
    result['loadCache'] = dict(result['loadCache'], hit=record is not None, scope='annual-ld-on-request')
    return dict(status='complete', installedModules=int(metrics['installedModules']),
                stored=record is not None, elapsedSeconds=round(time.monotonic()-started, 1), result=result)