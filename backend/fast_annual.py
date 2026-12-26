"""Same Dong/Park annual loop with faster table lookups; no change to the model.

The solver sources are part of the stored-result keys and stay untouched. This
module only supplies equivalent inputs to them:
- FastProperties: the piecewise-linear PK table evaluated without numpy calls.
- saved_tables: the same table values, stored when the site is built.
- HourlyWeather: plain hourly records instead of a pandas Series per hour.
backend/test_custom_annual.py checks exact equality with the reference code.
"""
from collections import namedtuple
import hashlib
import math
from functools import lru_cache
from pathlib import Path
import time

import numpy as np
import pandas as pd

from backend import dong_native, dong_numerical_loop as loop


def tables_path():
    digest = hashlib.sha256()
    for name in ('licl_patek_klomfar.py', 'dong_numerical_loop.py'):
        digest.update(Path(__file__).with_name(name).read_bytes())
    return Path(__file__).parent / 'native' / f'pk-{digest.hexdigest()[:16]}.npz'


def save_tables():
    """Build step: keep the full PK table so that a new server starts quickly."""
    h, p, grid = dong_native.tables()
    path = tables_path()
    path.parent.mkdir(exist_ok=True)
    np.savez(path, h=h, p=p, grid=grid)
    return path


@lru_cache(maxsize=1)
def saved_tables():
    path = tables_path()
    if not path.is_file():
        return None
    with np.load(path, allow_pickle=False) as data:
        return tuple(np.ascontiguousarray(data[n]) for n in ('h', 'p', 'grid'))


class FastProperties(loop.TabulatedProperties):
    """Bitwise the same linear interpolation as np.interp on the same table."""
    grid = [float(t) for t in loop.TabulatedProperties.temperatures]
    last = len(grid) - 1

    def __init__(self):
        self.lists = {}
        self.recent = (None, None)

    def columns(self, index):
        found = self.lists.get(index)
        if found is None:
            saved = saved_tables()
            h, p = self.row(index) if saved is None else (saved[0][index], saved[1][index])
            found = self.lists[index] = (h.tolist(), p.tolist())
        return found

    def rows(self, x):
        key, value = self.recent
        if key == x:
            return value
        if not math.isfinite(x) or not 0 < x <= .5:
            raise ValueError("Dong LiCl properties require 0 < mass fraction <= 0.5")
        f = x * 1000
        low = min(int(math.floor(f)), 499)
        value = (self.columns(low), self.columns(low+1), f-low)
        self.recent = (x, value)
        return value

    def value(self, x, t, column):
        if not 0 <= t <= 126.85:
            raise ValueError("Dong LiCl properties require 0..126.85 C; no silent extrapolation")
        a, b, f = self.rows(x)
        a, b, ts = a[column], b[column], self.grid
        j = min(int(t * 2), 253)
        if t >= ts[self.last]:
            left, right = a[self.last], b[self.last]
        elif t == ts[j]:
            left, right = a[j], b[j]
        else:
            t0 = ts[j]; dt = ts[j+1] - t0; d = t - t0
            left = (a[j+1]-a[j])/dt*d + a[j]
            right = (b[j+1]-b[j])/dt*d + b[j]
        return float((1-f)*left + f*right)

    def temperature(self, h, x):
        a, b, f = self.rows(x)
        a, b, g = a[0], b[0], 1-f
        low, high = 0, self.last
        if not g*a[0]+f*b[0] <= h <= g*a[high]+f*b[high]:
            raise ValueError("Tank/solution enthalpy outside PK temperature domain")
        if h == g*a[high]+f*b[high]:
            return self.grid[high]
        while high - low > 1:
            mid = (low + high) // 2
            if g*a[mid]+f*b[mid] <= h: low = mid
            else: high = mid
        h0 = g*a[low]+f*b[low]
        t0 = self.grid[low]
        if h == h0:
            return t0
        return (self.grid[low+1]-t0)/((g*a[low+1]+f*b[low+1])-h0)*(h-h0) + t0


class AnnualTimeLimit(ValueError):
    pass


class HourlyWeather(pd.DataFrame):
    """The engine reads named hourly values only; stop before the host does."""
    _metadata = ['deadline']

    @property
    def _constructor(self):
        return HourlyWeather

    def iterrows(self):
        record = namedtuple('Hour', self.columns)
        deadline = getattr(self, 'deadline', None)
        columns = [self[name].tolist() for name in self.columns]
        for k, values in enumerate(zip(*columns)):
            if deadline is not None and k % 24 == 0 and time.monotonic() > deadline:
                raise AnnualTimeLimit(
                    f'연간 해석이 웹 제한시간 안에 끝나지 않았습니다({k // 24}일까지 계산). '
                    '풍량을 줄이거나 내려받은 Python 코드로 계산하세요. 일부 기간의 결과를 연간 결과로 표시하지 않습니다.')
            yield k, record(*values)


def install():
    """Equivalent table for every solver call in this process."""
    if not isinstance(loop.PROPERTIES, FastProperties):
        loop.PROPERTIES = FastProperties()
        if saved_tables() is not None:
            dong_native.tables = saved_tables


def hourly(weather, deadline=None):
    out = HourlyWeather(weather)
    out.attrs.update(weather.attrs)
    out.deadline = deadline
    return out