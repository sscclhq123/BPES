"""Run the engine's substep loop in C, keeping the engine source unchanged.

install() compiles the engine's own _run_simulation text with ONE change: the
inner `for _ in range(n_sub)` loop is handed to annual_step_kernel.c. All hourly
logic, equipment controls and reports stay the Python code. Without a compiled
kernel, or for settings the kernel does not cover, the original loop runs.
"""
import ctypes
import hashlib
import inspect
from functools import lru_cache
import os
from pathlib import Path
import platform
import subprocess
import tempfile

import numpy as np

from backend import dong_native, solar_ld_engine as engine

SOURCE = Path(__file__).with_name('annual_step_kernel.c')
FLAGS = ('-O2', '-std=c99', '-fno-fast-math', '-ffp-contract=off', '-fPIC', '-shared')
ERRORS = {3: 'Tank/solution enthalpy outside PK temperature domain',
          4: 'Nonpositive mixed-tank inventory; no clipping permitted in hybrid run',
          5: 'Hybrid controller attempted to commit a non-regenerating state'}
STATE = ('SALT WATER TEMP CYCLE PROTECT STEP KEYXI KEYREQ ABSI REGI AUXON ABSDUTY').split()
S = {name: i for i, name in enumerate(STATE)}
ACC = ('abs_water des_water abs_cooling_kWh reg_need_kWh aux_kWh latent_kWh reg_mdot_time reg_air_mdot_time '
       'reg_module_time reg_temp_time reg_active_time reg_peak_modules reg_peak_air reg_peak_solution reg_peak_rate '
       'xi_min xi_max tank_t_min tank_t_max abs_lg_time abs_mdot_time abs_temp_time abs_heating_kWh reg_cooling_kWh '
       'hx_residual_kWh abs_active_time supply_enthalpy_time abs_process_fraction_time abs_bypass_limited_time res_sol_kJ '
       'reg_requested_water reg_capacity_deficit_time reg_target_capacity_margin reg_target_capacity_deficit_time '
       'abs_protection_time dong_active_time dong_heat_kWh salt_residual_max_kg water_residual_max_kg '
       'contactor_energy_residual_max_kw').split()
TRANSFER = [(side, key) for side in ('ABS', 'REG') for key in ('actual', 'potential', 'invalid_s', 'outside_s')]
NABS, NREG, SIZE = 14, 16, 512


def name():
    return 'annual-' + hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:16] + '-' + platform.machine() + '.so'


def build(directory, compiler=('cc',)):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name()
    if not target.exists():
        subprocess.run([*compiler, *FLAGS, str(SOURCE), '-lm', '-o', str(target)], check=True, capture_output=True, text=True)
    return target


@lru_cache(maxsize=1)
def kernel():
    if os.environ.get('SALDOP_PYTHON_LOOP') == '1' or not SOURCE.is_file():
        return None
    target = SOURCE.parent / 'native' / name()
    try:
        if not target.is_file():
            target = build(tempfile.mkdtemp(prefix='saldop-annual-native-'))
        call = ctypes.CDLL(str(target)).saldop_hour
    except (OSError, AttributeError, subprocess.CalledProcessError):
        return None
    pointer = ctypes.POINTER(ctypes.c_double)
    call.argtypes = [pointer]*5 + [ctypes.c_int, pointer, ctypes.c_int, pointer, pointer]
    call.restype = ctypes.c_int
    return call


def pointer(array):
    return array.ctypes.data_as(ctypes.POINTER(ctypes.c_double))


class Steps:
    def __init__(self, call, config, hybrid, flows):
        h, _, grid = dong_native.tables()
        self.call, self.config, self.hybrid, self.flows = call, config, hybrid, flows
        self.state, self.constants = np.zeros(len(STATE)), np.zeros(14)
        self.abs, self.reg = np.zeros((SIZE, NABS)), np.zeros((SIZE, NREG))
        self.acc = np.zeros(len(ACC) + len(TRANSFER))
        self.on = np.zeros(flows['reg_modules'] + 1)
        self.keep = h, grid
        self.p = [pointer(a) for a in (self.state, self.constants, h, grid, self.abs, self.reg, self.on, self.acc)]

    def absorber(self, hour, xi):
        c, f = self.config, self.flows
        r = engine.controlled_parallel_absorber_block(
            hour['ta'], hour['rh'], hour['w'], hour['h'], c.p_atm_kpa, f['abs_air'], f['abs_solution'], f['abs_modules'],
            c.t_abs_in_target_c, xi, c.eff_enthalpy, c.target_supply_w_g_kg / 1000, c.abs_temp_auto_control,
            auto_lg_control=c.lg_auto_control, lg_ratio_min=c.lg_ratio_min, lg_ratio_max=c.lg_ratio_max)
        return r, (xi, r['ABS_SOL_IN_T_CONTROLLED_degC'], r['ABS_SOL_IN_mdot_kg_s'], r['m_water_absorb'],
                   r.get('contactor_w_air_out', r['w_air_out']), r['w_eq'], r.get('process_air_fraction', 1.0),
                   r['m_sol_out'], r['xi_out'], r['h_sol_out'], r['ABS_LG_CONTROLLED'], r['T_air_out'], r['w_air_out'],
                   bool(r.get('bypass_target_limited')))

    def regenerator(self, hour, xi, requested):
        c, f = self.config, self.flows
        r, temp, duty, capacity, target = self.hybrid.control(
            c, hour['ta'], hour['rh'], hour['w'], hour['h'], f['reg_air'], f['reg_solution'], f['reg_modules'], xi, requested)
        air = r.get('controlled_air_kg_s', f['reg_air'])
        solution = r.get('controlled_solution_kg_s', f['reg_solution'])
        modules = int(r.get('controlled_modules', f['reg_modules']))
        point = dict(r)
        if solution > 0 and duty > 0:
            point = self.hybrid.evaluate(hour['ta'], hour['w'], air, solution, modules, temp, xi)
        return point, (xi, requested, duty, capacity, target, temp, air, solution, modules, point['m_water_desorb'],
                       point['m_sol_out'], point['xi_out'], point['h_sol_out'], point['w_air_out'], point['w_eq'],
                       point.get('energy_balance_residual_kw', 0.))

    def hour(self, hour, state, acc, transfer, on_seconds):
        s, c = self.state, self.config
        s[:] = 0
        s[:5] = state
        s[S['ABSI']] = s[S['REGI']] = -1
        self.constants[:] = (hour['dt'], hour['dt_h'], hour['n'], hour['needed'], hour['w'], hour['h'], self.flows['abs_air'],
                             c.xi_regen_on, c.xi_target, c.xi_abs_stop, c.xi_abs_restart, c.concentration_recovery_time_s,
                             self.flows['tank_ua'], c.solution_tank_ambient_c)
        self.acc[:] = [acc[key] for key in ACC] + [transfer[side][key] for side, key in TRANSFER]
        absorbers, regenerators, last_abs = [], [], None
        while True:
            code = self.call(*self.p[:5], len(absorbers), self.p[5], len(regenerators), self.p[6], self.p[7])
            if s[S['ABSI']] >= 0: last_abs = absorbers[int(s[S['ABSI']])], s[S['ABSDUTY']]
            if s[S['REGI']] >= 0: last_reg = regenerators[int(s[S['REGI']])]
            if code == 0:
                break
            if code in ERRORS:
                raise ValueError(ERRORS[code])
            if code == 1:
                if len(absorbers) == SIZE: absorbers, s[S['ABSI']] = [], -1
                point, values = self.absorber(hour, float(s[S['KEYXI']]))
                self.abs[len(absorbers)] = values; absorbers.append(point)
            else:
                if len(regenerators) == SIZE: regenerators, s[S['REGI']] = [], -1
                point, values = self.regenerator(hour, float(s[S['KEYXI']]), float(s[S['KEYREQ']]))
                self.reg[len(regenerators)] = values; regenerators.append(point)
        totals = self.acc.tolist()
        acc.update(zip(ACC, totals))
        acc['reg_peak_modules'] = int(acc['reg_peak_modules'])
        for (side, key), value in zip(TRANSFER, totals[len(ACC):]): transfer[side][key] = value
        on_seconds.clear()
        on_seconds.update((n, float(self.on[n])) for n in np.flatnonzero(self.on).tolist())
        if last_abs is not None:
            point, duty = last_abs
            last_abs = dict(point, m_water_absorb=point['m_water_absorb'] * duty)
        regenerated = acc['reg_active_time'] > 0
        out = s.tolist()
        return (out[0], out[1], out[2], bool(out[3]), bool(out[4]), last_abs, last_reg if regenerated else None, bool(out[S['AUXON']]))


def make_steps(config, collector, hybrid, traces, tes_temperature, **flows):
    """None selects the unchanged Python loop."""
    covered = (config.reg_model == 'dong-numerical' and hybrid is not None and not traces and collector.area_m2 == 0
               and config.ua_tes_w_k == 0 and not config.reg_flow_control_by_tes and config.reg_capacity_auto_size
               and config.solution_tank_ambient_c is not None and tes_temperature <= min(config.t_tes_min_c, config.t_tes_max_c))
    call = kernel() if covered else None
    return None if call is None else Steps(call, config, hybrid, flows)


SETUP = "    rows = []\n    regen_cycle_active = False\n"
LOOP = "        for _ in range(n_sub):\n"
NEW_SETUP = """    from backend.annual_kernel import make_steps
    _steps = make_steps(config, collector, hybrid, trace_stamps, state_tes_t, abs_air=m_dot_oa_abs, abs_solution=m_dot_sol_abs_cmd,
        abs_modules=abs_module_count, reg_air=m_dot_oa_reg, reg_solution=m_dot_sol_reg_design, reg_modules=reg_module_count,
        tank_ua=solution_tank_ua_w_k)
"""
NEW_LOOP = """        if _steps is not None:
            (state_sol_m_salt, state_sol_m_water, state_sol_t, regen_cycle_active, absorber_protection_active,
             _abs, _reg, hour_aux_on) = _steps.hour(dict(ta=ta, rh=rh, w=w_oa, h=h_oa, dt=dt_sub_s, dt_h=dt_sub_h, n=n_sub, needed=ld_needed_hour),
                (state_sol_m_salt, state_sol_m_water, state_sol_t, regen_cycle_active, absorber_protection_active),
                acc, transfer, reg_module_on_seconds)
            if _abs is not None:
                last_abs = _abs; hour_abs_on = True
            if _reg is not None:
                last_reg = _reg; hour_reg_on = True
                regen_reason = "post_schedule_recovery" if post_schedule_recovery else "absorption_feedforward_concentration_recovery"
        for _ in range(0 if _steps is not None else n_sub):
"""


def install():
    original = engine._run_simulation
    if getattr(original, 'substep_kernel', False) or kernel() is None:
        return
    source = inspect.getsource(original)
    if source.count(SETUP) != 1 or source.count(LOOP) != 1:
        return
    source = source.replace(SETUP, NEW_SETUP + SETUP).replace(LOOP, NEW_LOOP)
    made = {}
    # Same module globals, so run_case's own checks and patches still apply.
    exec(compile('from __future__ import annotations\n' + source, 'solar_ld_engine (C substeps)', 'exec'), engine.__dict__, made)
    made['_run_simulation'].substep_kernel = True
    made['_run_simulation'].reference = original
    engine._run_simulation = made['_run_simulation']


if __name__ == '__main__':
    print('Built annual step kernel', build(SOURCE.parent / 'native'))