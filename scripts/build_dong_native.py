"""Build the small portable C99 kernel in the deployment's own OS/architecture.

Uses stdlib only: Python function dependencies may not be installed yet.
Never packages a macOS binary as a Linux deployment artifact.
"""
import hashlib
from pathlib import Path
import platform
import subprocess

source=Path(__file__).resolve().parents[1]/'backend'/'dong_grid_kernel.c'
target=source.parent/'native'
target.mkdir(exist_ok=True)
name='dong-'+hashlib.sha256(source.read_bytes()).hexdigest()[:16]+'-'+platform.machine()+'.so'
subprocess.run(['cc','-O3','-std=c99','-fno-fast-math','-fPIC','-shared',str(source),'-lm','-o',str(target/name)],check=True)
print('Built Dong grid kernel for',platform.system(),platform.machine(),name)
