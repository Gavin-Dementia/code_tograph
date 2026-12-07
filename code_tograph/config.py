"""Per-target settings in ``.code_tograph.toml`` at the target's root.

    build_dir = "build"                    # has compile_commands.json
    vault     = "../my-vault"
    glsl      = ["shaders"]                # optional
    only      = []                         # optional path prefixes
    externals = "vulkan"                   # optional: none | vulkan | all
    exclude   = ["third_party", "out", "build"]
    extra_args = []
    jobs      = 8                          # optional
    diagrams  = true                       # optional: Mermaid flowcharts + overview/ canvases
    hide_trivial = true                    # optional: leave getters out of the flowcharts
    entry_points = ["Engine::tick"]        # optional: entry points besides main / shader stages
    [[dispatch]]                           # optional: callables run later through a registry
    registrar  = "FrameGraph::addPass"
    dispatcher = ["FrameGraph::execute"]

Relative paths are relative to the file's directory, which is also the
project root unless ``root`` is given.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .dispatch import parse_rules

FILENAME = ".code_tograph.toml"


@dataclass
class Config:
    path: Path
    root: Path
    build_dir: Path
    vault: Path
    glsl: list[Path] = field(default_factory=list)
    only: list[str] = field(default_factory=list)
    externals: str | None = None
    exclude: list[str] | None = None
    extra_args: list[str] = field(default_factory=list)
    jobs: int | None = None
    diagrams: bool | None = None
    hide_trivial: bool | None = None
    dispatch: list = field(default_factory=list)  # [DispatchRule]
    entry_points: list[str] = field(default_factory=list)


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

    unknown = set(data) - {"root", "build_dir", "vault", "glsl", "only", "externals", "exclude",
                           "extra_args", "jobs", "diagrams", "hide_trivial", "dispatch", "entry_points"}
    if unknown:
        raise ValueError(f"{path}: unknown keys {sorted(unknown)}")
    for key in ("build_dir", "vault"):
        if key not in data:
            raise ValueError(f"{path}: '{key}' is required")
    return Config(
        path=path,
        root=p(data.get("root", ".")),
        build_dir=p(data["build_dir"]),
        vault=p(data["vault"]),
        glsl=[p(x) for x in data.get("glsl", [])],
        only=list(data.get("only", [])),
        externals=data.get("externals"),
        exclude=data.get("exclude"),
        extra_args=list(data.get("extra_args", [])),
        jobs=data.get("jobs"),
        diagrams=data.get("diagrams"),
        hide_trivial=data.get("hide_trivial"),
        dispatch=parse_rules(data.get("dispatch")),
        entry_points=[str(x) for x in data.get("entry_points", [])],
    )
