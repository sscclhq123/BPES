"""Publish an allowlisted, annotated copy of the LD and solar calculations."""
import ast
import hashlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
ANNOTATED = (
    "backend/solar_ld_engine.py", "backend/automatic_regenerator_design.py",
    "backend/licl_patek_klomfar.py", "backend/dong_numerical_loop.py",
    "backend/dong_regenerator.py", "backend/dong_solar_bridge.py",
    "backend/server.py", "backend/regional_temperature.py",
    "scripts/recalculate_annual.py",
)
# Only code already in the public project. Never traverse the deployment directory.
SUPPORT = (
    "backend/__init__.py", "backend/dong_paper_reference.py",
    "backend/dong_fixed_flow_study.py", "backend/dong_study_catalog.py",
    "backend/dong_native.py", "backend/dong_grid_kernel.c",
    "backend/default_load_cache.py", "backend/ld_performance.py",
    "backend/published_artifacts.py", "backend/solar_result_cache.py",
    "backend/custom_annual.py", "backend/fast_annual.py", "backend/weather_file.py",
    "backend/annual_kernel.py", "backend/annual_step_kernel.c",
    "backend/dong_study_api.py", "backend/http_response.py",
    "backend/hybrid_loop.py", "backend/chung_transfer.py", "backend/chung_dong_research.py",
    "backend/regeneration_hybrid.py", "backend/dong_transport.py",
    "backend/licl_fumo_goswami.py", "requirements.txt",
)
ANNOTATION_PREFIXES = ("# [LD] ", "# [SOLAR] ")


def read_source(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected regular source file: {path.name}")
    return path.read_bytes().replace(b"\r\n", b"\n")


def checked_copy(root, name):
    original = read_source(root / name).decode("utf-8")
    copy = read_source(root / "calculation-source" / name).decode("utf-8")
    stripped = "".join(line for line in copy.splitlines(keepends=True)
                       if not line.lstrip().startswith(ANNOTATION_PREFIXES))
    if stripped != original or copy == original:
        raise ValueError(f"Annotations must preserve the original source: {name}")
    if ast.dump(ast.parse(copy)) != ast.dump(ast.parse(original)):
        raise ValueError(f"Unexpected change to calculations: {name}")
    return copy.encode("utf-8")


def publish(root=ROOT):
    root = Path(root)
    files = {name: checked_copy(root, name) for name in ANNOTATED}
    files.update({name: read_source(root / name) for name in SUPPORT})
    for name in ("README.md", "example.py"):
        files[name] = read_source(root / "calculation-source" / name)
    files["SHA256SUMS.txt"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(files.items())
    ).encode()
    target = root / "public" / "SALDDP-Python.zip"
    target.parent.mkdir(exist_ok=True)
    with ZipFile(target, "w") as archive:
        for name, data in sorted(files.items()):
            info = ZipInfo("SALDDP-Python/" + name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED)
    return target


if __name__ == "__main__":
    print(publish())
