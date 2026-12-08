"""Graph model shared by extractors and consumers (see docs/design.md).

A node is ``id`` + ``kind`` + free-form fields; an edge is
``(src, relation, dst)`` + call-site lines + free-form fields. Extractors
build a :class:`Graph` per translation unit / file and :meth:`Graph.merge`
them; the result is written as ``graph.json``.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable

SCHEMA = 1

# Relations whose edges are listed "in order" inside their source.
ORDERED_RELATIONS = ("calls", "defines_lambda")


# A call site is a line number in the source node's own file, or
# "path:line" when it is in another file (a default argument declared in a
# header, an inline function's body pulled in from a header).
def site_key(s: int | str) -> tuple:
    return (0, s, "") if isinstance(s, int) else (1, 0, str(s))


def site_label(s: int | str) -> str:
    """``41`` -> ``L41``; ``"include/a.h:41"`` stays as it is."""
    return f"L{s}" if isinstance(s, int) else str(s)


def site_line(s: int | str) -> int:
    if isinstance(s, int):
        return s
    try:
        return int(str(s).rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return 0


def site_where(file: str | None, s: int | str) -> str:
    """Full location: ``file:line`` for a line, the site itself for ``path:line``."""
    return f"{file or '?'}:{s}" if isinstance(s, int) else str(s)


@dataclass
class Node:
    id: str
    kind: str  # function | lambda | class | shader | formula | external
    name: str = ""
    file: str | None = None
    line: int | None = None
    end_line: int | None = None
    defined: bool = True  # False = only a declaration was seen
    attrs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "kind": self.kind, "name": self.name}
        for k in ("file", "line", "end_line"):
            v = getattr(self, k)
            if v is not None:
                d[k] = v
        if not self.defined:
            d["defined"] = False
        d.update(self.attrs)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Node":
        d = dict(d)
        return cls(
            id=d.pop("id"),
            kind=d.pop("kind"),
            name=d.pop("name", ""),
            file=d.pop("file", None),
            line=d.pop("line", None),
            end_line=d.pop("end_line", None),
            defined=d.pop("defined", True),
            attrs=d,
        )


@dataclass
class Edge:
    src: str
    relation: str
    dst: str
    sites: list[int | str] = field(default_factory=list)
    attrs: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.src, self.relation, self.dst)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"from": self.src, "relation": self.relation, "to": self.dst}
        if self.sites:
            d["sites"] = self.sites
        d.update(self.attrs)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Edge":
        d = dict(d)
        return cls(
            src=d.pop("from"),
            relation=d.pop("relation"),
            dst=d.pop("to"),
            sites=d.pop("sites", []),
            attrs=d,
        )


def _merge_list(a: list, b: list) -> list:
    out = list(a)
    for x in b:
        if x not in out:
            out.append(x)
    return out


class Graph:
    def __init__(self, meta: dict[str, Any] | None = None) -> None:
        self.meta: dict[str, Any] = dict(meta or {})
        self.nodes: dict[str, Node] = {}
        self.edges: dict[tuple[str, str, str], Edge] = {}

    # ---- building -------------------------------------------------------
    def add_node(self, node: Node) -> Node:
        """Add or merge a node. A definition wins over a declaration for
        location fields; list attrs are unioned; other attrs fill gaps."""
        old = self.nodes.get(node.id)
        if old is None:
            self.nodes[node.id] = node
            return node
        if node.defined and not old.defined:
            primary, secondary = node, old
        else:
            primary, secondary = old, node
        attrs = dict(secondary.attrs)
        for k, v in primary.attrs.items():
            if isinstance(v, list) and isinstance(attrs.get(k), list):
                attrs[k] = _merge_list(v, attrs[k])
            else:
                attrs[k] = v
        for k, v in secondary.attrs.items():
            if isinstance(v, list) and isinstance(primary.attrs.get(k), list):
                attrs[k] = _merge_list(primary.attrs[k], v)
        merged = Node(
            id=node.id,
            kind=primary.kind,
            name=primary.name or secondary.name,
            file=primary.file if primary.file is not None else secondary.file,
            line=primary.line if primary.line is not None else secondary.line,
            end_line=primary.end_line if primary.end_line is not None else secondary.end_line,
            defined=primary.defined or secondary.defined,
            attrs=attrs,
        )
        self.nodes[node.id] = merged
        return merged

    def add_edge(self, edge: Edge) -> Edge:
        old = self.edges.get(edge.key)
        if old is None:
            edge.sites = sorted(set(edge.sites), key=site_key)
            self.edges[edge.key] = edge
            return edge
        old.sites = sorted(set(old.sites) | set(edge.sites), key=site_key)
        for k, v in edge.attrs.items():
            if k == "pos" and "pos" in old.attrs:
                old.attrs["pos"] = min(old.attrs["pos"], v)
            else:
                old.attrs.setdefault(k, v)
        return old

    def merge(self, other: "Graph") -> "Graph":
        for n in other.nodes.values():
            self.add_node(Node.from_dict(n.to_dict()))
        for e in other.edges.values():
            self.add_edge(Edge.from_dict(e.to_dict()))
        return self

    def finalize(self) -> "Graph":
        """Compute derived fields: ``order`` on ordered edges (rank of the
        first site within the source), ``methods`` on classes; sort for a
        stable file."""
        by_src: dict[str, list[Edge]] = {}
        for e in self.edges.values():
            if e.relation in ORDERED_RELATIONS:
                by_src.setdefault(e.src, []).append(e)
        def key(e: Edge) -> tuple:
            # "pos" = [line, column] set by extractors so that several calls
            # on one line keep their evaluation order.
            pos = e.attrs.get("pos")
            if pos:
                return (pos[0], pos[1], e.dst)
            return (site_line(e.sites[0]) if e.sites else 1 << 30, 0, e.dst)

        for edges in by_src.values():
            if all("pos" not in e.attrs and "order" in e.attrs for e in edges):
                continue  # already ordered by an earlier finalize(); "pos" is gone
            edges.sort(key=key)
            for i, e in enumerate(edges):
                e.attrs["order"] = i
        for e in self.edges.values():
            e.attrs.pop("pos", None)
        for e in self.edges.values():
            if e.relation == "member_of" and e.dst in self.nodes:
                cls = self.nodes[e.dst]
                methods = cls.attrs.setdefault("methods", [])
                if e.src not in methods:
                    methods.append(e.src)
        for n in self.nodes.values():
            if n.kind == "class" and "methods" in n.attrs:
                n.attrs["methods"].sort()
        self.nodes = dict(sorted(self.nodes.items()))
        self.edges = dict(sorted(self.edges.items()))
        return self

    # ---- queries ---------------------------------------------------------
    def out_edges(self, src: str, relations: Iterable[str] | None = None) -> list[Edge]:
        rel = set(relations) if relations else None
        return [e for e in self.edges.values() if e.src == src and (rel is None or e.relation in rel)]

    def in_edges(self, dst: str, relations: Iterable[str] | None = None) -> list[Edge]:
        rel = set(relations) if relations else None
        return [e for e in self.edges.values() if e.dst == dst and (rel is None or e.relation in rel)]

    # ---- serialization ---------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"schema": SCHEMA}
        d.update(self.meta)
        d["nodes"] = [n.to_dict() for n in self.nodes.values()]
        d["edges"] = [e.to_dict() for e in self.edges.values()]
        return d

    def to_json(self, indent: int | None = 1) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Graph":
        d = dict(d)
        schema = d.pop("schema", SCHEMA)
        if schema != SCHEMA:
            raise ValueError(f"graph schema {schema} not supported (expected {SCHEMA})")
        nodes = d.pop("nodes", [])
        edges = d.pop("edges", [])
        g = cls(meta=d)
        for n in nodes:
            g.add_node(Node.from_dict(n))
        for e in edges:
            g.add_edge(Edge.from_dict(e))
        return g

    @classmethod
    def from_json(cls, text: str) -> "Graph":
        return cls.from_dict(json.loads(text))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Graph) and self.to_dict() == other.to_dict()

    def stats(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for n in self.nodes.values():
            out[n.kind] = out.get(n.kind, 0) + 1
        for e in self.edges.values():
            out[f"edge:{e.relation}"] = out.get(f"edge:{e.relation}", 0) + 1
        return out
