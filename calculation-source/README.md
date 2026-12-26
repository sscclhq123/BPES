# SALDDP | 액체식 제습 외조기와 태양열 집열면적 계산

[주석이 포함된 Python 파일 내려받기](https://saldop.vercel.app/downloads/SALDDP-Python.zip) · [프로그램](https://saldop.vercel.app/) · [원본 저장소](https://github.com/sscclhq123/BPES)

시간별로 제습기에서 제거한 수분을 재생기에서 방출하도록 용액의 유량과 운전시간을 정합니다. 공용 수용액탱크의 상태를 갱신하면서 재생기 입구의 용액을 가열하는 데 필요한 열량을 합산합니다. 이 열량이 집열면적 계산의 입력입니다.

## 계산 순서와 파일

주석의 `[LD]`는 액체식 제습 계통, `[SOLAR]`는 집열·축열 계통에 해당합니다. 표의 경로는 이 폴더와 내려받은 ZIP 양쪽에서 같습니다.

| 순서 | 파일 | 확인할 내용 |
| --- | --- | --- |
| 1 | [연간 해석](scripts/recalculate_annual.py) | 기상자료와 입력조건, 모듈 수 산정 및 연간 수분 방출 능력 확인 |
| 2 | [제습기와 공용 수용액탱크](backend/solar_ld_engine.py) | `absorber_block`, `controlled_parallel_absorber_block`, `_run_simulation`. 제습 유효도, 우회 외기 혼합, 시간 적분 |
| 3 | [LiCl 물성](backend/licl_patek_klomfar.py) | 온도와 질량분율에 따른 평형 수증기압 및 비엔탈피 |
| 4 | [재생기 모듈 수](backend/automatic_regenerator_design.py) | 설계 모듈 수의 초깃값과 계산이 불가능한 조건 |
| 5 | [재생기 운전](backend/dong_numerical_loop.py) · [교차류 해석](backend/dong_regenerator.py) | 공기와 용액의 열·물질수지, 단위시간당 수분 방출량, 가동시간 |
| 6 | [재생열 수요 전달](backend/dong_solar_bridge.py) | 연간 입력조건 대조, 시간별 재생열 수요와 월별 합계 확인 |
| 7 | [집열기 출력](backend/solar_ld_engine.py) · [월별 열수지와 면적 탐색](backend/server.py) | `collector_output_w_m2`, `prepare_ideal_monthly_solar`, `simulate_ideal_monthly_tes`, `calculate_collector_area_sweep` |
| 8 | [재생기 공급온도 선택](backend/regional_temperature.py) | 월별 목표값을 만족하는 후보 중 소요 집열면적이 가장 작은 온도 |

표준기상·표준건물 조건은 미리 해석한 702개 후보의 결과를 불러옵니다. 개인 기상파일이나 직접 입력한 건물 조건은 [연간 해석 요청](https://github.com/sscclhq123/BPES/blob/main/backend/custom_annual.py)이 같은 해석 순서로 1년(8760시간)을 새로 계산합니다. [기상파일 읽기](https://github.com/sscclhq123/BPES/blob/main/backend/weather_file.py)는 EPW와 시간별 표 자료(CSV, TXT, XLSX, XLS)를 읽고, [계산 시간 단축](https://github.com/sscclhq123/BPES/blob/main/backend/fast_annual.py)과 [시간간격 반복](https://github.com/sscclhq123/BPES/blob/main/backend/annual_step_kernel.c)은 물성표 보간과 수용액탱크의 시간 적분을 같은 값을 내는 코드로 바꿉니다. 계산식과 적분 시간간격은 같습니다.

## 내려받은 파일 실행

ZIP을 풀고 `SALDDP-Python` 폴더에서 Python 3.12 환경으로 아래 명령을 실행합니다. 저장소에서 바로 실행할 때는 루트에서 `python scripts/publish_calculation_source.py`로 같은 ZIP을 만들 수 있습니다.

```sh
python -m pip install -r requirements.txt
python example.py
```

예제는 제습기 한 운전점과 두 달의 가상 열수지를 각각 계산합니다. 제습기 출구 절대습도는 8.500 g/kgDA, 월별 재생열 커버율의 목표값을 100%로 둔 예제의 소요 집열면적은 14.2 m²입니다. 두 예제는 실행 확인용이며 실험자료와 구분합니다.

표준기상년 자료 및 702개 후보의 해석 자료는 이 ZIP에 포함하지 않습니다. 도시별 연간 재계산에는 [전체 저장소](https://github.com/sscclhq123/BPES)의 기상자료와 실행 환경이 필요합니다. 운영용 자료는 원본 코드의 파일 내용과 대조하므로 주석본을 운영 폴더에 덮어쓰지 마십시오. 빌드 시 아홉 개의 주석본에서 설명 행을 제거한 내용과 Python 구문 구조를 각각 원본과 비교합니다.

## 결과를 읽을 때

- 절대습도는 계산 중 kg/kgDA로 저장하며 제습 유효도 회귀식에는 g/kgDA로 환산합니다. LiCl 농도 38 wt%는 질량분율 0.38입니다.
- 제습 유효도 예측값이 0.70을 넘을 때 0.69로 조정하는 규칙은 프로그램에 추가된 조건입니다. 회귀식의 적용 범위를 벗어나는 운전점과 실제 연간 시스템 성능에는 별도의 실험 검증이 필요합니다.
- 재생기의 물질전달단위수는 문헌의 그림에서 읽은 값에 맞춘 추정치입니다. 모듈은 해석 단위이며 설치 대수는 설비 설계에서 별도로 검토합니다.
- 집열기 공급·환수 열매체 온도의 평균을 대표온도로 사용합니다. 집열기 식의 계수와 기준면적은 실제 제품의 시험성적서와 대조해야 합니다. 원본의 월별 계산에는 외기온도 0 °C를 환수온도로 대체하는 처리가 남아 있습니다.
- 월별 무손실 축열을 가정하고 같은 달 안에서만 열을 배분합니다. 연간 커버율과 월별 커버율의 최솟값은 서로 다를 수 있습니다. 급기 절대습도의 상한 초과시간도 별도로 확인합니다.

## 근거 문헌

1. [Park et al. (2016), 식(7), Tables 5–6](https://doi.org/10.1016/j.enbuild.2016.05.050). 제습 유효도 회귀계수와 적용 범위.
2. [Pátek and Klomfar (2008)](https://doi.org/10.1016/j.ijrefrig.2007.05.003). 염화리튬 수용액의 기액평형 물성.
3. [Dong et al. (2019), Fig. 10 및 식(19)–(23)](https://doi.org/10.1016/j.ijrefrig.2019.03.037). 교차류 재생기의 실험조건과 지배방정식.
4. Duffie and Beckman, *Solar Engineering of Thermal Processes*. 평판형 집열기 열수지와 집열기 효율식의 온도 기준.
