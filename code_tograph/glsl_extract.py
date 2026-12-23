"""GLSL extraction with tree-sitter (see docs/design.md).

Shader files become ``shader`` nodes, ``#include`` becomes ``includes``
edges, function definitions become ``function`` nodes (lang ``glsl``) and
calls are resolved by name against the file plus everything it transitively
includes, using the argument count to pick between overloads. Built-ins
(``texture``, ``normalize``, ``traceRayEXT``, ...) are dropped unless
``externals="all"``; type constructors (``vec3(...)``) are never calls.

C++ -> shader: the C++ extractor records string literals naming a shader
(``x.frag.spv``, or a source file: ``x.frag``, ``x.vs``) as ``loads_shader``
edges to ``spv:<C++ file>|<literal>``; :func:`link_shader_loads` maps them to the shader
file of that name (``triangle.frag.spv`` -> ``triangle.frag``, the glslc /
CMake convention), by folder when several share it.
"""
from __future__ import annotations

import os
import re
import warnings
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .model import Edge, Graph, Node, site_where

STAGES = {
    ".vert": "vert", ".frag": "frag", ".comp": "comp", ".geom": "geom", ".tesc": "tesc",
    ".tese": "tese", ".rgen": "rgen", ".rchit": "rchit", ".rahit": "rahit", ".rmiss": "rmiss",
    ".rint": "rint", ".rcall": "rcall", ".mesh": "mesh", ".task": "task",
    # OpenGL habits; not .cs, which is C# more often than a compute shader
    ".vs": "vert", ".fs": "frag", ".gs": "geom", ".tcs": "tesc", ".tes": "tese", ".vsh": "vert", ".fsh": "frag",
}
INCLUDE_EXTS = (".glsl", ".h", ".inc")
EXTENSIONS = tuple(STAGES) + INCLUDE_EXTS
# what a C++ string literal naming a shader ends with
LITERAL_EXTS = (*STAGES, ".glsl", ".spv")


def stage_of(name: str) -> str | None:
    """The stage a file name tells: ``x.frag``, ``x.fs`` or ``x.frag.glsl``."""
    p = PurePosixPath(name.lower())
    return STAGES.get(p.suffix) or (STAGES.get(PurePosixPath(p.stem).suffix) if p.suffix == ".glsl" else None)

# vecN / matN / matNxM with optional b, i, u, d prefix, plus scalar types
_TYPE_RE = re.compile(r"^(?:[biud]?vec[234]|d?mat[234](?:x[234])?|float|double|int|uint|bool)$")
# "layout(local_size_x = 64) in;" - valid GLSL the grammar does not know; it
# carries nothing we need, so it is blanked (same length: lines stay put)
_LAYOUT_IN_RE = re.compile(rb"^[ \t]*layout\s*\([^)]*\)\s*in\s*;", re.M)
# array constructors "vec2[](...)" / "float[3](...)": the grammar fails on
# the brackets; blanking them leaves a constructor call, which is not a call
# edge anyway, and the calls in its arguments are still seen
_ARRAY_CTOR_RE = re.compile(rb"(?<=[A-Za-z0-9_])\s*\[\s*\w*\s*\](?=\s*\()")
# cross-check for functions the parser may have dropped
_FUNC_RE = re.compile(r"^[ \t]*(?:[\w]+[ \t]+)+(\w+)\s*\([^;{)]*\)\s*\{", re.M)
_KEYWORDS = {"if", "for", "while", "switch", "return", "else", "do"}


@dataclass
class GlslOptions:
    root: Path
    dirs: list[Path]
    externals: str = "vulkan"  # only "all" keeps built-ins

    def __post_init__(self) -> None:
        self.root = Path(self.root).resolve()
        self.dirs = [Path(d).resolve() for d in self.dirs]


@dataclass
class GlslReport:
    files: int = 0
    paths: list[str] = field(default_factory=list)  # every shader file read
    parse_errors: dict[str, list[int]] = field(default_factory=dict)  # rel file -> lines
    missed_functions: dict[str, list[str]] = field(default_factory=dict)  # regex saw, parser did not
    unresolved_includes: list[str] = field(default_factory=list)


@dataclass
class _Func:
    name: str
    params: list[str]
    line: int
    end_line: int
    signature: str
    calls: list[tuple[str, int, int, int, int]]  # name, argc, line, end line, end column


@dataclass
class _File:
    rel: str
    abs: Path
    includes: list[tuple[str, int]]
    funcs: list[_Func]
    errors: list[int]
    structs: set[str]
    version: bool = False  # has a #version line: GLSL, not HLSL in a .vert file


def _parser():
    import tree_sitter
    import tree_sitter_glsl

    with warnings.catch_warnings():
        # tree-sitter-glsl 0.2.0 (latest) still returns an int pointer
        warnings.simplefilter("ignore", DeprecationWarning)
        lang = tree_sitter.Language(tree_sitter_glsl.language())
    return tree_sitter.Parser(lang)


def _text(src: bytes, n) -> str:
    return src[n.start_byte:n.end_byte].decode("utf-8", "replace")


def _blank(m: re.Match) -> bytes:
    return re.sub(rb"[^\n]", b" ", m.group(0))


def parse_file(parser, path: Path, rel: str) -> _File:
    raw = path.read_bytes()
    src = _ARRAY_CTOR_RE.sub(_blank, _LAYOUT_IN_RE.sub(_blank, raw))
    tree = parser.parse(src)
    info = _File(rel, path, [], [], [], set(), version=re.search(rb"^[ \t]*#[ \t]*version\b", raw, re.M) is not None)

    def walk(n) -> None:
        t = n.type
        if t == "ERROR" or n.is_missing:
            info.errors.append(n.start_point[0] + 1)
        if t == "preproc_include":
            path_node = n.child_by_field_name("path")
            if path_node is not None:
                info.includes.append((_text(src, path_node).strip('"<>'), n.start_point[0] + 1))
            return
        if t == "struct_specifier":
            name = n.child_by_field_name("name")
            if name is not None:
                info.structs.add(_text(src, name))
        if t == "function_definition":
            f = _function(src, n)
            if f is not None:
                info.funcs.append(f)
            for c in n.children:  # still look for parse errors inside
                _errors(c)
            return
        for c in n.children:
            walk(c)

    def _errors(n) -> None:
        if n.type == "ERROR" or n.is_missing:
            info.errors.append(n.start_point[0] + 1)
        for c in n.children:
            _errors(c)

    walk(tree.root_node)
    info.errors = sorted(set(info.errors))
    return info


def _function(src: bytes, n) -> _Func | None:
    decl = n.child_by_field_name("declarator")
    while decl is not None and decl.type != "function_declarator":
        decl = decl.child_by_field_name("declarator")
    if decl is None:
        return None
    name_node = decl.child_by_field_name("declarator")
    params_node = decl.child_by_field_name("parameters")
    if name_node is None:
        return None
    params = []
    if params_node is not None:
        for p in params_node.named_children:
            if p.type == "parameter_declaration":
                ty = p.child_by_field_name("type")
                if ty is not None:
                    params.append(" ".join(_text(src, ty).split()))
    if params == ["void"]:
        params = []
    ret = n.child_by_field_name("type")
    sig = " ".join(f"{_text(src, ret) if ret is not None else ''} {_text(src, decl)}".split())
    calls: list[tuple[str, int, int, int, int]] = []
    body = n.child_by_field_name("body")

    def walk(c) -> None:
        if c.type == "call_expression":
            fn = c.child_by_field_name("function")
            args = c.child_by_field_name("arguments")
            if fn is not None and fn.type == "identifier":
                argc = len([a for a in args.named_children if a.type != "comment"]) if args is not None else 0
                calls.append((_text(src, fn), argc, c.start_point[0] + 1,
                              c.end_point[0] + 1, c.end_point[1] + 1))
        for ch in c.children:
            walk(ch)

    if body is not None:
        walk(body)
    return _Func(_text(src, name_node), params, n.start_point[0] + 1, n.end_point[0] + 1, sig, calls)


def _rel(root: Path, p: Path) -> str:
    return os.path.relpath(p, root).replace("\\", "/")


def _shader_files(dirs: list[Path]) -> list[Path]:
    out: set[Path] = set()
    for d in dirs:
        for p in d.rglob("*"):
            if p.is_file() and p.suffix.lower() in EXTENSIONS:
                out.add(p.resolve())
    return sorted(out)


def _func_id(rel: str, f: _Func) -> str:
    return f"glsl:{rel}#{f.name}({','.join(f.params)})"


def _include_candidates(f: _File, target: str, opts: GlslOptions) -> list[Path]:
    return [f.abs.parent / target] + [d / target for d in opts.dirs] + [opts.root / target]


def extract_glsl(opts: GlslOptions) -> tuple[Graph, GlslReport]:
    parser = _parser()
    report = GlslReport()
    files: dict[str, _File] = {}
    found = _shader_files(opts.dirs)
    # a .h / .inc counts only when a shader includes it: next to C++ code it is C++
    todo = [p for p in found if p.suffix.lower() not in (".h", ".inc")]
    maybe = {os.path.normcase(str(p)): p for p in found if p.suffix.lower() in (".h", ".inc")}
    while todo:
        p = todo.pop()
        rel = _rel(opts.root, p)
        f = files[rel] = parse_file(parser, p, rel)
        for target, _ in f.includes:
            for c in _include_candidates(f, target, opts):
                hit = maybe.pop(os.path.normcase(str(c.resolve())), None)
                if hit is not None:
                    todo.append(hit)
    files = dict(sorted(files.items()))
    report.files = len(files)
    report.paths = sorted(str(f.abs) for f in files.values())
    by_abs = {os.path.normcase(str(f.abs)): rel for rel, f in files.items()}

    g = Graph()
    includes: dict[str, list[str]] = {}
    for rel, f in files.items():
        stage = stage_of(rel)
        attrs = {"stage": stage} if stage else {}
        if f.version:
            attrs["version"] = True
        resolved: list[str] = []
        for target, line in f.includes:
            cands = _include_candidates(f, target, opts)
            hit = next((by_abs[k] for c in cands if (k := os.path.normcase(str(c.resolve()))) in by_abs), None)
            if hit is None:
                report.unresolved_includes.append(f"{rel}:{line}: #include \"{target}\"")
                continue
            resolved.append(hit)
            g.add_edge(Edge(f"shader:{rel}", "includes", f"shader:{hit}", [line]))
        includes[rel] = resolved
        g.add_node(Node(f"shader:{rel}", "shader", PurePosixPath(rel).name, rel, 1,
                        attrs={**attrs, "includes": [f"shader:{h}" for h in resolved]}))
        if f.errors:
            report.parse_errors[rel] = f.errors
        text = f.abs.read_text(encoding="utf-8", errors="replace")
        seen = {fn.name for fn in f.funcs}
        missed = sorted({m.group(1) for m in _FUNC_RE.finditer(text)} - seen - _KEYWORDS)
        if missed:
            report.missed_functions[rel] = missed

        for fn in f.funcs:
            local = PurePosixPath(rel).name
            qualified = f"{local}::{fn.name}" if stage else fn.name
            g.add_node(Node(_func_id(rel, fn), "function", fn.name, rel, fn.line, fn.end_line,
                            attrs={"qualified": qualified, "signature": fn.signature, "params": fn.params,
                                   "lang": "glsl", "is_method": False, "shader": f"shader:{rel}"}))

    def visible(rel: str) -> list[str]:
        out, stack = [], [rel]
        while stack:
            r = stack.pop()
            if r in out:
                continue
            out.append(r)
            stack.extend(includes.get(r, []))
        return out

    for rel, f in files.items():
        scope = [(r, fn) for r in visible(rel) for fn in files[r].funcs]
        structs = set().union(*(files[r].structs for r in visible(rel)))
        for fn in f.funcs:
            src_id = _func_id(rel, fn)
            for name, argc, line, end_line, end_col in fn.calls:
                cands = [(r, c) for r, c in scope if c.name == name]
                pos = {"pos": [end_line, end_col]}
                if cands:
                    exact = [(r, c) for r, c in cands if len(c.params) == argc]
                    chosen = exact or cands
                    for r, c in chosen:
                        attrs = dict(pos, ambiguous=True) if len(chosen) > 1 else dict(pos)
                        g.add_edge(Edge(src_id, "calls", _func_id(r, c), [line], attrs=attrs))
                elif opts.externals == "all" and not _TYPE_RE.match(name) and name not in structs:
                    target = f"glsl-builtin:{name}"
                    g.add_node(Node(target, "external", name, attrs={"qualified": name, "origin": "glsl"}))
                    g.add_edge(Edge(src_id, "calls", target, [line], attrs=pos))
    return g.finalize(), report


def _parts(path: str) -> list[str]:
    return [x for x in path.replace("\\", "/").lower().split("/") if x not in ("", ".", "..")]


def _common(a: list[str], b: list[str]) -> int:
    """How many leading items are the same."""
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return n


def _pick(g: Graph, hits: list[str], literal: str, src_file: str) -> list[str]:
    """Narrow down shaders sharing the literal's file name: those whose path
    ends most like the literal (``pbr/cube.vert``), then the nearest to the
    C++ file, then those with a ``#version`` line (an HLSL copy has none)."""
    def best(ids: list[str], score) -> list[str]:
        top = max(score(i) for i in ids)
        return [i for i in ids if score(i) == top]

    want = _parts(literal)[::-1]
    here = _parts(src_file)[:-1]
    path = {i: _parts(g.nodes[i].file or "") for i in hits}
    hits = best(hits, lambda i: _common(path[i][::-1], want))
    hits = best(hits, lambda i: _common(path[i][:-1], here))
    return best(hits, lambda i: bool(g.nodes[i].attrs.get("version")))


def link_shader_loads(g: Graph) -> list[tuple[str, str, list[str]]]:
    """Replace ``loads_shader -> spv:<file>|<literal>`` edges with edges to shader
    nodes. Returns (literal, "file:line", the shaders it could be) for the
    literals left without one; their edges are dropped. A source file name
    matching nothing is left out: ``"x.fs"`` need not be a shader."""
    by_name: dict[str, list[str]] = {}
    for n in g.nodes.values():
        if n.kind == "shader" and n.file:
            by_name.setdefault(PurePosixPath(n.file).name.lower(), []).append(n.id)
    unmapped: list[tuple[str, str, list[str]]] = []
    for key, e in list(g.edges.items()):
        if e.relation != "loads_shader" or not e.dst.startswith("spv:"):
            continue
        del g.edges[key]
        file, _, literal = e.dst[4:].partition("|")
        spv = literal.lower().endswith(".spv")
        source = literal[:-4] if spv else literal
        names = _parts(source)
        hits = sorted(by_name.get(names[-1], [])) if names else []
        src = g.nodes.get(e.src)
        sites = e.sites
        if file and src is not None and src.file != file:
            sites = [s if isinstance(s, str) else f"{file}:{s}" for s in sites]
        where = site_where(file, sites[0]) if sites else f"{file or '?'}:?"
        if len(hits) > 1:
            hits = _pick(g, hits, source, file)
        if len(hits) == 1:
            g.add_edge(Edge(e.src, "loads_shader", hits[0], sites, attrs={"spv": literal}))
        elif hits or spv:
            unmapped.append((literal, where, [g.nodes[h].file or h for h in hits]))
    return sorted(unmapped)
