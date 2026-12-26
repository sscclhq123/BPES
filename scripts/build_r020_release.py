"""Check all application bundles, materialize the catalog, and stage the site."""
from pathlib import Path
from zipfile import ZipFile
import hashlib, io, json, lzma, subprocess, sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from backend import dong_study_catalog as cat, server
from scripts.build_r004_release import stage_static


def validate(root=ROOT, *, partial=False):
    backend=root/'backend'
    out=backend/'dong_study_results'
    out.mkdir(exist_ok=True)
    manifest=dict(schema=2,loads={},responses={},checked=0,infeasible=0,
                  pressure='Patek-Klomfar 2008, absorber T and LiCl mass fraction',
                  sources=cat.source_hashes())
    expected={(city,preset,t) for city in server.WEATHER_DATASETS
              for preset in cat.PRESETS for t in cat.TEMPERATURES}
    assert len(expected)==702
    for f in sorted((backend/'annual_data').glob('*.xz')):
        encoded=f.read_bytes()
        digest=hashlib.sha256(encoded).hexdigest()
        with ZipFile(io.BytesIO(lzma.decompress(encoded))) as z:
            for n in z.namelist():
                if not n.endswith('.json'): continue
                data=z.read(n)
                rec=json.loads(data)
                triple=rec['city'],rec['preset'],rec['temperatureC']
                expected.remove(triple)
                key,basis=cat.identity(*triple)
                assert key==rec['inputKey'] and n==key+'.json' and rec['profile']==cat.PROFILE
                assert rec['basis']==json.loads(json.dumps(basis,allow_nan=False))
                assert rec['deviceValidated'] is False
                if rec['status']=='complete':
                    assert rec['metrics']['capacityGatePass'] and rec['annualHours']==8760
                    assert len(rec['monthly'])==12
                    spec=json.loads(z.read(key+'.frame'))
                    assert spec['meta']['key']==key
                    assert all(checksum in z.NameToInfo for checksum in spec['refs'].values())
                    manifest['loads'][key]=dict(file=f.name,sha256=digest)
                else:
                    assert rec['status']=='infeasible'
                    assert rec['design']['installedModules'] is None and rec['design']['noPositiveCapacityTimes']
                    manifest['infeasible']+=1
                manifest['checked']+=1
                (out/n).write_bytes(data)
    if not partial and expected:
        raise RuntimeError(f'Missing {len(expected)} annual designs')
    (backend/'prepared_artifacts.json').write_text(json.dumps(manifest,sort_keys=True),encoding='utf8')
    print('Verified',manifest['checked'],'candidates,',len(manifest['loads']),'full annual runs and',
          manifest['infeasible'],'unavailable temperatures')
    return manifest


if __name__=='__main__':
    validate()
    subprocess.run([sys.executable,str(ROOT/'scripts/build_dong_native.py')],check=True)
    from backend import annual_kernel, fast_annual
    print('Built annual step kernel:',annual_kernel.build(ROOT/'backend/native').name)
    print('Saved property table:',fast_annual.save_tables().name)
    print('Staged static assets:',stage_static(ROOT))
    from scripts.publish_calculation_source import publish
    print('Published annotated Python source:', publish(ROOT))
