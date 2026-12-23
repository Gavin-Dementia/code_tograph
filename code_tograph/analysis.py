"""Whole-graph facts shared by the CLI and the viewer: entry points, code
nothing calls (split into "called implicitly" and "possibly unused"), and
fan-in / fan-out rankings."""
from __future__ import annotations

from .model import Edge, Graph, Node

# a function reached through any of these is not "never called"
REACHING = ("calls", "dispatches")


def incomplete(g: Graph) -> str | None:
    """One line when some C++ files did not parse cleanly, else None: what
    is missing from the graph is then not proof that it does not exist."""
    p = g.meta.get("parse") or {}  # absent in older graphs
    n, total = len(p.get("errors") or {}), p.get("tus", 0)
    if not n:
        return None
    return f"incomplete graph: {n} of {total} C++ files had parse errors, so calls may be missing"


def _is_shader_code(n: Node) -> bool:
    return n.attrs.get("lang", "cpp") != "cpp"


def is_shader_entry(n: Node) -> bool:
    """A stage's ``main``, or a function its shader marks as an entry point."""
    return n.kind == "function" and _is_shader_code(n) and (n.name == "main" or "entry" in n.attrs)


def shader_loads(g: Graph, shader: str) -> list[Edge]:
    """The edges loading a shader file, whole or one of its entry points."""
    out = g.in_edges(shader, ["loads_shader"])
    for n in g.nodes.values():
        if n.attrs.get("shader") == shader and "entry" in n.attrs:
            out += g.in_edges(n.id, ["loads_shader"])
    return out


def entry_points(g: Graph) -> list[str]:
    """``main``, shader entry points, and the names listed under
    ``entry_points`` in the settings (stored in the graph's meta)."""
    extra = {str(x).replace(".", "::") for x in g.meta.get("entry_points") or []}
    out = []
    for n in g.nodes.values():
        if n.kind != "function" or not n.defined:
            continue
        q = n.attrs.get("qualified", n.name)
        if (n.name == "main" and n.attrs.get("lang", "cpp") == "cpp" and not n.attrs.get("is_method")) \
                or is_shader_entry(n) or q in extra:
            out.append(n.id)
    return sorted(out, key=lambda i: (_is_shader_code(g.nodes[i]), g.nodes[i].name != "main",
                                      g.nodes[i].attrs.get("qualified", ""), i))


def implicit_reason(n: Node, g: Graph) -> str | None:
    """Why a never-called function is probably still used, if we can tell."""
    name = n.name or ""
    cls = g.nodes.get(n.attrs.get("class", ""))
    if name.startswith("operator"):
        return "operator (called implicitly, e.g. by std containers or algorithms)"
    if name.startswith("~"):
        return "destructor"
    if cls is not None and name == cls.name:
        return "constructor"
    if "macro" in n.attrs:
        return f"made by the library macro {n.attrs['macro']}, for the library to call"
    return None


def never_called(g: Graph) -> list[tuple[str, str | None]]:
    """Defined functions with no caller in the project, other than entry
    points: (id, implicit reason or None = possibly unused)."""
    reached = {e.dst for e in g.edges.values() if e.relation in REACHING}
    entries = set(entry_points(g))
    out = []
    for n in g.nodes.values():
        if n.kind == "function" and n.defined and n.id not in reached and n.id not in entries:
            out.append((n.id, implicit_reason(n, g)))
    return sorted(out, key=lambda t: (t[1] is not None, g.nodes[t[0]].attrs.get("qualified", ""), t[0]))


def fan_in(g: Graph) -> dict[str, int]:
    """Distinct project callers per function."""
    callers: dict[str, set[str]] = {}
    for e in g.edges.values():
        if e.relation == "calls":
            callers.setdefault(e.dst, set()).add(e.src)
    return {k: len(v) for k, v in callers.items() if g.nodes.get(k) is not None and g.nodes[k].kind == "function"}


def fan_out(g: Graph) -> dict[str, int]:
    """Distinct project functions called (externals not counted)."""
    out: dict[str, set[str]] = {}
    for e in g.edges.values():
        if e.relation == "calls":
            d = g.nodes.get(e.dst)
            if d is not None and d.kind in ("function", "lambda"):
                out.setdefault(e.src, set()).add(e.dst)
    return {k: len(v) for k, v in out.items()}


def class_fan_in(g: Graph) -> dict[str, int]:
    """Calls into a class's methods from code outside the class."""
    out: dict[str, int] = {}

    def owner(nid: str) -> str | None:
        n = g.nodes.get(nid)
        while n is not None and n.kind == "lambda":
            n = g.nodes.get(n.attrs.get("parent", ""))
        return n.attrs.get("class") if n is not None else None

    for e in g.edges.values():
        if e.relation == "calls":
            dst_cls = owner(e.dst)
            if dst_cls and owner(e.src) != dst_cls:
                out[dst_cls] = out.get(dst_cls, 0) + 1
    return out
