"""Small public projection; local provenance paths and raw configs stay offline."""
from backend.dong_study_catalog import lookup

def public_lookup(payload):
    result=lookup(payload)
    if result['status']=='infeasible':
        result['reason']='현재 모듈·수치해석 조건에서 유효한 양의 재생능력을 산정하지 못한 시간이 있습니다. 원인 검토 전 임의 대수를 적용하지 않습니다. 모든 장치·온도 조건의 물리적 불가능을 뜻하지 않습니다.'
    fields=('profile','inputKey','city','preset','temperatureC','status','reason','changedInputs',
            'deviceValidated','scenario','warnings','preparedTemperaturesC','plannedCases',
            'annualHours','annualScenarioReviewCompleted','metrics','monthly','model')
    return {k:result[k] for k in fields if k in result}
