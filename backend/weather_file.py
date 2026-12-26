"""Read a user's own hourly weather file and pass it on as a complete EPW year.

The annual solver already reads EPW, so every accepted format is converted to
the same 8760 hourly records. Nothing is written outside a temporary folder.
"""
import base64
import binascii
import io
import math
import zlib
from pathlib import Path

import numpy as np
import pandas as pd

MAX_BYTES = 24 * 1024 * 1024
MAX_GAP_HOURS = 6
SUFFIXES = ('.epw', '.csv', '.txt', '.xlsx', '.xls')


def decode_file(item):
    """The browser sends the file with each request; servers share no storage."""
    if not isinstance(item, dict) or not isinstance(item.get('data'), str):
        raise ValueError('기상파일을 선택하세요.')
    suffix = Path(str(item.get('name') or '')).suffix.lower()
    if suffix not in SUFFIXES:
        raise ValueError('기상파일은 EPW, CSV, TXT, XLSX, XLS 형식으로 선택하세요.')
    try:
        data = base64.b64decode(item['data'], validate=True)
        if item.get('encoding') == 'gzip':
            reader = zlib.decompressobj(31)
            data = reader.decompress(data, MAX_BYTES + 1)
    except (binascii.Error, zlib.error, ValueError):
        raise ValueError('기상파일을 읽지 못했습니다. 다시 선택하세요.') from None
    if not data:
        raise ValueError('빈 기상파일은 계산할 수 없습니다.')
    if len(data) > MAX_BYTES:
        raise ValueError('기상파일이 너무 큽니다. 1년 시간별 자료만 선택하세요.')
    return suffix, data


def text(data):
    for encoding in ('utf-8-sig', 'cp949', 'latin-1'):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue


def number(item, key, low, high, label):
    value = item.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'기상파일의 {label}를 {low}~{high} 사이 숫자로 입력하세요.')
    return float(value)


def check_ranges(temperature, humidity, radiation):
    if not temperature.between(-70, 70).all():
        raise ValueError('기상파일의 기온에 빈 값이나 범위(-70~70 °C)를 벗어난 값이 있습니다.')
    if not humidity.between(0, 110).all():
        raise ValueError('기상파일의 상대습도에 빈 값이나 범위(0~110 %)를 벗어난 값이 있습니다.')
    if not radiation.between(0, 1500).all():
        raise ValueError('기상파일의 수평면 전일사량에 빈 값이나 범위(0~1500 Wh/m²)를 벗어난 값이 있습니다.')
    if radiation.sum() <= 0:
        raise ValueError('기상파일에 일사량 자료가 없어 집열면적을 산정할 수 없습니다.')


def from_epw(data):
    content = text(data).replace('\r\n', '\n').replace('\r', '\n')
    lines = content.split('\n')
    if not lines[0].startswith('LOCATION') or len(lines) < 9:
        raise ValueError('EPW 형식이 아닙니다. 첫 줄의 LOCATION 정보를 확인하세요.')
    try:
        table = pd.read_csv(io.StringIO('\n'.join(lines[8:])), header=None)
        columns = [pd.to_numeric(table.iloc[:, i], errors='coerce') for i in (1, 2, 3, 6, 8, 13)]
    except (ValueError, IndexError):
        raise ValueError('EPW의 시간별 자료를 읽지 못했습니다.') from None
    check_ranges(*columns[3:])
    keep = ~((columns[0] == 2) & (columns[1] == 29))
    if int(keep.sum()) != 8760:
        raise ValueError(f'1년(8760시간) 자료가 필요합니다. 이 EPW에는 {int(keep.sum())}시간이 있습니다.')
    return content


def pick(columns, words):
    for word in words:
        for name in columns:
            label = str(name).strip().lower()
            if label.startswith(word) and 'qc' not in label and '플래그' not in label:
                return name
    return None


def read_table(suffix, data):
    if suffix in ('.xlsx', '.xls'):
        try:
            return pd.read_excel(io.BytesIO(data))
        except ImportError:
            raise
        except Exception:
            raise ValueError('Excel 기상파일을 읽지 못했습니다. 첫 번째 시트의 첫 줄에 열 이름을 두세요.') from None
    content = text(data)
    first = content.split('\n', 1)[0]
    separator = max(('\t', ',', ';'), key=first.count)
    try:
        return pd.read_csv(io.StringIO(content), sep=separator)
    except ValueError:
        raise ValueError('CSV·TXT 기상파일을 읽지 못했습니다. 첫 줄에 열 이름을 두세요.') from None


def fill(series):
    """Interpolate short sensor gaps as the ASOS reader does, never long ones."""
    missing = series.isna()
    run = missing.groupby((~missing).cumsum()).sum().max()
    if run > MAX_GAP_HOURS:
        raise ValueError(f'기상파일의 기온 또는 상대습도가 {int(run)}시간 연속 비어 있습니다({MAX_GAP_HOURS}시간까지 보간).')
    return series.interpolate(limit_direction='both')


def from_table(suffix, data, item):
    """Hour-ending records (KMA ASOS convention) to EPW hours 1..24."""
    table = read_table(suffix, data)
    names = [pick(table.columns, words) for words in (
        ('일시', 'datetime', 'date', 'time'), ('기온', 'temperature', 'dry bulb', 'dry-bulb', 'temp'),
        ('습도', '상대습도', 'relative humidity', 'rh', 'humidity'), ('일사', '전일사', 'ghi', 'global horizontal', 'solar'))]
    missing = [label for name, label in zip(names, ('일시', '기온', '습도', '일사')) if name is None]
    if missing:
        raise ValueError('기상파일의 첫 줄에서 다음 열을 찾지 못했습니다: ' + ', '.join(missing)
                         + '. 기상청 ASOS 시간자료의 열 이름(일시, 기온(°C), 습도(%), 일사(MJ/m2))을 사용하세요.')
    unit = str(names[3]).lower()
    if 'mj' in unit: factor = 1e6 / 3600
    elif 'w' in unit.replace('global horizontal', ''): factor = 1.
    else: raise ValueError('일사 열 이름에 단위(MJ/m2 또는 W/m2)를 적으세요.')
    ending = pd.to_datetime(table[names[0]].astype(str).str.strip(), errors='coerce')
    frame = pd.DataFrame({'t': pd.to_numeric(table[names[1]], errors='coerce'),
                          'rh': pd.to_numeric(table[names[2]], errors='coerce'),
                          'ghi': pd.to_numeric(table[names[3]], errors='coerce') * factor}).set_axis(ending)
    frame = frame[frame.index.notna()]
    if not frame.index.is_unique:
        raise ValueError('기상파일에 같은 시각이 두 번 이상 있습니다. 한 지점의 1년 자료만 선택하세요.')
    # Row "10:00" holds the 09-10 h total; EPW calls the same interval hour 10.
    start = frame.index.sort_values()[:1] - pd.Timedelta(hours=1)
    if len(start) == 0 or not (frame.index == frame.index.floor('h')).all():
        raise ValueError('정시 기준의 시간별 기상자료를 선택하세요.')
    frame.index = frame.index - pd.Timedelta(hours=1)
    frame = frame[~((frame.index.month == 2) & (frame.index.day == 29))]
    keys = pd.MultiIndex.from_arrays([frame.index.month, frame.index.day, frame.index.hour])
    if not keys.is_unique:
        raise ValueError('기상파일에 1년보다 긴 자료가 있습니다. 1년 자료만 선택하세요.')
    year = pd.date_range('2001-01-01', periods=8760, freq='h')
    frame = frame.set_axis(keys).reindex(pd.MultiIndex.from_arrays([year.month, year.day, year.hour]))
    frame = frame.reset_index(drop=True)
    temperature, humidity = fill(frame.t), fill(frame.rh)
    radiation = frame.ghi.fillna(0).clip(lower=0)  # ASOS leaves night hours empty.
    check_ranges(temperature, humidity, radiation)
    site = (number(item, 'latitude', -90, 90, '위도'), number(item, 'longitude', -180, 180, '경도'),
            number(item, 'timezone', -12, 14, '표준시'))
    rows = ['LOCATION,User weather,-,-,User file,0,%r,%r,%r,0' % site,
            'DESIGN CONDITIONS,0', 'TYPICAL/EXTREME PERIODS,0', 'GROUND TEMPERATURES,0',
            'HOLIDAYS/DAYLIGHT SAVINGS,No,0,0,0', 'COMMENTS 1,Converted from hour-ending records',
            'COMMENTS 2,', 'DATA PERIODS,1,1,Data,Sunday,1/1,12/31']
    for stamp, t, rh, ghi in zip(year, temperature, humidity, radiation):
        rows.append(f'2001,{stamp.month},{stamp.day},{stamp.hour+1},0,-,{float(t)!r},0,{float(rh)!r},0,0,0,0,{float(ghi)!r}')
    return '\n'.join(rows) + '\n'


def to_epw(item):
    suffix, data = decode_file(item)
    return from_epw(data) if suffix == '.epw' else from_table(suffix, data, item)