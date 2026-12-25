"""제습기 한 운전점과 이상 축열 조건의 집열면적 계산 예시. 아래 값은 사용법을 보여 주는 예제 입력이다."""
from dataclasses import replace

import pandas as pd

from backend import server, solar_ld_engine as engine


def dehumidifier():
    # [LD] 우회 혼합 전 제습기 한 모듈의 입구조건. 절대습도는 kg/kgDA, 용액 농도는 질량분율로 입력한다.
    ta, w, p = 30.0, 0.018, 101.325
    # [LD] 상대습도는 약 67%다. 이 함수에서 수분 제거량 계산에는 입력한 절대습도 w가 쓰인다.
    state = engine.absorber_block(
        ta, 67.0, w, engine.moist_air_enthalpy(ta, w), p,
        0.50, 1.00, 25.0, 0.38, 0.70,
    )
    print("제습 유효도 %.3f" % state["eff"])
    print("제습기 출구 절대습도 %.3f g/kgDA" % (state["w_air_out"] * 1000))
    print("단위시간당 수분 제거량 %.6f kg/s" % state["m_water_absorb"])


def monthly_balance():
    # [SOLAR] 설명용 2개월, 월별 2개 시간대. 실제 연간 해석에서는 8,760행을 받아 처리한다.
    data = pd.DataFrame({
        "time": pd.to_datetime(["2001-07-01 09:00", "2001-07-01 18:00",
                                "2001-08-01 09:00", "2001-08-01 18:00"]),
        "dt_h": [1., 1., 1., 1.],
        "Ta_degC": [30., 28., 31., 29.],
        "GT_COLLECTOR_W_m2": [800., 0., 700., 0.],
        "REG_HX_HEAT_NEED_kWh": [3., 2., 4., 2.],
    })
    cfg = replace(engine.SystemConfig(), t_tes_max_c=70., t_tes_min_c=45.)
    collector = engine.CollectorConfig.for_type("evacuated_tube")
    # [SOLAR] 월별 목표값 100%. 한 달의 잉여열을 다른 달로 이월하지 않는다.
    output, _ = server.calculate_collector_area_sweep(
        data, {"targetSolarShare": 100, "tesSupplyTemp": 70, "tesReturnTemp": 45},
        collector, cfg,
    )
    best = output["best"]
    assert best["targetAchieved"]
    print("예제 소요 집열면적 %.1f m²" % best["collectorArea"])


if __name__ == "__main__":
    dehumidifier()
    monthly_balance()
