"""Compare three exact annual designs; never interpolate or rerun the LD solver.

User-approved criterion: smallest collector area satisfying requested coverage.
TES supply is regeneration solution supply +5 C (an idealized design setting,
not verification of exchanger UA or actual TES delivery temperature).
"""
import math
from backend import dong_study_catalog as catalog, server

# [SOLAR] 연간 해석마다 일정하게 유지한 재생기 입구 용액온도 후보(°C)이다. 집열기 열매체 온도와 구분한다.
TEMPERATURES = (60, 65, 70)


def select_temperature(payload):
    if payload.get('studyProfile') != catalog.PROFILE:
        raise ValueError('현재 연간 계산 프로필로 온도 비교를 요청하세요.')
    rows, eligible = [], []
    for temperature in TEMPERATURES:
        # [SOLAR] 열교환을 위해 열매체 공급온도를 재생기 공급온도보다 5 K 높게 둔 초기 설계 가정이다.
        request = dict(payload, regenTemp=temperature, tesSupplyTemp=temperature+5)
        record = catalog.lookup(dict(request, studyAcknowledged=True))
        row = dict(regenTemp=temperature, tesSupplyTemp=temperature+5)
        # [SOLAR] 예비 계산에서 수분 방출량을 확보하지 못한 후보는 제외한다. 연간 해석 자료가 누락된 경우와 구분한다.
        if record['status'] == 'infeasible':
            rows.append(dict(row, status='infeasible', reason=record.get('reason','산정 불가')))
            continue
        if record['status'] != 'complete':
            raise ValueError(f"{temperature}°C 후보를 비교할 수 없습니다. " + record.get('reason','정확히 일치하는 연간 계산이 필요합니다.'))
        # Errors or missing data are not equivalent to physical infeasibility.
        # Never label the remaining two candidates the three-temperature optimum.
        result = server.simulate(request)
        best = result['best']
        area = best['collectorArea']
        if isinstance(area,bool) or not isinstance(area,(int,float)) or not math.isfinite(area) or area < 0:
            raise ValueError('집열기 면적 비교에 유효하지 않은 계산 결과가 있습니다.')
        meets = best.get('targetAchieved') is True
        row.update(status='eligible' if meets else 'coverage-unmet', collectorArea=area,
                   monthlyMinimumCoverage=best['monthlyMinimumCoverage'],
                   heatingKWh=best['regenNeed'], humidityUnmetHours=best['unmetHours'])
        rows.append(row)
        if meets:
            eligible.append((area,temperature,result))
    if not eligible:
        raise ValueError('60·65·70°C 후보 중 목표 커버율을 만족하는 유효한 설계가 없습니다. '
                         + ' / '.join(f"{r['regenTemp']}°C: {r.get('reason','목표 커버율 미충족')}" for r in rows))
    # Compare at the existing 0.1 m2 sizing resolution, with no extra rounding.
    # Exact ties use the lower supply temperature.
    # [SOLAR] 월별 목표를 만족한 후보 중 최소 집열면적(m²)을 선택한다. 같은 면적이면 낮은 온도가 우선이다.
    _,temperature,result = min(eligible, key=lambda item:(item[0],item[1]))
    return dict(result, temperatureSelection=dict(mode='regional-min-area',
        criterion='minimum-collector-area-at-requested-coverage',
        selectedRegenTemp=temperature, selectedTesSupplyTemp=temperature+5,
        temperatureDifferenceC=5, candidates=rows,
        note='세 온도 후보의 집열기 면적 비교이며 팬·펌프·보조열원 비용의 종합 최적화는 아닙니다.'))
