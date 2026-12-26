"""Inputs outside the stored designs: fast checks plus one opt-in annual comparison."""
import base64
import gzip
import io
import os
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pandas as pd

from backend import annual_kernel, custom_annual, dong_study_catalog as catalog, fast_annual, server, solar_ld_engine as engine
from backend.default_load_cache import PRESETS, default_payload
from backend.dong_fixed_flow_study import run_case
from backend.dong_numerical_loop import TabulatedProperties
from backend.weather_file import to_epw


def request(city='seoul_epw', preset='office_medium', temp=70, **changes):
    return dict(default_payload(city, preset), studyProfile=catalog.PROFILE, regenTemp=temp, tesSupplyTemp=temp+5,
                tesReturnTemp=45, collectorType='evacuated', targetSolarShare=100, weatherMode='standard', **changes)


def packed(name, data, **extra):
    return dict(name=name, encoding='gzip', data=base64.b64encode(gzip.compress(data)).decode(), **extra)


def standard_epw(city='seoul_epw'):
    return gzip.decompress(server.resolve_weather_file({'weatherDataset': city}).read_bytes())


def table(city='seoul_epw'):
    """The same weather written the way a KMA ASOS hourly file is laid out."""
    w = engine.read_weather(server.resolve_weather_file({'weatherDataset': city}))
    ghi = w.GHI_Wh_m2 / 277.7778
    return w, pd.DataFrame({'지점': 108, '지점명': '서울', '일시': (w.time + pd.Timedelta(hours=1)).dt.strftime('%Y-%m-%d %H:%M'),
        '기온(°C)': w.Ta_degC, '기온 QC플래그': '', '습도(%)': w.RH_pct, '일사(MJ/m2)': ghi.where(ghi > 0)})


class Fast(unittest.TestCase):
    def test_properties_are_bitwise_equal(self):
        slow, fast = TabulatedProperties(), fast_annual.FastProperties()
        rng = np.random.default_rng(1)
        for x in (.36, .38, .3801234, .39, .5):
            for t in (0., .5, 126.5, 126.6, 126.85, *rng.uniform(0, 126.85, 800)):
                for column in (0, 1):
                    self.assertEqual(slow.value(x, float(t), column), fast.value(x, float(t), column))
                h = slow.enthalpy(x, float(t))
                self.assertEqual(slow.temperature(h, x), fast.temperature(h, x))
        for bad in ((.38, -1.), (.38, 127.), (.38, float('nan')), (0., 20.), (float('nan'), 20.)):
            with self.assertRaises(ValueError): fast.value(*bad, 0)
        for bad in (-1e6, 1e6, float('nan')):
            with self.assertRaises(ValueError): fast.temperature(bad, .38)

    def test_same_settings_as_stored_designs(self):
        for preset in PRESETS:
            for temp in catalog.TEMPERATURES:
                cfg, col = custom_annual.configuration(request(preset=preset, temp=temp))
                expected, collector = catalog.configuration('seoul_epw', preset, temp)
                self.assertEqual(asdict(cfg), asdict(expected)); self.assertEqual(asdict(col), asdict(collector))

    def test_rejects_unusable_inputs(self):
        for change in (dict(airflow=0), dict(airflow=float('nan')), dict(airflow='7000'), dict(operationHours=10),
                       dict(regenTemp=75), dict(solutionConcentration=45)):
            with self.assertRaises(ValueError): custom_annual.configuration(dict(request(), **change))


@unittest.skipIf(annual_kernel.kernel() is None, 'needs a C compiler')
class Kernel(unittest.TestCase):
    CASES = (('seoul_epw', 'office_medium', 70, 210, {}, '2001-07-01', 6), ('seoul_epw', 'office_medium', 70, 150, {}, '2001-07-24', 6),
             ('seoul_epw', 'office_medium', 70, 210, dict(solutionConcentration=36.5, lgMode='fixed', absTempMode='fixed', absSolutionTemp=30, targetAbsHumidity=8), '2001-07-01', 4),
             ('manila_tmy', 'hospital_small', 70, 1500, {}, '2001-01-01', 2), ('berlin_tmyx', 'office_small', 60, 60, {}, '2001-06-01', 20))

    def test_every_hourly_value_equals_the_python_loop(self):
        fast_annual.install()
        for city, preset, temp, count, change, start, days in self.CASES:
            ask = dict(request(city, preset, temp), **change)
            cfg, col = custom_annual.configuration(ask)
            weather = custom_annual.read_weather(ask, cfg, col)
            begin = pd.Timestamp(start)
            weather = weather[(weather.time >= begin) & (weather.time < begin + pd.Timedelta(days=days))].reset_index(drop=True)
            cfg = replace(cfg, reg_installed_modules=count)
            annual_kernel.install(); quick = engine._run_simulation
            self.assertTrue(quick.substep_kernel)
            compiled = run_case(fast_annual.hourly(weather), cfg, col)
            engine._run_simulation = quick.reference
            try: python = run_case(fast_annual.hourly(weather), cfg, col)
            finally: engine._run_simulation = quick
            pd.testing.assert_frame_equal(compiled[1], python[1], check_exact=True)
            pd.testing.assert_frame_equal(compiled[2], python[2], check_exact=True)
            self.assertEqual(compiled[0]['metrics'], python[0]['metrics'])


class Weather(unittest.TestCase):
    def load(self, item):
        cfg, col = custom_annual.configuration(request())
        return custom_annual.read_weather(request(weatherFile=item) | dict(weatherMode='upload'), cfg, col)

    def standard(self, city='seoul_epw'):
        cfg, col = custom_annual.configuration(request())
        return custom_annual.read_weather(request(city), cfg, col)

    def test_epw_equals_standard(self):
        for city in ('seoul_epw', 'manila_tmy'):
            pd.testing.assert_frame_equal(self.load(packed('my.epw', standard_epw(city))), self.standard(city), check_exact=True)

    def test_tables_equal_standard(self):
        w, frame = table(); site = w.attrs['solar_location']
        place = dict(latitude=site['lat_deg'], longitude=site['lon_deg'], timezone=site['tz'])
        excel = io.BytesIO(); frame.to_excel(excel, index=False)
        for name, data in (('a.csv', frame.to_csv(index=False).encode('cp949')), ('a.txt', frame.to_csv(index=False, sep='\t').encode('utf-8')),
                           ('a.xlsx', excel.getvalue())):
            pd.testing.assert_frame_equal(self.load(packed(name, data, **place)), self.standard(), rtol=1e-6, check_dtype=False)

    def test_leap_year_and_gaps(self):
        _, frame = table(); place = dict(latitude=37.57, longitude=126.98, timezone=9)
        stamps = pd.date_range('2024-01-01 00:00', '2024-12-31 23:00', freq='h')
        leap = pd.DataFrame({'일시': stamps, '기온(°C)': 20., '습도(%)': 50., '일사(MJ/m2)': 1.})
        self.assertEqual(len(self.load(packed('b.csv', leap.to_csv(index=False).encode(), **place))), 8760)
        self.assertEqual(len(self.load(packed('b.csv', frame.drop(index=range(100, 104)).to_csv(index=False).encode(), **place))), 8760)
        for bad in (frame.drop(index=range(100, 120)), frame.head(3000), frame.drop(columns='일사(MJ/m2)'),
                    frame.assign(**{'일사(MJ/m2)': np.nan}), pd.concat([frame, frame.head(5)])):
            with self.assertRaises(ValueError): self.load(packed('b.csv', bad.to_csv(index=False).encode(), **place))
        with self.assertRaises(ValueError): self.load(packed('b.csv', frame.to_csv(index=False).encode()))

    def test_bad_files(self):
        epw = standard_epw()
        for item in (None, packed('a.pdf', b'x'), packed('a.epw', b'hello'), packed('a.epw', b'\n'.join(epw.split(b'\n')[:500])),
                     packed('a.xlsx', b'nope'), dict(name='a.epw', data='***')):
            with self.assertRaises(ValueError): to_epw(item)


@unittest.skipUnless(os.environ.get('SALDOP_ANNUAL_TEST'), 'one full annual run, set SALDOP_ANNUAL_TEST=city,preset,temp')
class Annual(unittest.TestCase):
    def test_equals_stored_design(self):
        city, preset, temp = os.environ['SALDOP_ANNUAL_TEST'].split(',')
        temp = int(temp)
        stored = server._simulate_uncached(request(city, preset, temp))
        ask = request(city, preset, temp, weatherFile=packed('my.epw', standard_epw(city))) | dict(weatherMode='upload', weatherDataset='upload', buildingInputMode='custom')
        first = custom_annual.solve(ask)
        self.assertEqual(first['status'], 'complete')
        for name in ('best', 'monthly', 'areaResults', 'weatherMonthly', 'unmetTrend', 'warnings'):
            self.compare(first['result'][name], stored[name], name)
        self.assertEqual(custom_annual.solve(ask)['result'], first['result'])  # reuse in the same process
        half = custom_annual.solve(dict(ask, analysisPeriod='custom', simulationMonths=[6, 7, 8]))['result']
        self.assertEqual(len(half['monthly']), 3)
        print(city, preset, temp, first['installedModules'], first['elapsedSeconds'], 's', first['result']['best']['collectorArea'], half['best']['collectorArea'])

    def compare(self, a, b, where):
        if isinstance(b, dict):
            self.assertEqual(set(a), set(b), where)
            for k in b: self.compare(a[k], b[k], f'{where}.{k}')
        elif isinstance(b, list):
            self.assertEqual(len(a), len(b), where)
            for i, v in enumerate(b): self.compare(a[i], v, f'{where}[{i}]')
        elif isinstance(b, float) and not isinstance(a, str) and a is not None:
            self.assertTrue(np.isclose(a, b, rtol=1e-6, atol=1e-6, equal_nan=True), f'{where}: {a} != {b}')
        else: self.assertEqual(a, b, where)


if __name__ == '__main__':
    unittest.main()