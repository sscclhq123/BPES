"""Exact validated Dong + solar responses; offline disk cache and bounded warm cache.

No interpolation, no solver substitution, no change to scientific assumptions.
Only validated standard annual LD cases qualify. Solar settings remain part of
the key; cached responses are copied, never shared mutable result dictionaries.
"""
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
import gzip
import hashlib
import json
import math
import os
import tempfile
import threading

DIRECTORY = Path(__file__).with_name('solar_results')
MEMORY = OrderedDict()
LOCK = threading.Lock()
SCHEMA = 'R016-exact-solar-v1'


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


@lru_cache(maxsize=1)
def sources():
    names = ('server.py', 'solar_result_cache.py', 'dong_solar_bridge.py',
             'default_load_cache.py', 'ld_performance.py', 'published_artifacts.py')
    return {n: hashlib.sha256(Path(__file__).with_name(n).read_bytes()).hexdigest() for n in names}


@lru_cache(maxsize=256)
def file_hash(path, mtime_ns, size):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def identity(payload):
    if payload.get('studyProfile') is None:
        return None
    from backend import dong_study_catalog as catalog
    record = catalog.lookup(dict(payload, studyAcknowledged=True))
    if record['status'] != 'complete':
        return None
    for name in ('targetSolarShare', 'tesSupplyTemp', 'tesReturnTemp'):
        value = payload.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return None
    if not 1 <= payload['targetSolarShare'] <= 100 or payload['tesReturnTemp'] >= payload['tesSupplyTemp']:
        return None
    if payload.get('collectorType') not in ('evacuated', 'flat'):
        return None
    from backend.dong_solar_bridge import LOADS
    snapshot = LOADS / (record['inputKey'] + '.npz')
    if snapshot.is_file():
        stat = snapshot.stat()
        snapshot_digest = file_hash(str(snapshot), stat.st_mtime_ns, stat.st_size)
    else:
        from backend.published_artifacts import entry
        item = entry('loads', record['inputKey'])
        if item is None:
            return None
        snapshot_digest = item['sha256']
    # These are all payload fields read by the fixed-flow solar calculation,
    # after catalog validation of LD inputs. UI-only selected-city lists, empty
    # legacy controls and unused legacy regen L/G do not change its result.
    solar = {n: float(payload[n]) for n in ('targetSolarShare', 'tesSupplyTemp', 'tesReturnTemp', 'buildingArea')}
    solar['collectorType'] = payload['collectorType']
    solar['annualAutoLabel'] = payload.get('regenSizingMode') == 'annual-auto'
    solar['mallParking'] = payload.get('mallParking') == 'yes'
    if solar['mallParking']:
        from backend.server import to_number
        solar['parkingArea'] = to_number(payload, 'parkingArea', 0)
        solar['parkingCollectorCoverage'] = max(0., min(100., to_number(payload, 'parkingCollectorCoverage', 35)))
    # Publication removes local-path/timing provenance. Scientific inputs and
    # hourly bytes remain in the identity; archival path labels must not break
    # an otherwise exact cache on the deployed server.
    scientific_record = {k: v for k, v in record.items() if k != 'provenance'}
    basis = dict(schema=SCHEMA, sources=sources(), record=hashlib.sha256(encode(scientific_record)).hexdigest(),
                 snapshot=snapshot_digest, solar=solar)
    return hashlib.sha256(encode(basis)).hexdigest()


def cached_result(payload):
    key = identity(payload)
    if key is None:
        return None, None
    with LOCK:
        body = MEMORY.get(key)
        if body is not None:
            MEMORY.move_to_end(key)
    origin = 'memory'
    if body is None:
        path = DIRECTORY / (key + '.json.gz')
        try:
            if path.is_file():
                encoded = path.read_bytes()
            else:
                from backend.published_artifacts import fetch
                encoded = fetch('responses', key)
                if encoded is None:
                    return key, None
            packed = json.loads(gzip.decompress(encoded))
            if packed['schema'] != SCHEMA or packed['key'] != key:
                return key, None
            body = encode(packed['response'])
            if hashlib.sha256(body).hexdigest() != packed['sha256']:
                return key, None
            origin = 'precomputed'
        except (OSError, ValueError, KeyError, TypeError, EOFError):
            return key, None
    response = json.loads(body)
    response['solarCache'] = dict(hit=True, source=origin, key=key)
    response['loadCache']['solarSizing'] = 'exact-input-cache'
    _remember(key, body)
    return key, response


def _remember(key, body):
    with LOCK:
        MEMORY[key] = body
        MEMORY.move_to_end(key)
        while len(MEMORY) > 8:
            MEMORY.popitem(last=False)


def remember_result(key, response):
    if key is not None:
        _remember(key, encode(response))
        response['solarCache'] = dict(hit=False, source='live', key=key)
    return response


def write_result(key, response, directory=DIRECTORY):
    assert key and len(key) == 64 and all(c in '0123456789abcdef' for c in key)
    response = dict(response)
    response.pop('solarCache', None)
    response['loadCache'] = dict(response['loadCache'], solarSizing='live')
    body = encode(response)
    packed = encode(dict(schema=SCHEMA, key=key, sha256=hashlib.sha256(body).hexdigest(), response=response))
    directory = Path(directory); directory.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.solar-', dir=directory)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(gzip.compress(packed, compresslevel=5, mtime=0))
        os.replace(temporary, directory / (key + '.json.gz'))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
