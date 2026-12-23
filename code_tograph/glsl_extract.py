"""Shader extraction with tree-sitter: GLSL and HLSL.

Functions, calls and ``#include``s of the shader folders. Calls resolve by
name against the file and everything it (transitively) includes, using the
argument count to pick between overloads. Built-ins (``texture``,
``normalize``, ``traceRayEXT``, ``mul``, ...) are dropped unless
``externals="all"``; type constructors (``vec3(...)``) are never calls.

C++ -> shader: the C++ extractor records string literals naming a shader
(``x.frag.spv``, or a source file: ``x.frag``, ``x.hlsl``) as
``loads_shader`` edges to ``spv:<C++ file>|<literal>``;
:func:`link_shader_loads` maps them to the shader file of that name
(``triangle.frag.spv`` -> ``triangle.frag``, the glslc / CMake convention),
by folder when several share it.
"""
from __future__ import annotations

import functools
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
# HLSL: plain files, Unreal's .usf / .ush, Unity's .compute / .cginc
HLSL_EXTS = (".hlsl", ".hlsli", ".fx", ".fxh", ".usf", ".ush", ".compute", ".cginc", ".raytrace")
# "x.ps.hlsl": as the stage extensions, plus the Direct3D names
_HLSL_STAGES = {**STAGES, ".ps": "frag", ".cs": "comp", ".hs": "tesc", ".ds": "tese", ".as": "task", ".ms": "mesh"}
SHARED_EXTS = (".h", ".inc")  # shader code only when a shader includes them
SOURCE_EXTS = (*STAGES, ".glsl", *HLSL_EXTS)
COMPILED_EXTS = (".spv", ".cso", ".dxil")
# what a C++ string literal naming a shader ends with
LITERAL_EXTS = (*SOURCE_EXTS, *COMPILED_EXTS)


def stage_of(name: str) -> str | None:
    """The stage a file name tells: ``x.frag``, ``x.fs``, ``x.frag.glsl`` or ``x.ps.hlsl``."""
    p = PurePosixPath(name.lower())
    inner = PurePosixPath(p.stem).suffix
    if p.suffix == ".glsl":
        return STAGES.get(inner)
    if p.suffix in HLSL_EXTS:
        return _HLSL_STAGES.get(inner)
    return STAGES.get(p.suffix)


# written in one of the languages only; then what is merely usual in one
_VERSION_RE = re.compile(rb"^[ \t]*#[ \t]*version\b", re.M)
_HLSL_ONLY_RE = re.compile(rb"\bSV_[A-Z]\w+|\bcbuffer\b|:\s*register\s*\(|\[\s*(?:numthreads|shader)\s*\(")
_HLSL_RE = re.compile(rb"\bfloat[234]\b")
_GLSL_RE = re.compile(rb"\bgl_\w+|\b[biud]?vec[234]\b|\blayout\s*\(")


def lang_of(name: str, raw: bytes, includer: str | None = None) -> str:
    """``glsl`` or ``hlsl``. A ``.vert`` can hold either: the text decides."""
    ext = PurePosixPath(name.lower()).suffix
    if ext in HLSL_EXTS:
        return "hlsl"
    if ext in SHARED_EXTS:
        return includer or "glsl"
    if ext == ".glsl" or _VERSION_RE.search(raw):
        return "glsl"
    return "hlsl" if _HLSL_ONLY_RE.search(raw) or _HLSL_RE.search(raw) and not _GLSL_RE.search(raw) else "glsl"


# type constructors: vecN / matN / matNxM with optional b, i, u, d prefix, floatN / floatNxM, scalar types
_TYPE_RE = re.compile(r"^(?:[biud]?vec[234]|d?mat[234](?:x[234])?"
                      r"|(?:float|double|int|uint|bool|half|real|fixed|min16\w+|(?:u?int|float)(?:16|64)_t)"
                      r"(?:[1-4](?:x[1-4])?)?)$")
# "layout(local_size_x = 64) in;" - valid GLSL the grammar does not know; it
# carries nothing we need, so it is blanked (same length: lines stay put)
_LAYOUT_IN_RE = re.compile(rb"^[ \t]*layout\s*\([^)]*\)\s*in\s*;", re.M)
# array constructors "vec2[](...)" / "float[3](...)": the grammar fails on
# the brackets; blanking them leaves a constructor call, which is not a call
# edge anyway, and the calls in its arguments are still seen
_ARRAY_CTOR_RE = re.compile(rb"(?<=[A-Za-z0-9_])\s*\[\s*\w*\s*\](?=\s*\()")
# cross-check for functions the parser may have dropped
_FUNC_RE = re.compile(r"^[ \t]*(?:[\w]+[ \t]+)+(\w+)\s*\([^;{)]*\)\s*(?::\s*\w+\s*)?\{", re.M)
# HLSL attributes ("[numthreads(8,8,1)]", "[unroll]", "[[vk::binding(0)]]"):
# the grammar knows one per function, so they are read here and blanked
_ATTR_RE = re.compile(rb"\[(?:\[[^\]\n]*\]|\s*[A-Za-z]\w*\s*(?:\((?:\"[^\"\n]*\"|[^)\"])*\))?\s*)\]")
_ATTR_STAGE_RE = re.compile(rb'\[\s*(?:(numthreads)\b|shader\s*\(\s*"(\w+)")', re.I)
_SHADER_KINDS = {"vertex": "vert", "pixel": "frag", "fragment": "frag", "compute": "comp", "kernel": "comp",
                 "geometry": "geom", "hull": "tesc", "domain": "tese", "amplification": "task", "mesh": "mesh",
                 "raygeneration": "rgen", "closesthit": "rchit", "anyhit": "rahit", "miss": "rmiss",
                 "intersection": "rint", "callable": "rcall"}
# Unreal: "RAY_TRACING_ENTRY_CLOSEST_HIT(MainCHS, FPayload, Payload, ...)" heads a function
_RAY_ENTRY_RE = re.compile(rb"^[ \t]*RAY_TRACING_ENTRY_(\w+?)(?:_\w+)?[ \t]*\(\s*(\w+)([^)]*)\)", re.M)
_RAY_STAGES = {"RAYGEN": "rgen", "CLOSEST": "rchit", "ANY": "rahit", "MISS": "rmiss", "INTERSECTION": "rint",
               "CALLABLE": "rcall"}
_PRAGMA_ENTRY_RE = re.compile(rb"^[ \t]*#[ \t]*pragma[ \t]+(vertex|fragment|geometry|hull|domain|kernel)[ \t]+(\w+)", re.M)
# a macro alone on its line ("CBUFFER_START(X)", "UNITY_BRANCH"): not HLSL
# until it is expanded, and one of them can cost the rest of the file
_MACRO_LINE_RE = re.compile(rb"^[ \t]*[A-Z][A-Z0-9_]{3,}[ \t]*(?:\([^\n;{}]*\))?[ \t]*$"
                            rb"|^[A-Z][A-Z0-9_]{3,}[ \t]*\([^\n;{}]*\)[ \t]*;$")  # "TEXTURE2D_X(float, _Tex);"
_MACRO_BEFORE_RE = re.compile(rb"^([ \t]*)([A-Z][A-Z0-9_]{3,})(?=[ \t]+(?:if|for|while|do|switch)\b)", re.M)
# read as a namespace: a block of declarations with no ";" after it
_CBUFFER_RE = re.compile(rb"^([ \t]*)[ct]buffer([ \t]+\w+)[ \t]*(?::[ \t]*register[ \t]*\([^)\n]*\))?", re.M)
_KEYWORDS = {"if", "for", "while", "switch", "return", "else", "do"}


@dataclass
class GlslOptions:
    root: Path
    dirs: list[Path]
    externals: str = "vulkan"  # only "all" keeps built-ins
    # an engine's virtual include path -> folder: {"/Engine": ".../Engine/Shaders"}
    paths: dict[str, Path] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.root = Path(self.root).resolve()
        self.dirs = [Path(d).resolve() for d in self.dirs]
        self.paths = {k.rstrip("/"): Path(v).resolve() for k, v in self.paths.items()}


@dataclass
class GlslReport:
    files: int = 0
    paths: list[str] = field(default_factory=list)  # every shader file read
    parse_errors: dict[str, list[int]] = field(default_factory=dict)  # rel file -> lines
    missed_functions: dict[str, list[str]] = field(default_factory=dict)  # regex saw, parser did not
    unresolved_includes: list[str] = field(default_factory=list)
    unmapped: dict[str, int] = field(default_factory=dict)  # virtual path ("/Engine") -> #includes below it


@dataclass
class _Func:
    name: str
    params: list[str]
    required: int  # parameters without a default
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
    lang: str = "glsl"
    entries: dict[str, str] = field(default_factory=dict)  # function -> stage, where the text says so


@functools.cache
def _parser(lang: str):
    import tree_sitter
    if lang == "hlsl":
        import tree_sitter_hlsl as grammar
    else:
        import tree_sitter_glsl as grammar

    with warnings.catch_warnings():
        # both grammars (0.2.0, latest) still return an int pointer
        warnings.simplefilter("ignore", DeprecationWarning)
        return tree_sitter.Parser(tree_sitter.Language(grammar.language()))


def _text(src: bytes, n) -> str:
    return src[n.start_byte:n.end_byte].decode("utf-8", "replace")


def _blank(m: re.Match) -> bytes:
    return re.sub(rb"[^\n]", b" ", m.group(0))


def _blank_macro_lines(src: bytes) -> bytes:
    """Blank macros standing where a statement or declaration would."""
    out, before = [], b";"  # the last character of code seen
    for line in src.split(b"\n"):
        code = line.split(b"//")[0].rstrip()
        if before in b";{}" and _MACRO_LINE_RE.match(code):
            line = b" " * len(line)
        elif code.strip() and not code.lstrip().startswith(b"#"):
            before = code[-1:]
        out.append(line)
    return b"\n".join(out)


def _attributes(raw: bytes) -> list[re.Match]:
    """``[...]`` that is an attribute, not an index (``a[i]``, ``a [i]``)."""
    def attr(m: re.Match) -> bool:
        before = raw[raw.rfind(b"\n", 0, m.start()) + 1:m.start()].rstrip()
        return not re.search(rb"[\w\])]$", before) or re.search(rb"\b(?:else|do)$", before) is not None
    return [m for m in _ATTR_RE.finditer(raw) if attr(m)]


def _hlsl_source(raw: bytes) -> tuple[bytes, list[tuple[int, str]]]:
    """The text to parse, and (end offset, stage) of attributes telling one."""
    # both shift columns, not lines
    raw = _CBUFFER_RE.sub(rb"\1namespace\2", raw)
    raw = _RAY_ENTRY_RE.sub(lambda m: b"void " + m.group(2) + b"()" + b"\n" * m.group(0).count(b"\n"), raw)
    stages, src = [], bytearray(raw)
    for m in _attributes(raw):
        src[m.start():m.end()] = _blank(m)
        s = _ATTR_STAGE_RE.search(m.group(0))
        if s:
            stage = "comp" if s.group(1) else _SHADER_KINDS.get(s.group(2).decode().lower())
            if stage:
                stages.append((m.end(), stage))
    return _blank_macro_lines(_MACRO_BEFORE_RE.sub(_blank, bytes(src))), stages


def parse_file(path: Path, rel: str, includer: str | None = None) -> _File:
    raw = path.read_bytes()
    lang = lang_of(rel, raw, includer)
    marks: list[tuple[int, str]] = []
    if lang == "hlsl":
        src, marks = _hlsl_source(raw)
    else:
        src = _ARRAY_CTOR_RE.sub(_blank, _LAYOUT_IN_RE.sub(_blank, raw))
    tree = _parser(lang).parse(src)
    info = _File(rel, path, [], [], [], set(), lang)
    if lang == "hlsl":
        info.entries = {m.group(2).decode(): _SHADER_KINDS[m.group(1).decode()] for m in _PRAGMA_ENTRY_RE.finditer(raw)}
        info.entries |= {m.group(2).decode(): _RAY_STAGES[m.group(1).decode()] for m in _RAY_ENTRY_RE.finditer(raw)
                         if m.group(1).decode() in _RAY_STAGES}

    def broken(n) -> bool:
        return n.type == "ERROR" or n.is_missing

    def walk(n) -> None:
        t = n.type
        if broken(n):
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
                if lang == "hlsl":
                    stage = next((s for end, s in marks if end <= n.start_byte and not src[end:n.start_byte].strip()), None)
                    if stage is None and re.search(r"\bSV_Target", f.signature, re.I):
                        stage = "frag"
                    if stage is not None:
                        info.entries.setdefault(f.name, stage)
            for c in n.children:  # still look for parse errors inside
                _errors(c)
            return
        for c in n.children:
            walk(c)

    def _errors(n) -> None:
        if broken(n):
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
    params, required = [], 0
    if params_node is not None:
        for p in params_node.named_children:
            if p.type in ("parameter_declaration", "optional_parameter_declaration"):
                ty = p.child_by_field_name("type")
                if ty is not None:
                    params.append(" ".join(_text(src, ty).split()))
                    required += p.type == "parameter_declaration"
    if params == ["void"]:
        params, required = [], 0
    ret = n.child_by_field_name("type")
    sig = " ".join(f"{_text(src, ret) if ret is not None else ''} {_text(src, decl)}".split())
    calls: list[tuple[str, int, int, int, int]] = []
    body = n.child_by_field_name("body")

    def walk(c) -> None:
        if c.type == "call_expression":
            fn = c.child_by_field_name("function")
            args = c.child_by_field_name("arguments")
            while fn is not None and fn.type in ("qualified_identifier", "template_function"):
                fn = fn.child_by_field_name("name")  # N::f(...), f<float>(...)
            if fn is not None and fn.type == "identifier":
                argc = len([a for a in args.named_children if a.type != "comment"]) if args is not None else 0
                calls.append((_text(src, fn), argc, c.start_point[0] + 1,
                              c.end_point[0] + 1, c.end_point[1] + 1))
        for ch in c.children:
            walk(ch)

    if body is not None:
        walk(body)
    return _Func(_text(src, name_node), params, required, n.start_point[0] + 1, n.end_point[0] + 1, sig, calls)


def _rel(root: Path, p: Path) -> str:
    try:
        return os.path.relpath(p, root).replace("\\", "/")
    except ValueError:  # another drive: an engine on C:, the project on D:
        return p.as_posix()


def _shader_files(dirs: list[Path]) -> list[Path]:
    out: set[Path] = set()
    for d in dirs:
        for p in d.rglob("*"):
            if p.suffix.lower() in SOURCE_EXTS + SHARED_EXTS and p.is_file():
                out.add(p.resolve())
    return sorted(out)


def _func_id(file: _File, f: _Func) -> str:
    return f"{file.lang}:{file.rel}#{f.name}({','.join(f.params)})"


def _virtual_head(target: str) -> str | None:
    """``/Engine`` of ``/Engine/Private/X.ush``, ``/Plugin/Fx``, ``Packages/com.x`` of Unity's paths."""
    parts = target.split("/")
    if target.startswith("/") and len(parts) > 2:
        return "/".join(parts[:3 if parts[1] == "Plugin" and len(parts) > 3 else 2])
    return "/".join(parts[:2]) if parts[0] == "Packages" and len(parts) > 2 else None


def _by_name(files) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for rel in files:
        out.setdefault(PurePosixPath(rel).name.lower(), []).append(rel)
    return out


def _find_virtual(target: str, by_name: dict[str, list[str]]) -> str | None:
    """The one shader file a virtual path can mean without being told its
    folder: ``/Plugin/Fx/Private/X.usf`` is ``Plugins/Fx/Shaders/Private/X.usf``,
    ``Packages/com.x/Y.hlsl`` is ``Library/PackageCache/com.x@1.2/Y.hlsl``."""
    head = _virtual_head(target)
    if head is None:
        return None
    owner = head.rsplit("/", 1)[-1].lower()
    rest = _parts(target)[len(_parts(head)):]
    if head == "/Engine":  # only when the engine's folder is among the shader folders
        rest = ["engine", "shaders", *rest]
    hits = [r for r in by_name.get(rest[-1], []) if _parts(r)[-len(rest):] == rest]
    if head == "/Engine":
        return hits[0] if len(hits) == 1 else None
    named = [r for r in hits if any(x == owner or x.startswith(owner + "@") for x in _parts(r)[:-len(rest)])]
    hits = named or ([] if head.startswith(("/Plugin/", "Packages/")) else hits)
    return hits[0] if len(hits) == 1 else None


def _include_candidates(f: _File, target: str, opts: GlslOptions) -> list[Path]:
    target = target.replace("\\", "/")
    for prefix in sorted(opts.paths, key=len, reverse=True):
        if target.startswith(prefix + "/"):
            return [opts.paths[prefix] / target[len(prefix) + 1:]]
    return [f.abs.parent / target] + [d / target for d in opts.dirs] + [opts.root / target]


def extract_glsl(opts: GlslOptions) -> tuple[Graph, GlslReport]:
    report = GlslReport()
    files: dict[str, _File] = {}
    found = _shader_files(opts.dirs)
    # a .h / .inc counts only when a shader includes it: next to C++ code it is C++
    todo = [(p, None) for p in found if p.suffix.lower() not in SHARED_EXTS]
    maybe = {os.path.normcase(str(p)): p for p in found if p.suffix.lower() in SHARED_EXTS}
    while todo:
        p, includer = todo.pop()
        rel = _rel(opts.root, p)
        f = files[rel] = parse_file(p, rel, includer)
        for target, _ in f.includes:
            for c in _include_candidates(f, target, opts):
                hit = maybe.pop(os.path.normcase(str(c.resolve())), None)
                if hit is not None:
                    todo.append((hit, f.lang))
    files = dict(sorted(files.items()))
    report.files = len(files)
    report.paths = sorted(str(f.abs) for f in files.values())
    by_abs = {os.path.normcase(str(f.abs)): rel for rel, f in files.items()}

    g = Graph()
    includes: dict[str, list[str]] = {}
    ends = _by_name(files)
    for rel, f in files.items():
        stage = stage_of(rel)
        attrs = {"lang": f.lang, **({"stage": stage} if stage else {})}
        resolved: list[str] = []
        for target, line in f.includes:
            cands = _include_candidates(f, target, opts)
            hit = next((by_abs[k] for c in cands if (k := os.path.normcase(str(c.resolve()))) in by_abs), None)
            head = _virtual_head(target)
            if hit is None and head and head not in opts.paths:
                hit = _find_virtual(target, ends)
            if hit is None:
                if any(c.is_file() for c in cands):
                    pass  # outside the shader folders: left out on purpose
                elif head == "/Engine":
                    pass  # Unreal's own shaders, as little part of the project as its C++
                elif head and head not in opts.paths:
                    report.unmapped[head] = report.unmapped.get(head, 0) + 1
                else:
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
            entry = f.entries.get(fn.name) or (stage if fn.name == "main" else None)
            qualified = f"{local}::{fn.name}" if stage or entry else fn.name
            g.add_node(Node(_func_id(f, fn), "function", fn.name, rel, fn.line, fn.end_line,
                            attrs={"qualified": qualified, "signature": fn.signature, "params": fn.params,
                                   "lang": f.lang, "is_method": False, "shader": f"shader:{rel}",
                                   **({"entry": entry} if entry else {})}))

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
        scope = [(files[r], fn) for r in visible(rel) for fn in files[r].funcs]
        structs = set().union(*(files[r].structs for r in visible(rel)))
        for fn in f.funcs:
            src_id = _func_id(f, fn)
            for name, argc, line, end_line, end_col in fn.calls:
                cands = [(r, c) for r, c in scope if c.name == name]
                pos = {"pos": [end_line, end_col]}
                if cands:
                    exact = [(r, c) for r, c in cands if len(c.params) == argc] \
                        or [(r, c) for r, c in cands if c.required <= argc <= len(c.params)]
                    chosen = exact or cands
                    for r, c in chosen:
                        attrs = dict(pos, ambiguous=True) if len(chosen) > 1 else dict(pos)
                        g.add_edge(Edge(src_id, "calls", _func_id(r, c), [line], attrs=attrs))
                elif opts.externals == "all" and not _TYPE_RE.match(name) and name not in structs:
                    target = f"{f.lang}-builtin:{name}"
                    g.add_node(Node(target, "external", name, attrs={"qualified": name, "origin": f.lang}))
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
    C++ file, then the GLSL one (next to a copy in HLSL)."""
    def best(ids: list[str], score) -> list[str]:
        top = max(score(i) for i in ids)
        return [i for i in ids if score(i) == top]

    want = _parts(literal)[::-1]
    here = _parts(src_file)[:-1]
    path = {i: _parts(g.nodes[i].file or "") for i in hits}
    hits = best(hits, lambda i: _common(path[i][::-1], want))
    hits = best(hits, lambda i: _common(path[i][:-1], here))
    return best(hits, lambda i: bool(g.nodes[i].attrs.get("lang") == "glsl"))


def _link_bindings(g: Graph, paths: dict[str, Path], root: Path | None) -> list[tuple[str, str, list[str]]]:
    """Unreal: a shader class is bound to one function of a .usf file
    (``spv:<file>|<path>|<function>|<stage>``), and C++ functions use the class
    (``spvclass:<class>``). Both get edges to that function."""
    shaders = {n.file: n.id for n in g.nodes.values() if n.kind == "shader" and n.file}
    by_name = _by_name(shaders)
    functions: dict[tuple[str, str], str] = {}
    for n in g.nodes.values():
        if n.kind == "function" and "shader" in n.attrs:
            functions.setdefault((n.attrs["shader"], n.name), n.id)
    bound: dict[str, list[tuple[str, dict]]] = {}
    left: list[tuple[str, str, list[str]]] = []
    uses = []
    for key, e in list(g.edges.items()):
        if e.relation != "loads_shader":
            continue
        if e.dst.startswith("spvclass:"):
            uses.append(g.edges.pop(key))
        elif e.dst.startswith("spv:") and e.dst.count("|") == 3:
            del g.edges[key]
            file, path, entry, stage = e.dst[4:].split("|")
            rel = None
            prefix = next((p for p in sorted(paths, key=len, reverse=True) if path.startswith(p + "/")), None)
            if prefix and root is not None:
                rel = _rel(root, Path(paths[prefix]) / path[len(prefix) + 1:])
            elif path.startswith("/"):
                rel = _find_virtual(path, by_name)
            else:  # before virtual paths: TEXT("MyShader"), without extension
                hits = by_name.get(PurePosixPath(path).name.lower() + ("" if path.lower().endswith(".usf") else ".usf"), [])
                rel = hits[0] if len(hits) == 1 else None
            if rel not in shaders:
                if not path.startswith("/Engine/"):  # the engine's own shaders are not part of the project
                    left.append((path, site_where(file, e.sites[0]), []))
                continue
            dst = functions.get((shaders[rel], entry), shaders[rel])
            n = g.nodes[dst]
            if n.kind == "function":
                n.attrs.setdefault("entry", stage or "entry")
                if "::" not in n.attrs["qualified"]:
                    n.attrs["qualified"] = f"{PurePosixPath(rel).name}::{n.name}"
            g.add_edge(Edge(e.src, "loads_shader", dst, e.sites, attrs={"spv": path}))
            bound.setdefault(e.src, []).append((dst, {"spv": path, "class": g.nodes[e.src].attrs.get("qualified", "")}))
    for e in uses:
        for dst, attrs in bound.get(e.dst[len("spvclass:"):], []):
            g.add_edge(Edge(e.src, "loads_shader", dst, e.sites, attrs=dict(attrs)))
    return left


def link_shader_loads(g: Graph, paths: dict[str, Path] | None = None,
                      root: Path | None = None) -> list[tuple[str, str, list[str]]]:
    """Replace ``loads_shader -> spv:<file>|<literal>`` edges with edges to shader
    nodes. Returns (literal, "file:line", the shaders it could be) for the
    literals left without one; their edges are dropped. A source file name
    matching nothing is left out: ``"x.fs"`` need not be a shader."""
    left = _link_bindings(g, {k.rstrip("/"): v for k, v in (paths or {}).items()}, root)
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
        compiled = literal.lower().endswith(COMPILED_EXTS)
        source = literal.rsplit(".", 1)[0] if compiled else literal
        names = _parts(source)
        # "x.frag.spv" is x.frag; if there is none, x.frag.glsl or x.frag.hlsl
        tries = [source] + ([source + ext for ext in (".glsl", *HLSL_EXTS)] if compiled else []) if names else []
        source, hits = next(((t, sorted(ids)) for t in tries if (ids := by_name.get(_parts(t)[-1]))), (source, []))
        src = g.nodes.get(e.src)
        sites = e.sites
        if file and src is not None and src.file != file:
            sites = [s if isinstance(s, str) else f"{file}:{s}" for s in sites]
        where = site_where(file, sites[0]) if sites else f"{file or '?'}:?"
        if len(hits) > 1:
            hits = _pick(g, hits, source, file)
        if len(hits) == 1:
            g.add_edge(Edge(e.src, "loads_shader", hits[0], sites, attrs={"spv": literal}))
        elif hits or compiled:
            unmapped.append((literal, where, [g.nodes[h].file or h for h in hits]))
    return sorted(unmapped + left)
