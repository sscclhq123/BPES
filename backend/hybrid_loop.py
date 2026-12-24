"""Opt-in, closed-loop research backend. No silent Liu fallback on grid errors.

Upper outdoor thresholds only select the model; lower-domain flags remain audit
information. All capacities, control candidates and committed return states use
the same evaluator. This is explicitly a Chung-to-Dong research adaptation, not
an experimentally validated device. TES assumptions are untouched.
"""
from dataclasses import replace
from functools import lru_cache
import math

from backend.chung_dong_research import ResearchClosure
from backend.regeneration_hybrid import DongModel, RegeneratorInlet, parallel_hybrid_regenerator_block
from backend.solar_ld_engine import (
    controlled_regeneration, humidity_ratio_from_trh, is_operation_hour,
    moist_air_enthalpy, regeneration_air_domain, regeneration_vav_domains,
    solution_enthalpy, solution_temperature_from_h,
)
from backend.chung_dong_research import equilibrium_humidity
from backend.dong_regenerator import saturation_humidity_ratio


class HybridLoop:
    switch_basis = 'outdoor-upper'

    def __init__(self, config):
        self.config=config
        self.closure=ResearchClosure(config.reg_dong_length_basis, config.reg_dong_molar_basis)
        self.provenance=(f'RESEARCH ONLY: Chung correlation -> Dong crossflow; '
                         f'routing={self.switch_basis}; '
                         f'length={config.reg_dong_length_basis}; basis={config.reg_dong_molar_basis}; '
                         f'packing={self.closure.packing_basis}; Liu2011 external geometry; '
                         f'Liu2007 channel 7.85mm same-packing assumption; no extra area multiplier; '
                         f'current-engine LiCl properties; Le=1; '
                         f'grid={config.reg_dong_cells}x{config.reg_dong_cells}')
        self.dong=DongModel(lambda s:self.closure.transfer(s)['ntu'],equilibrium_humidity,
                            solution_enthalpy,solution_temperature_from_h,self.provenance,
                            config.reg_dong_cells,config.reg_dong_cells)
        self.grid_calls=0
        self._unit=lru_cache(maxsize=8192)(self._unit_uncached)

    @staticmethod
    def selected(ta,w):
        return ta>36.6+1e-12 or w>.022+1e-12

    def _unit_uncached(self,ta,w,temp,xi):
        c=self.config
        _,a=regeneration_air_domain(c)
        s=RegeneratorInlet(ta,w,a,a*c.reg_fixed_lg,temp,xi,c.p_atm_kpa)
        if self.selected(ta,w): self.grid_calls+=1
        return parallel_hybrid_regenerator_block(s,1,dong_evaluator=self.dong,switch_basis=self.switch_basis)

    def evaluate(self,ta,w,air,solution,modules,temp,xi):
        c=self.config
        if modules<1 or air<=0 or solution<=0:
            raise ValueError('Hybrid ON state requires positive flows and installed modules')
        if abs(solution/air-c.reg_fixed_lg)>1e-9:
            raise ValueError('Fixed-L/G controller cannot evaluate a different L/G')
        amin,amax=regeneration_air_domain(c)
        if not amin-1e-9<=air/modules<=amax+1e-9:
            raise ValueError('Hybrid control violated per-module air/solution flow domain')
        if not self.selected(ta,w):
            s=RegeneratorInlet(ta,w,air,solution,temp,xi,c.p_atm_kpa)
            return parallel_hybrid_regenerator_block(s,modules,dong_evaluator=self.dong,switch_basis='outdoor-upper')
        # Exact homogeneity for THIS closure at fixed L/G: Chung Re exponent=1,
        # KGa ∝ both-flow scale; NTU and intensive grid states are invariant.
        # This is NOT Liu's 0.6467 exponent, an interpolation or fitted capacity.
        r=dict(self._unit(ta,w,temp,xi))
        scale=air/amax
        for key in ('m_water_desorb','m_sol_out','water_balance_residual_kg_s',
                    'salt_balance_residual_kg_s','energy_balance_residual_kw'):
            if key in r:r[key]*=scale
        r.update(module_count=modules,module_air_kg_s=air/modules,
                 module_solution_kg_s=solution/modules)
        return r

    def size(self,weather,c,absorber_air):
        amin,amax=regeneration_air_domain(c)
        upper=min(c.reg_temp_max_c,max(c.reg_temp_min_c,c.t_reg_in_target_c))
        budget=math.inf if c.reg_max_air_ratio is None else absorber_air*c.reg_max_air_ratio
        limit=None if math.isinf(budget) else math.ceil(budget/amax-1e-10)
        if limit is not None and limit<1:raise ValueError('Airflow budget cannot support one module')
        required=max(1,math.ceil(absorber_air*c.reg_min_air_ratio/amax-1e-10))
        impossible=0;peak=0.;worst='';limited_hours=0
        for row in weather.itertuples(index=False):
            if not is_operation_hour(row.time,c):continue
            w=humidity_ratio_from_trh(row.Ta_degC,row.RH_pct,c.p_atm_kpa)
            if w<=(c.target_supply_w_g_kg+c.target_humidity_tolerance_g_kg)/1000:continue
            need=absorber_air*max(w-c.target_supply_w_g_kg/1000,0)
            peak=max(peak,need)
            cap=self._unit(float(row.Ta_degC),float(w),upper,c.xi_target)['m_water_desorb']
            if cap<=1e-12:
                impossible+=1
                continue
            n=max(1,math.ceil(need/cap-1e-10))
            if n>required:required,worst=n,str(row.time)
            if limit is not None:
                domains=regeneration_vav_domains(c,limit)
                available=max((self.evaluate(row.Ta_degC,w,b,b*c.reg_fixed_lg,m,upper,c.xi_target)['m_water_desorb']
                               for m,a,b in domains),default=0.)
                limited_hours+=need>available+1e-10
        installed=required if limit is None else min(required,limit)
        design_air=min(installed*amax,budget)
        return dict(modules=installed,requiredModules=required,limited=impossible>0 or limited_hours>0 or installed<required,
                    budgetLimitedHours=int(limited_hours),zeroCapacityHours=impossible,sizingTime=worst,
                    peakLoadKgH=peak*3600,designAirKgS=design_air,
                    designSolutionKgS=design_air*c.reg_fixed_lg,airRatio=design_air/absorber_air,
                    maxAirRatio=design_air/absorber_air,airRatioBudget=c.reg_max_air_ratio,
                    capacityBasis=('dong-only-load-sized' if self.switch_basis == 'dong-only'
                                   else 'hybrid-upper-load-sized'),minAirRatio=c.reg_min_air_ratio,
                    modelProvenance=self.provenance)

    def control(self,c,ta,rh,w,h,air,solution,modules,xi,requested):
        if not self.selected(ta,w):
            trial=controlled_regeneration(c,ta,rh,w,h,air,solution,modules,xi,requested)
            def admissible(v):
                r,t,d,cap,tc=v
                if d<=0:return True
                potential=r['w_eq']-w
                actual=r['w_air_out']-w
                return (potential>1e-9 and 0<=actual<=potential*(1+1e-10) and
                        r['w_air_out']<=saturation_humidity_ratio(r['T_air_out'],c.p_atm_kpa)+1e-10)
            if admissible(trial):return trial
            if not c.reg_temp_auto_control:
                raise ValueError('Fixed Liu state violates equilibrium/saturation; refusing clipped effectiveness')
            low=trial[1];high=min(c.reg_temp_max_c,max(c.reg_temp_min_c,c.t_reg_in_target_c))
            def at(t):
                fixed=replace(c,reg_temp_auto_control=False,t_reg_in_target_c=t)
                return controlled_regeneration(fixed,ta,rh,w,h,air,solution,modules,xi,requested)
            accepted=at(high)
            if not admissible(accepted):
                raise ValueError('No physically admissible Liu control at the configured temperature limit')
            # Re-select a real operating state; never cap water transfer to force
            # epsilon=1 while retaining an inconsistent outlet or heat balance.
            for _ in range(14):
                mid=(low+high)/2
                candidate=at(mid)
                if admissible(candidate):high,accepted=mid,candidate
                else:low=mid
            return accepted
        domains=regeneration_vav_domains(c,modules)
        if not domains:raise ValueError('No feasible hybrid airflow/staging domain')
        _,amax=regeneration_air_domain(c)
        maxair=max(b for _,a,b in domains)
        upper=min(c.reg_temp_max_c,max(c.reg_temp_min_c,c.t_reg_in_target_c))
        def specific(t,x=xi):return self._unit(ta,w,t,x)['m_water_desorb']/amax
        maxspec=specific(upper)
        maximum=max(0.,maxair*maxspec)
        target_capacity=max(0.,maxair*specific(upper,c.xi_target))
        temp=upper
        # Airflow-first objective within the unchanged T limit. Cooling the
        # inlet first and then maximizing circulation is mechanically wasteful.
        # Reduce T only when the minimum allowed bank airflow is already enough.
        minair=min(a for _,a,b in domains)
        if c.reg_temp_auto_control and minair*maxspec>=requested and maxspec>0:
            lo=c.reg_temp_min_c
            lowrate=specific(lo)
            if lowrate>0 and minair*lowrate>=requested:temp=lo
            else:
                hi=upper
                for _ in range(14):
                    mid=(lo+hi)/2
                    s=specific(mid)
                    if s>0 and minair*s>=requested:hi=mid
                    else:lo=mid
                temp=hi
        spec=specific(temp)
        n,a,b=max(domains,key=lambda v:v[2])
        if spec>0:
            demand=requested/spec
            feasible=[(max(a,demand),n) for n,a,b in domains if max(a,demand)<=b+1e-10]
            if feasible:chosen_air,n=min(feasible)
            else:chosen_air=b
        else:chosen_air=b
        result=self.evaluate(ta,w,chosen_air,chosen_air*c.reg_fixed_lg,n,temp,xi)
        result.update(controlled_air_kg_s=chosen_air,controlled_solution_kg_s=chosen_air*c.reg_fixed_lg,controlled_modules=n)
        rate=result['m_water_desorb']
        # Signed evaluation is retained for diagnostics; never operate an
        # absorptive candidate as though it provided regeneration.
        duty=min(max(requested,0)/rate,1.) if rate>0 else 0.
        return result,temp,duty,maximum,target_capacity


class DongLoop(HybridLoop):
    """Dong numerical balances for every regenerator state, with no Liu fallback.

    Sizing, control trials and committed return states use the same solver.
    The inherited Chung closure and LiCl properties remain research assumptions;
    existing temperature/flow limits describe the retained device operating
    envelope, not claimed Dong experimental validity limits.
    """
    switch_basis = 'dong-only'

    @staticmethod
    def selected(ta, w):
        return True
