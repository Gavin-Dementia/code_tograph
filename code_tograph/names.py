"""Display names shared by the CLI, the viewer and the vault.

One rule everywhere: a function's qualified name; if that is ambiguous, add
the parameter list; if that is still ambiguous (const / non-const accessor
pairs), add the trailing qualifiers (``const``, ``&``, ``&&``, ``volatile``),
e.g. ``VulkanContext::settings() const``. The CLI accepts these exact names.
"""
from __future__ import annotations

import re

from .model import Graph, Node

_QUALS = ("const", "volatile", "&", "&&")


def trailing_qualifiers(n: Node) -> str:
    """``const`` / ``&`` / ``&&`` / ``volatile`` after the parameter list, from
    the signature (``"const T & C::f() const"`` -> ``"const"``)."""
    sig = n.attrs.get("signature") or ""
    q = n.attrs.get("qualified") or n.name
    i = sig.find(q + "(")
    if i < 0:
        return ""
    depth, j = 0, i + len(q)
    for j in range(i + len(q), len(sig)):
        if sig[j] == "(":
            depth += 1
        elif sig[j] == ")":
            depth -= 1
            if depth == 0:
                break
    tail = re.findall(r"&&|&|\w+", sig[j + 1:])
    return " ".join(t for t in tail if t in _QUALS)


def params_text(n: Node) -> str:
    return "(" + ", ".join(n.attrs.get("params", [])) + ")"


def function_suffixes(g: Graph, ids: list[str]) -> dict[str, tuple[bool, str]]:
    """For functions sharing one base name: (show the parameter list?, trailing
    qualifiers to show) - what it takes to tell them apart."""
    if len(ids) < 2:
        return {i: (False, "") for i in ids}
    out = {i: (True, "") for i in ids}
    groups: dict[str, list[str]] = {}
    for i in ids:
        groups.setdefault(params_text(g.nodes[i]), []).append(i)
    for same in groups.values():
        if len(same) > 1:
            for i in same:
                out[i] = (True, trailing_qualifiers(g.nodes[i]))
    return out


class Names:
    """Display names: qualified, with the disambiguating suffix for overloads,
    ``parent / label`` for lambdas, file path for shaders."""

    def __init__(self, g: Graph) -> None:
        self.g = g
        by_q: dict[str, list[str]] = {}
        for n in g.nodes.values():
            if n.kind == "function":
                by_q.setdefault(n.attrs.get("qualified", n.name), []).append(n.id)
        self._suffix: dict[str, str] = {}
        for ids in by_q.values():
            for i, (params, quals) in function_suffixes(g, sorted(ids)).items():
                text = params_text(g.nodes[i]) if params else ""
                self._suffix[i] = text + (" " + quals if quals else "")

    def __call__(self, nid: str) -> str:
        n = self.g.nodes.get(nid)
        if n is None:
            return nid
        if n.kind == "lambda":
            return f"{self(n.attrs.get('parent', ''))} / {n.attrs.get('label', n.name)}"
        if n.kind == "formula":
            return n.id.removeprefix("math:")
        q = n.attrs.get("qualified") or n.name or n.id
        if n.kind == "function":
            return q + self._suffix.get(nid, "")
        return q
