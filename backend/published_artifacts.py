"""Read trusted release bundles, keyed by model, city, building and temperature.

No HTTP requests, legacy cache fallbacks or pickle objects. The build creates
the manifest only after checking the identity of every case. The original safe
NPZ loader is also used here so frame types and attributes stay identical.
"""
import hashlib
import io
import json
import lzma
from functools import lru_cache
from pathlib import Path
import re
import tempfile
from zipfile import ZipFile

import numpy as np

ROOT = Path(__file__).resolve().parent
MANIFEST = ROOT/'prepared_artifacts.json'
HEX = re.compile(r'^[a-f0-9]{64}$')


@lru_cache(maxsize=1)
def manifest():
    if not MANIFEST.is_file():
        return {'schema': 2, 'loads': {}, 'responses': {}}
    data = json.loads(MANIFEST.read_bytes())
    if data.get('schema') != 2:
        raise ValueError('Unsupported annual data release')
    return data


def entry(kind, key):
    if kind not in ('loads','responses') or not isinstance(key,str) or not HEX.fullmatch(key):
        return None
    return manifest()[kind].get(key)


def fetch(kind, key):
    # On-demand solar sizing only. No remote response is authoritative.
    return None


@lru_cache(maxsize=2)
def _open(filename,digest):
    if not re.fullmatch(r'[a-z0-9_]+-[a-z_]+\.xz',filename):
        raise ValueError('Invalid bundle')
    data=(ROOT/'annual_data'/filename).read_bytes()
    if hashlib.sha256(data).hexdigest()!=digest:
        raise ValueError('Incorrect annual data digest')
    return ZipFile(io.BytesIO(lzma.decompress(data)))


def read_annual(key, directory, reader):
    item=entry('loads',key)
    if item is None:
        return None
    archive=_open(item['file'],item['sha256'])
    spec=json.loads(archive.read(key+'.frame'))
    if spec['meta']['key']!=key:
        raise ValueError('Data key mismatch')
    with tempfile.TemporaryDirectory(prefix='saldop-') as folder:
        with ZipFile(Path(folder)/(key+'.npz'),'w') as snapshot:
            for field,checksum in spec['refs'].items():
                raw=archive.read(checksum)
                if hashlib.sha256(raw).hexdigest()!=checksum:
                    raise ValueError('Hourly series verification failed')
                snapshot.writestr(field+'.npy',raw)
            meta=io.BytesIO()
            np.save(meta,np.array(json.dumps(spec['meta'],allow_nan=False)),allow_pickle=False)
            snapshot.writestr('metadata.npy',meta.getvalue())
        return reader(key,directory=Path(folder))
