"""Package reviewed calculations and an explicit, non-secret static output."""
from pathlib import Path
import shutil


def stage_static(root):
    root = Path(root).resolve()
    public = root / 'public'
    selected = ['index.html', 'styles.css', 'app.js', 'vendor', 'studio']
    sources = []
    for item in selected:
        source = root / item
        if source.is_symlink():
            raise RuntimeError(f'Symlink not allowed: {item}')
        candidates = list(source.rglob('*')) if source.is_dir() else [source]
        for candidate in candidates:
            if candidate.is_symlink():
                raise RuntimeError(f'Symlink not allowed: {candidate}')
            if candidate.is_file():
                sources.append(candidate)
    public.mkdir(exist_ok=True)
    for source in sources:
        dest = public / source.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    return len(sources)
