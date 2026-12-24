"""Optional C99 acceleration of the unchanged Dong grid + PK table.

The generic callback-based Python implementation remains the reference/fallback.
No reduced mesh, state quantization, surrogate, rate correlation or fast-math.
Build with `python -m backend.dong_native --build` before packaging on Linux.
"""
import ctypes
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import platform
import subprocess
import tempfile

import numpy as np
from backend.dong_regenerator import DongRegeneratorResult, DongModelError

SOURCE = Path(__file__).with_name('dong_grid_kernel.c')


def identity():
    return hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:16] + '-' + platform.machine()


def build(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / ('dong-' + identity() + '.so')
    if not dest.exists():
        subprocess.run(['cc', '-O3', '-std=c99', '-fno-fast-math', '-fPIC',
                        '-shared', str(SOURCE), '-lm', '-o', str(dest)], check=True,
                       capture_output=True, text=True)
    return dest


@lru_cache(maxsize=1)
def kernel():
    if os.environ.get('SALDOP_DONG_REFERENCE') == '1':
        return None
    dest = SOURCE.parent / 'native' / ('dong-' + identity() + '.so')
    if not dest.is_file():
        try:
            dest = build(tempfile.mkdtemp(prefix='saldop-dong-native-'))
        except (OSError, subprocess.CalledProcessError):
            return None
    try:
        lib = ctypes.CDLL(str(dest))
        fn = lib.saldop_dong
        pointer = np.ctypeslib.ndpointer(dtype=np.float64, flags='C_CONTIGUOUS')
        fn.argtypes = [pointer,ctypes.c_int,ctypes.c_int,pointer,pointer,pointer,pointer]
        fn.restype = ctypes.c_int
        return fn
    except (OSError, AttributeError):
        return None


@lru_cache(maxsize=1)
def tables():
    from backend.dong_numerical_loop import PROPERTIES
    rows = [PROPERTIES.row(i) for i in range(501)]
    return (np.ascontiguousarray([r[0] for r in rows]),
            np.ascontiguousarray([r[1] for r in rows]),
            np.ascontiguousarray(PROPERTIES.temperatures))


def solve(ta,w,g,ts,xi,l,p,ntu,cells):
    """Return None only if acceleration unavailable; never hide physics failures."""
    fn=kernel()
    if fn is None:
        return None
    h,pv,temps=tables()
    output=np.empty(17,dtype=np.float64)
    args=np.array([ta,w,g,ts,xi,l,p,ntu],dtype=np.float64)
    error=fn(args,cells,cells,h,pv,temps,output)
    if error:
        messages={1:'supersaturated air; condensation is not modeled',
                  2:'property callback failed: PK table domain exceeded',
                  3:'invalid grid/state or solution water exhausted'}
        raise DongModelError(messages.get(error,'native Dong failure'))
    values=output.tolist()
    if np.isnan(values[10]):values[10]=None
    return DongRegeneratorResult(*values,ntu,cells,cells)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build',action='store_true',required=True)
    parser.parse_args()
    print(build(SOURCE.parent/'native'))
