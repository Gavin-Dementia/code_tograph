"""``code-tograph init``: find a usable build directory and suggest settings.

Scans the project for CMake build directories (``CMakeCache.txt``), shows
which generator each uses and whether it has ``compile_commands.json``,
and prints a ``.code_tograph.toml`` (written only with ``--write``).
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import FILENAME
from .cpp_extract import DEFAULT_EXCLUDE
from .glsl_extract import SOURCE_EXTS

USABLE = ("Ninja", "Ninja Multi-Config", "Unix Makefiles", "MinGW Makefiles", "MSYS Makefiles",
          "NMake Makefiles", "NMake Makefiles JOM", "Watcom WMake")
SKIP_DIRS = {".git", ".svn", ".hg", "node_modules", ".venv", "venv", "__pycache__", ".vs", ".idea",
             ".code_tograph", "CMakeFiles"}
MAX_DEPTH = 5


@dataclass
class BuildDir:
    path: Path
    generator: str
    export: bool
    has_db: bool

    @property
    def usable(self) -> bool:
        return self.generator in USABLE


def _cache_value(text: str, key: str) -> str | None:
    m = re.search(rf"^{re.escape(key)}:[A-Z]+=(.*)$", text, re.M)
    return m.group(1).strip() if m else None


def find_build_dirs(root: Path) -> list[BuildDir]:
    out = []
    root = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and depth < MAX_DEPTH)
        if "CMakeCache.txt" in filenames:
            d = Path(dirpath)
            try:
                text = (d / "CMakeCache.txt").read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            out.append(BuildDir(d, _cache_value(text, "CMAKE_GENERATOR") or "?",
                                (_cache_value(text, "CMAKE_EXPORT_COMPILE_COMMANDS") or "").upper()
                                in ("ON", "1", "TRUE", "YES"),
                                (d / "compile_commands.json").is_file()))
            dirnames[:] = []  # nothing to find inside a build tree
    return out


def find_shader_dirs(root: Path, build_dirs: list[Path]) -> list[Path]:
    """Top-most directories holding shader sources, outside build trees."""
    exts = set(SOURCE_EXTS)
    builds = {b.resolve() for b in build_dirs}
    hits: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        d = Path(dirpath).resolve()
        depth = len(d.relative_to(root.resolve()).parts)
        dirnames[:] = sorted(x for x in dirnames
                             if x not in SKIP_DIRS and depth < MAX_DEPTH and (d / x).resolve() not in builds
                             and x not in DEFAULT_EXCLUDE)
        if any(Path(f).suffix.lower() in exts for f in filenames):
            if not any(d == h or h in d.parents for h in hits):
                hits.append(d)
                dirnames[:] = []
    if len(hits) > 5:  # one folder per demo: name their top-level folders instead
        top = root.resolve()
        hits = sorted({top / h.relative_to(top).parts[0] for h in hits if h != top})
    return hits


def _rel(root: Path, p: Path) -> str:
    try:
        return p.resolve().relative_to(root.resolve()).as_posix() or "."
    except ValueError:
        return p.resolve().as_posix()


def _project_root(start: Path) -> Path:
    try:
        r = subprocess.run(["git", "-C", str(start), "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            return Path(r.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return start


def suggest_config(root: Path, build: BuildDir, shaders: list[Path]) -> str:
    lines = [f'build_dir = "{_rel(root, build.path)}"',
             f'vault     = "../{root.resolve().name}-vault"']
    if shaders:
        lines.append("shaders   = [" + ", ".join(f'"{_rel(root, s)}"' for s in shaders) + "]")
    return "\n".join(lines) + "\n"


HOW_TO_EXPORT = """\
Turn on compile_commands.json for {dir} in one of these ways, then configure again:
  a) CMakeLists.txt (top level):  set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
  b) command line:                cmake -S . -B {dir} -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
  c) CMakePresets.json preset:    "cacheVariables": {{ "CMAKE_EXPORT_COMPILE_COMMANDS": "ON" }}
Configuring is enough; no build needed."""

NO_NINJA = """\
No build directory uses a generator that writes compile_commands.json
(Visual Studio and Xcode generators do not). Add a Ninja build next to it:
  cmake -S . -B build-ninja -G Ninja -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
{win}Then run `code-tograph init` again."""

WIN_NOTE = """\
On Windows run it from a "Developer PowerShell for VS" / "x64 Native Tools Command
Prompt" (Visual Studio ships ninja and sets up the compiler there).
"""


UNREAL = """\
Unreal project, but no .vscode/compileCommands_*.json, which lists how each file is compiled.
Build the project once, then let Unreal write it, in one of these ways:
  a) in the editor:  Tools > Refresh Visual Studio Code Project
  b) command line:   <engine folder>\\Engine\\Build\\BatchFiles\\Build.bat -projectfiles "-project={project}" -game -rocket -progress -VSCode
VS Code itself is not needed. Then run `code-tograph init` again."""


def find_unreal(start: Path) -> Path | None:
    """The .uproject of the project ``start`` is in."""
    for d in [start.resolve(), *start.resolve().parents]:
        hit = next(iter(sorted(d.glob("*.uproject"))), None)
        if hit is not None:
            return hit
    return None


def unreal_config(uproject: Path) -> str | None:
    """Settings for an Unreal project; None when its compile commands are missing."""
    root = uproject.parent
    lists = sorted((root / ".vscode").glob("compileCommands_*.json"))
    # one is named after the project, "Default" covers the same files
    best = next((p for p in lists if p.stem == f"compileCommands_{uproject.stem}"), lists[0] if lists else None)
    if best is None:
        return None
    lines = [f'build_dir = "{_rel(root, best)}"', f'vault     = "../{root.name}-vault"']
    shaders = [d.name for d in (root / "Shaders", root / "Plugins") if d.is_dir()]
    if shaders:
        lines.append("shaders   = [" + ", ".join(f'"{s}"' for s in shaders) + "]")
    return "\n".join(lines) + "\n"


def _suggest(root: Path, cfg: str, write: bool, out) -> int:
    target = root / FILENAME
    if target.exists():
        print(f"\n{FILENAME} already exists; suggested settings for comparison:\n\n{cfg}", file=out)
    elif write:
        target.write_text(cfg, encoding="utf-8")
        print(f"\nwrote {target}:\n\n{cfg}\nnext: code-tograph", file=out)
    else:
        print(f"\nsuggested {FILENAME} (run with --write to create it):\n\n{cfg}", file=out)
    return 0


def main(argv: list[str] | None = None, out=None) -> int:
    out = out or sys.stdout
    p = argparse.ArgumentParser(prog="code-tograph init", description=__doc__.split("\n")[0])
    p.add_argument("--root", type=Path, help="project root (default: git top level of the current dir)")
    p.add_argument("--write", action="store_true", help=f"write {FILENAME} (never overwrites)")
    args = p.parse_args(argv)
    uproject = find_unreal(args.root or Path.cwd())
    root = (args.root or (uproject.parent if uproject else _project_root(Path.cwd()))).resolve()
    print(f"project: {root}", file=out)
    if uproject is not None:
        cfg = unreal_config(uproject)
        if cfg is None:
            print("\n" + UNREAL.format(project=uproject), file=out)
            return 2
        return _suggest(uproject.parent, cfg, args.write, out)

    builds = find_build_dirs(root)
    if builds:
        print("build directories:", file=out)
        for b in builds:
            state = ("ready" if b.usable and b.has_db else
                     "export off" if b.usable else "generator cannot export")
            print(f"  {_rel(root, b.path):30} {b.generator:24} {state}", file=out)
    else:
        print("no configured CMake build directory found (no CMakeCache.txt)", file=out)

    ready = [b for b in builds if b.usable and b.has_db]
    if not ready:
        usable = [b for b in builds if b.usable]
        if usable:
            print("\n" + HOW_TO_EXPORT.format(dir=_rel(root, usable[0].path)), file=out)
        else:
            print("\n" + NO_NINJA.format(win=WIN_NOTE if os.name == "nt" else ""), file=out)
        return 2

    build = ready[0]
    shaders = find_shader_dirs(root, [b.path for b in builds])
    return _suggest(root, suggest_config(root, build, shaders), args.write, out)
