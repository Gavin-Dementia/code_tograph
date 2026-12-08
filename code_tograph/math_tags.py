"""``@math`` comment tags -> formula nodes linked to code (see docs/design.md).

Syntax, in ``//`` or ``/* */`` comments of C++ and GLSL sources::

    // @math[fresnel-schlick] Fresnel (Schlick):
    //   F = F_0 + (1 - F_0)(1 - \\cos\\theta)^5
    // @math-var F_0 = F0: reflectance at normal incidence
    vec3 fresnelSchlick(float cosTheta, vec3 F0) { ... }

    return fresnelSchlick(...); // @math-ref[fresnel-schlick]

A definition is the tag line plus the following comment lines indented
deeper than it (the LaTeX), and ``@math-var <symbol>[ = <code name>]: <meaning>``
lines (the code name is the variable / parameter / function holding the
symbol's value, shown next to the symbol). LaTeX may also follow
the title's colon on the tag line. A tag attaches to the function that
starts on the first code line after its comment, else to the innermost
function containing it.
"""
from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

from .model import Edge, Graph, Node

_DEF_RE = re.compile(r"@math\[([A-Za-z0-9_.-]+)\]\s*(.*)$")
_REF_RE = re.compile(r"@math-ref\[([A-Za-z0-9_.-]+)\]")
_VAR_RE = re.compile(r"@math-var\s+(.+?):\s*(.*)$")
# "<symbol> = <code name>": the code name is an identifier, member access or call path
_VAR_CODE_RE = re.compile(r"^(.+?)\s+=\s+([A-Za-z_][\w.:]*(?:\(\))?)$")

# kinds that can own a tag, and the languages whose files are scanned
ATTACHABLE = ("function", "lambda")


@dataclass
class MathTag:
    kind: str  # def | ref
    slug: str
    file: str
    line: int
    end_line: int = 0
    title: str = ""
    latex: str = ""
    vars: dict[str, str] = field(default_factory=dict)
    var_code: dict[str, str] = field(default_factory=dict)  # symbol -> name in the code
    block_end: int = 0  # last line of the comment holding the tag


@dataclass
class MathReport:
    formulas: int = 0
    links: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# comments


@dataclass
class _CommentLine:
    line: int
    text: str  # content after "//" or inside "/* */" (leading "*" removed)
    block: int  # id of the comment this line belongs to


def _comments(src: str) -> list[_CommentLine]:
    """Comment lines of C-like source, skipping string and char literals.
    Consecutive whole-line ``//`` comments form one block."""
    out: list[_CommentLine] = []
    i, n, line = 0, len(src), 1
    block = 0
    last_line_comment = -10  # line of the previous // comment, to chain blocks
    code_on_line = False
    while i < n:
        c = src[i]
        if c == "\n":
            line += 1
            code_on_line = False
            i += 1
        elif src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            if code_on_line or last_line_comment != line - 1:
                block += 1
            out.append(_CommentLine(line, src[i + 2:j].rstrip("\r"), block))
            # a trailing comment after code stands alone
            last_line_comment = -10 if code_on_line else line
            i = j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            j = n if j < 0 else j
            block += 1
            body = src[i + 2:j]
            for k, part in enumerate(body.split("\n")):
                part = part.rstrip("\r")
                if k > 0:
                    part = re.sub(r"^\s*\*(?!/)", "", part)  # " * text" -> " text"
                out.append(_CommentLine(line + k, part, block))
            line += body.count("\n")
            i = j + 2
            code_on_line = True
            last_line_comment = -10
        elif c in "\"'":
            j = i + 1
            while j < n and src[j] != c and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            i = j + 1
            code_on_line = True
        else:
            if not c.isspace():
                code_on_line = True
            i += 1
    return out


def _indent(s: str) -> int:
    return len(s) - len(s.lstrip(" \t"))


def parse_tags(src: str, file: str) -> tuple[list[MathTag], list[str]]:
    lines = _comments(src)
    tags: list[MathTag] = []
    errors: list[str] = []
    block_end: dict[int, int] = {}
    for cl in lines:
        block_end[cl.block] = cl.line
    i = 0
    while i < len(lines):
        cl = lines[i]
        for m in _REF_RE.finditer(cl.text):
            tags.append(MathTag("ref", m.group(1), file, cl.line, cl.line, block_end=block_end[cl.block]))
        m = _DEF_RE.search(cl.text)
        if not m:
            i += 1
            continue
        slug, rest = m.group(1), m.group(2).strip()
        title, _, inline = rest.partition(":")
        tag = MathTag("def", slug, file, cl.line, cl.line, title=title.strip() or slug,
                      block_end=block_end[cl.block])
        cont: list[str] = []  # continuation lines, still indented
        base = _indent(cl.text)
        i += 1
        in_latex = True
        while i < len(lines) and lines[i].block == cl.block:
            t = lines[i].text
            stripped = t.strip()
            if _DEF_RE.search(t) or _REF_RE.search(t):
                break
            vm = _VAR_RE.search(t)
            if vm and stripped.startswith("@math-var"):
                sym = vm.group(1).strip()
                cm = _VAR_CODE_RE.match(sym)
                if cm:
                    sym = cm.group(1).strip()
                    tag.var_code[sym] = cm.group(2)
                tag.vars[sym] = vm.group(2).strip()
                in_latex = False
            elif in_latex and stripped and _indent(t) > base:
                cont.append(t.rstrip())
            elif not stripped:
                in_latex = False
            else:
                break
            tag.end_line = lines[i].line
            i += 1
        parts = [inline.strip()] if inline.strip() else []
        parts += textwrap.dedent("\n".join(cont)).strip("\n").splitlines()
        tag.latex = "\n".join(parts)
        tags.append(tag)
    return tags, errors


# ---------------------------------------------------------------------------
# attaching


def _owner(tag: MathTag, nodes: list[Node], src_lines: list[str]) -> Node | None:
    # 1. the function starting on the first code line after the comment
    k = tag.block_end  # 1-based line of the comment's end == 0-based index of the next line
    while k < len(src_lines) and not src_lines[k].strip():
        k += 1
    starts = [n for n in nodes if n.line == k + 1 and tag.line < n.line]
    if starts:
        return min(starts, key=lambda n: (n.end_line or n.line) - n.line)
    # 2. the innermost function containing the tag
    inside = [n for n in nodes if n.line is not None and n.line <= tag.line <= (n.end_line or n.line)]
    if inside:
        return min(inside, key=lambda n: (n.end_line or n.line) - n.line)
    return None


def apply_math_tags(g: Graph, root: Path | str, files: list[str] | None = None) -> MathReport:
    """Scan ``files`` (default: every file holding a function or lambda in
    ``g``) for tags; add formula nodes and implements / uses_formula edges."""
    root = Path(root)
    report = MathReport()
    by_file: dict[str, list[Node]] = {}
    for n in g.nodes.values():
        if n.kind in ATTACHABLE and n.file and n.defined:
            by_file.setdefault(n.file, []).append(n)
    scan = sorted(files if files is not None else by_file)

    defs: dict[str, MathTag] = {}
    pending: list[tuple[MathTag, Node | None]] = []
    for rel in scan:
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            report.warnings.append(f"{rel}: cannot read ({e})")
            continue
        if "@math" not in text:
            continue
        tags, errs = parse_tags(text, rel)
        report.errors += errs
        src_lines = text.splitlines()
        for t in tags:
            if t.kind == "def":
                if t.slug in defs:
                    first = defs[t.slug]
                    report.errors.append(f"@math[{t.slug}] defined twice: {first.file}:{first.line} "
                                         f"and {t.file}:{t.line} (the first is used)")
                    continue
                defs[t.slug] = t
            pending.append((t, _owner(t, by_file.get(rel, []), src_lines)))

    for slug, t in defs.items():
        g.add_node(Node(f"math:{slug}", "formula", t.title, t.file, t.line, t.end_line,
                        attrs={"title": t.title, "latex": t.latex, "defined_at": f"{t.file}:{t.line}",
                               "vars": t.vars, **({"var_code": t.var_code} if t.var_code else {})}))
        report.formulas += 1
        if not t.latex:
            report.warnings.append(f"{t.file}:{t.line}: @math[{slug}] has no formula text")

    for t, owner in pending:
        where = f"{t.file}:{t.line}"
        if t.kind == "def" and defs.get(t.slug) is not t:
            continue  # duplicate, reported above
        if t.kind == "ref" and t.slug not in defs:
            report.warnings.append(f"{where}: @math-ref[{t.slug}] refers to an undefined formula")
            continue
        if owner is None:
            tag = "@math" if t.kind == "def" else "@math-ref"
            report.warnings.append(f"{where}: {tag}[{t.slug}] is not attached to any function")
            continue
        rel = "implements" if t.kind == "def" else "uses_formula"
        g.add_edge(Edge(owner.id, rel, f"math:{t.slug}", [t.line]))
        report.links += 1
    return report
