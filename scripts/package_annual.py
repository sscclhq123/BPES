"""Package verified annual results without rounding, pickles or cross-case substitution.

Usage: python scripts/package_annual.py path/to/runs [city ...]
Input: <weather>-<preset>-<temp>.json and, for each feasible case, <inputKey>.npz.
Only the columns consumed by the web API are served. Repeated arrays are stored
once per city. Never put user uploads in these public preset bundles.
"""
import lzma, hashlib, io, json, sys, zipfile
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend import dong_study_catalog as cat, server

OUT = ROOT/'backend'/'annual_data'
# Keep the full summary and every hourly field used by the site, including weather,
# heatmaps, humidity, module utilisation and solution/air flow drill-downs.
COLUMNS = set("""
REG_WATER_DESORB_kg_h REG_MODEL
ABS_TRANSFER_actual ABS_TRANSFER_potential ABS_TRANSFER_invalid_s ABS_TRANSFER_outside_s
REG_TRANSFER_actual REG_TRANSFER_potential REG_TRANSFER_invalid_s REG_TRANSFER_outside_s
time dt_h Ta_degC RH_pct IT_COLLECTOR_Wh_m2 GT_COLLECTOR_W_m2
ABS_ON REG_ON ABS_DUTY_FRACTION REG_DUTY_FRACTION ABS_PROTECTION_HOURS
REG_CAPACITY_DEFICIT_HOURS REG_TARGET_CAPACITY_DEFICIT_HOURS AUX_ON
OA_w_kgkg TANK_xi_NEXT ABS_WATER_ABSORB_kg_h TARGET_MOISTURE_REMOVAL_kg_h
ACCEPTABLE_MIN_MOISTURE_REMOVAL_kg_h ABS_LG_CONTROLLED ABS_AIR_IN_mdot_ON_kg_s
ABS_SOL_IN_mdot_kg_s ABS_SOL_IN_T_MEAN_degC REG_SOL_IN_mdot_kg_s REG_AIR_IN_mdot_kg_s
REG_ACTIVE_MODULE_COUNT REG_ACTIVE_MODULE_COUNT_PEAK REG_AIR_ON_PEAK_kg_s
REG_SOL_ON_PEAK_kg_s REG_SOL_IN_T_CONTROLLED_degC REG_SOL_IN_LG SUPPLY_AIR_w_kgkg
REG_HX_BALANCE_RESIDUAL_kWh REG_HX_HEAT_NEED_kWh REG_HX_HEAT_FROM_TES_kWh
REG_HX_HEAT_FROM_AUX_kWh COLLECTOR_QU_TOTAL_kWh
""".split())

def encoded(obj):
    return json.dumps(obj,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()

def entry(z, name, body):
    info = zipfile.ZipInfo(name)
    z.writestr(info,body,compress_type=zipfile.ZIP_STORED)

def store_columns(z, src, key):
    refs = {}
    with np.load(src/(key+'.npz'),allow_pickle=False) as arrays:
        meta=json.loads(str(arrays['metadata']))
        assert meta['key']==key
        for tag,frame in meta['frames'].items():
            kept=[]
            for i,(name,dtype) in enumerate(frame['columns']):
                if tag=='result' and name not in COLUMNS:
                    continue
                arr=arrays[f'{tag}_{i}']
                assert len(arr)==(8760 if tag=='result' else 1)
                buf=io.BytesIO()
                np.save(buf,arr,allow_pickle=False)
                data=buf.getvalue()
                checksum=hashlib.sha256(data).hexdigest()
                if checksum not in z.NameToInfo:
                    entry(z,checksum,data)
                refs[f'{tag}_{len(kept)}']=checksum
                kept.append([name,dtype])
            if tag=='result':
                assert {n for n,t in kept}==COLUMNS
            frame['columns']=kept
    entry(z,key+'.frame',encoded(dict(meta=meta,refs=refs)))

def pack(src,city,group):
    OUT.mkdir(exist_ok=True)
    outfile=OUT/(city+'-'+group+'.xz')
    bundle=io.BytesIO()
    with zipfile.ZipFile(bundle,'w') as z:
        count=0
        for preset in cat.PRESETS:
            if group != group_for(preset): continue
            for temp in cat.TEMPERATURES:
                f=src/f'{city}-{preset}-{temp}.json'
                obj=json.loads(f.read_text(encoding='utf8'))
                key,basis=cat.identity(city,preset,temp)
                assert obj['sourceHashes']==cat.source_hashes()
                assert obj['city']==city and obj['temp']==temp
                assert cat.validate_request(dict(obj['inputs'],studyAcknowledged=True))==(city,preset,temp,None)
                if obj['status']=='infeasible':
                    design=obj['design']
                    assert design['installedModules'] is None and design['noPositiveCapacityTimes']
                    rec=dict(city=city,preset=preset,temperatureC=temp,status='infeasible',
                             inputKey=key,basis=basis,profile=cat.PROFILE,deviceValidated=False,
                             reason='제습이 필요한 시간 중 재생기 모듈의 수분 방출량이 양수가 되지 않는 구간이 있어 이 공급온도로는 설계할 수 없습니다.',
                             design=design)
                else:
                    rec=obj['record']
                    assert rec['status']=='complete' and rec['inputKey']==key and encoded(rec['basis'])==encoded(basis)
                    assert rec['annualHours']==8760 and rec['metrics']['capacityGatePass']
                    assert abs(sum(m['heatingKWh'] for m in rec['monthly'])-obj['load'])<1e-6
                    store_columns(z,src,key)
                    count+=1
                entry(z,key+'.json',encoded(rec))
    # Group identical fields across cases for repeated weather/schedules and similar loads.
    ordered=io.BytesIO()
    with zipfile.ZipFile(bundle) as z, zipfile.ZipFile(ordered,'w') as dst:
        fields={}
        for name in z.namelist():
            if name.endswith('.frame'):
                frame=json.loads(z.read(name))
                fields.update({v:k for k,v in frame['refs'].items()})
        for name in sorted(z.namelist(),key=lambda k:fields.get(k,k.split('.')[-1])):
            data=z.read(name)
            if any(p in data for p in (b'C:\\\\Users',b'/Users/',b'OneDrive',b'/home/')):
                raise ValueError("Local path in data")
            entry(dst,name,data)
    outfile.with_suffix('.tmp').write_bytes(lzma.compress(ordered.getvalue(),preset=3))
    outfile.with_suffix('.tmp').replace(outfile)
    print(city,group,count,outfile.stat().st_size,flush=True)

def group_for(preset):
    return preset if preset=='office_medium' else preset.split('_')[0]

if __name__=='__main__':
    for city in sys.argv[2:] or server.WEATHER_DATASETS:
        for group in sorted({group_for(p) for p in cat.PRESETS}):
            pack(Path(sys.argv[1]),city,group)
