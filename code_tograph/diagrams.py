"""Flowcharts for the vault (see docs/design.md).

* Mermaid blocks inside notes: a function's calls in order, a class's
  methods and what they reach, a shader's loaders / includes / functions.
  Obsidian renders them natively; boxes are clickable (``internal-link``).
* JSON Canvas boards in ``overview/``: the call tree from the entry point,
  the passes registered as lambdas, and C++ -> shader links.

Trivial functions (no calls at all and a short body: getters, accessors)
are hidden by default, and every diagram has a node cap, so a busy
function stays readable.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import PurePosixPath

from .analysis import shader_loads
from .model import Graph, Node

CALL_RELS = ("calls", "defines_lambda")
MAX_CALLS_INTO = 12  # classes listed under a class overview


@dataclass
class DiagramOptions:
    enabled: bool = True
    hide_trivial: bool = True
    max_nodes: int = 25        # per Mermaid diagram
    trivial_lines: int = 5     # body length up to which a call-free function is trivial
    canvas_depth: int = 4      # call-flow board depth
    canvas_nodes: int = 60     # per board


# one palette for notes, canvases and the viewer: function purple, lambda
# amber, external grey, shader green, class pink. Fills are translucent and
# text colour is left to the theme, so light and dark Obsidian themes both work.
PALETTE = {"function": "#7f6df2", "lambda": "#d9a400", "external": "#8a8a8a",
           "shader": "#3fb67a", "class": "#c678dd", "formula": "#e5a84b"}
MERMAID_STYLES = [
    f"classDef cg_root fill:{PALETTE['function']},stroke:{PALETTE['function']},color:#fff",
    f"classDef cg_fn fill:{PALETTE['function']}1f,stroke:{PALETTE['function']}",
    f"classDef cg_lambda fill:{PALETTE['lambda']}24,stroke:{PALETTE['lambda']}",
    f"classDef cg_ext fill:{PALETTE['external']}1f,stroke:{PALETTE['external']}",
    f"classDef cg_shader fill:{PALETTE['shader']}24,stroke:{PALETTE['shader']}",
    f"classDef cg_cls fill:{PALETTE['class']}24,stroke:{PALETTE['class']}",
    f"classDef cg_more fill:none,stroke:{PALETTE['external']},stroke-dasharray:3 3",
]

# JSON Canvas accepts hex colours: the same palette as the notes and the viewer
CANVAS_COLOR = {"root": PALETTE["function"], "lambda": PALETTE["lambda"], "shader": PALETTE["shader"],
                "class": PALETTE["class"], "external": PALETTE["external"]}


def _note_name(paths: dict[str, str], nid: str) -> str | None:
    p = paths.get(nid)
    return PurePosixPath(p).name if p else None


class Diagrams:
    def __init__(self, g: Graph, paths: dict[str, str], opts: DiagramOptions | None = None) -> None:
        self.g = g
        self.paths = paths
        self.opts = opts or DiagramOptions()
        self._trivial: dict[str, bool] = {}

    # ---- filtering ----
    def is_trivial(self, nid: str) -> bool:
        if nid not in self._trivial:
            self._trivial[nid] = self._compute_trivial(nid)
        return self._trivial[nid]

    def _compute_trivial(self, nid: str) -> bool:
        n = self.g.nodes.get(nid)
        if n is None or n.kind != "function" or not n.defined or not n.line:
            return False
        if self.g.out_edges(nid, [*CALL_RELS, "loads_shader", "implements", "uses_formula"]):
            return False
        return (n.end_line or n.line) - n.line + 1 <= self.opts.trivial_lines

    def callees(self, nid: str) -> tuple[list[tuple[int, str, str]], int]:
        """-> ([(call number, callee id, relation)], number hidden as trivial).
        Numbers match the note's "Calls (in order)" list."""
        edges = self.g.out_edges(nid, list(CALL_RELS))
        edges.sort(key=lambda e: (e.attrs.get("order", 0), e.dst))
        out, seen, hidden = [], set(), 0
        for i, e in enumerate(edges, 1):
            if e.dst in seen:
                continue
            seen.add(e.dst)
            if self.opts.hide_trivial and self.is_trivial(e.dst):
                hidden += 1
                continue
            out.append((i, e.dst, e.relation))
        return out, hidden

    def style_of(self, nid: str) -> str:
        n = self.g.nodes.get(nid)
        kind = n.kind if n else "external"
        return {"lambda": "lambda", "external": "ext", "shader": "shader", "class": "cls"}.get(kind, "fn")

    # ---- Mermaid ----
    def _mermaid(self, direction: str, build) -> list[str]:
        m = _Mermaid(self)
        build(m)
        if not m.edges:
            return []
        return m.render(direction)

    def function_flow(self, nid: str) -> list[str]:
        """Mermaid lines for a function / lambda note ([] when nothing to draw)."""
        items, hidden = self.callees(nid)
        loads = sorted(e.dst for e in self.g.out_edges(nid, ["loads_shader"]))

        def build(m: _Mermaid) -> None:
            m.node(nid, root=True)
            cap = self.opts.max_nodes - 1
            for num, dst, rel in items[:cap]:
                m.edge(nid, dst, str(num))
            rest = len(items) - cap
            for dst in loads:
                m.edge(nid, dst, "loads", dashed=True)
            for e in sorted(self.g.out_edges(nid, ["dispatches"]), key=lambda e: e.dst)[:cap]:
                m.edge(nid, e.dst, "registry", dashed=True)
            if rest > 0:
                m.more(nid, f"+{rest} more calls")

        lines = self._mermaid("LR", build)
        if lines and hidden:
            lines.append(f"\n_{hidden} trivial call{'s' if hidden != 1 else ''} (getters etc.) not drawn; "
                         "all calls are listed below._")
        return lines

    def class_overview(self, cid: str) -> list[str]:
        """Calls between a class's own methods (a method's lambdas count as the
        method), plus one line naming the other classes they call into."""
        n = self.g.nodes[cid]
        methods = [m for m in n.attrs.get("methods", []) if m in self.g.nodes]
        mset = set(methods)

        def out_of(method: str) -> list[str]:
            """Callees of a method and of the lambdas it defines."""
            todo, seen, out = [method], {method}, []
            while todo:
                x = todo.pop()
                for e in self.g.out_edges(x, list(CALL_RELS)):
                    if e.relation == "defines_lambda" or self.g.nodes.get(e.dst, n).kind == "lambda":
                        if e.dst not in seen:
                            seen.add(e.dst)
                            todo.append(e.dst)
                    else:
                        out.append(e.dst)
            return out

        inner: set[tuple[str, str]] = set()
        reach: dict[str, set[str]] = {}
        for src in methods:
            for dst in out_of(src):
                if dst in mset and dst != src:
                    if not (self.opts.hide_trivial and self.is_trivial(dst)):
                        inner.add((src, dst))
                else:
                    f = self.g.nodes.get(dst)
                    other = f.attrs.get("class") if f is not None else None
                    if other and other != cid and other in self.g.nodes:
                        reach.setdefault(other, set()).add(src)

        def build(m: _Mermaid) -> None:
            nodes = sorted({x for e in inner for x in e}, key=lambda x: (self.g.nodes[x].line or 0, x))
            drawn = set(nodes[: self.opts.max_nodes])
            for x in nodes:
                if x in drawn:
                    m.node(x)
            for src, dst in sorted(inner):
                if src in drawn and dst in drawn:
                    m.edge(src, dst)
            if len(nodes) > len(drawn):
                m.more(cid, f"+{len(nodes) - len(drawn)} more methods", anchor=False)

        lines = self._mermaid("LR", build)
        if reach:
            ranked = sorted(reach, key=lambda c: (-len(reach[c]), self._label(c).lower()))
            uses = [f"[[{self._label(c)}]] ({len(reach[c])})" if c in self.paths else f"`{self._label(c)}`"
                    for c in ranked[:MAX_CALLS_INTO]]
            if len(ranked) > MAX_CALLS_INTO:
                uses.append(f"and {len(ranked) - MAX_CALLS_INTO} more")
            lines.append(("\n" if lines else "") + "Calls into: " + ", ".join(uses)
                         + " _(number of this class's methods calling each)_")
        return lines

    def shader_overview(self, sid: str) -> list[str]:
        """Who loads the shader, what it includes, and its functions' calls."""
        s = self.g.nodes[sid]

        def build(m: _Mermaid) -> None:
            m.node(sid, root=True)
            for e in sorted(shader_loads(self.g, sid), key=lambda e: e.src):
                m.edge(e.src, sid, "loads", dashed=True)
            for e in sorted(self.g.out_edges(sid, ["includes"]), key=lambda e: e.dst):
                m.edge(sid, e.dst, "includes")
            fns = sorted((f for f in self.g.nodes.values() if f.kind == "function" and f.file == s.file),
                         key=lambda f: (f.line or 0, f.id))
            for f in fns[: self.opts.max_nodes]:
                m.edge(sid, f.id, dashed=True)
                for e in sorted(self.g.out_edges(f.id, ["calls"]), key=lambda e: e.attrs.get("order", 0)):
                    if self.g.nodes.get(e.dst) is not None and self.g.nodes[e.dst].kind == "function":
                        if not (self.opts.hide_trivial and self.is_trivial(e.dst)) or e.dst in m.ids:
                            m.edge(f.id, e.dst)

        return self._mermaid("LR", build)

    # ---- Canvas boards ----
    def canvases(self) -> dict[str, str]:
        """-> {vault-relative path: JSON text} for the overview boards."""
        out = {}
        for name, board in (("Call flow", self._board_call_flow()),
                            ("Lambdas by owner", self._board_passes()),
                            ("Shaders", self._board_shaders())):
            if board is not None and board.nodes:
                out[f"overview/{name}.canvas"] = board.to_json()
        return out

    def entry_point(self) -> str | None:
        called = {e.dst for e in self.g.edges.values() if e.relation == "calls"}
        entries = [n for n in self.g.nodes.values()
                   if n.kind == "function" and n.defined and n.id not in called
                   and n.attrs.get("lang", "cpp") == "cpp"]
        mains = [n for n in entries if n.name == "main"]
        if mains:
            return sorted(mains, key=lambda n: n.id)[0].id
        best, best_size = None, 0
        for n in sorted(entries, key=lambda n: n.id):
            size = len(self._reach(n.id, 3))
            if size > best_size:
                best, best_size = n.id, size
        return best

    def _reach(self, nid: str, depth: int) -> set[str]:
        seen, frontier = {nid}, [nid]
        for _ in range(depth):
            nxt = []
            for x in frontier:
                for e in self.g.out_edges(x, list(CALL_RELS)):
                    if e.dst not in seen:
                        seen.add(e.dst)
                        nxt.append(e.dst)
            frontier = nxt
        return seen

    def _board_call_flow(self) -> _Canvas | None:
        root = self.entry_point()
        if root is None:
            return None
        children: dict[str, list[tuple[str, str]]] = {}
        placed, frontier = {root}, [root]
        for _ in range(self.opts.canvas_depth):
            nxt = []
            for x in frontier:
                kids = []
                for num, dst, _rel in self.callees(x)[0]:
                    d = self.g.nodes.get(dst)
                    if d is None or d.kind == "external" or dst in placed:
                        continue
                    if len(placed) >= self.opts.canvas_nodes:
                        break
                    placed.add(dst)
                    kids.append((dst, str(num)))
                    nxt.append(dst)
                children[x] = kids
            frontier = nxt
        c = _Canvas(self)
        c.tree(root, children, x0=0, y0=0)
        return c

    def _shaders_reached(self, nid: str, depth: int = 4) -> list[str]:
        out = set()
        for x in self._reach(nid, depth):
            for e in self.g.out_edges(x, ["loads_shader"]):
                out.add(e.dst)
        return sorted(out)

    def _board_passes(self) -> _Canvas | None:
        by_parent: dict[str, list[tuple[int, str]]] = {}
        for e in self.g.edges.values():
            if e.relation == "defines_lambda":
                by_parent.setdefault(e.src, []).append((e.attrs.get("order", 0), e.dst))
        if not by_parent:
            return None
        c = _Canvas(self)
        y = 0
        for parent in sorted(by_parent, key=lambda p: self._label(p).lower()):
            lambdas = [lid for _, lid in sorted(by_parent[parent])]
            top = y
            c.node(parent, 0, top, root=True)
            for i, lid in enumerate(lambdas, 1):
                c.node(lid, c.width(parent) + 120, y)
                c.edge(parent, lid, str(i))
                sx = c.nodes[lid]["x"] + c.width(lid) + 120
                for j, sh in enumerate(self._shaders_reached(lid)):
                    sy = y + j * 70
                    c.node(sh, sx, sy)
                    c.edge(lid, sh, "loads", dashed=True)
                y += max(1, len(self._shaders_reached(lid))) * 70 + 20
            c.nodes[parent]["y"] = top + max(0, (y - top - 90) // 2)
            y += 80
        return c

    def _board_shaders(self) -> _Canvas | None:
        loads = [e for e in self.g.edges.values() if e.relation == "loads_shader"]
        includes = [e for e in self.g.edges.values() if e.relation == "includes"]
        if not loads and not includes:
            return None
        c = _Canvas(self)
        loaders = sorted({e.src for e in loads}, key=lambda x: self._label(x).lower())
        stages = sorted({e.dst for e in loads} | {e.src for e in includes}, key=lambda x: self._label(x).lower())
        incs = sorted({e.dst for e in includes} - set(stages), key=lambda x: self._label(x).lower())
        lw = max((c.width(x) for x in loaders), default=0)
        sw = max((c.width(x) for x in stages), default=0)
        for i, x in enumerate(loaders):
            c.node(x, 0, i * 70)
        for i, x in enumerate(stages):
            c.node(x, lw + 160, i * 70)
        for i, x in enumerate(incs):
            c.node(x, lw + sw + 320, i * 70)
        for e in sorted(loads, key=lambda e: (e.src, e.dst)):
            c.edge(e.src, e.dst, "loads", dashed=True)
        for e in sorted(includes, key=lambda e: (e.src, e.dst)):
            c.edge(e.src, e.dst, "includes")
        return c

    def _label(self, nid: str) -> str:
        return _note_name(self.paths, nid) or (self.g.nodes[nid].name if nid in self.g.nodes else nid)


class _Mermaid:
    def __init__(self, d: Diagrams) -> None:
        self.d = d
        self.ids: dict[str, str] = {}
        self.decl: list[str] = []
        self.edges: list[str] = []
        self.links: list[str] = []

    def node(self, nid: str, root: bool = False) -> str:
        if nid in self.ids:
            return self.ids[nid]
        mid = f"n{len(self.ids)}"
        self.ids[nid] = mid
        name = _note_name(self.d.paths, nid)
        n = self.d.g.nodes.get(nid)
        text = name or (n.name if n else nid)
        text = text.replace('"', "#quot;")
        style = "cg_" + ("root" if root else self.d.style_of(nid))
        kind = n.kind if n else "external"
        shape = {"lambda": '(["{}"])', "external": '[["{}"]]', "shader": '[/"{}"/]'}.get(kind, '["{}"]')
        self.decl.append(f"  {mid}{shape.format(text)}:::{style}")
        if name and not root:
            self.links.append(mid)
        return mid

    def edge(self, src: str, dst: str, label: str = "", dashed: bool = False) -> None:
        a, b = self.node(src), self.node(dst)
        arrow = "-.->" if dashed else "-->"
        self.edges.append(f"  {a} {arrow}{f'|{label}|' if label else ''} {b}")

    def more(self, src: str, text: str, anchor: bool = True) -> None:
        mid = f"more{len(self.decl)}"
        self.decl.append(f'  {mid}["{text}"]:::cg_more')
        if anchor:
            self.edges.append(f"  {self.node(src)} -.- {mid}")

    def render(self, direction: str) -> list[str]:
        lines = ["```mermaid", f"flowchart {direction}", *self.decl, *self.edges]
        if self.links:
            lines.append(f"  class {','.join(self.links)} internal-link")
        lines += [f"  {s}" for s in MERMAID_STYLES]
        lines.append("```")
        return lines


class _Canvas:
    """JSON Canvas (https://jsoncanvas.org) with text nodes holding a [[link]]."""

    ROW = 70

    def __init__(self, d: Diagrams) -> None:
        self.d = d
        self.nodes: dict[str, dict] = {}
        self.edges: list[dict] = []

    @staticmethod
    def _cid(nid: str) -> str:
        return hashlib.sha1(nid.encode()).hexdigest()[:16]

    def width(self, nid: str) -> int:
        return max(180, 9 * len(self.d._label(nid)) + 50)

    def node(self, nid: str, x: int, y: int, root: bool = False) -> None:
        if nid in self.nodes:
            return
        name = _note_name(self.d.paths, nid)
        n = self.d.g.nodes.get(nid)
        text = f"[[{name}]]" if name else f"`{n.name if n else nid}`"
        node = {"id": self._cid(nid), "type": "text", "text": text,
                "x": int(x), "y": int(y), "width": self.width(nid), "height": 50}
        color = CANVAS_COLOR.get("root" if root else (n.kind if n else "external"))
        if color:
            node["color"] = color
        self.nodes[nid] = node

    def edge(self, src: str, dst: str, label: str = "", dashed: bool = False) -> None:
        if src not in self.nodes or dst not in self.nodes:
            return
        e = {"id": self._cid(f"{src}->{dst}"), "fromNode": self._cid(src), "fromSide": "right",
             "toNode": self._cid(dst), "toSide": "left"}
        if label:
            e["label"] = label
        if dashed:
            e["color"] = "4"
        if all(x["id"] != e["id"] for x in self.edges):
            self.edges.append(e)

    def tree(self, root: str, children: dict[str, list[tuple[str, str]]], x0: int, y0: int) -> None:
        """Left-to-right tree: leaves stacked, parents centred on their children."""
        col_w: dict[int, int] = {}

        def widths(n: str, depth: int) -> None:
            col_w[depth] = max(col_w.get(depth, 0), self.width(n))
            for k, _ in children.get(n, []):
                widths(k, depth + 1)

        widths(root, 0)
        xs = [x0]
        for dpt in range(1, len(col_w)):
            xs.append(xs[-1] + col_w[dpt - 1] + 120)
        cursor = [y0]

        def place(n: str, depth: int) -> int:
            kids = children.get(n, [])
            if not kids:
                y = cursor[0]
                cursor[0] += self.ROW
            else:
                ys = [place(k, depth + 1) for k, _ in kids]
                y = (ys[0] + ys[-1]) // 2
            self.node(n, xs[depth], y, root=(n == root))
            return y

        place(root, 0)
        for parent, kids in children.items():
            for k, label in kids:
                self.edge(parent, k, label)

    def to_json(self) -> str:
        nodes = sorted(self.nodes.values(), key=lambda n: (n["x"], n["y"], n["id"]))
        return json.dumps({"nodes": nodes, "edges": self.edges}, indent=1) + "\n"
