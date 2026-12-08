"""Inferred edges for run-time dispatch through a registry (see docs/design.md).

Callables stored in a container and run later (``std::function`` passes in
a frame graph, event handlers, ...) are invisible to the compiler: the graph
shows where a lambda is *registered*, not who *runs* it. A rule in
``.code_tograph.toml`` names the registering function and the functions
that run what was registered:

    [[dispatch]]
    registrar  = "FrameGraph::addPass"
    dispatcher = ["FrameGraph::execute"]

Every lambda passed to the registrar gets a ``dispatches`` edge from each
dispatcher. When different dispatchers run different registrations, map each
to a tag that must appear in the registration call (an enum constant among
the call's arguments, e.g. a pass's stage):

    [[dispatch]]
    registrar = "FrameGraph::addPass"
    [dispatch.dispatcher]
    "FrameGraph::executeGraphics" = "PassStage::Graphics"
    "FrameGraph::executeCompute"  = "PassStage::Compute"

A registration that names no tag (it relies on a default member value) can
be given one with ``untagged = "PassStage::Graphics"`` in the rule.

These edges are inferred, not resolved: they are kept apart from ``calls``
and always shown as "via registry".
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .model import Edge, Graph


@dataclass
class DispatchRule:
    registrar: str
    dispatcher: list[str]
    when: dict[str, str] = field(default_factory=dict)  # dispatcher -> required tag
    untagged: str | None = None  # tag assumed for registrations that name none


@dataclass
class DispatchReport:
    edges: int = 0
    warnings: list[str] = field(default_factory=list)


def parse_rules(raw, warnings: list[str] | None = None) -> list[DispatchRule]:
    rules = []
    for i, r in enumerate(raw or []):
        if not isinstance(r, dict) or not isinstance(r.get("registrar"), str):
            raise ValueError(f"dispatch rule {i + 1}: 'registrar' (a function name) is required")
        d = r.get("dispatcher")
        when: dict[str, str] = {}
        if isinstance(d, dict):
            if not all(isinstance(v, str) for v in d.values()):
                raise ValueError(f"dispatch rule {i + 1}: dispatcher table values must be tags (strings)")
            when = {k.replace(".", "::"): v for k, v in d.items()}
            d = list(d)
        d = [d] if isinstance(d, str) else d
        if not d or not all(isinstance(x, str) for x in d):
            raise ValueError(f"dispatch rule {i + 1}: 'dispatcher' must be a name, a list of names, "
                             "or a table of name = tag")
        untagged = r.get("untagged")
        if untagged is not None and not isinstance(untagged, str):
            raise ValueError(f"dispatch rule {i + 1}: 'untagged' must be a tag (string)")
        unknown = set(r) - {"registrar", "dispatcher", "untagged"}
        if unknown:
            msg = f"dispatch rule {i + 1}: unknown keys {sorted(unknown)}"
            if warnings is None:
                raise ValueError(msg)
            warnings.append(msg + " ignored")
        rules.append(DispatchRule(r["registrar"].replace(".", "::"), [x.replace(".", "::") for x in d],
                                  when, untagged))
    return rules


def _has_tag(attrs: dict, tag: str, untagged: str | None) -> bool:
    tags = attrs.get("registered_with") or ([untagged] if untagged else [])
    return any(t == tag or t.endswith("::" + tag) or tag.endswith("::" + t) for t in tags)


def apply_dispatch(g: Graph, rules: list[DispatchRule]) -> DispatchReport:
    rep = DispatchReport()
    by_q: dict[str, list[str]] = {}
    for n in g.nodes.values():
        if n.kind == "function":
            by_q.setdefault(n.attrs.get("qualified", n.name), []).append(n.id)
    for rule in rules:
        lambdas = sorted((n for n in g.nodes.values()
                          if n.kind == "lambda" and n.attrs.get("registered_by") == rule.registrar),
                         key=lambda n: (n.file or "", n.line or 0, n.id))
        if not lambdas:
            rep.warnings.append(f"dispatch: no lambda is passed to {rule.registrar}")
            continue
        for name in rule.dispatcher:
            ids = by_q.get(name)
            if not ids:
                rep.warnings.append(f"dispatch: no function named {name}")
                continue
            tag = rule.when.get(name)
            picked = lambdas if tag is None else [lam for lam in lambdas
                                                  if _has_tag(lam.attrs, tag, rule.untagged)]
            if tag is not None and not picked:
                rep.warnings.append(f"dispatch: no lambda passed to {rule.registrar} is tagged {tag}")
            for d in ids:
                for lam in picked:
                    attrs = {"via": rule.registrar} | ({"when": tag} if tag else {})
                    g.add_edge(Edge(d, "dispatches", lam.id, attrs=attrs))
                    rep.edges += 1
    return rep
