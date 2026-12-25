"""Reference batch for the annual preset data, independent of the web cache.

Run python scripts/recalculate_annual.py <new output folder> [city ...].
Use separate worker processes with disjoint cities for parallel execution.
"""
from pathlib import Path
from dataclasses import replace
import math, sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend import dong_study_catalog as cat, server, solar_ld_engine as engine
from backend.automatic_regenerator_design import preliminary_design
from backend.default_load_cache import default_payload, write_snapshot
from backend.dong_fixed_flow_study import check_weather, run_case


# [LD] 한 지역·건물·재생기 공급온도의 계산 순서. 표준기상년 한 해의 외기와 일사를 동일한 시간축으로 읽는다.
def run(out,city,preset,temp):
    path=out/f'{city}-{preset}-{temp}.json'
    if path.exists():
        raise FileExistsError(path)
    inputs=dict(default_payload(city,preset),studyProfile=cat.PROFILE,
                regenTemp=temp,tesSupplyTemp=temp+5,tesReturnTemp=45,
                collectorType='evacuated',targetSolarShare=100)
    cfg,col=cat.configuration(city,preset,temp)
    weather=engine.prepare_weather(server.resolve_weather_file(inputs),col,cfg)
    check_weather(weather)
    assert len(weather)==8760
    # [LD] 목표 용액 농도에서 필요한 시간별 재생기 모듈 수의 최댓값으로 설계 모듈 수를 먼저 추정한다.
    design=preliminary_design(weather,cfg)
    base=dict(inputs=inputs,city=city,temp=temp,design=design,sourceHashes=cat.source_hashes())
    n=design['installedModules']
    if n is None:
        assert design['noPositiveCapacityTimes']
        cat.atomic_json(path,dict(base,status='infeasible'))
        return
    # [LD] 각 연간 해석의 설계 모듈 수는 일정하다. 가동 모듈 수와 가동시간 비율은 구간마다 결정한다.
    # [LD] 연간 해석에서 재생이 부족한 시간이 있으면 설계 모듈 수를 보완하고 처음부터 다시 해석한다.
    for trial in range(20):
        conf=replace(cfg,reg_installed_modules=n)
        raw,data,summary=run_case(weather,conf,col)
        if data is None:
            raise RuntimeError(raw)
        record=cat.completed_record(city,preset,temp,raw,data,summary,dict(trial=trial,design=design))
        if record['metrics']['capacityGatePass']:
            break
        limited=data[data.REG_CAPACITY_DEFICIT_HOURS>0]
        # [LD] 단위시간당 최대 수분 방출량(kg/s)을 kg/h로 바꾸어 필요한 수분 방출량과 비교한다.
        capacity=limited.REG_RATE_ON_PEAK_kg_s*3600
        if limited.empty or (capacity<=1e-8).any():
            raise RuntimeError('Annual capacity or concentration check failed')
        ratio=float((limited.REG_REQUESTED_WATER_kg_h/capacity).max())
        proposed=max(n+1,math.ceil(n*ratio)+1)
        if proposed>2*n:
            raise RuntimeError('Inspect capacity growth before proceeding')
        n=proposed
    else:
        raise RuntimeError('Annual verification did not converge')
    data.attrs={k:v for k,v in data.attrs.items() if 'trace' not in k}
    key=record['inputKey']
    write_snapshot(key,data,summary,dict(inputKey=key,profile=cat.PROFILE,kind='annual LD PK absorber'),directory=out)
    # [LD] 진공관형 집열기와 월별 무손실 축열을 적용한다. 공급·환수온도는 각각 재생기 공급온도 + 5 K, 45 °C이다.
    collector=server.CollectorConfig.for_type('evacuated_tube')
    solar=replace(conf,t_tes_min_c=45,t_tes_max_c=temp+5)
    case,_=server.calculate_collector_area_sweep(data,inputs,collector,solar)
    best=case['best']
    assert best['targetAchieved']
    cat.atomic_json(path,dict(base,status='complete',record=record,installed=n,
                    area=best['collectorArea'],load=float(data.REG_HX_HEAT_NEED_kWh.sum()),
                    unmet=float(summary.iloc[0]['TARGET_HUMIDITY_UNMET_hours'])))


if __name__=='__main__':
    out=Path(sys.argv[1])
    out.mkdir(exist_ok=True,parents=True)
    for city in sys.argv[2:] or server.WEATHER_DATASETS:
        for preset in cat.PRESETS:
            for temp in cat.TEMPERATURES:
                print(city,preset,temp,flush=True)
                run(out,city,preset,temp)
