from __future__ import annotations

import json
import math
import os
import re
import socket
import sys
import time
from dataclasses import replace
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))  # Also support `python /absolute/path/backend/server.py`.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solar_ld_engine import (  # noqa: E402
    CollectorConfig,
    SystemConfig,
    collector_output_w_m2,
    prepare_weather,
    CollectorConfig as WeatherCollectorConfig,
    run_simulation,
)
from default_load_cache import signature as load_cache_signature, read_snapshot
from ld_performance import ld_performance, area_ratio


UPLOAD_DIR = Path("/tmp/bpes-weather-uploads") if os.environ.get("VERCEL") else ROOT / "data" / "weather" / "uploads"
WEATHER_DATA_ROOT = ROOT / "data" / "weather" / "tmy_collection"
WEATHER_DATASETS = {
    "seoul_epw": WEATHER_DATA_ROOT / "Korea" / "KOR_SO_Seoul.WS.471080_TMYx.2011-2025.epw.gz",
    "daejeon_tmyx": WEATHER_DATA_ROOT / "Korea" / "KOR_TJ_Daejeon.WS.471330_TMYx.2011-2025.epw.gz",
    "busan_tmyx": WEATHER_DATA_ROOT / "Korea" / "KOR_PU_Busan-Daecheongdong.WS.471590_TMYx.2011-2025.epw.gz",
    "gwangju_tmyx": WEATHER_DATA_ROOT / "Korea" / "KOR_KJ_Gwangju.471560_TMYx.2011-2025.epw.gz",
    "daegu_tmyx": WEATHER_DATA_ROOT / "Korea" / "KOR_TG_Daegu.471430_TMYx.2011-2025.epw.gz",
    "incheon_tmyx": WEATHER_DATA_ROOT / "Korea" / "KOR_IN_Incheon.WS.471120_TMYx.2011-2025.epw.gz",
    "ulsan_tmyx": WEATHER_DATA_ROOT / "Korea" / "KOR_UL_Ulsan.471520_TMYx.2011-2025.epw.gz",
    "jeju_tmyx": WEATHER_DATA_ROOT / "Korea" / "KOR_CJ_Jeju.WS.471840_TMYx.2011-2025.epw.gz",
    "manila_tmy": WEATHER_DATA_ROOT / "Philippines" / "PHL_NCR_Manila-Aquino.Intl.AP.984290_TMYx.2011-2025.epw.gz",
    "hanoi_tmyx": WEATHER_DATA_ROOT / "Vietnam" / "VNM_NVN_Hanoi-Noi.Bai.Intl.AP.488200_TMYx.2011-2025.epw.gz",
    "houston_tmyx": WEATHER_DATA_ROOT / "USA" / "USA_TX_Houston-Bush.Intercontinental.AP.722430_TMYx.2011-2025.epw.gz",
    "shanghai_tmyx": WEATHER_DATA_ROOT / "China" / "CHN_SH_Shanghai-Pudong.Intl.AP.583211_TMYx.2011-2025.epw.gz",
    "berlin_tmyx": WEATHER_DATA_ROOT / "Germany" / "DEU_BE_Berlin-Dahlem.103810_TMYx.2011-2025.epw.gz",
}
DEFAULT_WEATHER = WEATHER_DATASETS["seoul_epw"]


def clean_value(value):
    if isinstance(value, (pd.Timestamp,)):
        return value.isoformat()
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if hasattr(value, "item"):
        return clean_value(value.item())
    return value


def to_number(payload, key, default):
    try:
        value = payload.get(key, default)
        if value in ("", None):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def selected_simulation_months(payload):
    if payload.get("analysisPeriodMode", "annual") == "annual":
        return tuple(range(1, 13))
    raw_months = payload.get("simulationMonths", [])
    if isinstance(raw_months, str):
        raw_months = raw_months.split(",")
    try:
        months = tuple(sorted({int(month) for month in raw_months}))
    except (TypeError, ValueError):
        months = ()
    if not months or any(month < 1 or month > 12 for month in months):
        raise ValueError("월별 선택에서는 1~12월 중 하나 이상을 선택해야 합니다.")
    return months


def period_label(months):
    return "연간 전체 · 1~12월" if tuple(months) == tuple(range(1, 13)) else "선택 월 · " + ", ".join(f"{month}월" for month in months)


def safe_filename(filename):
    stem = Path(filename).stem or "weather"
    suffix = Path(filename).suffix.lower()
    safe_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("._") or "weather"
    safe_suffix = suffix if suffix in {".csv", ".txt", ".xls", ".epw"} else ".dat"
    return f"{safe_stem}{safe_suffix}"


def parse_multipart_file(headers, body):
    content_type = headers.get("Content-Type", "")
    match = re.search(r"boundary=(?P<boundary>[^;]+)", content_type)
    if not match:
        raise ValueError("multipart boundary를 찾을 수 없습니다.")
    boundary = ("--" + match.group("boundary").strip('"')).encode()
    for part in body.split(boundary):
        if b'Content-Disposition:' not in part or b'name="weather_file"' not in part:
            continue
        header_blob, _, file_blob = part.partition(b"\r\n\r\n")
        disposition = header_blob.decode("utf-8", errors="ignore")
        filename_match = re.search(r'filename="([^"]+)"', disposition)
        if not filename_match:
            raise ValueError("파일명을 찾을 수 없습니다.")
        file_blob = file_blob.rstrip(b"\r\n")
        if file_blob.endswith(b"--"):
            file_blob = file_blob[:-2].rstrip(b"\r\n")
        return filename_match.group(1), file_blob
    raise ValueError("weather_file 필드를 찾을 수 없습니다.")


def resolve_weather_file(payload):
    dataset = str(payload.get("weatherDataset", ""))
    if dataset.startswith("uploaded:"):
      filename = dataset.split(":", 1)[1]
      candidate = (UPLOAD_DIR / filename).resolve()
      upload_root = UPLOAD_DIR.resolve()
      if upload_root not in candidate.parents and candidate != upload_root:
          raise ValueError("허용되지 않는 업로드 파일 경로입니다.")
      if not candidate.exists():
          raise FileNotFoundError(f"업로드 파일을 찾을 수 없습니다: {filename}")
      return candidate
    candidate = WEATHER_DATASETS.get(dataset or "seoul_epw")
    if candidate is None:
        raise ValueError(f"등록되지 않은 표준 기상 데이터입니다: {dataset}")
    if not candidate.exists():
        raise FileNotFoundError(f"표준 기상 파일을 찾을 수 없습니다: {candidate.name}")
    return candidate


def build_configs(payload):
    collector_type = "evacuated_tube" if payload.get("collectorType") == "evacuated" else "flat_plate"
    collector = CollectorConfig.for_type(collector_type)
    collector.area_m2 = to_number(payload, "collectorArea", collector.area_m2)
    if collector.area_m2 <= 0:
        raise ValueError("집열기 면적은 0보다 커야 합니다.")

    config = SystemConfig()
    config.reg_model = str(payload.get("regenerationModel", "dong-numerical"))
    if config.reg_model not in ("dong-numerical", "liu", "hybrid-upper-chung-dong-research", "dong-only-chung-research"):
        raise ValueError("지원하지 않는 재생 모델입니다.")
    if config.reg_model not in ("liu", "dong-numerical"):
        config.reg_dong_length_basis = payload.get("dongReynoldsLengthBasis")
        config.reg_dong_molar_basis = payload.get("dongMolarFluxBasis")
        if config.reg_dong_length_basis not in ("source-column", "equal-area-column"):
            raise ValueError("연구용 수치모델의 Reynolds 대표 길이 가정을 명시해야 합니다.")
        if config.reg_dong_molar_basis not in ("linear", "logmean-stefan"):
            raise ValueError("연구용 수치모델의 몰분율 계수 변환 가정을 명시해야 합니다.")
        cells = payload.get("dongGridCells", 60)
        if isinstance(cells, bool) or not isinstance(cells, int) or not 15 <= cells <= 240:
            raise ValueError("수치모델 격자는 15–240 사이 정수여야 합니다.")
        config.reg_dong_cells = cells
    config.sim_months = selected_simulation_months(payload)
    config.v_tes_l = to_number(payload, "tesVolume", config.v_tes_l / 1000) * 1000
    if config.v_tes_l <= 0:
        raise ValueError("축열조 용량은 0보다 커야 합니다.")
    config.xi_tank_init = to_number(payload, "solutionConcentration", config.xi_tank_init * 100) / 100
    config.xi_target = config.xi_tank_init
    if not 0.364 < config.xi_target <= 0.39:
        raise ValueError("농도 유지 목표는 보호하한 36.4%보다 높고 39.0% 이하여야 합니다.")
    # Operating band is separate from the empirical protection floor.
    config.xi_regen_on = max(0.364, config.xi_target - 0.005)
    config.xi_aux_on = config.xi_regen_on
    config.xi_abs_stop = 0.364
    config.xi_abs_restart = min(config.xi_target, 0.366)
    config.lg_ratio_abs = to_number(payload, "lgRatio", config.lg_ratio_abs)
    # 1.1 is the installed-module sizing reference, NOT the on-state control L/G.
    # Independent air/solution flow control stays inside per-module input bounds.
    config.lg_ratio_reg_design = 1.1
    config.reg_flow_auto_control = payload.get("regenFlowMode", "auto") == "auto"
    config.reg_capacity_auto_size = payload.get("regenSizingMode", "load") != "legacy"
    config.reg_vav_control = config.reg_capacity_auto_size
    config.reg_min_air_ratio = 1.0
    config.reg_fixed_lg = to_number(payload, "regenLgRatio", 1.2)
    # Old saved URLs may still send regenMaxAirRatio=3; do not silently restore
    # that retired design budget. VAV is bounded by the load-sized installed bank.
    config.reg_max_air_ratio = None
    if not np.isfinite(config.reg_fixed_lg) or not .65 <= config.reg_fixed_lg <= 2:
        raise ValueError("재생 L/G는 모듈 유량 교집합이 존재하는 0.65~2.0 사이여야 합니다.")
    config.lg_auto_control = payload.get("lgMode", "auto") == "auto"
    config.t_abs_in_target_c = to_number(payload, "absSolutionTemp", config.t_abs_in_target_c)
    config.abs_temp_auto_control = payload.get("absTempMode", "fixed") == "auto"
    config.t_reg_in_target_c = to_number(payload, "regenTemp", config.t_reg_in_target_c)
    config.reg_temp_auto_control = payload.get("regenMode", "auto") == "auto"
    config.t_tes_min_c = to_number(payload, "tesReturnTemp", config.t_tes_min_c)
    config.t_tes_max_c = to_number(payload, "tesSupplyTemp", config.t_tes_max_c)
    config.t_tes_init_c = to_number(payload, "tesInitialTemp", config.t_tes_init_c)
    config.tes_insulation_k_w_mk = to_number(
        payload, "tesInsulationK", config.tes_insulation_k_w_mk
    )
    if config.tes_insulation_k_w_mk <= 0:
        raise ValueError("TES 단열재 열전도율은 0보다 커야 합니다.")
    config.target_supply_w_g_kg = to_number(payload, "targetAbsHumidity", config.target_supply_w_g_kg)
    config.target_humidity_tolerance_g_kg = float(np.clip(
        to_number(payload, "targetHumidityTolerance", config.target_humidity_tolerance_g_kg),
        0,
        3,
    ))
    config.sa_abs_m3h = to_number(payload, "airflow", config.sa_abs_m3h)
    config.operation_hours_per_day = int(to_number(payload, "operationHours", config.operation_hours_per_day))
    if config.reg_model == "dong-numerical":
        from backend.dong_numerical_loop import configure
        # System design inputs, not Dong's experimental apparatus/temperature range.
        for key,field in (
            ('regenTempMin','reg_temp_min_c'),('regenTempMax','reg_temp_max_c'),
            ('dongPackingLengthM','reg_packing_length_m'),('dongPackingWidthM','reg_packing_width_m'),
            ('dongPackingHeightM','reg_packing_height_m'),('dongPackingSpecificArea','reg_packing_specific_area_m2_m3')):
            if key in payload:setattr(config,field,float(payload[key]))
        for key,field in (('dongKm','reg_dong_km_kg_da_m2_s'),('dongWettedFraction','reg_dong_wetted_fraction')):
            if payload.get(key) is not None:setattr(config,field,float(payload[key]))
        config.reg_dong_transfer_source=payload.get('dongTransferSource')
        if payload.get('regenInstalledModules') is not None:
            count=payload['regenInstalledModules']
            if isinstance(count,bool) or not isinstance(count,int) or count<1:
                raise ValueError('설치 대수는 1 이상의 정수여야 합니다.')
            config.reg_installed_modules=count
        cells = payload.get("dongGridCells", 15)
        if isinstance(cells, bool) or not isinstance(cells, int) or not 15 <= cells <= 120:
            raise ValueError("Dong 수치 격자는 15~120 사이 정수여야 합니다.")
        config.reg_dong_cells = cells
        if payload.get("dongNTU") is not None:
            ntu = float(payload["dongNTU"])
            if not np.isfinite(ntu) or not 0 < ntu <= cells:
                raise ValueError("Dong NTU는 0보다 크고 격자 수 이하여야 합니다.")
            config.reg_dong_ntu = ntu
        # Explicit design assumption, echoed in warnings. No below-domain PK extrapolation.
        config.solution_tank_ambient_c = to_number(payload, "solutionTankAmbientTemp", 20.)
        if not np.isfinite(config.solution_tank_ambient_c) or not 0 <= config.solution_tank_ambient_c <= 100:
            raise ValueError("용액 탱크 주변 온도는 0~100°C 사이로 입력하세요.")
        config = configure(config)
    return collector_type, collector, config


def require_dong_request(payload):
    """Old models are offline comparison tools, not web simulation options."""
    request = payload.get("request",payload)
    if request.get("regenerationModel", "dong-numerical") != "dong-numerical":
        raise ValueError("재생부는 Dong 수치해석으로 교체되었습니다. Liu/Chung 혼합 모델은 운영 계산에서 사용할 수 없습니다.")


def empirical_warnings(payload):
    checks = [
        (
            36.4 <= to_number(payload, "solutionConcentration", 38) <= 39.0,
            f"LiCl 농도 {to_number(payload, 'solutionConcentration', 38):.1f} %는 실험식 권장 범위 36.4~39.0 %를 벗어납니다.",
        ),
        (
            20.0 <= to_number(payload, "absSolutionTemp", 25) <= 31.4,
            f"제습부 입구 용액 목표온도 {to_number(payload, 'absSolutionTemp', 25):.1f} °C는 Lim 자동제어 범위 20.0~31.4 °C를 벗어납니다.",
        ),
        (
            payload.get("regenMode", "auto") == "auto" or to_number(payload,'regenTempMin',48.5) <= to_number(payload,"regenTemp",59.4) <= to_number(payload,'regenTempMax',59.4),
            "재생부 고정 용액온도가 입력된 시스템 운전온도 범위를 벗어납니다.",
        ),
        (
            1.0 <= to_number(payload, "lgRatio", 1.0) <= 3.0,
            f"L/G {to_number(payload, 'lgRatio', 1.0):.2f}는 Lim 제어범위 1.0~3.0을 벗어납니다.",
        ),
    ]
    return [message + " 결과는 외삽값으로 해석하세요." for ok, message in checks if not ok]


def monthly_rows(result):
    monthly = result.copy()
    if "TES_DUMP_SIZED_kWh" not in monthly:
        monthly["TES_DUMP_SIZED_kWh"] = 0.0
    if "TANK_xi_NEXT" not in monthly:
        monthly["TANK_xi_NEXT"] = np.nan
    monthly["month"] = pd.to_datetime(monthly["time"]).dt.month
    monthly["unmet_shortfall_kg"] = (
        monthly["ACCEPTABLE_MIN_MOISTURE_REMOVAL_kg_h"]
        - monthly["ABS_WATER_ABSORB_kg_h"]
    ).clip(lower=0) * monthly["dt_h"]
    monthly["unmet_hours"] = monthly["dt_h"].where(monthly["unmet_shortfall_kg"] > 1e-9, 0)
    grouped = monthly.groupby("month", as_index=False).agg(
        reg_need_kWh=("REG_HX_HEAT_NEED_kWh", "sum"),
        tes_to_reg_kWh=("REG_HX_HEAT_FROM_TES_kWh", "sum"),
        aux_kWh=("REG_HX_HEAT_FROM_AUX_kWh", "sum"),
        collector_kWh=("COLLECTOR_QU_TOTAL_kWh", "sum"),
        unused_solar_kWh=("TES_DUMP_SIZED_kWh", "sum"),
        target_dehumid_kg=("TARGET_MOISTURE_REMOVAL_kg_h", lambda values: float((values * monthly.loc[values.index, "dt_h"]).sum())),
        acceptable_min_dehumid_kg=("ACCEPTABLE_MIN_MOISTURE_REMOVAL_kg_h", lambda values: float((values * monthly.loc[values.index, "dt_h"]).sum())),
        actual_dehumid_kg=("ABS_WATER_ABSORB_kg_h", lambda values: float((values * monthly.loc[values.index, "dt_h"]).sum())),
        unmet_shortfall_kg=("unmet_shortfall_kg", "sum"),
        unmet_hours=("unmet_hours", "sum"),
        solution_concentration_mean=("TANK_xi_NEXT", "mean"),
        solution_concentration_min=("TANK_xi_NEXT", "min"),
        solution_concentration_max=("TANK_xi_NEXT", "max"),
    )
    return [
        {
            "month": f"{int(row.month)}월",
            "load": clean_value(row.reg_need_kWh),
            "solar": clean_value(row.tes_to_reg_kWh),
            "aux": clean_value(row.aux_kWh),
            "collector": clean_value(row.collector_kWh),
            "unusedSolar": clean_value(row.unused_solar_kWh),
            "targetDehumidification": clean_value(row.target_dehumid_kg),
            "acceptableMinDehumidification": clean_value(row.acceptable_min_dehumid_kg),
            "actualDehumidification": clean_value(row.actual_dehumid_kg),
            "unmetShortfall": clean_value(row.unmet_shortfall_kg),
            "unmetHours": clean_value(row.unmet_hours),
            "solutionConcentrationMean": clean_value(row.solution_concentration_mean * 100),
            "solutionConcentrationMin": clean_value(row.solution_concentration_min * 100),
            "solutionConcentrationMax": clean_value(row.solution_concentration_max * 100),
            "dehumidificationAccepted": (
                bool(row.unmet_hours <= 1e-9)
                if row.target_dehumid_kg > 0 else None
            ),
            "dehumidificationAchievement": clean_value(
                min(row.actual_dehumid_kg, row.target_dehumid_kg) / row.target_dehumid_kg
                if row.target_dehumid_kg > 0 else None
            ),
        }
        for row in grouped.itertuples(index=False)
    ]


def weather_hourly_rows(result):
    """Actual simulation weather; solar is irradiance, not accumulated energy."""
    return [
        {"month": int(pd.Timestamp(row.time).month),
         "day": int(pd.Timestamp(row.time).day),
         "hour": int(pd.Timestamp(row.time).hour),
         "outdoorTemp": clean_value(row.Ta_degC),
         "outdoorHumidity": clean_value(row.OA_w_kgkg * 1000),
         "irradiance": clean_value(row.GT_COLLECTOR_W_m2),
         "duration": clean_value(row.dt_h)}
        for row in result.itertuples(index=False)
    ]


def ld_flow_hourly(result):
    """Compact diagnostic logs, not a new control model. Flows are ON-time means.

    Fixed tuple schema v1 keeps multi-region annual responses small. Stopped
    equipment has null ON flows/LG, never a fictitious zero liquid/gas ratio.
    """
    records = []
    for r in result.itertuples(index=False):
        a, g = float(r.ABS_DUTY_FRACTION), float(r.REG_DUTY_FRACTION)
        on = lambda value, duty: clean_value(float(value) / duty) if duty > 0 else None
        values = [str(r.time), float(r.dt_h) * 3600, a, g,
                  clean_value(r.ABS_LG_CONTROLLED) if a > 0 else None,
                  clean_value(r.REG_SOL_IN_LG) if g > 0 else None,
                  clean_value(r.ABS_AIR_IN_mdot_ON_kg_s) if a > 0 else None,
                  on(r.ABS_SOL_IN_mdot_kg_s, a),
                  on(r.REG_AIR_IN_mdot_kg_s, g),
                  on(r.REG_SOL_IN_mdot_kg_s, g),
                  on(r.REG_ACTIVE_MODULE_COUNT, g)]
        records.append([round(v, 8) if isinstance(v, float) else v for v in values])
    design = result.attrs.get("regeneration_design") or {}
    return {"version": 1, "rows": records, "designMaxAirRatio": design.get("maxAirRatio")}


def monthly_weather_rows(result):
    """Monthly weather inputs actually used by the simulation."""
    weather = result[["time", "Ta_degC", "OA_w_kgkg", "GT_COLLECTOR_W_m2", "dt_h"]].copy()
    weather["month"] = pd.to_datetime(weather["time"]).dt.month
    weather["solar_kWh_m2"] = weather["GT_COLLECTOR_W_m2"].fillna(0).clip(lower=0) * weather["dt_h"].fillna(0) / 1000
    grouped = weather.groupby("month", as_index=False).agg(
        outdoor_temp_c=("Ta_degC", "mean"),
        outdoor_humidity_g_kg=("OA_w_kgkg", lambda values: float(values.mean()) * 1000),
        irradiation_kWh_m2=("solar_kWh_m2", "sum"),
    )
    return [
        {
            "month": int(row.month),
            "outdoorTemp": clean_value(row.outdoor_temp_c),
            "outdoorHumidity": clean_value(row.outdoor_humidity_g_kg),
            "irradiation": clean_value(row.irradiation_kWh_m2),
        }
        for row in grouped.itertuples(index=False)
    ]


def solution_concentration_drilldown(result):
    """Compact month/day/hour hierarchy for interactive LiCl trend charts."""
    if "TANK_xi_NEXT" not in result:
        return []
    concentration = result[["time", "TANK_xi_NEXT"]].copy()
    concentration["time"] = pd.to_datetime(concentration["time"])
    concentration["value"] = pd.to_numeric(
        concentration["TANK_xi_NEXT"], errors="coerce"
    ) * 100
    concentration = concentration.dropna(subset=["time", "value"])
    concentration["month"] = concentration["time"].dt.month
    concentration["day"] = concentration["time"].dt.day
    concentration["hour"] = concentration["time"].dt.hour
    hourly = (
        concentration.groupby(["month", "day", "hour"], as_index=False)["value"]
        .mean()
        .sort_values(["month", "day", "hour"])
    )
    months = []
    for month, month_rows in hourly.groupby("month", sort=True):
        days = []
        for day, day_rows in month_rows.groupby("day", sort=True):
            days.append(
                {
                    "day": int(day),
                    "hours": [
                        {
                            "hour": int(row.hour),
                            "value": clean_value(row.value),
                        }
                        for row in day_rows.itertuples(index=False)
                    ],
                }
            )
        months.append({"month": int(month), "days": days})
    return months


def dehumidification_metrics(result):
    target = float((result["TARGET_MOISTURE_REMOVAL_kg_h"] * result["dt_h"]).sum(skipna=True))
    acceptable_min = float((result["ACCEPTABLE_MIN_MOISTURE_REMOVAL_kg_h"] * result["dt_h"]).sum(skipna=True))
    actual = float((result["ABS_WATER_ABSORB_kg_h"] * result["dt_h"]).sum(skipna=True))
    shortfall_rate = (
        result["ACCEPTABLE_MIN_MOISTURE_REMOVAL_kg_h"]
        - result["ABS_WATER_ABSORB_kg_h"]
    ).clip(lower=0)
    unmet_shortfall = float((shortfall_rate * result["dt_h"]).sum(skipna=True))
    unmet_hours = float(result.loc[shortfall_rate > 1e-9, "dt_h"].sum(skipna=True))
    served = min(actual, target)
    return {
        "targetDehumidification": clean_value(target),
        "acceptableMinDehumidification": clean_value(acceptable_min),
        "actualDehumidification": clean_value(actual),
        "dehumidificationAccepted": bool(unmet_hours <= 1e-9) if target > 0 else None,
        "unmetShortfall": clean_value(unmet_shortfall),
        "unmetHours": clean_value(unmet_hours),
        "servedDehumidification": clean_value(served),
        "dehumidificationAchievement": clean_value(served / target if target > 0 else None),
    }


def ld_usage_heatmap(result, operation_column="ABS_ON"):
    usage = result[["time", operation_column]].copy()
    duty_column = "REG_DUTY_FRACTION" if operation_column == "REG_ON" else "ABS_DUTY_FRACTION"
    if duty_column in result:
        usage[operation_column] = result[duty_column].clip(0, 1)
    usage["time"] = pd.to_datetime(usage["time"])
    usage["month"] = usage["time"].dt.month
    usage["hour"] = usage["time"].dt.hour
    usage["weekday"] = usage["time"].dt.weekday
    # Four design-review periods per month: days 1-7, 8-14, 15-21, 22-end.
    # Keeping the last period open-ended covers the entire month without a
    # misleading partial fifth row.
    usage["week"] = ((usage["time"].dt.day - 1) // 7 + 1).clip(upper=4)
    grouped = usage.groupby(["month", "hour"], as_index=False)[operation_column].mean()
    lookup = {(int(row.month), int(row.hour)): clean_value(float(getattr(row, operation_column)) * 100) for row in grouped.itertuples(index=False)}
    weekly_grouped = usage.groupby(["month", "week", "hour"], as_index=False)[operation_column].mean()
    weekly_lookup = {
        (int(row.month), int(row.week), int(row.hour)): clean_value(float(getattr(row, operation_column)) * 100)
        for row in weekly_grouped.itertuples(index=False)
    }
    daily_grouped = usage.groupby(["month", "week", "weekday", "hour"], as_index=False)[operation_column].mean()
    daily_lookup = {
        (int(row.month), int(row.week), int(row.weekday), int(row.hour)): clean_value(float(getattr(row, operation_column)) * 100)
        for row in daily_grouped.itertuples(index=False)
    }
    return [
        {
            "month": month,
            "hours": [lookup.get((month, hour), 0.0) for hour in range(24)],
            "weeks": [
                {
                    "week": week,
                    "hours": [weekly_lookup.get((month, week, hour), 0.0) for hour in range(24)],
                    "days": [
                        {
                            "day": weekday,
                            "hours": [daily_lookup.get((month, week, weekday, hour), 0.0) for hour in range(24)],
                        }
                        for weekday in range(7)
                    ],
                }
                for week in range(1, 5)
            ],
        }
        for month in range(1, 13)
    ]


def unmet_dehumidification_trend(result, accepted_upper_humidity):
    trend = result.copy()
    trend["time"] = pd.to_datetime(trend["time"])
    trend["shortfallRate"] = (
        trend["ACCEPTABLE_MIN_MOISTURE_REMOVAL_kg_h"]
        - trend["ABS_WATER_ABSORB_kg_h"]
    ).clip(lower=0)
    trend["shortfall"] = trend["shortfallRate"] * trend["dt_h"]
    trend["humidityExcess"] = (
        trend["SUPPLY_AIR_w_kgkg"] * 1000 - accepted_upper_humidity
    ).clip(lower=0)
    unmet = trend.loc[trend["shortfall"] > 1e-9].copy()
    if unmet.empty:
        return {"totalHours": 0.0, "totalShortfall": 0.0, "maxHumidityExcess": 0.0, "averageHumidityExcess": 0.0, "daily": [], "events": []}
    unmet["date"] = unmet["time"].dt.strftime("%Y-%m-%d")
    unmet["humidityExcessTime"] = unmet["humidityExcess"] * unmet["dt_h"]
    daily = unmet.groupby("date", as_index=False).agg(
        hours=("dt_h", "sum"),
        shortfall=("shortfall", "sum"),
        maxShortfallRate=("shortfallRate", "max"),
        maxHumidityExcess=("humidityExcess", "max"),
        humidityExcessTime=("humidityExcessTime", "sum"),
    )
    daily["averageHumidityExcess"] = daily["humidityExcessTime"] / daily["hours"].clip(lower=1e-9)
    events = [
        {
            "time": row.time.strftime("%Y-%m-%d %H:%M"),
            "durationHours": clean_value(row.dt_h),
            "requiredRate": clean_value(row.ACCEPTABLE_MIN_MOISTURE_REMOVAL_kg_h),
            "actualRate": clean_value(row.ABS_WATER_ABSORB_kg_h),
            "shortfallRate": clean_value(row.shortfallRate),
            "shortfall": clean_value(row.shortfall),
            "supplyHumidity": clean_value(row.SUPPLY_AIR_w_kgkg * 1000),
            "humidityExcess": clean_value(row.humidityExcess),
            "outdoorTemp": clean_value(row.Ta_degC),
            "outdoorHumidity": clean_value(row.OA_w_kgkg * 1000),
            "absLg": clean_value(getattr(row, "ABS_LG_CONTROLLED", None)) if getattr(row, "ABS_DUTY_FRACTION", 0) > 0 else None,
            "regLg": clean_value(getattr(row, "REG_SOL_IN_LG", None)) if getattr(row, "REG_DUTY_FRACTION", 0) > 0 else None,
            "absTemp": clean_value(getattr(row, "ABS_SOL_IN_T_MEAN_degC", None)),
            "regTemp": clean_value(getattr(row, "REG_SOL_IN_T_CONTROLLED_degC", None)),
        }
        for row in unmet.itertuples(index=False)
    ]
    return {
        "totalHours": clean_value(unmet["dt_h"].sum()),
        "totalShortfall": clean_value(unmet["shortfall"].sum()),
        "maxHumidityExcess": clean_value(unmet["humidityExcess"].max()),
        "averageHumidityExcess": clean_value(
            unmet["humidityExcessTime"].sum() / max(unmet["dt_h"].sum(), 1e-9)
        ),
        "daily": [
            {
                "date": row.date,
                "hours": clean_value(row.hours),
                "shortfall": clean_value(row.shortfall),
                "maxShortfallRate": clean_value(row.maxShortfallRate),
                "maxHumidityExcess": clean_value(row.maxHumidityExcess),
                "averageHumidityExcess": clean_value(row.averageHumidityExcess),
            }
            for row in daily.itertuples(index=False)
        ],
        "events": events,
    }


def solar_utilization_metrics(collector_production, solar_used, regen_need):
    production = max(float(collector_production or 0), 0.0)
    used = max(float(solar_used or 0), 0.0)
    demand = max(float(regen_need or 0), 0.0)
    return {
        "solarUseCoverage": clean_value(used / demand if demand > 0 else 0.0),
        "unutilizedSolar": clean_value(max(production - used, 0.0)),
    }


# [SOLAR] 식(15)에서 면적을 결정하는 값은 재생열 수요가 있는 달의 커버율 중 최솟값이다.
# [SOLAR] 입력 solar_used는 부하에 실제로 배분한 열량(kWh)이다. 해당 월의 잉여열은 분자에서 빠진다.
def monthly_coverage_metrics(result, solar_used):
    frame = pd.DataFrame(
        {
            "month": pd.to_datetime(result["time"]).dt.to_period("M"),
            "load": result["REG_HX_HEAT_NEED_kWh"].fillna(0).clip(lower=0).to_numpy(dtype=float),
            "solar": np.asarray(solar_used, dtype=float),
        }
    )
    grouped = frame.groupby("month", as_index=False)[["load", "solar"]].sum()
    active = grouped[grouped["load"] > 1e-9].copy()
    if active.empty:
        return {"monthlyMinimumCoverage": 1.0, "designCriticalMonth": None}
    active["coverage"] = active["solar"] / active["load"]
    worst = active.loc[active["coverage"].idxmin()]
    return {
        "monthlyMinimumCoverage": clean_value(float(worst["coverage"])),
        "designCriticalMonth": f"{worst['month'].month}월",
    }


def tes_energy_density_kwh_m3(config):
    delta_t = max(config.t_tes_max_c - config.t_tes_min_c, 1e-9)
    return config.rho_w_kg_m3 * config.cp_w_j_kgk * delta_t / 3600 / 1000


def tes_heat_loss_ua_w_k(volume_m3, config):
    """Return insulation-conduction UA for a closed vertical cylindrical tank."""
    volume_m3 = max(float(volume_m3), 0.0)
    if volume_m3 <= 0:
        return 0.0
    aspect_ratio = max(float(config.tes_tank_height_diameter_ratio), 1e-9)
    conductivity = max(float(config.tes_insulation_k_w_mk), 0.0)
    thickness = max(float(config.tes_insulation_thickness_m), 1e-9)
    if conductivity <= 0:
        return 0.0

    inner_radius = (volume_m3 / (2 * math.pi * aspect_ratio)) ** (1 / 3)
    inner_height = 2 * aspect_ratio * inner_radius
    outer_radius = inner_radius + thickness

    ua_side = 2 * math.pi * conductivity * inner_height / math.log(outer_radius / inner_radius)
    ua_ends = conductivity * (2 * math.pi * inner_radius**2) / thickness
    return ua_side + ua_ends


# [SOLAR] 유한 용량 축열조의 시간별 계산을 위한 별도 함수다. 논문 조건은 아래의 simulate_ideal_monthly_tes를 따른다.
def simulate_tes_tank(result, config, collector, collector_area_m2, volume_m3, design_flow_m3_h):
    volume_m3 = max(float(volume_m3), 0.0)
    design_flow_m3_h = max(float(design_flow_m3_h), 0.0)
    energy_density = tes_energy_density_kwh_m3(config)
    storage_capacity_kwh = volume_m3 * energy_density
    tank_ua_w_k = tes_heat_loss_ua_w_k(volume_m3, config)
    initial_fraction = np.clip(
        (config.t_tes_init_c - config.t_tes_min_c)
        / max(config.t_tes_max_c - config.t_tes_min_c, 1e-9),
        0,
        1,
    )
    storage_kwh = storage_capacity_kwh * initial_fraction

    output = {
        "collector": [],
        "solarDirect": [],
        "storageToReg": [],
        "tesToReg": [],
        "aux": [],
        "flow": [],
        "loss": [],
        "dump": [],
        "tempStart": [],
        "tempEnd": [],
        "storedEnd": [],
    }

    for row in result.itertuples(index=False):
        dt_h = max(float(getattr(row, "dt_h", 1) or 1), 1e-9)
        regen_kwh = max(float(getattr(row, "REG_HX_HEAT_NEED_kWh", 0) or 0), 0.0)
        ambient_c = float(getattr(row, "Ta_degC", config.t_tes_min_c) or config.t_tes_min_c)
        irradiance_w_m2 = max(float(getattr(row, "GT_COLLECTOR_W_m2", 0) or 0), 0.0)
        fill_fraction = storage_kwh / storage_capacity_kwh if storage_capacity_kwh > 1e-9 else 0.0
        tes_temp_start = config.t_tes_min_c + fill_fraction * (config.t_tes_max_c - config.t_tes_min_c)

        useful_w_m2, _, _ = collector_output_w_m2(collector, irradiance_w_m2, tes_temp_start, ambient_c)
        collector_kwh = max(collector_area_m2 * useful_w_m2 * dt_h / 1000, 0.0)
        loss_kwh = min(
            storage_kwh,
            max(tank_ua_w_k * max(tes_temp_start - ambient_c, 0) * dt_h / 1000, 0.0),
        )
        storage_kwh -= loss_kwh

        transfer_limit_kwh = design_flow_m3_h * energy_density * dt_h
        solar_direct_kwh = min(collector_kwh, regen_kwh, transfer_limit_kwh)
        remaining_demand_kwh = regen_kwh - solar_direct_kwh
        remaining_transfer_kwh = max(transfer_limit_kwh - solar_direct_kwh, 0.0)
        storage_to_reg_kwh = min(storage_kwh, remaining_demand_kwh, remaining_transfer_kwh)
        storage_kwh -= storage_to_reg_kwh

        charge_kwh = max(collector_kwh - solar_direct_kwh, 0.0)
        storage_kwh += charge_kwh
        dump_kwh = max(storage_kwh - storage_capacity_kwh, 0.0)
        storage_kwh = min(storage_kwh, storage_capacity_kwh)
        tes_to_reg_kwh = solar_direct_kwh + storage_to_reg_kwh
        aux_kwh = max(regen_kwh - tes_to_reg_kwh, 0.0)
        actual_flow_m3_h = tes_to_reg_kwh / energy_density / dt_h if energy_density > 0 else 0.0
        end_fraction = storage_kwh / storage_capacity_kwh if storage_capacity_kwh > 1e-9 else 0.0
        tes_temp_end = config.t_tes_min_c + end_fraction * (config.t_tes_max_c - config.t_tes_min_c)

        output["collector"].append(collector_kwh)
        output["solarDirect"].append(solar_direct_kwh)
        output["storageToReg"].append(storage_to_reg_kwh)
        output["tesToReg"].append(tes_to_reg_kwh)
        output["aux"].append(aux_kwh)
        output["flow"].append(actual_flow_m3_h)
        output["loss"].append(loss_kwh)
        output["dump"].append(dump_kwh)
        output["tempStart"].append(tes_temp_start)
        output["tempEnd"].append(tes_temp_end)
        output["storedEnd"].append(storage_kwh)

    output["auxTotal"] = sum(output["aux"])
    output["lossTotal"] = sum(output["loss"])
    output["dumpTotal"] = sum(output["dump"])
    output["collectorTotal"] = sum(output["collector"])
    output["tesToRegTotal"] = sum(output["tesToReg"])
    output["maxActualFlow"] = max(output["flow"], default=0.0)
    output["storageCapacityKWh"] = storage_capacity_kwh
    output["tankUA"] = tank_ua_w_k
    return output


def simulate_tes_grid(result, config, collector, collector_area_m2, volume_values, flow_values):
    energy_density = tes_energy_density_kwh_m3(config)
    volumes, flows = np.meshgrid(
        np.asarray(volume_values, dtype=float),
        np.asarray(flow_values, dtype=float),
        indexing="ij",
    )
    volumes = volumes.ravel()
    flows = flows.ravel()
    capacities = volumes * energy_density
    tank_ua = np.asarray([tes_heat_loss_ua_w_k(volume, config) for volume in volumes])
    initial_fraction = np.clip(
        (config.t_tes_init_c - config.t_tes_min_c)
        / max(config.t_tes_max_c - config.t_tes_min_c, 1e-9),
        0,
        1,
    )
    stored = capacities * initial_fraction
    aux_total = np.zeros_like(stored)
    loss_total = np.zeros_like(stored)
    dump_total = np.zeros_like(stored)
    collector_total = np.zeros_like(stored)
    tes_to_reg_total = np.zeros_like(stored)
    max_actual_flow = np.zeros_like(stored)
    delta_t = config.t_tes_max_c - config.t_tes_min_c

    loads = result["REG_HX_HEAT_NEED_kWh"].fillna(0).clip(lower=0).to_numpy(dtype=float)
    time_steps = result["dt_h"].fillna(1).clip(lower=1e-9).to_numpy(dtype=float)
    ambient = result["Ta_degC"].fillna(config.t_tes_min_c).to_numpy(dtype=float)
    irradiance = result["GT_COLLECTOR_W_m2"].fillna(0).clip(lower=0).to_numpy(dtype=float)

    for regen_kwh, dt_h, ambient_c, irradiance_w_m2 in zip(loads, time_steps, ambient, irradiance):
        fill_fraction = np.divide(stored, capacities, out=np.zeros_like(stored), where=capacities > 1e-9)
        tes_temp = config.t_tes_min_c + fill_fraction * delta_t
        if collector.collector_type == "evacuated_tube":
            if irradiance_w_m2 <= 1:
                useful_w_m2 = np.zeros_like(stored)
            else:
                collector_delta_t = np.maximum(tes_temp - ambient_c, 0)
                efficiency = collector.eta0_evacuated
                efficiency -= collector.a1_evacuated * collector_delta_t / irradiance_w_m2
                efficiency -= collector.a2_evacuated * collector_delta_t**2 / irradiance_w_m2
                useful_w_m2 = irradiance_w_m2 * np.maximum(efficiency, 0)
        else:
            absorbed_w_m2 = collector.tau_alpha * irradiance_w_m2
            useful_w_m2 = collector.fr * (absorbed_w_m2 - collector.ul_w_m2k * (tes_temp - ambient_c))
            useful_w_m2 = np.maximum(useful_w_m2, 0) if irradiance_w_m2 > 1 else np.zeros_like(stored)

        collector_kwh = collector_area_m2 * useful_w_m2 * dt_h / 1000
        loss_kwh = np.minimum(
            stored,
            tank_ua * np.maximum(tes_temp - ambient_c, 0) * dt_h / 1000,
        )
        stored -= loss_kwh
        transfer_limit = flows * energy_density * dt_h
        direct = np.minimum(np.minimum(collector_kwh, regen_kwh), transfer_limit)
        remaining_demand = regen_kwh - direct
        remaining_transfer = np.maximum(transfer_limit - direct, 0)
        discharge = np.minimum(np.minimum(stored, remaining_demand), remaining_transfer)
        stored -= discharge
        stored += np.maximum(collector_kwh - direct, 0)
        dump = np.maximum(stored - capacities, 0)
        stored = np.minimum(stored, capacities)
        served = direct + discharge
        aux = np.maximum(regen_kwh - served, 0)
        actual_flow = served / energy_density / dt_h

        aux_total += aux
        loss_total += loss_kwh
        dump_total += dump
        collector_total += collector_kwh
        tes_to_reg_total += served
        max_actual_flow = np.maximum(max_actual_flow, actual_flow)

    return [
        {
            "volume": float(volume),
            "flow": float(flow),
            "storageCapacityKWh": float(capacity),
            "tankUA": float(ua),
            "auxTotal": float(aux),
            "lossTotal": float(loss),
            "dumpTotal": float(dump),
            "collectorTotal": float(collected),
            "tesToRegTotal": float(served),
            "maxActualFlow": float(max_flow),
        }
        for volume, flow, capacity, ua, aux, loss, dump, collected, served, max_flow in zip(
            volumes,
            flows,
            capacities,
            tank_ua,
            aux_total,
            loss_total,
            dump_total,
            collector_total,
            tes_to_reg_total,
            max_actual_flow,
        )
    ]


def apply_tes_dispatch(result, dispatch, design_flow_m3_h):
    adjusted = result.copy()
    adjusted["COLLECTOR_QU_TOTAL_kWh"] = dispatch["collector"]
    adjusted["TES_SOLAR_DIRECT_kWh"] = dispatch["solarDirect"]
    adjusted["TES_STORAGE_TO_REG_kWh"] = dispatch["storageToReg"]
    adjusted["REG_HX_HEAT_FROM_TES_kWh"] = dispatch["tesToReg"]
    adjusted["REG_HX_HEAT_FROM_AUX_kWh"] = dispatch["aux"]
    adjusted["REG_HX_BALANCE_RESIDUAL_kWh"] = adjusted["REG_HX_HEAT_NEED_kWh"] - adjusted["REG_HX_HEAT_FROM_TES_kWh"] - adjusted["REG_HX_HEAT_FROM_AUX_kWh"]
    adjusted["TES_DESIGN_FLOW_m3_h"] = design_flow_m3_h
    adjusted["TES_ACTUAL_FLOW_m3_h"] = dispatch["flow"]
    adjusted["TES_LOSS_SIZED_kWh"] = dispatch["loss"]
    adjusted["TES_DUMP_SIZED_kWh"] = dispatch["dump"]
    adjusted["TES_T_START_SIZED_degC"] = dispatch["tempStart"]
    adjusted["TES_T_SIZED_degC"] = dispatch["tempEnd"]
    adjusted["TES_STORED_END_kWh"] = dispatch["storedEnd"]
    adjusted["AUX_ON"] = adjusted["REG_HX_HEAT_FROM_AUX_kWh"] > 1e-6
    adjusted["REG_ON"] = adjusted["REG_HX_HEAT_NEED_kWh"] > 1e-6
    return adjusted


# [SOLAR] 식(13)~(14). 경사면 일사강도(W/m²), 외기 건구온도(°C), 대표 열매체 온도(°C)로 집열 출력을 구한다.
# [SOLAR] 집열면적을 바꾸어도 단위면적당 출력은 같으므로 한 설계안에 대해 한 번만 계산한다.
def prepare_ideal_monthly_solar(result, config, collector):
    """Area-independent heat flux, prepared once per request (never shared frames)."""
    # [SOLAR] 공급온도와 환수온도의 산술평균으로 집열기 평균 유체온도를 근사한다.
    # [SOLAR] 저장된 시간별 탱크 수온의 평균이 아니다. 집열기 형식별 식과 계수는 solar_ld_engine.py를 참조한다.
    temp = (config.t_tes_min_c + config.t_tes_max_c) / 2
    useful, durations = [], []
    # Do not construct 300-column hourly namedtuples for each area candidate.
    for dt, ambient, irradiance in zip(
        result.get('dt_h', pd.Series(1., index=result.index)),
        result.get('Ta_degC', pd.Series(config.t_tes_min_c, index=result.index)),
        result.get('GT_COLLECTOR_W_m2', pd.Series(0., index=result.index)),
    ):
        durations.append(max(float(dt or 1), 1e-9))
        # [SOLAR] 재현 시 주의. 현행 식은 외기온도가 정확히 0 °C여도 or 연산으로 환수온도를 대입한다.
        power, _, _ = collector_output_w_m2(collector, max(float(irradiance or 0), 0.),
                                           temp, float(ambient or config.t_tes_min_c))
        useful.append(power)
    months = pd.to_datetime(result['time']).dt.to_period('M')
    return (np.asarray(useful), np.asarray(durations),
            result['REG_HX_HEAT_NEED_kWh'].fillna(0).clip(lower=0).to_numpy(dtype=float),
            [(months == month).to_numpy() for month in months.unique()])


# [SOLAR] 월별 무손실 축열 조건. 월 안에서 열의 생산과 사용 순서를 구분하지 않고 다음 달로 이월하지 않는다.
# [SOLAR] 따라서 이 결과로 시간대별 축열조 용량이나 보조열원 출력을 결정할 수 없다.
def simulate_ideal_monthly_tes(result, config, collector, collector_area_m2, *, _prepared=None):
    """Dispatch solar heat with an ideal, lossless TES independently in each month.

    The phase-1 sizing model intentionally ignores tank capacity, charge/discharge
    flow and standing losses. Solar collected within a calendar month may serve
    any regeneration load in that same month, but is not carried between months.
    """
    area = max(float(collector_area_m2), 0.0)
    useful, durations, loads, month_masks = _prepared if _prepared is not None else prepare_ideal_monthly_solar(result, config, collector)
    # [SOLAR] 집열면적(m²) × 단위면적당 집열 출력(W/m²) × 시간 간격(h) ÷ 1,000 = 시간별 집열량(kWh).
    production = np.maximum(area * useful * durations / 1000, 0.)
    served = np.zeros(len(result), dtype=float)
    dump = np.zeros(len(result), dtype=float)

    for mask in month_masks:
        monthly_load = float(loads[mask].sum())
        monthly_production = float(production[mask].sum())
        # [SOLAR] 집열량이 수요를 넘으면 그 달의 사용량은 수요까지만 인정한다.
        # [SOLAR] 아래 시간별 배분은 월 합계를 보존하기 위한 비례 배분이다.
        monthly_used = min(monthly_load, monthly_production)
        if monthly_load > 0:
            served[mask] = loads[mask] * (monthly_used / monthly_load)
        if monthly_production > 0:
            dump[mask] = production[mask] * ((monthly_production - monthly_used) / monthly_production)

    aux = np.maximum(loads - served, 0.0)
    zero = np.zeros(len(result), dtype=float)
    supply_temp = np.full(len(result), config.t_tes_max_c, dtype=float)
    return_temp = np.full(len(result), config.t_tes_min_c, dtype=float)
    output = {
        "collector": production.tolist(),
        "solarDirect": zero.tolist(),
        "storageToReg": served.tolist(),
        "tesToReg": served.tolist(),
        "aux": aux.tolist(),
        "flow": zero.tolist(),
        "loss": zero.tolist(),
        "dump": dump.tolist(),
        "tempStart": supply_temp.tolist(),
        "tempEnd": return_temp.tolist(),
        "storedEnd": zero.tolist(),
        "auxTotal": float(aux.sum()),
        "lossTotal": 0.0,
        "dumpTotal": float(dump.sum()),
        "collectorTotal": float(production.sum()),
        "tesToRegTotal": float(served.sum()),
        "maxActualFlow": 0.0,
        "storageCapacityKWh": 0.0,
        "tankUA": 0.0,
    }
    return output


def values_for_range(min_value, max_value, step, fixed=False):
    if fixed:
        return [float(min_value)]
    lo = min(float(min_value), float(max_value))
    hi = max(float(min_value), float(max_value))
    if abs(hi - lo) < 1e-9:
        return [lo]
    count = max(1, int(round((hi - lo) / step)))
    return [round(lo + (hi - lo) * idx / count, 3) for idx in range(count + 1)]


def initial_collector_area_candidates(min_value, max_value, fixed=False):
    if fixed:
        return [float(min_value)]
    lo = min(float(min_value), float(max_value))
    hi = max(float(min_value), float(max_value))
    span = hi - lo
    if span < 1e-9:
        return [lo]
    count = int(np.clip(math.ceil(span / 250) + 1, 9, 17))
    return np.round(np.linspace(lo, hi, count), 3).tolist()


def refined_collector_area_candidates(initial_values, preferred_areas):
    if len(initial_values) < 2:
        return []
    lo, hi = min(initial_values), max(initial_values)
    coarse_step = (hi - lo) / (len(initial_values) - 1)
    offsets = (-coarse_step / 2, -coarse_step / 4, coarse_step / 4, coarse_step / 2)
    existing = set(initial_values)
    refined = {
        round(np.clip(center + offset, lo, hi), 3)
        for center in preferred_areas
        for offset in offsets
    }
    return sorted(refined - existing)


def derived_tes_candidates(result, config, payload):
    energy_density = tes_energy_density_kwh_m3(config)
    margin = max(to_number(payload, "tesDesignMargin", 15), 0) / 100
    dated_load = pd.DataFrame(
        {
            "date": pd.to_datetime(result["time"]).dt.date,
            "load": result["REG_HX_HEAT_NEED_kWh"].fillna(0).clip(lower=0),
        }
    )
    daily_load = dated_load.groupby("date")["load"].sum()
    max_daily_load_kwh = float(daily_load.max()) if not daily_load.empty else 0.0
    peak_power_kw = float(
        (result["REG_HX_HEAT_NEED_kWh"].fillna(0) / result["dt_h"].clip(lower=1e-9)).max()
    )
    volume_upper_m3 = max(max_daily_load_kwh * (1 + margin) / max(energy_density, 1e-9), 0.2)
    flow_upper_m3_h = max(peak_power_kw / max(energy_density, 1e-9), 0.05)

    volume_candidates = np.square(np.linspace(0, math.sqrt(volume_upper_m3), 10))
    flow_candidates = np.square(np.linspace(0, math.sqrt(flow_upper_m3_h), 10))
    volume_candidates = np.unique(np.round(volume_candidates, 3)).tolist()
    flow_candidates = np.unique(np.round(flow_candidates, 3)).tolist()
    return volume_candidates, flow_candidates, energy_density


def pareto_front(candidates):
    objective_keys = ("auxEnergy", "collectorArea", "tesVolume", "tesDesignFlow", "tesDump")
    front = []
    for index, candidate in enumerate(candidates):
        values = [candidate["best"][key] for key in objective_keys]
        dominated = False
        for other_index, other in enumerate(candidates):
            if index == other_index:
                continue
            other_values = [other["best"][key] for key in objective_keys]
            if all(a <= b + 1e-9 for a, b in zip(other_values, values)) and any(
                a < b - 1e-9 for a, b in zip(other_values, values)
            ):
                dominated = True
                break
        if not dominated:
            front.append(candidate)

    for key in objective_keys:
        values = [item["best"][key] for item in front]
        low, high = min(values), max(values)
        span = high - low
        for item in front:
            item["best"][f"normalized_{key}"] = (item["best"][key] - low) / span if span > 1e-9 else 0.0

    for item in front:
        normalized = [item["best"][f"normalized_{key}"] for key in objective_keys]
        item["best"]["score"] = clean_value(math.sqrt(sum(value**2 for value in normalized)))
        item["best"]["pareto"] = True
    return sorted(front, key=lambda item: item["best"]["score"])


def optimize_tes_design(base_result, payload, base_collector, base_config):
    collector_min = to_number(payload, "collectorMin", base_collector.area_m2)
    collector_max = to_number(payload, "collectorMax", base_collector.area_m2)
    collector_values = initial_collector_area_candidates(
        collector_min,
        collector_max,
        fixed=payload.get("collectorMode") == "fixed",
    )
    supply_temp = to_number(payload, "tesSupplyTemp", base_config.t_tes_max_c)
    return_temp = to_number(payload, "tesReturnTemp", base_config.t_tes_min_c)
    available_area = max(
        to_number(payload, "buildingArea", 0)
        + (
            to_number(payload, "parkingArea", 0)
            * float(np.clip(to_number(payload, "parkingCollectorCoverage", 35), 0, 100))
            / 100
            if payload.get("mallParking") == "yes"
            else 0
        ),
        0,
    )
    if supply_temp <= return_temp:
        raise ValueError("TES 공급수온도는 환수온도보다 높아야 합니다.")
    candidate_config = replace(base_config, t_tes_min_c=return_temp, t_tes_max_c=supply_temp)
    volume_values, flow_values, energy_density = derived_tes_candidates(base_result, candidate_config, payload)
    candidates = []
    reg_need = float(base_result["REG_HX_HEAT_NEED_kWh"].sum(skipna=True))
    refinement_parents = []
    refined_parent_by_area = {}

    def evaluate_areas(area_values, search_stage, parent_by_area=None):
        for area in area_values:
            grid_results = simulate_tes_grid(
                base_result,
                candidate_config,
                base_collector,
                area,
                volume_values,
                flow_values,
            )
            for trial in grid_results:
                tes_to_reg = trial["tesToRegTotal"]
                aux = trial["auxTotal"]
                coverage = area / available_area if available_area > 0 else 0
                candidates.append(
                    {
                        "best": {
                            "collectorArea": clean_value(area),
                            "searchStage": search_stage,
                            "parentCollectorArea": clean_value((parent_by_area or {}).get(area)) if parent_by_area else None,
                            "tesVolume": clean_value(trial["volume"]),
                            "tesStorageEnergy": clean_value(trial["storageCapacityKWh"]),
                            "tesHeatLossUA": clean_value(trial["tankUA"]),
                            "tesInsulationK": candidate_config.tes_insulation_k_w_mk,
                            "tesKWhPerM3": clean_value(energy_density),
                            "tesSizingMethod": "Two-stage adaptive hourly TES + Pareto closest-to-utopia",
                            "tesDesignFlow": clean_value(trial["flow"]),
                            "tesMaxFlow": clean_value(trial["maxActualFlow"]),
                            "tesLoss": clean_value(trial["lossTotal"]),
                            "tesDump": clean_value(trial["dumpTotal"]),
                            "collectorUsefulEnergy": clean_value(trial["collectorTotal"]),
                            "solutionConcentration": base_config.xi_tank_init * 100,
                            "lgRatio": base_config.lg_ratio_abs,
                            "absSolutionTemp": base_config.t_abs_in_target_c,
                            "regenTemp": base_config.t_reg_in_target_c,
                            "solarShare": tes_to_reg / reg_need if reg_need > 0 else 0,
                            "collectorCoverage": clean_value(coverage),
                            "availableCollectorArea": clean_value(available_area),
                            "auxEnergy": clean_value(aux),
                            "regenNeed": clean_value(reg_need),
                            "usefulSolar": clean_value(tes_to_reg),
                            **solar_utilization_metrics(trial["collectorTotal"], tes_to_reg, reg_need),
                        },
                    }
                )

    evaluate_areas(collector_values, "coarse")

    if abs(collector_max - collector_min) > 500 and payload.get("collectorMode") != "fixed":
        preliminary = pareto_front(candidates)
        preferred_areas = []
        for item in preliminary:
            area = item["best"]["collectorArea"]
            if area not in preferred_areas:
                preferred_areas.append(area)
                refinement_parents.append(dict(item["best"]))
            if len(preferred_areas) == 3:
                break
        refined_values = refined_collector_area_candidates(collector_values, preferred_areas)
        refined_parent_by_area = {
            area: min(preferred_areas, key=lambda parent: (abs(area - parent), parent))
            for area in refined_values
        }
        evaluate_areas(refined_values, "refined", refined_parent_by_area)
        collector_values = sorted(set(collector_values + refined_values))

    if not candidates:
        raise ValueError("TES 설계 후보를 만들 수 없습니다. 공급수온도와 환수온도 범위를 확인하세요.")
    optimized = pareto_front(candidates)
    selected = optimized[0]
    selected["best"]["evaluatedCollectorAreas"] = len(collector_values)
    selected["best"]["evaluatedDesignCombinations"] = len(candidates)
    search_hierarchy = []
    for parent in refinement_parents:
        parent_area = parent["collectorArea"]
        child_candidates = [
            {"best": dict(item["best"])}
            for item in candidates
            if item["best"].get("searchStage") == "refined"
            and item["best"].get("parentCollectorArea") == parent_area
        ]
        child_front = pareto_front(child_candidates) if child_candidates else []
        search_hierarchy.append(
            {
                "id": f"collector-{parent_area:g}",
                "parent": parent,
                "children": [item["best"] for item in child_front[:8]],
            }
        )
    selected["best"]["searchHierarchy"] = search_hierarchy
    selected_dispatch = simulate_tes_tank(
        base_result,
        candidate_config,
        base_collector,
        selected["best"]["collectorArea"],
        selected["best"]["tesVolume"],
        selected["best"]["tesDesignFlow"],
    )
    selected["best"]["auxiliaryHours"] = int(sum(value > 1e-6 for value in selected_dispatch["aux"]))
    selected["result"] = apply_tes_dispatch(
        base_result,
        selected_dispatch,
        selected["best"]["tesDesignFlow"],
    )
    return optimized


# [SOLAR] 먼저 각 재생기 공급온도의 최소 집열면적을 계산한다. 온도 간 비교는 regional_temperature.py에서 수행한다.
def calculate_collector_area_sweep(base_result, payload, base_collector, base_config, *, _prepared=None):
    """Find minimum collector area with an ideal monthly TES assumption."""
    supply_temp = to_number(payload, "tesSupplyTemp", base_config.t_tes_max_c)
    return_temp = to_number(payload, "tesReturnTemp", base_config.t_tes_min_c)
    # [SOLAR] 사용자 목표값(%)을 0~1의 비율로 환산한다. 건물과 추가 설치공간은 비교용 정보이며 면적 탐색의 상한으로 쓰지 않는다.
    target_share = np.clip(to_number(payload, "targetSolarShare", 50) / 100, 0.01, 1.0)
    available_area = max(
        to_number(payload, "buildingArea", 0)
        + (
            to_number(payload, "parkingArea", 0)
            * float(np.clip(to_number(payload, "parkingCollectorCoverage", 35), 0, 100))
            / 100
            if payload.get("mallParking") == "yes"
            else 0
        ),
        0,
    )
    if supply_temp <= return_temp:
        raise ValueError("TES 공급수온도는 환수온도보다 높아야 합니다.")

    candidate_config = replace(base_config, t_tes_min_c=return_temp, t_tes_max_c=supply_temp)
    prepared = _prepared if _prepared is not None else prepare_ideal_monthly_solar(base_result, candidate_config, base_collector)
    reg_need = float(base_result["REG_HX_HEAT_NEED_kWh"].sum(skipna=True))
    area_designs = []

    # [SOLAR] solar_share는 연간 합계로 구한 비율이다. 목표 달성 여부는 월별 최솟값으로 판정한다.
    def evaluate(area):
        trial = simulate_ideal_monthly_tes(
            base_result, candidate_config, base_collector, area, _prepared=prepared
        )
        solar_share = trial["tesToRegTotal"] / reg_need if reg_need > 0 else 0.0
        monthly_coverage = monthly_coverage_metrics(base_result, trial["tesToReg"])
        return {
                "best": {
                    "collectorArea": clean_value(area),
                    "tesVolume": None,
                    "tesStorageEnergy": None,
                    "tesHeatLossUA": 0.0,
                    "tesKWhPerM3": None,
                    "tesSizingMethod": "Ideal lossless monthly TES buffer (phase-1 assumption)",
                    "tesDesignFlow": None,
                    "tesMaxFlow": None,
                    "tesLoss": 0.0,
                    "tesDump": clean_value(trial["dumpTotal"]),
                    "collectorUsefulEnergy": clean_value(trial["collectorTotal"]),
                    "solutionConcentration": base_config.xi_tank_init * 100,
                    "lgRatio": base_config.lg_ratio_abs,
                    "absSolutionTemp": base_config.t_abs_in_target_c,
                    "regenTemp": base_config.t_reg_in_target_c,
                    "solarShare": clean_value(solar_share),
                    "collectorCoverage": clean_value(solar_share),
                    "availableCollectorArea": clean_value(available_area),
                    "auxEnergy": clean_value(trial["auxTotal"]),
                    "regenNeed": clean_value(reg_need),
                    "usefulSolar": clean_value(trial["tesToRegTotal"]),
                    "targetSolarShare": clean_value(target_share),
                    "targetAchieved": bool(
                        monthly_coverage["monthlyMinimumCoverage"] + 1e-9 >= target_share
                    ),
                    **monthly_coverage,
                    **solar_utilization_metrics(
                        trial["collectorTotal"], trial["tesToRegTotal"], reg_need
                    ),
                },
                "dispatch": trial,
            }

    low = 0.0
    high = 10.0
    high_trial = evaluate(high)
    # [SOLAR] 10 m²에서 시작해 목표를 만족할 때까지 면적을 두 배씩 늘린다. 계산상 안전 상한은 부지 면적과 무관하다.
    automatic_safety_cap_m2 = 10_000_000.0
    while not high_trial["best"]["targetAchieved"] and high < automatic_safety_cap_m2:
        low = high
        high = min(high * 2, automatic_safety_cap_m2)
        high_trial = evaluate(high)

    if high_trial["best"]["targetAchieved"]:
        # [SOLAR] 목표를 만족하는 쪽을 상한으로 유지한 채 이분 탐색한다. 탐색 구간의 단위는 m²이다.
        while high - low > 0.1:
            mid = (low + high) / 2
            trial = evaluate(mid)
            if trial["best"]["targetAchieved"]:
                high = mid
                high_trial = trial
            else:
                low = mid
        # [SOLAR] 소수 첫째 자리로 올림한 면적에서 목표값을 다시 확인한다. 1e-9는 부동소수점 오차를 고려한 값이다.
        selected_area = 0.0 if reg_need <= 1e-9 else math.ceil(high * 10 - 1e-9) / 10
        selected = evaluate(selected_area)
        display_upper = max(selected_area * 1.25, 10.0)
    else:
        selected_area = high
        selected = high_trial
        display_upper = high

    display_areas = np.linspace(0, display_upper, 9).tolist()
    display_areas.append(selected_area)
    area_designs = [
        evaluate(area)
        for area in sorted(set(round(value, 3) for value in display_areas))
    ]

    if not area_designs:
        raise ValueError("집열기 면적별 계산 결과를 만들 수 없습니다. 입력 범위를 확인하세요.")
    area_designs.sort(key=lambda item: item["best"]["collectorArea"])
    selected["best"]["evaluatedCollectorAreas"] = len(area_designs)
    selected["best"]["evaluatedDesignCombinations"] = len(area_designs)
    selected_dispatch = selected.pop("dispatch")
    selected["best"]["auxiliaryHours"] = int(sum(value > 1e-6 for value in selected_dispatch["aux"]))
    selected["result"] = apply_tes_dispatch(base_result, selected_dispatch, 0.0)
    for item in area_designs:
        item.pop("dispatch", None)
    return selected, area_designs


def build_weather_preview_from_file(weather_file, source_label, months=tuple(range(1, 13))):
    config = SystemConfig(sim_months=tuple(months))
    collector = WeatherCollectorConfig.for_type("evacuated_tube")
    weather = prepare_weather(weather_file, collector, config)
    n_days = max(weather["time"].dt.date.nunique(), 1)
    grouped = weather.assign(month=weather["time"].dt.month).groupby("month", as_index=False).agg(
        temp=("Ta_degC", "mean"),
        humidity=("RH_pct", "mean"),
        solar=("IT_COLLECTOR_Wh_m2", "sum"),
    )
    points = [
        {
            "month": f"{int(row.month)}월",
            "temp": clean_value(row.temp),
            "humidity": clean_value(row.humidity),
            "solar": clean_value(row.solar / 1000),
        }
        for row in grouped.itertuples(index=False)
    ]
    return {
        "source": source_label,
        "points": points,
        "representative": {
            "outdoorTemp": clean_value(weather["Ta_degC"].mean()),
            "humidity": clean_value(weather["RH_pct"].mean()),
            "irradiance": clean_value(weather["IT_COLLECTOR_Wh_m2"].sum() / 1000 / n_days),
        },
    }


def weather_preview(payload):
    weather_file = resolve_weather_file(payload)
    months = selected_simulation_months(payload)
    dataset = str(payload.get("weatherDataset", ""))
    dataset_labels = {
        "seoul_epw": "서울 TMYx EPW · 2011-2025",
        "daejeon_tmyx": "대전 TMYx EPW · 2011-2025",
        "busan_tmyx": "부산 TMYx EPW · 2011-2025",
        "gwangju_tmyx": "광주 TMYx EPW · 2011-2025",
        "daegu_tmyx": "대구 TMYx EPW · 2011-2025",
        "incheon_tmyx": "인천 TMYx EPW · 2011-2025",
        "ulsan_tmyx": "울산 TMYx EPW · 2011-2025",
        "jeju_tmyx": "제주 TMYx EPW · 2011-2025",
        "manila_tmy": "마닐라 TMYx EPW · 2011-2025",
        "hanoi_tmyx": "하노이 TMYx EPW · 2011-2025",
        "houston_tmyx": "휴스턴 TMYx EPW · 2011-2025",
        "shanghai_tmyx": "상하이 TMYx EPW · 2011-2025",
        "berlin_tmyx": "베를린 TMYx EPW · 2011-2025",
    }
    dataset_label = "사용자 업로드" if dataset.startswith("uploaded:") else dataset_labels.get(dataset, "표준 기상 데이터")
    return build_weather_preview_from_file(weather_file, f"{dataset_label} · {period_label(months)}", months)


def upload_weather(headers, body):
    original_name, data = parse_multipart_file(headers, body)
    if not data:
        raise ValueError("빈 파일은 업로드할 수 없습니다.")

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = safe_filename(original_name)
    target = UPLOAD_DIR / filename
    counter = 2
    while target.exists():
        filename = f"{Path(filename).stem}_{counter}{Path(filename).suffix}"
        target = UPLOAD_DIR / filename
        counter += 1
    target.write_bytes(data)

    dataset_id = f"uploaded:{filename}"
    try:
        preview = build_weather_preview_from_file(target, "사용자 업로드 · 연간 전체")
        return {
            "datasetId": dataset_id,
            "filename": filename,
            "label": original_name,
            "supported": True,
            "representative": preview["representative"],
            "message": f"{original_name} 업로드 완료. 기상 추세와 계산에 연결했습니다.",
        }
    except Exception as exc:
        return {
            "datasetId": dataset_id,
            "filename": filename,
            "label": original_name,
            "supported": False,
            "representative": None,
            "message": f"{original_name} 파일은 저장했습니다. 현재 미리보기/계산 파서는 ASOS 탭 형식 우선 지원입니다. ({exc})",
        }


def substep_trace(payload):
    if (payload.get('request') or {}).get('studyProfile'):
        raise ValueError('현재 고정유량 연간 자료의 내부 시간단계 추적값은 게시되지 않았습니다. 이전 모델로 재계산하지 않습니다.')
    require_dong_request(payload)
    if "times" in payload:
        return substep_windows(payload)
    request = payload.get("request")
    if not isinstance(request, dict):
        raise ValueError("기존 계산 조건이 필요합니다. 설계 계산을 다시 실행하세요.")
    stamp = pd.Timestamp(payload.get("time"))
    if pd.isna(stamp):
        raise ValueError("계산 시점을 선택하세요.")
    collector_type, collector, config = build_configs(request)
    load_config = replace(config, reg_flow_control_by_tes=False, t_tes_init_c=config.t_tes_min_c, ua_tes_w_k=0.0)
    result, _ = run_simulation(resolve_weather_file(request), collector_type,
        config=load_config, collector=replace(collector, area_m2=0.0), trace_time=str(stamp))
    row = result.iloc[-1]
    return {
        "time": str(stamp), "durationSeconds": float(row.dt_h * 3600),
        "outdoorTemp": float(row.Ta_degC), "outdoorHumidity": float(row.OA_w_kgkg * 1000),
        "irradiance": float(row.GT_COLLECTOR_W_m2),
        "target": config.target_supply_w_g_kg,
        "upper": config.target_supply_w_g_kg + config.target_humidity_tolerance_g_kg,
        "floor": config.xi_abs_stop * 100,
        "hourSupplyHumidity": float(row.SUPPLY_AIR_w_kgkg * 1000),
        "designMaxAirRatio": (result.attrs.get("regeneration_design") or {}).get("maxAirRatio"),
        "steps": [{k: clean_value(v) for k, v in step.items()} for step in result.attrs["substep_trace"]],
    }


def substep_windows(payload):
    require_dong_request(payload)
    request = payload.get("request")
    if not isinstance(request, dict) or not payload.get("times"):
        raise ValueError("계산 조건과 선택 시점이 필요합니다.")
    stamps = sorted(set(pd.Timestamp(t) for t in payload["times"]))
    if any(pd.isna(t) for t in stamps):
        raise ValueError("유효하지 않은 시점입니다.")
    kind, collector, config = build_configs(request)
    config = replace(config, reg_flow_control_by_tes=False, t_tes_init_c=config.t_tes_min_c, ua_tes_w_k=0.)
    collector = replace(collector, area_m2=0.)
    path = resolve_weather_file(request)
    weather = prepare_weather(path, collector, config)
    available = set(weather.time)
    if any(t not in available for t in stamps):
        raise ValueError("선택 시점이 분석 기간에 없습니다.")
    windows = []
    for t in stamps:
        start, end = t-pd.Timedelta(minutes=30), t+pd.Timedelta(minutes=90)
        if windows and start <= windows[-1][1]:
            windows[-1][1] = max(end, windows[-1][1])
        else:
            windows.append([start, end])
    hours = [t for t in weather.time if any(t < b and t+pd.Timedelta(hours=1) > a for a,b in windows)]
    result, _ = run_simulation(path, kind, config=config, collector=collector, trace_times=hours)
    traces = []
    for a,b in windows:
        steps = [dict(s) for s in result.attrs["substep_trace"] if a <= pd.Timestamp(s["time"]) < b]
        if not steps:
            continue
        start = pd.Timestamp(steps[0]["time"])
        end = pd.Timestamp(steps[-1]["time"])+pd.Timedelta(seconds=steps[-1]["durationSeconds"])
        for s in steps:
            s["startSeconds"] = (pd.Timestamp(s["time"])-start).total_seconds()
            s["endSeconds"] = s["startSeconds"]+s["durationSeconds"]
        duration = sum(s["durationSeconds"] for s in steps)
        traces.append(dict(time=str(start), endTime=str(end), durationSeconds=duration,
            clipped=start>a or end<b, outdoorTemp=steps[0]["outdoorTemp"],
            outdoorHumidity=steps[0]["outdoorHumidity"], irradiance=steps[0]["irradiance"],
            target=config.target_supply_w_g_kg, upper=config.target_supply_w_g_kg+config.target_humidity_tolerance_g_kg,
            floor=config.xi_abs_stop*100,
            hourSupplyHumidity=sum(s["supplyHumidity"]*s["durationSeconds"] for s in steps)/duration,
            designMaxAirRatio=(result.attrs.get("regeneration_design") or {}).get("maxAirRatio"),
            steps=steps))
    return {"traces": traces}


def _legacy_annual_load(payload):
    require_dong_request(payload)
    automatic_design = None
    if payload.get('regenSizingMode') == 'annual-auto':
        from backend.automatic_regenerator_design import published_designs, TRANSFER_SOURCE
        designs=published_designs(payload)
        selected=next((c for c in designs['cases'] if c['ntu']==payload.get('dongNTU') and c['selectable']),None)
        if selected is None:
            raise ValueError('이 NTU 시나리오는 자동 설계의 연간 합격 기준을 충족하지 못했습니다.')
        automatic_design = selected
        # Never trust an installed count from the client in automatic mode.
        payload=dict(payload,regenInstalledModules=selected['installedModules'],dongTransferSource=TRANSFER_SOURCE)
    collector_type, collector, config = build_configs(payload)
    weather_file = resolve_weather_file(payload)
    load_config = replace(
        config,
        reg_flow_control_by_tes=False,
        t_tes_init_c=config.t_tes_min_c,
        ua_tes_w_k=0.0,
    )
    load_collector = replace(collector, area_m2=0.0)
    cache_key = load_cache_signature(weather_file, collector_type, load_config, load_collector)
    cached_load = read_snapshot(cache_key)
    if cached_load is not None:
        result, summary = cached_load
    else:
        if os.environ.get("VERCEL"):
            raise ValueError(
                "이 입력과 정확히 일치하는 연간 검토 결과가 없습니다. 운영 서버의 실행시간 제한 때문에 "
                "다른 입력의 결과로 대체하지 않습니다. 서울·마닐라 / 중형 오피스 / 기본 운전조건 / "
                "자동 대수 산정의 연간 검증 시나리오를 확인하거나, "
                "변경한 입력은 로컬에서 전체 계산·검토 후 게시해 주세요."
            )
        result, summary = run_simulation(
            weather_file,
            collector_type,
            config=load_config,
            collector=load_collector,
        )
    return payload, collector, config, result, summary, cache_key, cached_load, automatic_design


def simulate(payload):
    from backend.solar_result_cache import cached_result, remember_result
    key, cached = cached_result(payload)
    if cached is not None:
        return cached
    response = _simulate_uncached(payload)
    return remember_result(key, response)


# [SOLAR] 웹 요청의 연결 지점. 연간 제습·재생 해석 결과를 읽은 뒤 해당 집열기와 열매체 조건으로 월별 열수지를 계산한다.
# [SOLAR] 시간별 재생열 수요는 REG_HX_HEAT_NEED_kWh 열을 통해 전달된다.
def _simulate_uncached(payload):
    fixed_flow_study = payload.get('studyProfile') is not None
    if fixed_flow_study:
        from backend.dong_solar_bridge import load_for_solar
        _, collector, config, result, summary, study_record = load_for_solar(payload)
        cache_key = study_record['inputKey']
        cached_load = (result, summary)
        automatic_design = None
    else:
        payload, collector, config, result, summary, cache_key, cached_load, automatic_design = _legacy_annual_load(payload)
    base_result = result
    solar_config = replace(config, t_tes_min_c=to_number(payload, 'tesReturnTemp', config.t_tes_min_c),
                           t_tes_max_c=to_number(payload, 'tesSupplyTemp', config.t_tes_max_c))
    prepared_solar = prepare_ideal_monthly_solar(base_result, solar_config, collector)
    best_case, area_designs = calculate_collector_area_sweep(base_result, payload, collector, config, _prepared=prepared_solar)
    result = best_case["result"]
    best = best_case["best"]
    row = summary.iloc[0].to_dict()
    reg_need = float(result["REG_HX_HEAT_NEED_kWh"].sum(skipna=True))
    tes_to_reg = float(result["REG_HX_HEAT_FROM_TES_kWh"].sum(skipna=True))
    aux = float(result["REG_HX_HEAT_FROM_AUX_kWh"].sum(skipna=True))
    row["REG_HX_NEED_total_kWh"] = reg_need
    row["TES_TO_REG_total_kWh"] = tes_to_reg
    row["AUX_TO_REG_total_kWh"] = aux
    row["AUX_ON_hours"] = int(result["AUX_ON"].sum())
    dehumidification = dehumidification_metrics(result)
    row["TARGET_DEHUMIDIFICATION_total_kg"] = dehumidification["targetDehumidification"]
    row["ACTUAL_DEHUMIDIFICATION_total_kg"] = dehumidification["actualDehumidification"]
    row["DEHUMIDIFICATION_ACHIEVEMENT"] = dehumidification["dehumidificationAchievement"]
    target_unmet_hours = float(row.get("TARGET_HUMIDITY_UNMET_hours", 0) or 0)
    solar_share = tes_to_reg / reg_need if reg_need > 0 else 0
    warnings = [] if fixed_flow_study else empirical_warnings(payload)
    if fixed_flow_study:
        warnings.extend([
            '재생부는 Dong 교차류 수치해석(30×30), 모듈당 공기·용액 각각 0.05016375 kg/s, L/G 1.0, 입력 용액온도 고정 조건입니다. 설치 대수는 연간 고정하고 가동 대수·시간 비율로 부하를 맞춥니다.',
            'NTU 0.155187은 Fig.10 기반 추정값이며 실측값이나 논문에 공개된 확정 설계값이 아닙니다. 최소 설치 대수·격자 독립성·실장 성능은 보장하지 않습니다.',
            '집열기 면적은 Dong 재생열 부하와 시간별 집열량을 연결해, 부하가 있는 모든 달의 목표 재생열 커버율을 만족하도록 초기 산정합니다.',
            'TES는 같은 달 안에서 손실·용량·충방전 제한 없이 열을 이용하는 이상적 가정입니다. 월간 이월은 없으며 실제 TES 크기·시간별 열 자립·열교환기 접근온도는 검증하지 않습니다. 부족열은 보조열원으로 공급합니다.',
        ])
        if config.t_tes_max_c <= config.t_reg_in_target_c:
            warnings.append('TES 공급 온도가 재생 공급 용액 온도 이하입니다. 표시 커버율은 이상적 에너지량 기준이며 실제 온도 구동력을 보장하지 않습니다. 실제 설계에는 더 높은 열원 온도 또는 추가 승온이 필요합니다.')
    if automatic_design is not None:
        warnings.append('설치 대수는 연간 기상·모듈 성능에서 자동 산정한 15×15 격자 추정 후보입니다. 전역 최소 대수·격자 수렴·실제 장치 성능을 확정한 결과가 아닙니다.')
        if automatic_design.get('numericalWarning'):
            warnings.append(automatic_design['numericalWarning'])
    if config.reg_model == "dong-numerical":
        if not fixed_flow_study:
            warnings.append(f"우리 시스템의 장치 조건에 Dong 교차류 보존식(Le=1)을 적용했습니다. 설정 L/G={config.reg_fixed_lg:g}, 용액온도 {config.reg_temp_min_c:g}~{config.reg_temp_max_c:g}°C를 사용하며 Dong 실험장치의 유량·온도·NTU를 강제하지 않습니다.")
            warnings.append("전달계수는 명시적으로 입력한 시스템 Km·유효 접촉면적 또는 기준 NTU입니다. 현재 입력 방식은 Km×면적 일정 가정이며, 다른 유량·온도에서의 전달계수 변화를 자동 추정하지 않습니다. 논문 그림 보정값은 운영 계산에 사용하지 않습니다.")
        if config.reg_installed_modules is not None and not fixed_flow_study:
            warnings.append(f"추정 시나리오: 설치 {config.reg_installed_modules}대를 연간 고정합니다. 허용 구간 내 공기유량 3수준과 공급온도 3수준(자동 모드)을 탐색합니다. 가동 대수와 가동률은 별개이며, 팬·펌프·가열 에너지 최적화나 실장 성능 검증 결과가 아닙니다.")
        warnings.append(f"공통 용액 물성은 Pátek–Klomfar 기반이며, 탱크 주변은 {config.solution_tank_ambient_c:g}°C의 일정한 실내 조건으로 가정했습니다. 실제 열원·냉각기 용량과 결정화 안전성은 별도 검증이 필요합니다.")
        warnings.append("급기 습도 미충족 시간은 시간별 평균 급기 상태로 판정합니다. 부분시간의 농도 보호 정지·재생 용량 부족은 별도로 적산하므로, 습도 미충족 0 h가 모든 순간의 목표 충족을 뜻하지 않습니다.")
        warnings.append("유지한 Park 제습 모델의 기존 유효도 보정 규칙과 제습·재생 평형물성 차이는 추가 원문·실험 검증이 남아 있습니다. 현재 결과를 실제 장치 성능 검증으로 사용하지 마세요.")
        rejected = int(result.attrs.get('regenerator_rejected_candidates',0))
        if rejected:
            warnings.append(f"Dong 증기 단상 모델에서 과포화가 발생한 운전 후보 {rejected}개를 제외했습니다. 가능한 온도를 재선정하며, 유효 후보가 없으면 재생 정지·용량 부족으로 기록합니다. 이는 시간 수가 아닌 후보 계산 횟수입니다.")
    capacity_hours = float(result["REG_CAPACITY_DEFICIT_HOURS"].sum())
    target_capacity_hours = float(result["REG_TARGET_CAPACITY_DEFICIT_HOURS"].sum())
    protection_hours = float(result["ABS_PROTECTION_HOURS"].sum())
    if capacity_hours > 0:
        warnings.append(
            f"설치된 재생부의 허용 운전조건에서 흡수량 및 농도 회복 요구량을 "
            f"감당하지 못한 시간이 {capacity_hours:.2f} h입니다. 운전 중 설치 대수를 초과해 늘리지 않습니다."
        )
    if protection_hours > 0:
        warnings.append(f"LiCl 36.4% 보호하한을 지키기 위한 제습 정지시간은 {protection_hours:.2f} h입니다.")
    if target_capacity_hours > 0:
        warnings.append(f"목표농도 {config.xi_target * 100:.2f}%에서의 재생 용량이 실제 흡수량보다 작은 시간은 {target_capacity_hours:.2f} h입니다.")
    row["REG_CAPACITY_DEFICIT_hours"] = capacity_hours
    row["REG_TARGET_CAPACITY_DEFICIT_hours"] = target_capacity_hours
    row["REG_ACTUAL_RUNTIME_hours"] = float((result["REG_DUTY_FRACTION"] * result["dt_h"]).sum())
    row["ABS_PROTECTION_hours"] = protection_hours
    row["LD_CONTROL_VERSION"] = "concentration-feedforward-v1"
    if target_unmet_hours > 0:
        lg_control_text = (
            f"L/G를 {config.lg_ratio_min:.2f}~{config.lg_ratio_max:.2f}에서 자동제어"
            if config.lg_auto_control
            else f"L/G를 {config.lg_ratio_abs:.2f}로 고정"
        )
        if config.reg_temp_auto_control:
            warnings.append(
                f"{lg_control_text}하고 재생부 용액온도를 "
                f"{config.reg_temp_min_c:.1f}~{config.reg_temp_max_c:.1f} °C에서 자동제어했지만, "
                f"목표 급기 절대습도 미충족 시간이 {target_unmet_hours} h입니다. "
                "제습부 자체 성능, 농도 보호 및 재생 용량 제한을 함께 확인해야 합니다."
            )
        else:
            warnings.append(
                f"{lg_control_text}하고 재생부 용액온도 {config.t_reg_in_target_c:.1f} °C 고정조건에서 "
                f"목표 급기 절대습도 미충족 시간이 {target_unmet_hours} h입니다."
            )
    monthly_candidate_cache = {}
    regen_design = {key.removeprefix("REG_DESIGN_"): clean_value(value)
                    for key,value in row.items() if key.startswith("REG_DESIGN_")}
    if payload.get('regenSizingMode') == 'annual-auto':
        regen_design['sizingMode']='annual-verified-auto'
    if regen_design.get("limited"):
        warnings.append("허용 용액온도·농도에서 재생이 불가능한 외기조건이 있습니다. 풍량 증설만으로 해결되지 않으며 결과를 목표 충족으로 간주하지 마세요.")

    def candidate_with_monthly(candidate):
        cache_key = candidate["collectorArea"]
        if cache_key not in monthly_candidate_cache:
            dispatch = simulate_ideal_monthly_tes(
                base_result, solar_config, collector, candidate["collectorArea"], _prepared=prepared_solar
            )
            candidate_result = apply_tes_dispatch(
                base_result, dispatch, 0.0
            )
            candidate_reg_need = float(candidate_result["REG_HX_HEAT_NEED_kWh"].sum(skipna=True))
            candidate_solar = float(candidate_result["REG_HX_HEAT_FROM_TES_kWh"].sum(skipna=True))
            candidate_aux = float(candidate_result["REG_HX_HEAT_FROM_AUX_kWh"].sum(skipna=True))
            monthly_candidate_cache[cache_key] = {
                "regenNeed": clean_value(candidate_reg_need),
                "usefulSolar": clean_value(candidate_solar),
                "auxEnergy": clean_value(candidate_aux),
                "solarShare": clean_value(candidate_solar / candidate_reg_need if candidate_reg_need > 0 else 0),
                **solar_utilization_metrics(
                    dispatch["collectorTotal"], candidate_solar, candidate_reg_need
                ),
                "monthly": monthly_rows(candidate_result),
                **dehumidification_metrics(candidate_result),
            }
        return {
            **candidate,
            **monthly_candidate_cache[cache_key],
            "lgRatio": clean_value(row["LG_ratio_abs"]),
            "lgMode": "auto" if config.lg_auto_control else "fixed",
            "lgRatioMean": clean_value(row["LG_control_mean"]),
            "lgRatioMin": clean_value(row["LG_control_min"]),
            "lgRatioMax": clean_value(row["LG_control_max"]),
            "absorberModules": int(row["ABS_module_count"]),
            "regeneratorModules": int(row["REG_module_count"]),
            "unmetHours": target_unmet_hours,
        }

    display_area_results = [
        candidate_with_monthly(
            {
                **item["best"],
                "absorberModules": int(row["ABS_module_count"]),
                "regeneratorModules": int(row["REG_module_count"]),
                "unmetHours": target_unmet_hours,
            }
        )
        for item in area_designs
    ]

    return {
        "warnings": warnings,
        "regeneratorModel": {
            "name": config.reg_model,
            "provenance": result.attrs.get("regenerator_model_provenance"),
            "calibration": result.attrs.get("regenerator_calibration"),
            "rejectedCandidates": result.attrs.get("regenerator_rejected_candidates", 0),
            "tankAmbientC": config.solution_tank_ambient_c,
            "deviceValidated": False,
            "installedModules": config.reg_installed_modules,
            "sizingMode": "annual-fixed-flow-estimated" if fixed_flow_study else ("annual-verified-auto" if payload.get('regenSizingMode') == 'annual-auto' else "fixed-user-scenario"),
            "controller": "fixed module flows and temperature; staging + time duty" if fixed_flow_study else "fixed-bank; staging + 3 flow levels, then temperature; time-duty below minimum",
            "activeModulesPeak": int(result.REG_ACTIVE_MODULE_COUNT_PEAK.max()),
            "activeModuleOnHours": result.attrs.get('reg_active_module_on_hours',{}),
            "airOnPeakKgS": float(result.REG_AIR_ON_PEAK_kg_s.max()),
            "airHourlyMeanPeakKgS": float(result.REG_AIR_IN_mdot_kg_s.max()),
            "solutionOnPeakKgS": float(result.REG_SOL_ON_PEAK_kg_s.max()),
            "solutionHourlyMeanPeakKgS": float(result.REG_SOL_IN_mdot_kg_s.max()),
            "capacityDeficitHours": capacity_hours,
            "protectionHours": protection_hours,
        },
        "loadCache": {"hit": cached_load is not None, "key": cache_key,
                      "scope": "dong30-fixed-flow-annual" if fixed_flow_study else "versioned-exact-input-annual-ld", "solarSizing": "live"},
        "traceRequest": None if fixed_flow_study else payload,
        "traceUnavailableReason": "이 연간 자료에는 내부 시간단계 추적값이 게시되지 않았습니다. 시간별 결과를 표시하며 이전 모델로 재계산하지 않습니다." if fixed_flow_study else None,
        "summary": {key: clean_value(value) for key, value in row.items()},
        "monthly": monthly_rows(result),
        "solutionConcentrationDrilldown": solution_concentration_drilldown(result),
        "weatherMonthly": monthly_weather_rows(result),
        "weatherHourly": weather_hourly_rows(result),
        "ldFlowHourly": ld_flow_hourly(result),
        "ldPerformance": ld_performance(result),
        "ldUsageHeatmap": ld_usage_heatmap(result, "ABS_ON"),
        "regUsageHeatmap": ld_usage_heatmap(result, "REG_ON"),
        "unmetTrend": unmet_dehumidification_trend(
            result,
            config.target_supply_w_g_kg + config.target_humidity_tolerance_g_kg,
        ),
        "best": {
            **{key: value for key, value in best.items() if key != "searchHierarchy"},
            **{"regenDesign" + key[0].upper() + key[1:]: value for key,value in regen_design.items()},
            "regenFixedLg": config.reg_fixed_lg,
            "collectorToBuildingAreaPct": area_ratio(best.get("collectorArea"), payload.get("buildingArea")),
            "regenSizingMode": "load" if config.reg_capacity_auto_size else "legacy",
            "integrationStepSeconds": clean_value(row.get("LD_integration_step_s",config.dt_internal_s)),
            "lgRatio": clean_value(row["LG_ratio_abs"]),
            "lgMode": "auto" if config.lg_auto_control else "fixed",
            "lgRatioMean": clean_value(row["LG_control_mean"]),
            "lgRatioMin": clean_value(row["LG_control_min"]),
            "lgRatioMax": clean_value(row["LG_control_max"]),
            "solarShare": solar_share,
            "auxEnergy": aux,
            "unmetHours": target_unmet_hours,
            "auxiliaryHours": int(max(0, row["AUX_ON_hours"])),
            "absorberModules": int(row["ABS_module_count"]),
            "regeneratorModules": int(row["REG_module_count"]),
            "absorberModuleAirFlow": clean_value(row["ABS_module_air_kg_s"]),
            "absorberModuleSolutionFlow": clean_value(row["ABS_module_solution_kg_s"]),
            "absorberSolutionTempMean": clean_value(row["ABS_solution_in_control_mean_degC"]),
            "absorberSolutionTempMin": clean_value(row["ABS_solution_in_control_min_degC"]),
            "absorberSolutionTempMax": clean_value(row["ABS_solution_in_control_max_degC"]),
            "absorberBypassHours": int(max(0, row["ABS_bypass_hours"])),
            "absorberTemperatureMode": "auto" if config.abs_temp_auto_control else "fixed",
            "regeneratorTemperatureMode": "auto" if config.reg_temp_auto_control else "fixed",
            "regeneratorSolutionTempMean": clean_value(row["REG_solution_in_control_mean_degC"]),
            "regeneratorSolutionTempMin": clean_value(row["REG_solution_in_control_min_degC"]),
            "regeneratorSolutionTempMax": clean_value(row["REG_solution_in_control_max_degC"]),
            "regenNeed": reg_need,
            "usefulSolar": tes_to_reg,
            "targetSupplyHumidity": config.target_supply_w_g_kg,
            "targetHumidityTolerance": config.target_humidity_tolerance_g_kg,
            "acceptedUpperHumidity": config.target_supply_w_g_kg
            + config.target_humidity_tolerance_g_kg,
            **solar_utilization_metrics(best.get("collectorUsefulEnergy", 0), tes_to_reg, reg_need),
            **dehumidification,
        },
        "areaResults": display_area_results,
    }


def render_calculation_page(payload):
    started_at = time.perf_counter()
    try:
        result = simulate(payload)
        bootstrap = {
            "input": payload,
            "result": result,
            "elapsedSeconds": time.perf_counter() - started_at,
        }
    except Exception as exc:
        bootstrap = {
            "input": payload,
            "error": str(exc),
            "elapsedSeconds": time.perf_counter() - started_at,
        }

    bootstrap_json = json.dumps(bootstrap, ensure_ascii=False).replace("<", "\\u003c")
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    html = html.replace(
        "window.__CALCULATION_BOOTSTRAP__ = null;",
        f"window.__CALCULATION_BOOTSTRAP__ = {bootstrap_json};",
    )
    return html.encode("utf-8")


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        if urlparse(self.path).path == "/api/health":
            body = json.dumps({"ok": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in {"/calculate", "/api/simulate", "/api/substep-trace", "/api/weather-preview", "/api/weather-upload", "/api/auto-design", "/api/dong-study"}:
            self.send_error(404)
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length)
            if path == "/calculate":
                form = parse_qs(raw_body.decode("utf-8"))
                payload = json.loads(form.get("payload", ["{}"])[0])
                body = render_calculation_page(payload)
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/weather-upload":
                response = upload_weather(self.headers, raw_body)
            else:
                payload = json.loads(raw_body or b"{}")
                if path == '/api/dong-study':
                    from backend.dong_study_api import public_lookup as lookup
                    response=lookup(payload)
                elif path == '/api/auto-design':
                    from backend.automatic_regenerator_design import published_designs
                    response=published_designs(payload)
                else:
                    response = substep_trace(payload) if path == "/api/substep-trace" else weather_preview(payload) if path == "/api/weather-preview" else simulate(payload)
            body = json.dumps(response, ensure_ascii=False).encode("utf-8")
            from backend.http_response import encode_body
            body,encoding=encode_body(body,'application/json',self.headers.get('Accept-Encoding',''))
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Vary", "Accept-Encoding")
            if encoding:self.send_header("Content-Encoding",encoding)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as exc:
            body = json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8")
            self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


def main():
    host = "0.0.0.0"
    port = 8765
    server = ThreadingHTTPServer((host, port), Handler)
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        local_ip = probe.getsockname()[0]
    finally:
        probe.close()
    print("Serving Solar LD Optimizer")
    print(f"  Local:   http://127.0.0.1:{port}")
    print(f"  Network: http://{local_ip}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
