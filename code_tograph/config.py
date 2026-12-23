"""Per-target settings in ``.code_tograph.toml`` at the target's root.

    build_dir = "build"                    # has compile_commands.json
    vault     = "../my-vault"
    shaders   = ["shaders"]                # optional: GLSL / HLSL folders ("glsl" works too)
    shader_paths = { "/Engine" = "C:/UE/Engine/Shaders" }  # optional: virtual #include paths
    only      = []                         # optional path prefixes
    externals = "vulkan"                   # optional: none | vulkan | all
    exclude   = ["third_party", "build"]     # optional: replaces the default list of folder names
    extra_args = []
    jobs      = 8                          # optional
    diagrams  = true                       # optional: Mermaid flowcharts + overview/ canvases
    hide_trivial = true                    # optional: leave getters out of the flowcharts
    entry_points = ["Engine::tick"]        # optional: entry points besides main / shader stages
    module_depth = 2                       # optional: folder levels per module (after src/, include/)
    changes_since = "main"                 # optional: highlight changes since a git ref
                                           #   (default: since the previous build)
    requires  = ">=0.2.1"                  # optional: minimum code_tograph version
    [[dispatch]]                           # optional: callables run later through a registry
    registrar  = "FrameGraph::addPass"
    dispatcher = ["FrameGraph::execute"]

Relative paths are relative to the file's directory, which is also the
project root unless ``root`` is given.

The file is shared by everyone on the project, whose code_tograph versions
may differ, so keys this version does not know are ignored with a warning
(``Config.warnings``) rather than rejected. ``requires`` turns a too-old
version into a clear error instead.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .dispatch import parse_rules

FILENAME = ".code_tograph.toml"
KEYS = {"root", "build_dir", "vault", "shaders", "glsl", "shader_paths", "only", "externals", "exclude", "extra_args", "jobs",
        "diagrams", "hide_trivial", "dispatch", "entry_points", "requires", "changes_since", "module_depth"}
UPDATE_HINT = ("update it: in Claude Code `/plugin marketplace update code-tograph` then `/plugin update` "
               "(or /reload-plugins); with pip `pip install -U code_tograph`")


@dataclass
class Config:
    path: Path
    root: Path
    build_dir: Path
    vault: Path
    glsl: list[Path] = field(default_factory=list)  # the shader folders, of either language
    shader_paths: dict[str, Path] = field(default_factory=dict)
    only: list[str] = field(default_factory=list)
    externals: str | None = None
    exclude: list[str] | None = None
    extra_args: list[str] = field(default_factory=list)
    jobs: int | None = None
    diagrams: bool | None = None
    hide_trivial: bool | None = None
    dispatch: list = field(default_factory=list)  # [DispatchRule]
    entry_points: list[str] = field(default_factory=list)
    changes_since: str | None = None
    module_depth: int | None = None
    warnings: list[str] = field(default_factory=list)


def _version(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.strip().split("."))


def check_requires(spec: str, path: Path, current: str = __version__) -> None:
    """``requires = ">=0.2.1"`` (or a bare version, meaning the same)."""
    want = spec.strip().removeprefix(">=")
    try:
        ok = _version(current) >= _version(want)
    except ValueError:
        raise ValueError(f"{path}: requires = {spec!r}: expected a version like \">=0.2.1\"") from None
    if not ok:
        raise ValueError(f"{path}: these settings need code_tograph >= {want.strip()}, this is {current}; "
                         + UPDATE_HINT)


def find_config(start: Path) -> Path | None:
    for d in [start.resolve(), *start.resolve().parents]:
        p = d / FILENAME
        if p.is_file():
            return p
    return None


def load_config(path: Path) -> Config:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    base = path.parent.resolve()

    def p(v: str) -> Path:
        return (base / v).resolve()

    if "requires" in data:
        check_requires(str(data["requires"]), path)
    warnings = []
    unknown = set(data) - KEYS
    if unknown:
        warnings.append(f"{path}: ignoring unknown keys {sorted(unknown)} (this is code_tograph {__version__}; "
                        "if the settings were written for a newer one, " + UPDATE_HINT + ")")
    for key in ("build_dir", "vault"):
        if key not in data:
            raise ValueError(f"{path}: '{key}' is required")
    return Config(
        path=path,
        root=p(data.get("root", ".")),
        build_dir=p(data["build_dir"]),
        vault=p(data["vault"]),
        glsl=[p(x) for x in [*data.get("shaders", []), *data.get("glsl", [])]],
        shader_paths={k: p(v) for k, v in data.get("shader_paths", {}).items()},
        only=list(data.get("only", [])),
        externals=data.get("externals"),
        exclude=data.get("exclude"),
        extra_args=list(data.get("extra_args", [])),
        jobs=data.get("jobs"),
        diagrams=data.get("diagrams"),
        hide_trivial=data.get("hide_trivial"),
        dispatch=parse_rules(data.get("dispatch"), warnings),
        entry_points=[str(x) for x in data.get("entry_points", [])],
        changes_since=str(data["changes_since"]) if data.get("changes_since") else None,
        module_depth=int(data["module_depth"]) if data.get("module_depth") else None,
        warnings=warnings,
    )
