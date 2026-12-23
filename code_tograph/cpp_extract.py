"""C++ extraction via libclang over compile_commands.json (see docs/design.md).

Every function defined in the project and every call between them, resolved
by the compiler front end. One worker per translation unit returns a plain
dict (libclang objects are not picklable); the results are merged with
:meth:`code_tograph.model.Graph.merge`.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .fileio import write_atomic
from .glsl_extract import LITERAL_EXTS
from .model import Edge, Graph, Node

# Directory names holding other people's code or build output. ``_deps`` is
# where CMake's FetchContent puts what it downloads.
DEFAULT_EXCLUDE = ("third_party", "external", "extern", "vendor", "_deps", "out", "build",
                   "Intermediate")  # the last one: what Unreal generates

# Added to cl-style commands: libclang (PyPI wheel, clang 18) is older than
# what recent MSVC STL headers require. These only relax version checks so
# the headers parse; they do not change which project code is compiled.
MSVC_COMPAT_ARGS = (
    "-D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH",
    "-D__builtin_verbose_trap(category,message)=__builtin_trap()",
    # C++20 / C++23 type traits of the STL in MSVC 14.5x, which expects clang 20 or newer
    "-D__is_layout_compatible=__is_same",
    "-D__is_pointer_interconvertible_base_of=__is_base_of",
    "-D__builtin_is_implicit_lifetime=__is_trivially_copyable",
    "-D__reference_converts_from_temporary(to,from)=false",
)
# The same for Apple's SDK, whose libc++ uses builtins newer than clang 18.
# The stand-ins are close enough to parse them, not to compile with.
MACOS_COMPAT_ARGS = (
    "-D__is_nothrow_convertible=__is_convertible",
    "-D__builtin_ctzg(x,...)=((x)?__builtin_ctzll(x):(int)(sizeof(x)*8))",
    "-D__builtin_popcountg(x)=__builtin_popcountll(x)",
    "-D__builtin_clzg(x,...)=((x)?__builtin_clzll(x)-(int)(64-sizeof(x)*8):(int)(sizeof(x)*8))",
)
EXTERNALS_MODES = ("none", "vulkan", "all")


@dataclass
class CompileJob:
    file: str  # absolute
    directory: str  # absolute
    args: list[str]  # cleaned, without compiler / source / outputs

    def key(self) -> str:
        blob = json.dumps([self.file, self.directory, self.args])
        return hashlib.sha1(blob.encode()).hexdigest()


@dataclass
class ExtractOptions:
    root: Path
    exclude: tuple[str, ...] = DEFAULT_EXCLUDE
    externals: str = "vulkan"  # none | vulkan | all
    only: list[str] = field(default_factory=list)  # project-relative path prefixes
    extra_args: list[str] = field(default_factory=list)  # appended to every TU's command
    build_dir: Path | None = None  # not project code if it is a separate build tree

    def __post_init__(self) -> None:
        self.root = Path(self.root).resolve()
        if self.externals not in EXTERNALS_MODES:
            raise ValueError(f"externals must be one of {EXTERNALS_MODES}")
        self.only = [p.replace("\\", "/").strip("/") for p in self.only]
        # Only a CMake build tree of its own: a compile_commands.json can also
        # lie next to the sources (an in-source build, bear, a copy).
        b = Path(self.build_dir).resolve() if self.build_dir else None
        own_tree = b is not None and (b / "CMakeCache.txt").is_file() and not (b / "CMakeLists.txt").is_file()
        self._build_rel = _rel_inside(str(b), str(self.root)) if own_tree else None

    def excluded(self, rel: str) -> bool:
        """Is this project-relative file third-party code or build output?"""
        if any(p in self.exclude for p in rel.split("/")[:-1]):
            return True
        b = self._build_rel
        return b is not None and os.path.normcase(rel).startswith(os.path.normcase(b + "/"))

    def in_only(self, rel: str) -> bool:
        return not self.only or any(rel == p or rel.startswith(p + "/") for p in self.only)


@dataclass
class ExtractReport:
    parsed: int = 0
    cached: int = 0
    errors: dict[str, list[str]] = field(default_factory=dict)  # rel file -> messages
    failed: list[str] = field(default_factory=list)  # TUs libclang could not load
    inputs: set[str] = field(default_factory=set)  # project files the graph depends on
    unresolved: list[list[str]] = field(default_factory=list)  # [name, "file:line"] of calls without a target
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# compile_commands.json


def split_windows_command(cmd: str) -> list[str]:
    """Split like CommandLineToArgvW (MSVC/Ninja commands on Windows)."""
    out: list[str] = []
    cur: list[str] = []
    in_arg = in_quote = False
    i, n = 0, len(cmd)
    while i < n:
        c = cmd[i]
        if c == "\\":
            j = i
            while j < n and cmd[j] == "\\":
                j += 1
            count = j - i
            if j < n and cmd[j] == '"':
                cur.append("\\" * (count // 2))
                if count % 2:
                    cur.append('"')
                    i = j + 1
                else:
                    i = j
                in_arg = True
                continue
            cur.append("\\" * count)
            in_arg = True
            i = j
            continue
        if c == '"':
            in_quote = not in_quote
            in_arg = True
        elif c in " \t" and not in_quote:
            if in_arg:
                out.append("".join(cur))
                cur, in_arg = [], False
        else:
            cur.append(c)
            in_arg = True
        i += 1
    if in_arg:
        out.append("".join(cur))
    return out


def expand_response_files(args: list[str], directory: str, depth: int = 0) -> list[str]:
    """Replace ``@file`` by the arguments in it, as compilers do (libclang does
    not). Unreal's build puts nearly everything there."""
    out: list[str] = []
    for a in args:
        path = os.path.join(directory, a[1:].strip('"'))
        if not a.startswith("@") or depth > 4 or not os.path.isfile(path):
            out.append(a)
            continue
        data = Path(path).read_bytes()
        text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", "replace")
        inner = [x for line in text.splitlines() for x in split_windows_command(line)]
        out += expand_response_files(inner, directory, depth + 1)
    return out


def _is_cl(compiler: str) -> bool:
    base = re.split(r"[\\/]", compiler)[-1].lower()
    return base in ("cl", "cl.exe", "clang-cl", "clang-cl.exe")


# Options that only name outputs; dropped. Values: number of extra args taken.
_GCC_DROP = {"-c": 0, "-o": 1, "-MF": 1, "-MT": 1, "-MQ": 1, "-MD": 0, "-MMD": 0, "-M": 0, "-MM": 0}
_CL_DROP_PREFIX = ("/Fo", "-Fo", "/Fd", "-Fd", "/Fe", "-Fe", "/Fp", "-Fp", "/Yu", "-Yu", "/Yc", "-Yc",
                   "/Fa", "-Fa", "/Fi", "-Fi", "/FR", "-FR", "/Fr", "-Fr")
_CL_DROP_EXACT = {"/c", "-c", "/FS", "-FS", "/showIncludes", "-showIncludes", "/Gm-", "/Zi", "-Zi",
                  "/ZI", "-ZI", "/Z7", "-Z7"}


def _same_path(a: str, b: str, directory: str) -> bool:
    na = os.path.normcase(os.path.normpath(os.path.join(directory, a)))
    nb = os.path.normcase(os.path.normpath(os.path.join(directory, b)))
    return na == nb


def clean_args(raw: list[str], source: str, directory: str = "") -> tuple[list[str], bool]:
    """Drop compiler, source file and output-only flags. Returns (args, is_cl)."""
    if not raw:
        return [], False
    cl = _is_cl(raw[0]) or "--driver-mode=cl" in raw
    out: list[str] = ["--driver-mode=cl"] if cl else []
    i = 1
    while i < len(raw):
        a = raw[i]
        i += 1
        if a == "--driver-mode=cl" or a == "--":
            continue
        if _same_path(a, source, directory):
            continue
        if cl:
            if a in _CL_DROP_EXACT or a.startswith(_CL_DROP_PREFIX):
                continue
            if a == "-o":
                i += 1
                continue
        else:
            if a in _GCC_DROP:
                i += _GCC_DROP[a]
                continue
        out.append(a)
    return out, cl


def _vscode_standard(path: Path) -> str:
    try:
        text = (path.parent / "c_cpp_properties.json").read_text(encoding="utf-8-sig")
    except OSError:
        text = ""
    m = re.search(r'"cppStandard"\s*:\s*"(c\+\+\w+)"', text)
    return m.group(1) if m else "c++20"


def load_compile_commands(build_dir: Path | str) -> list[CompileJob]:
    path = Path(build_dir)
    if not path.is_file():  # Unreal's VS Code files name it differently: the file itself works too
        path = path / "compile_commands.json"
    if not path.is_file():
        raise FileNotFoundError(
            f"{path} not found - configure the target with CMAKE_EXPORT_COMPILE_COMMANDS=ON "
            "and a Ninja/Makefiles generator"
        )
    entries = json.loads(path.read_text(encoding="utf-8"))
    jobs: list[CompileJob] = []
    seen: set[str] = set()
    for e in entries:
        directory = os.path.normpath(e["directory"])
        file = os.path.normpath(os.path.join(directory, e["file"]))
        if file.lower().endswith((".h", ".hpp", ".inl", ".cs")):
            continue  # Unreal lists headers and its build scripts too
        if "arguments" in e:
            raw = list(e["arguments"])
        else:
            raw = split_windows_command(e["command"]) if os.name == "nt" else shlex.split(e["command"])
        args, cl = clean_args(expand_response_files(raw, directory), e["file"], directory)
        if cl:
            args += MSVC_COMPAT_ARGS
        if path.name.startswith("compileCommands_") and not any(re.match(r"[-/]std[:=]", a) for a in args):
            args.append(("/std:" if cl else "-std=") + _vscode_standard(path))  # left out of these files
        job = CompileJob(file=file, directory=directory, args=args)
        k = os.path.normcase(file)
        if k in seen:  # same TU listed twice (several targets) - parse once
            continue
        seen.add(k)
        jobs.append(job)
    return jobs


# ---------------------------------------------------------------------------
# the compiler's own headers

# stddef.h, stdarg.h, ... belong to the compiler, not to the C++ library, and
# the PyPI libclang wheel does not ship them. MSVC brings its own; elsewhere
# every file including a standard header would stop at the first of them.
_BUILTIN_HEADERS = "#include <stddef.h>\n#include <stdarg.h>\n#include <float.h>\n"
# the wheel is clang 18, so headers of that version first
_CLANGS = ("clang-18", "clang", "clang-19", "clang-20", "clang-21", "clang-22", "clang-17", "clang-16")
_GCCS = ("gcc", "g++", "cc")
NO_BUILTIN_HEADERS = (
    "the compiler's own headers (stddef.h, ...) were not found, so files including standard headers will be "
    "incomplete: install clang (or gcc) and build again, or give their place with --extra-arg=-resource-dir=<dir>"
)


# clang and gcc refuse `struct S { int a = 1; }; void f(S s = S());` inside a
# class, MSVC does not (CWG 1397); clang keeps the function, its body and the calls
_KEPT_ANYWAY = re.compile(r"default member initializer for '.*' needed within definition of enclosing class")


def _loses_code(d) -> bool:
    """Whether a diagnostic can cost calls. An error that a -W option turns off
    is a warning by nature (a /WX or -Werror build, or one clang makes an error
    by default): clang has understood the code."""
    if d.severity < d.Error:
        return False
    return d.severity > d.Error or not (d.option or _KEPT_ANYWAY.match(d.spelling))


def _parses(text: str, args: list[str]) -> bool:
    ci = _ci()
    try:
        tu = ci.Index.create().parse("code_tograph_probe.cpp", args=["-xc++", *args],
                                     unsaved_files=[("code_tograph_probe.cpp", text)])
    except ci.TranslationUnitLoadError:
        return False
    return not any(_loses_code(d) for d in tu.diagnostics)


def _finds_builtin_headers(args: list[str]) -> bool:
    return _parses(_BUILTIN_HEADERS, args)


def _lacks(builtin: str) -> bool:
    return not _parses(f"static_assert(__has_builtin({builtin}));\n", ["-std=c++17"])


def _ask(compiler: str, flag: str) -> str | None:
    exe = shutil.which(compiler)
    if exe is None:
        return None
    try:
        r = subprocess.run([exe, flag], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = r.stdout.strip()
    return out if r.returncode == 0 and os.path.isabs(out) else None


def builtin_header_args() -> list[str] | None:
    """Arguments that let libclang find ``stddef.h`` and friends: [] when it
    already does, None when no compiler on PATH has them. clang's are tried
    first: gcc's work too, except its SIMD ones (``immintrin.h``)."""
    if _finds_builtin_headers([]):
        return []
    for name in _CLANGS:
        d = _ask(name, "-print-resource-dir")
        if d and _finds_builtin_headers([f"-resource-dir={d}"]):
            return [f"-resource-dir={d}"]
    for name in _GCCS:
        d = _ask(name, "-print-file-name=include")
        # after the system directories: libc++ wants its own stddef.h first
        if d and _finds_builtin_headers(["-idirafter", d]):
            return ["-idirafter", d]
    return None


def _add_macos_sdk(jobs: list[CompileJob]) -> None:
    """Apple's clang finds the SDK (with <string>, <vector>, ...) by itself, so
    commands need not name it (CMake 4 does not); libclang has to be told."""
    need = [j for j in jobs if "--driver-mode=cl" not in j.args
            and not any(a.startswith(("-isysroot", "--sysroot", "-nostdinc")) for a in j.args)]
    sdk = _ask("xcrun", "--show-sdk-path") if need else None
    for j in need if sdk else []:
        j.args = [*j.args, "-isysroot", sdk]
    if _lacks("__builtin_ctzg"):
        for j in jobs:
            if "--driver-mode=cl" not in j.args:
                j.args = [*j.args, *MACOS_COMPAT_ARGS]


def _add_builtin_headers(jobs: list[CompileJob], opts: ExtractOptions) -> list[str]:
    """Complete the gcc / clang style commands. cl-style ones are left alone
    (MSVC has these headers), and so are commands choosing their own.
    Returns warnings."""
    def own(args: list[str]) -> bool:
        return any(a.startswith(("-resource-dir", "-nobuiltininc", "-nostdinc")) for a in args)

    if sys.platform == "darwin" and not any(a.startswith(("-isysroot", "--sysroot")) for a in opts.extra_args):
        _add_macos_sdk(jobs)
    need = [j for j in jobs if "--driver-mode=cl" not in j.args and not own(j.args)]
    if not need or own(opts.extra_args):
        return []
    found = builtin_header_args()
    if found is None:
        # the extra arguments may name them in another way (-isystem <dir>)
        return [] if _finds_builtin_headers(list(opts.extra_args)) else [NO_BUILTIN_HEADERS]
    for j in need:
        j.args = [*j.args, *found]
    return []


# ---------------------------------------------------------------------------
# per-TU walk (runs in workers)


def _ci():
    import clang.cindex as ci  # imported lazily: workers and tests that don't parse

    return ci


_DEFINE_RE = re.compile(rb"^[ \t]*#[ \t]*define[ \t]+(\w+)", re.M)
_IDENT_RE = re.compile(rb"[A-Za-z_]\w*")
_MACRO_USE_RE = re.compile(rb"[A-Za-z_]\w*\s*(?:\(.*\))?", re.S)
_C_STRING_RE = re.compile(rb'"(?:\\.|[^"\\\n])*"')
_NAME_PAREN_RE = re.compile(rb"[A-Za-z_]\w*\s*(\()?")
_PAREN_RE = re.compile(rb'"(?:\\.|[^"\\\n])*"|[()]')


@functools.lru_cache(maxsize=None)
def _file_bytes(path: str) -> bytes:
    try:
        return Path(path).read_bytes()
    except OSError:
        return b""


@functools.lru_cache(maxsize=None)
def _macros_of(path: str) -> frozenset[bytes]:
    return frozenset(_DEFINE_RE.findall(_file_bytes(path)))


def _use_at(text: bytes, start: int) -> bytes:
    """``NAME`` or ``NAME(...)`` at ``start``, up to the closing parenthesis."""
    m = _NAME_PAREN_RE.match(text, start)
    if m is None or m.group(1) is None:
        return m.group(0).rstrip() if m else b""
    depth = 0
    for p in _PAREN_RE.finditer(text, m.start(1)):
        depth += {b"(": 1, b")": -1}.get(p.group(0), 0)
        if depth == 0:
            return text[start:p.end()]
    return b""


_PFN_RE = re.compile(r"(?:^|[^A-Za-z0-9_])PFN_(vk[A-Za-z0-9_]+)")
_STRING_RE = re.compile(r'^(?:u8|u|U|L)?R?"(?:([^(]*)\()?(.*?)(?:\)\1)?"$', re.S)


def _literal_text(spelling: str) -> str:
    m = _STRING_RE.match(spelling)
    return m.group(2) if m else spelling.strip('"')


# IMPLEMENT_GLOBAL_SHADER, IMPLEMENT_SHADER_TYPE, IMPLEMENT_MATERIAL_SHADER_TYPE, ...
_IMPLEMENT_RE = re.compile(r"^[ \t]*IMPLEMENT_\w*SHADER\w*[ \t]*\(([^;]*?\bSF_(\w+)[^;()]*)\)", re.M)
_STAGE_OF_SF = {"Vertex": "vert", "Pixel": "frag", "Compute": "comp", "Geometry": "geom", "Mesh": "mesh",
                "Amplification": "task", "RayGen": "rgen", "RayMiss": "rmiss", "RayHitGroup": "rchit",
                "RayCallable": "rcall"}


def _bindings(text: str):
    """(class, .usf path, entry function, stage, line) of each binding macro."""
    if "IMPLEMENT_" not in text:
        return
    # comments out, lines kept; a string may hold "//"
    text = re.sub(r'"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*.*?\*/',
                  lambda m: m.group(0) if m.group(0)[0] == '"' else re.sub(r"[^\n]", " ", m.group(0)), text, flags=re.S)
    for m in _IMPLEMENT_RE.finditer(text):
        strings = re.findall(r'"([^"]*)"', m.group(1))
        head = re.sub(r"\bTEXT\s*\(\s*$", "", m.group(1).split('"')[0]).rstrip().rstrip(",")
        name = re.search(r"([A-Za-z_][\w:]*)\s*(?:<[^<>]*>)?\s*$", head)
        if len(strings) < 2 or name is None:
            continue  # IMPLEMENT_SHADER_TYPE2(Class, Stage): bound elsewhere
        # a hit group names several: "closesthit=MainCHS anyhit=MainAHS"
        for entry in strings[1].split():
            kind, _, fn = entry.rpartition("=")
            stage = {"anyhit": "rahit", "intersection": "rint"}.get(kind.lower()) or _STAGE_OF_SF.get(m.group(2), "")
            yield name.group(1), strings[0], fn, stage, text.count("\n", 0, m.start()) + 1


class _Walker:
    def __init__(self, opts: ExtractOptions, directory: str, graph: Graph) -> None:
        ci = _ci()
        self.ci = ci
        self.K = ci.CursorKind
        self.opts = opts
        self.directory = directory
        self.g = graph
        self.root = os.path.normcase(str(opts.root))
        self._file_cache: dict[str, tuple[str | None, bool]] = {}
        self._project_macros: set[bytes] | None = None
        self._library_made: dict[str, bool] = {}
        self._tu = None
        self._lambda_ids: dict[str, int] = {}
        self._shader_classes: dict[str, str | None] = {}  # type seen in a body -> its USR if a shader class
        self.unresolved: set[tuple[str, str]] = set()  # (name, "file:line") of calls without a target
        # (file, line, column) of a lambda -> its node id, so a call to the
        # closure's operator() links to the lambda node
        self._lambda_at: dict[tuple[str, int, int], str] = {}
        K = self.K
        self.FUNC = {K.FUNCTION_DECL, K.CXX_METHOD, K.CONSTRUCTOR, K.DESTRUCTOR,
                     K.FUNCTION_TEMPLATE, K.CONVERSION_FUNCTION}
        self.SCOPE = {K.NAMESPACE, K.CLASS_DECL, K.STRUCT_DECL, K.UNION_DECL, K.CLASS_TEMPLATE,
                      K.CLASS_TEMPLATE_PARTIAL_SPECIALIZATION, K.LINKAGE_SPEC, K.UNEXPOSED_DECL}
        self.CLASS = {K.CLASS_DECL, K.STRUCT_DECL, K.UNION_DECL, K.CLASS_TEMPLATE,
                      K.CLASS_TEMPLATE_PARTIAL_SPECIALIZATION}

    # ---- files ----------------------------------------------------------
    def _classify(self, name: str) -> tuple[str | None, bool]:
        """-> (project-relative path or None, is_project_code)."""
        hit = self._file_cache.get(name)
        if hit is not None:
            return hit
        abs_ = os.path.normpath(os.path.join(self.directory, name))
        norm = os.path.normcase(abs_)
        res: tuple[str | None, bool] = (None, False)
        if norm == self.root or norm.startswith(self.root + os.sep):
            rel = os.path.relpath(abs_, str(self.opts.root)).replace("\\", "/")
            res = (rel, not self.opts.excluded(rel))
        self._file_cache[name] = res
        return res

    def _bytes_of(self, c) -> bytes:
        f = c.extent.start.file
        return _file_bytes(os.path.normpath(os.path.join(self.directory, f.name))) if f is not None else b""

    def source(self, c) -> bytes:
        """The text of ``c``, as bytes: files need not be UTF-8."""
        return self._bytes_of(c)[c.extent.start.offset:c.extent.end.offset]

    def _macro_use(self, c) -> bytes | None:
        """``NAME(...)`` if that is the whole text of ``c``: a macro made it."""
        text = self.source(c)
        if not text:  # libclang's range is empty when the last token comes from a macro's argument
            text = _use_at(self._bytes_of(c), c.extent.start.offset)
        m = _MACRO_USE_RE.fullmatch(text)
        return text if m else None

    def foreign_macro(self, c) -> bool:
        """A function or lambda a library's macro made (Unreal's
        SHADER_PARAMETER, Q_OBJECT): it has a project file's location, but no
        code there. One whose body stands in the project is not, be it after
        the macro (``TEST(A, B) { ... }``) or in it (``TASK(A, { ... })``)."""
        f = c.location.file
        if f is None or self.project_file(c) is None:
            return False
        text = self._macro_use(c)
        if text is None or re.search(rb"[{;]", _C_STRING_RE.sub(b"", text)):
            return False
        name = _IDENT_RE.match(text)[0]
        if name.decode() in (c.spelling, c.semantic_parent.spelling if c.semantic_parent else ""):
            return False  # "int f()", or a constructor's "Foo(int)"
        if self._project_macros is None:
            self._project_macros = set()
            for inc in [f.name, *(i.include.name for i in self._tu.get_includes())] if self._tu else [f.name]:
                if self._classify(inc)[1]:
                    self._project_macros |= _macros_of(os.path.normpath(os.path.join(self.directory, inc)))
        return name not in self._project_macros

    def library_made(self, c) -> bool:
        """``foreign_macro``, unless it calls the project's code (named in the
        macro's arguments): then it is what that code is called by."""
        usr = c.get_usr()
        if usr not in self._library_made:
            self._library_made[usr] = foreign = self.foreign_macro(c)  # set first: it may call itself
            if foreign:
                self._library_made[usr] = not any(
                    self._calls_project(x) for x in (c.get_definition() or c).walk_preorder() if x.kind == self.K.CALL_EXPR)
        return self._library_made[usr]

    def _calls_project(self, call) -> bool:
        r = call.referenced
        if r is None or r.kind not in self.FUNC:
            return False
        r = self._template_of(r)
        d = r.get_definition() or r
        return not self._implicit_member(r) and self.project_file(d) is not None and not self.library_made(d)

    def _template_of(self, r):
        for _ in range(8):  # specialization -> template it came from
            t = self.ci.conf.lib.clang_getSpecializedCursorTemplate(r)
            if t is None:
                break
            r = t
        return r

    def _implicit_member(self, r) -> bool:
        """A ctor, dtor or operator= nobody wrote; it is located at the class."""
        parent = r.semantic_parent
        return parent is not None and parent.kind in self.CLASS and r.location == parent.location

    def project_file(self, cursor) -> str | None:
        f = cursor.location.file
        if f is None:
            return None
        rel, ok = self._classify(f.name)
        return rel if ok else None

    def site(self, c, owner: str) -> int | str:
        """Where ``c`` is, for an edge from ``owner``: the line, or
        ``path:line`` when it is not in the owner's file (a default argument
        from a header, a macro defined elsewhere)."""
        loc = c.location
        o = self.g.nodes.get(owner)
        if loc.file is None or o is None or not o.file:
            return loc.line
        rel, _ = self._classify(loc.file.name)
        rel = rel or loc.file.name.replace("\\", "/")
        return loc.line if rel == o.file else f"{rel}:{loc.line}"

    def any_file(self, cursor) -> str | None:
        f = cursor.location.file
        return None if f is None else f.name.replace("\\", "/")

    # ---- names ----------------------------------------------------------
    def qualified(self, c) -> str:
        parts = [c.spelling]
        p = c.semantic_parent
        while p is not None and p.kind != self.K.TRANSLATION_UNIT:
            # anonymous namespaces are left out of the name (file-local helpers)
            if p.kind in self.CLASS or (p.kind == self.K.NAMESPACE and p.spelling):
                parts.append(p.spelling or "(anonymous)")
            p = p.semantic_parent
        return "::".join(reversed(parts))

    def params(self, c) -> list[str]:
        return [ch.type.spelling for ch in c.get_children() if ch.kind == self.K.PARM_DECL]

    def signature(self, c, qualified: str, params: list[str]) -> str:
        ret = "" if c.kind in (self.K.CONSTRUCTOR, self.K.DESTRUCTOR) else c.result_type.spelling + " "
        const = " const" if c.kind == self.K.CXX_METHOD and c.is_const_method() else ""
        return f"{ret}{qualified}({', '.join(params)}){const}"

    def _function_node(self, c, rel: str | None, defined: bool) -> Node:
        q = self.qualified(c)
        params = self.params(c)
        parent = c.semantic_parent
        is_method = parent is not None and parent.kind in self.CLASS
        attrs = {
            "qualified": q,
            "signature": self.signature(c, q, params),
            "params": params,
            "lang": "cpp",
            "is_method": is_method,
        }
        if is_method:
            attrs["class"] = parent.get_usr()
        if rel is not None and self.foreign_macro(c):
            attrs["macro"] = _IDENT_RE.match(self._macro_use(c))[0].decode()  # the library macro that made it
        ext = c.extent
        return Node(c.get_usr(), "function", c.spelling, rel, ext.start.line, ext.end.line,
                    defined=defined, attrs=attrs)

    # ---- walk -----------------------------------------------------------
    def walk_tu(self, tu) -> None:
        self._tu = tu
        for c in tu.cursor.get_children():
            self.visit_decl(c)

    def shader_bindings(self, tu, file: str) -> None:
        """Unreal's ``IMPLEMENT_GLOBAL_SHADER(FBlurCS, "/Plugin/Fx/Blur.usf",
        "MainCS", SF_Compute)``: the class loads that function. Read from the
        text, so it works with an engine header missing, too."""
        rel, ok = self._classify(file)
        if rel is None or not ok or not self.opts.in_only(rel):
            return
        try:
            text = Path(file).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        found = list(_bindings(text))
        if not found:
            return
        classes: dict[str, object] = {}

        def look(c) -> None:
            for ch in c.get_children():
                if ch.kind in self.SCOPE and self.project_file(ch) is not None:
                    if ch.kind in self.CLASS and (ch.is_definition() or ch.spelling not in classes):
                        classes[ch.spelling] = ch
                    look(ch)
        look(tu.cursor)
        for name, path, entry, stage, line in found:
            short = name.split("::")[-1]
            c = classes.get(short)
            if c is not None:
                self.add_class(c)
                src = c.get_usr()
            else:
                src = f"c:@S@{name.replace('::', '@S@')}"
                self.g.add_node(Node(src, "class", short, rel, line, line, attrs={"qualified": name}))
            site = line if self.g.nodes[src].file == rel else f"{rel}:{line}"
            self.g.add_edge(Edge(src, "loads_shader", f"spv:{rel}|{path}|{entry}|{stage}", [site]))

    def shader_class(self, ref) -> str | None:
        """The USR of the class ``ref`` names if it is an Unreal shader class."""
        d = ref.get_definition() if ref is not None and ref.kind in self.CLASS else None
        if d is None:
            return None
        usr = d.get_usr()
        if usr not in self._shader_classes:
            self._shader_classes[usr] = None  # a class deriving from itself does not compile, but may be read
            for b in d.get_children():
                if b.kind == self.K.CXX_BASE_SPECIFIER:
                    base = b.type.get_declaration()
                    if base.spelling == "FShader" or self.shader_class(base):
                        self._shader_classes[usr] = usr
            if self._shader_classes[usr] is None and self.project_file(d) \
                    and re.search(rb"\bDECLARE_(?:GLOBAL_SHADER|SHADER_TYPE)\b", self.source(d)):
                self._shader_classes[usr] = usr  # its base is in a header that was not found
        return self._shader_classes[usr]

    def visit_decl(self, c) -> None:
        if c.location.file is None:
            return
        rel = self.project_file(c)
        if rel is None:
            return
        if c.kind in self.SCOPE:
            for ch in c.get_children():
                self.visit_decl(ch)
        elif c.kind in self.FUNC and c.is_definition() and self.opts.in_only(rel) \
                and not self.library_made(c):
            self.function(c, rel)

    def function(self, c, rel: str) -> None:
        node = self.g.add_node(self._function_node(c, rel, True))
        if node.attrs.get("is_method"):
            self.add_class(c.semantic_parent)
            self.g.add_edge(Edge(node.id, "member_of", node.attrs["class"]))
        for ch in c.get_children():
            self.visit_expr(ch, node.id, None)

    def add_class(self, cls) -> None:
        d = cls.get_definition() or cls
        rel = self.project_file(d)
        self.g.add_node(Node(cls.get_usr(), "class", cls.spelling, rel, d.extent.start.line,
                             d.extent.end.line, attrs={"qualified": self.qualified(cls)}))

    def visit_expr(self, c, owner: str, label: str | None, via=None) -> None:
        """``label`` / ``via``: the innermost enclosing call's label and callee
        (qualified), given to a lambda passed as an argument."""
        K = self.K
        k = c.kind
        if k == K.LAMBDA_EXPR:
            if self.foreign_macro(c):  # SCOPED_DRAW_EVENT(...): what it calls, the function calls
                for ch in c.get_children():
                    self.visit_expr(ch, owner, None)
            else:
                self.lambda_(c, owner, label, via)
            return
        if k == K.STRING_LITERAL:
            text = _literal_text(c.spelling)
            if text.lower().endswith(LITERAL_EXTS):
                # resolved to a shader node by glsl_extract.link_shader_loads
                # The literal's own file goes along: several programs' ``main``
                # become one node, whose file is not where this literal stands.
                self.g.add_edge(Edge(owner, "loads_shader", f"spv:{self.project_file(c) or ''}|{text}",
                                     [self.site(c, owner)]))
            return
        if k == K.TYPE_REF:
            usr = self.shader_class(c.referenced)  # TShaderMapRef<FBlurCS>, FBlurCS::FParameters
            node = self.g.nodes.get(owner)
            if usr and self.project_file(c) and not (node is not None and node.attrs.get("class") == usr):
                self.g.add_edge(Edge(owner, "loads_shader", f"spvclass:{usr}", [self.site(c, owner)]))
            return
        if k == K.CALL_EXPR:
            self.call(c, owner)
            ref = c.referenced
            # implicit conversions (e.g. lambda -> std::function) keep the label
            if not (label and ref is not None and ref.kind == K.CONSTRUCTOR):
                label = self.call_label(c)
                via = (self.qualified(ref), c) if ref is not None and ref.kind in self.FUNC else None
        for ch in c.get_children():
            self.visit_expr(ch, owner, label, via)

    def _enum_tags(self, call) -> list[str]:
        """Enum constants named in a call's arguments, outside lambda bodies
        (``addPass({.stage = PassStage::Graphics, ...})`` -> PassStage::Graphics),
        for ``[[dispatch]]`` rules that pick passes by tag."""
        K = self.K
        out: set[str] = set()

        def walk(n, depth: int) -> None:
            if depth > 12 or n.kind == K.LAMBDA_EXPR:
                return
            if n.kind == K.DECL_REF_EXPR:
                r = n.referenced
                if r is not None and r.kind == K.ENUM_CONSTANT_DECL:
                    e = r.semantic_parent
                    out.add(f"{e.spelling}::{r.spelling}" if e is not None and e.spelling else r.spelling)
            for ch in n.get_children():
                walk(ch, depth + 1)

        for arg in call.get_arguments():
            walk(arg, 0)
        return sorted(out)

    def call_label(self, c) -> str:
        lit = None
        for arg in c.get_arguments():
            lit = self._first_literal(arg)
            if lit is not None:
                break
        return f"{c.spelling}({lit})" if lit is not None else f"{c.spelling}()"

    def _first_literal(self, c, depth: int = 0) -> str | None:
        if c.kind == self.K.STRING_LITERAL:
            return _literal_text(c.spelling)
        if c.kind == self.K.LAMBDA_EXPR or depth > 4:
            return None
        for ch in c.get_children():
            r = self._first_literal(ch, depth + 1)
            if r is not None:
                return r
        return None

    def lambda_(self, c, owner: str, label: str | None, via=None) -> None:
        line = c.extent.start.line
        col = c.extent.start.column
        base = f"{owner}#lambda@{line}"
        # plain "@line" id; a second lambda on the same line gets ":column"
        first_col = self._lambda_ids.setdefault(base, col)
        lid = base if first_col == col else f"{base}:{col}"
        if label is None or label.endswith("()"):
            # "()": copied into a variable, before C++17
            label = f"{label[:-2]}(lambda@{line})" if label and label != "()" else f"lambda@{line}"
        rel = self.project_file(c)
        start = c.extent.start
        self._lambda_at[(start.file.name if start.file else "", start.line, start.column)] = lid
        attrs = {"parent": owner, "label": label, "lang": "cpp"}
        if via:
            attrs["registered_by"] = via[0]  # the call it is passed to, e.g. FrameGraph::addPass
            tags = self._enum_tags(via[1])
            if tags:
                attrs["registered_with"] = tags  # e.g. ["PassStage::Graphics"]
        self.g.add_node(Node(lid, "lambda", label, rel, line, c.extent.end.line, attrs=attrs))
        self.g.add_edge(Edge(owner, "defines_lambda", lid, [line],
                             attrs={"pos": [line, c.extent.start.column]}))
        for ch in c.get_children():
            self.visit_expr(ch, lid, None)

    def call(self, c, owner: str) -> None:
        K = self.K
        r = c.referenced
        if r is None:
            self.unresolved_call(c)
            return
        if r.kind in (K.FIELD_DECL, K.VAR_DECL, K.PARM_DECL):
            self.pfn_call(c, owner, r)
            return
        if r.kind not in self.FUNC:
            return
        parent = r.semantic_parent
        if parent is not None and parent.spelling.startswith("(lambda at"):
            loc = parent.location
            lid = self._lambda_at.get((loc.file.name if loc.file else "", loc.line, loc.column))
            if lid is not None:
                end = c.extent.end
                self.g.add_edge(Edge(owner, "calls", lid, [self.site(c, owner)],
                                     attrs={"pos": [end.line, end.column]}))
            return  # closure defined elsewhere: not resolvable to a node
        r = self._template_of(r)
        if self._implicit_member(r):
            return
        target = r.get_usr()
        if not target:
            return
        decl = r.get_definition() or r
        rel = self.project_file(decl)
        if rel is not None and target not in self.g.nodes and self.library_made(decl):
            rel = None
        if rel is not None:
            if target not in self.g.nodes:
                node = self.g.add_node(self._function_node(decl, rel, False))
                if node.attrs.get("is_method"):
                    self.add_class(decl.semantic_parent)
                    self.g.add_edge(Edge(node.id, "member_of", node.attrs["class"]))
        else:
            origin = self.origin(r)
            mode = self.opts.externals
            if mode == "none" or (mode == "vulkan" and origin != "vulkan"):
                return
            if target not in self.g.nodes:
                self.g.add_node(Node(target, "external", r.spelling,
                                     attrs={"qualified": self.qualified(r), "origin": origin}))
        # Order key = end of the call expression: object expression and
        # arguments are evaluated before the call, so a.f(b()) -> a, b, f.
        end = c.extent.end
        self.g.add_edge(Edge(owner, "calls", target, [self.site(c, owner)],
                             attrs={"pos": [end.line, end.column]}))

    def unresolved_call(self, c) -> None:
        """A call the compiler gives no target for: inside a template, what
        ``t.draw()`` calls depends on the type ``t`` gets."""
        callee = next(iter(c.get_children()), None)
        text = " ".join(t.spelling for t in callee.get_tokens() if t.kind.name != "COMMENT") if callee is not None else ""
        m = re.search(r"([A-Za-z_]\w*)(?: <.*>)?$", text)
        rel = self.project_file(c)
        if m and rel:
            self.unresolved.add((m.group(1), f"{rel}:{c.location.line}"))

    def pfn_call(self, c, owner: str, r) -> None:
        """Call through a Vulkan function pointer (``PFN_vkX`` typed field or
        variable, how extension functions are called): edge to external vkX,
        the same node a direct call to vkX would use."""
        m = _PFN_RE.search(r.type.spelling)
        if m is None or self.opts.externals == "none":
            return
        name = m.group(1)
        target = f"c:@F@{name}"
        self.g.add_node(Node(target, "external", name,
                             attrs={"qualified": name, "origin": "vulkan", "via": f"PFN_{name}"}))
        end = c.extent.end
        self.g.add_edge(Edge(owner, "calls", target, [self.site(c, owner)],
                             attrs={"pos": [end.line, end.column]}))

    def origin(self, r) -> str:
        name = r.spelling
        path = (self.any_file(r) or "").lower()
        q = self.qualified(r)
        if name.startswith(("vk", "Vk", "PFN_vk")) or "vulkan" in path:
            return "vulkan"
        if q.startswith("std::"):
            return "std"
        if q.startswith("glm::") or "/glm/" in path:
            return "glm"
        if not path:
            return "builtin"
        return "other"


def parse_tu(job: CompileJob, opts: ExtractOptions) -> dict:
    """Parse one TU and return {"file", "graph", "errors", "deps", "failed"}."""
    ci = _ci()
    index = ci.Index.create()
    cwd = os.getcwd()
    os.chdir(job.directory)  # relative -I paths in the command are relative to it
    try:
        # clang gives up at 20 errors, and then leaves templates uninstantiated
        tu = index.parse(job.file, args=[*job.args, "-ferror-limit=0", "-Wno-fatal-errors", *opts.extra_args])
    except ci.TranslationUnitLoadError as e:
        return {"file": job.file, "graph": None, "errors": [str(e)], "deps": {}, "failed": True}
    finally:
        os.chdir(cwd)
    errors = []
    for d in tu.diagnostics:
        if _loses_code(d):
            loc = d.location
            where = f"{loc.file.name}:{loc.line}" if loc.file else "?"
            errors.append(f"{where}: {d.spelling}")
    g = Graph()
    walker = _Walker(opts, job.directory, g)
    walker.walk_tu(tu)
    walker.shader_bindings(tu, job.file)
    deps = {job.file: _mtime(job.file)}
    for inc in tu.get_includes():
        p = os.path.normpath(os.path.join(job.directory, inc.include.name))
        deps[p] = _mtime(p)
    return {"file": job.file, "graph": g.to_dict(), "errors": errors, "deps": deps, "failed": False,
            "unresolved": sorted(map(list, walker.unresolved))}


def _mtime(p: str) -> int:
    try:
        return os.stat(p).st_mtime_ns
    except OSError:
        return -1


def _parse_job(args: tuple[CompileJob, ExtractOptions]) -> dict:
    return parse_tu(*args)


# ---------------------------------------------------------------------------
# cache


def _source_hash(data: bytes) -> str:
    """sha1 of source text with CRLF taken as LF, so a CRLF checkout and an LF
    wheel of the same code agree."""
    return hashlib.sha1(data.replace(b"\r\n", b"\n")).hexdigest()[:12]


def _extractor_version(paths: list[Path] | None = None) -> str:
    """Hash of the extractor's source and of the model it stores (the cache
    holds ``Graph.to_dict()``): editing either invalidates the cache (U5)."""
    if paths is None:
        here = Path(__file__).parent
        paths = [here / "cpp_extract.py", here / "model.py"]
    try:
        return _source_hash(b"".join(_source_hash(p.read_bytes()).encode() for p in paths))
    except OSError:
        return "unknown"


EXTRACTOR_VERSION = _extractor_version()


def _opts_key(opts: ExtractOptions) -> str:
    return json.dumps([EXTRACTOR_VERSION, str(opts.root), list(opts.exclude), opts.externals, opts.only, opts.extra_args,
                       opts._build_rel, LITERAL_EXTS])


def _cache_path(cache_dir: Path, job: CompileJob, opts: ExtractOptions) -> Path:
    h = hashlib.sha1((job.key() + _opts_key(opts)).encode()).hexdigest()
    return cache_dir / f"{h}.json"


def _cacheable(res: dict) -> bool:
    """A failed parse is not kept, nor one missing a header: the missing
    file is not among its deps, so adding it would not invalidate the
    result and the error would stay (U6). Other errors come from the TU or
    its tracked headers and go away when those change."""
    return not res["failed"] and not any("file not found" in e for e in res["errors"])


def _prune_cache(cache_dir: Path, keep: set[Path]) -> None:
    """Drop cache files this build did not use: left by older versions or
    options, they would pile up forever (O1)."""
    for p in cache_dir.glob("*.json"):
        if p not in keep:
            try:
                p.unlink()
            except OSError:
                pass


def _rel_inside(path: str, root: str) -> str | None:
    """``path`` relative to ``root`` ("src/a.cpp"), None when outside. A
    prefix test, not relpath, which raises across drives (U7)."""
    r = os.path.normcase(os.path.normpath(root))
    p = os.path.normpath(path)
    if not os.path.normcase(p).startswith(r.rstrip(os.sep) + os.sep):
        return None
    return p[len(r.rstrip(os.sep)) + 1:].replace("\\", "/")


def _cache_load(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    for p, m in data["deps"].items():
        if _mtime(p) != m:
            return None
    return data


# ---------------------------------------------------------------------------
# entry point


def default_jobs() -> int:
    """Half the logical cores: a full parse loads MSVC/Vulkan headers in every
    worker, and using every core makes the machine stall for its duration."""
    return max(1, (os.cpu_count() or 1) // 2)


_BELOW_NORMAL_PRIORITY_CLASS = 0x4000


def _kernel32():
    """kernel32 with handle types declared: the default int would truncate
    the 64-bit process pseudo-handle and every call would fail."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.SetPriorityClass.restype = wintypes.BOOL
    k32.GetPriorityClass.argtypes = [wintypes.HANDLE]
    k32.GetPriorityClass.restype = wintypes.DWORD
    return k32


def lower_priority() -> None:
    """Worker initializer: run below normal priority so the editor, the
    build or a running renderer stay responsive while TUs are parsed."""
    try:
        if os.name == "nt":
            k32 = _kernel32()
            k32.SetPriorityClass(k32.GetCurrentProcess(), _BELOW_NORMAL_PRIORITY_CLASS)
        else:
            os.nice(10)
    except (OSError, AttributeError):
        pass  # best effort; parsing still works at normal priority


def current_priority_is_low() -> bool:
    if os.name == "nt":
        k32 = _kernel32()
        return k32.GetPriorityClass(k32.GetCurrentProcess()) == _BELOW_NORMAL_PRIORITY_CLASS
    return os.nice(0) > 0


def extract(build_dir: Path | str, opts: ExtractOptions, jobs: int | None = None,
            cache_dir: Path | str | None = None,
            low_priority: bool = True) -> tuple[Graph, ExtractReport]:
    """Parse every project TU. ``jobs`` defaults to :func:`default_jobs`;
    with ``low_priority`` the parse workers run below normal priority."""
    compile_jobs = load_compile_commands(build_dir)
    todo: list[CompileJob] = []
    for j in compile_jobs:
        r = _rel_inside(j.file, str(opts.root))
        if r is not None and not opts.excluded(r) and opts.in_only(r):
            todo.append(j)

    report = ExtractReport()
    report.warnings += _add_builtin_headers(todo, opts)
    results: list[dict] = []
    pending: list[CompileJob] = []
    cdir = Path(cache_dir) if cache_dir else None
    if cdir:
        cdir.mkdir(parents=True, exist_ok=True)
    for j in todo:
        hit = _cache_load(_cache_path(cdir, j, opts)) if cdir else None
        if hit is not None:
            results.append(hit)
            report.cached += 1
        else:
            pending.append(j)

    if jobs is None:
        jobs = default_jobs()
    if jobs > 1 and len(pending) > 1:
        init = lower_priority if low_priority else None
        with ProcessPoolExecutor(max_workers=min(jobs, len(pending)), initializer=init) as ex:
            fresh = list(ex.map(_parse_job, [(j, opts) for j in pending]))
    else:
        fresh = [parse_tu(j, opts) for j in pending]
    for j, res in zip(pending, fresh):
        report.parsed += 1
        if cdir and _cacheable(res):
            write_atomic(_cache_path(cdir, j, opts), json.dumps(res))
        results.append(res)
    if cdir and not opts.only:  # a partial build cannot tell what the others need
        _prune_cache(cdir, {_cache_path(cdir, j, opts) for j in todo})

    graph = Graph()
    unresolved: set[tuple[str, str]] = set()  # a header's call is seen from many TUs
    for res in sorted(results, key=lambda r: r["file"]):
        rel = os.path.relpath(res["file"], str(opts.root)).replace("\\", "/")
        if res["failed"]:
            report.failed.append(rel)
        if res["errors"]:
            report.errors[rel] = res["errors"]
        unresolved.update(map(tuple, res.get("unresolved", [])))
        if res["graph"]:
            graph.merge(Graph.from_dict(res["graph"]))
        root_norm = os.path.normcase(os.path.normpath(str(opts.root)))
        for dep in res.get("deps", {}):
            # prefix test, not relpath: relpath raises across drives (SDK on C:)
            d = os.path.normcase(os.path.normpath(dep))
            if d.startswith(root_norm + os.sep):
                report.inputs.add(os.path.normpath(dep))
    report.unresolved = sorted(map(list, unresolved))
    return graph.finalize(), report
