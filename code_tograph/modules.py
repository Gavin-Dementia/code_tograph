"""Module skeleton: the code grouped by folder, and who depends on whom
(see docs/design.md).

A module is a folder path with the usual source roots taken out, so
``src/vulkan/frame/X.cpp`` and ``include/vulkan/frame/X.h`` are both module
``vulkan/frame``; ``depth`` keeps that many folder levels (default 2).
Dependencies are calls (and inferred registry dispatch) between functions
of different modules, and shader loads.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .model import Graph

SOURCE_ROOTS = {"src", "source", "sources", "include", "includes", "inc", "lib", "libs"}
DEPTH = 2
TOP = "(root)"  # files directly under the project root
SPLIT = 60      # a module with more functions than this ...
SPLIT_STEMS = 8  # ... and at most this many file names in its own folder is split by file name
DEP_RELS = ("calls", "dispatches", "loads_shader")


def module_of(file: str | None, depth: int = DEPTH) -> str | None:
    if not file:
        return None
    parts = list(PurePosixPath(file).parts[:-1])
    if parts and (parts[0].startswith("/") or ":" in parts[0]):
        return None  # outside the project
    if parts and parts[0].lower() in SOURCE_ROOTS:
        parts = parts[1:]  # src/vulkan/x.cpp and include/vulkan/x.h -> vulkan; src/main.cpp -> (root)
    if not parts:
        return TOP
    return "/".join(parts[:max(1, depth)])


@dataclass
class Module:
    key: str
    files: set[str] = field(default_factory=set)
    functions: list[str] = field(default_factory=list)  # functions and lambdas
    classes: list[str] = field(default_factory=list)
    shaders: list[str] = field(default_factory=list)
    uses: Counter = field(default_factory=Counter)      # module -> number of call / load edges
    used_by: Counter = field(default_factory=Counter)
    entry: Counter = field(default_factory=Counter)     # function -> callers from other modules
    loads: Counter = field(default_factory=Counter)     # the shader-load part of ``uses``
    loaded_by: Counter = field(default_factory=Counter)  # the shader-load part of ``used_by``
    split: bool = False  # one file name (X.h / X.cpp) of a large folder, not a folder

    @property
    def label(self) -> str:
        """``vulkan/VulkanContext.*`` for a module split off by file name, else the key."""
        return f"{self.key}.*" if self.split else self.key

    def calls(self, other: str) -> int:
        return self.uses[other] - self.loads[other]

    def called_by(self, other: str) -> int:
        return self.used_by[other] - self.loaded_by[other]


def edge_words(calls: int, loads: int) -> str:
    """``2 calls``, ``1 shader load``, ``1 call, 3 shader loads``."""
    parts = [f"{calls} call{'s' if calls != 1 else ''}" if calls else "",
             f"{loads} shader load{'s' if loads != 1 else ''}" if loads else ""]
    return ", ".join(x for x in parts if x)


def size_words(m: Module, fn: str = "fn") -> str:
    """``12 fn, 1 class, 2 shaders`` (zero counts left out)."""
    parts = [f"{len(m.functions)} {fn}" if m.functions else "",
             f"{len(m.classes)} class{'es' if len(m.classes) != 1 else ''}" if m.classes else "",
             f"{len(m.shaders)} shader{'s' if len(m.shaders) != 1 else ''}" if m.shaders else ""]
    return ", ".join(x for x in parts if x) or f"0 {fn}"


def cycles(mods: dict[str, Module]) -> list[tuple[str, str, int, int]]:
    """Pairs of modules calling each other: (a, b, calls a -> b, calls b -> a),
    the heavier direction first (the other one is usually the edge to cut)."""
    out = []
    for a, m in mods.items():
        for b in m.uses:
            if a < b and b in mods and m.calls(b) and mods[b].calls(a):
                x, y = m.calls(b), mods[b].calls(a)
                out.append((a, b, x, y) if x >= y else (b, a, y, x))
    return sorted(out, key=lambda t: (-(t[2] + t[3]), t[0], t[1]))


def depth_of(g: Graph) -> int:
    try:
        return max(1, int(g.meta.get("module_depth") or DEPTH))
    except (TypeError, ValueError):
        return DEPTH


def _folder_key(file: str) -> str:
    """The module key a file would have with unlimited depth."""
    return module_of(file, 10 ** 6) or ""


def _splits(g: Graph, depth: int) -> dict[str, str]:
    """{file: split module key} for big modules whose own folder holds a few
    large files (e.g. ``vulkan`` -> ``vulkan/VulkanContext``,
    ``vulkan/RenderSettings``; a class's .h and .cpp share the file name)."""
    size: dict[str, int] = {}
    own: dict[str, dict[str, set[str]]] = {}  # module -> file stem -> files directly in its folder
    for n in g.nodes.values():
        if n.kind not in ("function", "lambda") or not n.file or (n.kind == "function" and not n.defined):
            continue
        key = module_of(n.file, depth)
        if key is None or key == TOP:
            continue
        size[key] = size.get(key, 0) + 1
        if _folder_key(n.file) == key:
            own.setdefault(key, {}).setdefault(PurePosixPath(n.file).stem.split(".")[0], set()).add(n.file)
    out: dict[str, str] = {}
    for key, stems in own.items():
        if size[key] > SPLIT and 1 < len(stems) <= SPLIT_STEMS:
            for stem, files in stems.items():
                out.update({f: f"{key}/{stem}" for f in files})
    return out


def module_for(file: str | None, mods: dict[str, Module], depth: int = DEPTH) -> str | None:
    """The module of a file, split modules included (for files no longer in the graph)."""
    for k, m in mods.items():
        if file in m.files:
            return k
    key = module_of(file, depth)
    if key is not None and file and f"{key}/{PurePosixPath(file).stem.split('.')[0]}" in mods:
        return f"{key}/{PurePosixPath(file).stem.split('.')[0]}"
    return key


def build_modules(g: Graph, depth: int | None = None) -> tuple[dict[str, Module], dict[str, str]]:
    """-> ({key: Module}, {node id: module key})."""
    depth = depth or depth_of(g)
    split = _splits(g, depth)
    mods: dict[str, Module] = {}
    of: dict[str, str] = {}
    for n in g.nodes.values():
        if n.kind not in ("function", "lambda", "class", "shader") or not n.file:
            continue
        if n.kind == "function" and not n.defined:
            continue
        key = split.get(n.file) or module_of(n.file, depth)
        if key is None:
            continue
        m = mods.setdefault(key, Module(key, split=n.file in split))
        m.files.add(n.file)
        of[n.id] = key
        {"function": m.functions, "lambda": m.functions, "class": m.classes, "shader": m.shaders}[n.kind].append(n.id)
    for e in g.edges.values():
        if e.relation not in DEP_RELS:
            continue
        a, b = of.get(e.src), of.get(e.dst)
        if a is None or b is None or a == b:
            continue
        mods[a].uses[b] += 1
        mods[b].used_by[a] += 1
        mods[b].entry[e.dst] += 1
        if e.relation == "loads_shader":
            mods[a].loads[b] += 1
            mods[b].loaded_by[a] += 1
    return dict(sorted(mods.items())), of


def change_counts(rec: dict | None, of: dict[str, str], mods: dict[str, Module] | None = None,
                  depth: int = DEPTH) -> dict[str, Counter]:
    """Changed functions per module, by status, from a change record
    (``Graph.meta["changes"]``); removed ones are placed by their old file."""
    out: dict[str, Counter] = {}
    for i in (rec or {}).get("items") or []:
        key = of.get(i["id"]) if i["status"] != "removed" else module_for(i.get("file"), mods or {}, depth)
        if key is not None:
            out.setdefault(key, Counter())[i["status"]] += 1
    return out


def changed_label(c: Counter | None) -> str:
    """``3 modified``, or ``2 changed (1 added, 1 removed)``; empty when nothing changed."""
    if not c:
        return ""
    n = sum(c.values())
    parts = [f"{c[s]} {s}" for s in ("added", "modified", "removed") if c.get(s)]
    return parts[0] if len(parts) == 1 else f"{n} changed ({', '.join(parts)})"


def layers(mods: dict[str, Module], starts: list[str] | None = None) -> list[list[str]]:
    """Columns for a left-to-right drawing, callers left of callees.
    A depth-first walk over "calls into", from ``starts`` (the modules
    holding the entry points) and then from modules nobody calls, marks the
    edges that close a cycle; without them, each module goes one column right
    of its rightmost caller."""
    order = [k for k in (starts or []) if k in mods]
    order += sorted((k for k in mods if not mods[k].used_by), key=lambda k: k)
    order += sorted(mods, key=lambda k: (len(mods[k].used_by), k))
    back: set[tuple[str, str]] = set()
    state: dict[str, int] = {}
    for root in order:
        if root in state:
            continue
        stack = [(root, iter(sorted(mods[root].uses, key=lambda d: (-mods[root].uses[d], d))))]
        state[root] = 1
        while stack:
            k, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[k] = 2
                stack.pop()
            elif nxt not in mods:
                continue
            elif state.get(nxt) == 1:
                back.add((k, nxt))
            elif nxt not in state:
                state[nxt] = 1
                stack.append((nxt, iter(sorted(mods[nxt].uses, key=lambda d: (-mods[nxt].uses[d], d)))))
    col: dict[str, int] = {}

    def column(k: str) -> int:
        if k not in col:
            col[k] = 0  # guard; the remaining edges have no cycle
            col[k] = max([column(u) + 1 for u in mods[k].used_by if u in mods and (u, k) not in back] or [0])
        return col[k]

    for k in mods:
        column(k)
    out: dict[int, list[str]] = {}
    for k, c in col.items():
        out.setdefault(c, []).append(k)
    return [sorted(out[c]) for c in sorted(out)]


def note_name(key: str) -> str:
    """Note file name for a module: ``vulkan/frame`` -> ``vulkan.frame (module)``."""
    return key.replace("/", ".") + " (module)"


def canvas(mods: dict[str, Module], starts: list[str] | None = None, min_edges: int = 1,
           changed: dict[str, Counter] | None = None) -> str:
    """overview/Modules.canvas: one box per module (linking its note),
    columns by dependency, arrows labelled with the number of calls;
    modules with changed functions are red and say how many."""
    import hashlib

    def cid(s: str) -> str:
        return hashlib.sha1(s.encode()).hexdigest()[:16]

    nodes, edges = [], []
    x = 0
    for column in layers(mods, starts):
        width = max(220, max(10 * len(note_name(k)) + 40 for k in column))
        for i, k in enumerate(column):
            m = mods[k]
            text = (f"[[{note_name(k)}|{k}]]\n{len(m.functions)} functions"
                    + (f", {len(m.classes)} class{'es' if len(m.classes) != 1 else ''}" if m.classes else "")
                    + (f", {len(m.shaders)} shader{'s' if len(m.shaders) != 1 else ''}" if m.shaders else ""))
            chg = changed_label((changed or {}).get(k))
            box = {"id": cid(k), "type": "text", "text": text + (f"\n**{chg}**" if chg else ""),
                   "x": x, "y": i * 130, "width": max(width, 10 * len(chg) + 40), "height": 100 if chg else 80}
            if chg:
                box["color"] = "1"
            nodes.append(box)
        x += width + 160
    for k, m in mods.items():
        for dst, n in sorted(m.uses.items()):
            if n >= min_edges and dst in mods:
                edges.append({"id": cid(f"{k}->{dst}"), "fromNode": cid(k), "fromSide": "right",
                              "toNode": cid(dst), "toSide": "left", "label": str(n)})
    return json.dumps({"nodes": nodes, "edges": edges}, indent=1) + "\n"
