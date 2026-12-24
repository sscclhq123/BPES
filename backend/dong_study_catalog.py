"""Exact-input R012 annual research results. No interpolation or online simulation.

The fixed-flow R009 solver is unchanged. This namespace NEVER reads R005 caches.
An acknowledged named estimate is not a default, measured transfer coefficient.
"""
from dataclasses import asdict, replace
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import math
import os
import tempfile

from backend.default_load_cache import PRESETS, default_payload
from backend.dong_fixed_flow_study import SOURCE_FILES, build_scenarios, scenario_metadata

PROFILE = 'R012-dong30-fixed-flow-estimated-ntu-v1'
TEMPERATURES = (60, 65, 70)
NTU = .15518698931193414
NTU_SOURCE = 'R006 approximate Fig10 humidity fit at 15-grid, held fixed for R011 30-grid; estimate NOT author-published NTU or design validation'
RESULTS = Path(__file__).with_name('dong_study_results')
WARNINGS = [
    'NTU 0.155187은 Fig.10 기반 추정값입니다. 논문 공개 보정값이나 실측 설계값이 아닙니다.',
    '30×30 격자 연구 시나리오이며 격자 독립성·실장 성능·최소 대수를 보장하지 않습니다.',
    '충분한 이상적 외부 가열·냉각을 가정합니다. TES 공급, 태양열 커버율, 집열기 면적은 이번 결과에 포함하지 않습니다.',
    '농도 유지와 급기 습도 충족은 별개입니다. 재생부 증설만으로 제습부의 미충족이 해결되지는 않습니다.',
]


def atomic_json(path, data):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    fd, name = tempfile.mkstemp(prefix='.'+path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(encoded+'\n'); f.flush(); os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name): os.unlink(name)


@lru_cache(maxsize=1)
def source_hashes():
    # Config serialization also detects changed server defaults; hash the actual
    # engine, weather preparation and sizing implementation, not UI/build files.
    names = (*SOURCE_FILES, 'dong_study_catalog.py')
    return {n:hashlib.sha256(Path(__file__).with_name(n).read_bytes()).hexdigest() for n in names}


@lru_cache(maxsize=64)
def weather_hash(city):
    from backend import server
    return hashlib.sha256(server.resolve_weather_file({'weatherDataset':city}).read_bytes()).hexdigest()


def configuration(city, preset, temp):
    from backend import server
    if city not in server.WEATHER_DATASETS or preset not in PRESETS:
        raise ValueError('지원하는 지역·건물 유형을 선택하세요.')
    if isinstance(temp, bool) or not isinstance(temp, (int, float)) or not math.isfinite(temp) or not 50 <= temp <= 70:
        raise ValueError('재생 공급 용액 온도는 현재 연구 범위인 50–70°C로 입력하세요.')
    payload = default_payload(city, preset)
    _, col, base = server.build_configs(payload)
    cfg = replace(build_scenarios(base, ntu=NTU, source=NTU_SOURCE, cells=30)[0], t_reg_in_target_c=float(temp))
    return cfg, replace(col, area_m2=0.)


@lru_cache(maxsize=1024)
def identity(city, preset, temp):
    cfg, col = configuration(city, preset, temp)
    basis = dict(profile=PROFILE, city=city, preset=preset, temp=float(temp),
                 config=asdict(cfg), collector=asdict(col), weatherSha256=weather_hash(city), sources=source_hashes())
    key = hashlib.sha256(json.dumps(basis, sort_keys=True, allow_nan=False).encode()).hexdigest()
    return key, basis


def case_path(city, preset, temp, directory=RESULTS):
    key, _ = identity(city, preset, temp)
    return Path(directory)/(key+'.json')


def validate_request(payload):
    if payload.get('studyProfile') != PROFILE or payload.get('studyAcknowledged') is not True:
        raise ValueError('추정 NTU·이상적 열원 연구 조건을 확인해 주세요.')
    city = payload.get('weatherDataset'); preset = str(payload.get('buildingUse'))+'_'+str(payload.get('buildingSize'))
    temp = payload.get('regenTemp')
    configuration(city, preset, temp)
    reference = default_payload(city, preset)
    mismatches = []
    for name in ('buildingArea','airflow','operationHours','targetAbsHumidity','targetHumidityTolerance',
                 'solutionConcentration','lgRatio','absSolutionTemp'):
        value = payload.get(name)
        if isinstance(value, bool) or not isinstance(value, (int,float)) or value != reference[name]: mismatches.append(name)
    for name, default in (('weatherMode','standard'),('buildingInputMode','template'),
                          ('ldDesignMode','auto'),('lgMode','auto'),('absTempMode','auto')):
        if payload.get(name,default) != default: mismatches.append(name)
    if payload.get('analysisPeriod', payload.get('analysisPeriodMode','annual')) != 'annual': mismatches.append('analysisPeriod')
    months=payload.get('simulationMonths', list(range(1,13)))
    if months != list(range(1,13)): mismatches.append('simulationMonths')
    # Reject hidden simulation overrides rather than silently ignoring them.
    for name in ('weatherUploadId','uploadedWeatherId','dongNTU','regenInstalledModules','dongKm','dongCells'):
        if payload.get(name) not in (None, ''): mismatches.append(name)
    if mismatches:
        return city, preset, temp, dict(status='needs-calculation', reason='사전 계산의 기준 입력과 다릅니다. 별도 연간 계산이 필요하며 다른 조건의 결과를 대신 표시하지 않습니다.', changedInputs=mismatches)
    return city, preset, temp, None


def lookup(payload, directory=RESULTS):
    city, preset, temp, mismatch = validate_request(payload)
    base = dict(profile=PROFILE, city=city, preset=preset, temperatureC=temp,
                deviceValidated=False, scenario='estimated', warnings=WARNINGS,
                preparedTemperaturesC=list(TEMPERATURES), plannedCases=702)
    if mismatch: return dict(base, **mismatch)
    if temp not in TEMPERATURES:
        return dict(base, status='needs-calculation', reason='이 온도는 입력할 수 있지만 사전 계산 대상은 60·65·70°C입니다. 보간하거나 가까운 온도로 바꾸지 않습니다. 별도 연간 계산이 필요합니다.')
    key, basis = identity(city, preset, temp)
    path = Path(directory)/(key+'.json')
    if not path.is_file(): return dict(base, status='pending', reason='이 조건의 연속 1년 계산은 아직 게시되지 않았습니다.')
    data = json.loads(path.read_text())
    if data.get('inputKey') != key or data.get('profile') != PROFILE:
        raise ValueError('계산 기록의 입력/모델 버전이 일치하지 않습니다.')
    if data.get('status') == 'complete':
        if data.get('annualHours') != 8760 or data.get('deviceValidated') is not False:
            raise ValueError('전체 연간 연구 결과가 아닌 자료는 게시할 수 없습니다.')
    return dict(base, **data)


def summarize(rec, data, summary):
    import numpy as np
    m = dict(rec['metrics']); cfg = rec['config']
    if len(data) != 8760 or float(data.dt_h.sum()) != 8760: raise ValueError('Full consecutive non-leap year required')
    on = data.SCHEDULE_ON.astype(bool)
    m.update(concentrationMaintained=bool(m['concentrationMin'] >= cfg['xi_target']-1e-6 and m['concentrationMax'] <= cfg['xi_target']+1e-6),
             actualStepS=float(summary.LD_integration_step_s.iloc[0]))
    for side in ('ABS','REG'):
        a=data[f'{side}_TRANSFER_actual']; b=data[f'{side}_TRANSFER_potential']
        m[side+'Effectiveness'] = float(a.sum()/b.sum()) if b.sum()>1e-9 else None
        m[side+'InvalidHours'] = float(data[f'{side}_TRANSFER_invalid_s'].sum()/3600)
        m[side+'Outside01Hours'] = float(data[f'{side}_TRANSFER_outside_s'].sum()/3600)
    m['capacityGatePass'] = bool(m['concentrationMaintained'] and m['capacityDeficitHours']==0 and m['concentrationProtectionHours']==0
        and all(m[side+suffix]==0 for side in ('ABS','REG') for suffix in ('InvalidHours','Outside01Hours')))
    m['fullServicePass'] = bool(m['capacityGatePass'] and m['humidityUnmetHours']==0)
    # Guard against nonfinite means even when the underlying residual test passes.
    if not np.isfinite(data[['TANK_xi_NEXT','TANK_T_NEXT_degC','SUPPLY_AIR_w_kgkg','REG_HX_HEAT_NEED_kWh']]).all().all():
        raise ValueError('Nonfinite annual state')
    monthly=[]
    for month, d in data.groupby(data.time.dt.month):
        item=dict(month=int(month), heatingKWh=float(d.REG_HX_HEAT_NEED_kWh.sum()),coolingKWh=float(d.ABS_SOLUTION_COOLING_kWh.sum()),
            absorbedKg=float((d.ABS_WATER_ABSORB_kg_h*d.dt_h).sum()),regeneratedKg=float((d.REG_WATER_DESORB_kg_h*d.dt_h).sum()),
            concentrationMin=float(d.TANK_xi_SUBSTEP_MIN.min()),concentrationMax=float(d.TANK_xi_SUBSTEP_MAX.max()),
            humidityUnmetHours=float(d.loc[d.SCHEDULE_ON.astype(bool)&(d.SUPPLY_AIR_w_kgkg>(cfg['target_supply_w_g_kg']+cfg['target_humidity_tolerance_g_kg'])/1000+1e-9),'dt_h'].sum()))
        monthly.append(item)
    return m, monthly


def completed_record(city, preset, temp, rec, data, summary, provenance):
    key, basis = identity(city, preset, temp)
    metrics, monthly = summarize(rec, data, summary)
    if rec.get('sourceHashes') != {n:basis['sources'][n] for n in SOURCE_FILES}:
        raise ValueError('Engine changed since calculation; do not reuse old evidence')
    expected = dict(basis['config'], reg_installed_modules=metrics['installedModules'])
    if json.dumps(rec['config'],sort_keys=True) != json.dumps(expected,sort_keys=True):
        raise ValueError('Annual config differs from requested profile')
    return dict(profile=PROFILE,inputKey=key,status='complete',annualHours=8760,
        annualScenarioReviewCompleted=True,deviceValidated=False,scenario='estimated',
        city=city,preset=preset,temperatureC=temp,metrics=metrics,monthly=monthly,
        basis=basis,provenance=provenance,model=scenario_metadata(configuration(city,preset,temp)[0]))
