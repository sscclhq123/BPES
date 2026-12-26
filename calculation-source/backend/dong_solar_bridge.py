"""R013: fixed-flow Dong annual LD load -> existing ideal monthly solar sizing.

LD model keys and the running R012 batch are unchanged. Solar settings are NOT
part of the LD load: collector dispatch is recalculated for each request.
"""
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
import math
import numpy as np
from backend import dong_study_catalog as catalog
from backend.default_load_cache import read_snapshot

LOADS = Path(__file__).with_name('precomputed')
# Annual load just calculated for this request (custom_annual.py), never client data.
REQUEST_LOAD = ContextVar('saldop_request_load', default=None)


# [SOLAR] 지역·건물·제습 및 재생 조건이 일치하는 연간 해석 결과만 사용한다. 다른 지역이나 온도 사이를 보간하지 않는다.
def check_solar(payload):
    for name in ('targetSolarShare','tesSupplyTemp','tesReturnTemp'):
        value=payload.get(name)
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
            raise ValueError('목표 커버율과 TES 공급·환수 온도를 숫자로 입력하세요.')
    if not 1 <= payload['targetSolarShare'] <= 100:
        raise ValueError('목표 재생열 커버율은 1–100%로 입력하세요.')
    if not payload['tesReturnTemp'] < payload['tesSupplyTemp']:
        raise ValueError('TES 공급 온도는 환수 온도보다 높아야 합니다.')
    if payload.get('collectorType') not in ('evacuated','flat'):
        raise ValueError('진공관형 또는 평판형 집열기를 선택하세요.')


def solar_collector(payload):
    check_solar(payload)
    from backend.server import CollectorConfig
    kind='evacuated_tube' if payload['collectorType']=='evacuated' else 'flat_plate'
    collector=CollectorConfig.for_type(kind)
    return kind,collector


def load_for_solar(payload):
    supplied = REQUEST_LOAD.get()
    if supplied is not None:
        return supplied
    # R014 removes the UI acknowledgement gate. The legacy catalog flag is only
    # an internal adapter for its unchanged API/cache identity, not user consent.
    # Do not mutate the client payload or persist a fabricated acknowledgement.
    record = catalog.lookup(dict(payload, studyAcknowledged=True))
    if record['status'] != 'complete':
        raise ValueError(record.get('reason') or '이 조건의 연속 1년 LD 계산이 아직 완료되지 않았습니다. 다른 조건으로 대체하지 않습니다.')
    check_solar(payload)
    from backend.published_artifacts import read_annual
    # [SOLAR] 공용 수용액탱크에서 재생기로 보낼 용액의 가열량(kWh)을 시간별로 읽는다. 집열기에서 생산한 열량과 구분한다.
    frames=read_annual(record['inputKey'],LOADS,read_snapshot)
    if frames is None:
        raise ValueError('연간 LD 결과는 있지만 집열기 연결용 시간별 자료가 아직 게시되지 않았습니다. 기존 모델 결과로 대체하지 않습니다.')
    result,summary=frames
    if len(result)!=8760 or not np.isclose(result.dt_h.sum(),8760) or not result.time.is_unique:
        raise ValueError('연속 1년 시간별 LD 자료 검증에 실패했습니다.')
    # [SOLAR] 시간별 재생열 수요의 연간 합계와 저장된 12개월 합계가 일치하는지 대조한다.
    if not np.isclose(result.REG_HX_HEAT_NEED_kWh.sum(),sum(m['heatingKWh'] for m in record['monthly']),rtol=1e-10,atol=1e-7):
        raise ValueError('Dong 연간 재생열 기록과 집열기 입력 부하가 일치하지 않습니다.')
    cfg,_=catalog.configuration(record['city'],record['preset'],record['temperatureC'])
    cfg=replace(cfg,reg_installed_modules=int(record['metrics']['installedModules']),
                t_tes_min_c=payload['tesReturnTemp'],t_tes_max_c=payload['tesSupplyTemp'])
    kind,collector=solar_collector(payload)
    return kind,collector,cfg,result,summary,record
