"""Is the graph still in sync with the sources it was built from?

At build time the graph records a snapshot of every input file under the
project root (translation units, the project headers they include, shader
files, compile_commands.json): size, mtime and a content hash. ``status``
compares the files against that snapshot, so edits elsewhere in the work
tree (CMakeLists.txt, docs, settings) do not make the graph "stale".
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path

from .glsl_extract import LITERAL_EXTS

SHADER_EXTS = set(LITERAL_EXTS) - {".spv"}


def _key(root: Path, p: Path) -> str:
    """Root-relative posix path, or absolute posix path outside the root."""
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return p.as_posix()


def _path(root: Path, key: str) -> Path:
    p = Path(key)
    return p if p.is_absolute() else root / key


def _sha(p: Path) -> str:
    h = hashlib.sha1()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def snapshot(root: Path, files) -> dict[str, list]:
    """{key: [size, mtime_ns, sha]} for the existing files among ``files``."""
    root = root.resolve()
    out: dict[str, list] = {}
    for f in files:
        p = Path(f)
        try:
            p = p.resolve()
            st = p.stat()
        except OSError:
            continue
        if p.is_file():
            out[_key(root, p)] = [st.st_size, st.st_mtime_ns, _sha(p)]
    return dict(sorted(out.items()))


def shader_files(root: Path, dirs: list[str]) -> list[Path]:
    out = []
    for d in dirs:
        base = _path(root, d)
        if not base.is_dir():
            continue
        for dirpath, _, names in os.walk(base):
            out += [Path(dirpath) / n for n in names if Path(n).suffix.lower() in SHADER_EXTS]
    return out


@dataclass
class Freshness:
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)  # new shader files in the shader dirs

    @property
    def fresh(self) -> bool:
        return not (self.changed or self.removed or self.added)


def check(meta: dict) -> Freshness | None:
    """Compare the sources with the snapshot in ``meta``; None if the graph
    has no snapshot (built by an older version)."""
    inputs = meta.get("inputs")
    if not isinstance(inputs, dict):
        return None
    root = Path(str(meta.get("project_root", "")))
    r = Freshness()
    for key, (size, mtime, sha) in inputs.items():
        p = _path(root, key)
        try:
            st = p.stat()
        except OSError:
            r.removed.append(key)
            continue
        if st.st_size == size and st.st_mtime_ns == mtime:
            continue
        try:
            if st.st_size != size or _sha(p) != sha:
                r.changed.append(key)
        except OSError:
            r.removed.append(key)
    for p in shader_files(root, meta.get("glsl_dirs") or []):
        k = _key(root.resolve(), p.resolve())
        if k not in inputs:
            r.added.append(k)
    r.added.sort()
    return r
