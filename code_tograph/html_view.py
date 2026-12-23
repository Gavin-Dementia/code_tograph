"""Interactive call-flow viewer: one self-contained HTML file (see docs/design.md).

The graph is embedded as compact JSON; the page lays out only the part on
screen (the selected function, its callees to the right in call order, its
callers to the left) and only when the view changes. No physics, no
animation loop, no network access: an idle page costs nothing.
"""
from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

from .analysis import entry_points, incomplete, never_called
from .changes import moved_words
from .diagrams import Diagrams
from .model import Graph, Node
from .modules import build_modules, change_counts, changed_label, depth_of, layers, note_name
from .names import Names

PLACEHOLDER = "__CODE_TOGRAPH_DATA__"
FILENAME = "code_tograph.html"


def display(names: Names, n: Node) -> str:
    if n.kind == "shader":
        return n.file or n.name
    if n.kind == "formula":
        return n.attrs.get("title") or n.name
    return names(n.id)


def build_data(g: Graph, paths: dict[str, str], diag: Diagrams, vault_name: str = "") -> dict:
    ids = sorted(g.nodes)
    ix = {nid: i for i, nid in enumerate(ids)}
    names = Names(g)
    labels = [display(names, g.nodes[nid]) for nid in ids]
    nodes = []
    for nid, label in zip(ids, labels):
        n = g.nodes[nid]
        nodes.append([label, n.kind, n.file or "", n.line or 0, n.attrs.get("signature") or "",
                      paths.get(nid, ""), 1 if diag.is_trivial(nid) else 0])

    R: list[list] = [[] for _ in ids]
    L: list[list] = [[] for _ in ids]

    def by_label(items: list[list]) -> list[list]:
        return sorted(items, key=lambda e: (labels[e[0]].lower(), e[0]))

    for nid in ids:
        i = ix[nid]
        n = g.nodes[nid]
        # numbered exactly like the note's "Calls (in order)" list
        calls = g.out_edges(nid, ["calls", "defines_lambda"])
        calls.sort(key=lambda e: (e.attrs.get("order", 0), e.dst))
        for k, e in enumerate(calls, 1):
            if e.dst in ix:
                R[i].append([ix[e.dst], "c" if e.relation == "calls" else "l", k])
        rest = [[ix[e.dst], "d"] for e in g.out_edges(nid, ["dispatches"]) if e.dst in ix]
        for rel, code in (("loads_shader", "s"), ("includes", "i"), ("implements", "x"), ("uses_formula", "u")):
            rest += [[ix[e.dst], code] for e in g.out_edges(nid, [rel]) if e.dst in ix]
        if n.kind == "class":
            ms = [g.nodes[m] for m in n.attrs.get("methods", []) if m in g.nodes]
            ms.sort(key=lambda m: (m.file or "", m.line or 0, m.id))
            R[i] += [[ix[m.id], "m"] for m in ms]
        if n.kind == "shader":
            fns = [f for f in g.nodes.values() if f.kind == "function" and f.attrs.get("shader") == nid]
            fns.sort(key=lambda f: (f.line or 0, f.id))
            R[i] += [[ix[f.id], "f"] for f in fns]
        R[i] += by_label(rest)

        back = []
        for rel, code in (("calls", "c"), ("defines_lambda", "l"), ("dispatches", "d"), ("loads_shader", "s"),
                          ("includes", "i"), ("implements", "x"), ("uses_formula", "u")):
            back += [[ix[e.src], code] for e in g.in_edges(nid, [rel]) if e.src in ix]
        cls = n.attrs.get("class")
        if cls in ix:
            back.append([ix[cls], "m"])
        sh = n.attrs.get("shader")
        if sh in ix:
            back.append([ix[sh], "f"])
        L[i] = by_label(back)

    entries = [ix[nid] for nid in entry_points(g)]
    never = [[ix[nid], why or ""] for nid, why in never_called(g)]
    classes = sorted((ix[nid] for nid in ids if g.nodes[nid].kind == "class"), key=lambda i: labels[i].lower())
    shaders = sorted((ix[nid] for nid in ids if g.nodes[nid].kind == "shader"), key=lambda i: labels[i].lower())
    start = diag.entry_point()
    # formulas: LaTeX source and [symbol, code name, meaning] rows, shown as
    # text in the side panel and the box tooltip (no TeX renderer bundled)
    math = {}
    for nid in ids:
        f = g.nodes[nid]
        if f.kind == "formula":
            code = f.attrs.get("var_code") or {}
            math[ix[nid]] = [f.attrs.get("latex") or "",
                             [[k, code.get(k, ""), v] for k, v in (f.attrs.get("vars") or {}).items()]]
    rec = g.meta.get("changes") or {}
    changes = {ix[i["id"]]: "a" if i["status"] == "added" else "m"
               for i in rec.get("items") or [] if i["status"] != "removed" and i["id"] in ix}
    removed = [[i["name"], i.get("file") or ""] for i in rec.get("items") or [] if i["status"] == "removed"]
    moved = {ix[i["id"]]: moved_words(i) for i in rec.get("items") or [] if i.get("moved_from") and i["id"] in ix}
    # modules (folders) as extra nodes after the graph's: module -> module
    # "M" [count], module -> member "n", module -> function called from
    # other modules "e" [count]; member -> its module "n" (side panel only)
    mods, of = build_modules(g)
    mod_ix: dict[str, int] = {}
    if len(mods) > 1:
        for key in mods:
            mod_ix[key] = len(nodes)
            nodes.append([key, "module", "", 0, "", f"modules/{note_name(key)}", 0])
            R.append([])
            L.append([])
        for key, m in mods.items():
            i = mod_ix[key]
            R[i] = [[mod_ix[k], "M", c] for k, c in sorted(m.uses.items(), key=lambda kv: (-kv[1], kv[0]))]
            R[i] += [[ix[x], "e", c] for x, c in sorted(m.entry.items(), key=lambda kv: (-kv[1], labels[ix[kv[0]]].lower()))]
            members = [x for x in m.functions + m.classes + m.shaders if g.nodes[x].kind != "lambda"]
            R[i] += [[ix[x], "n"] for x in sorted(members, key=lambda x: (labels[ix[x]].lower(), x))]
            L[i] = [[mod_ix[k], "M", c] for k, c in sorted(m.used_by.items(), key=lambda kv: (-kv[1], kv[0]))]
        for nid, key in of.items():
            if g.nodes[nid].kind != "lambda":
                L[ix[nid]].append([mod_ix[key], "n"])
    starts = [of[x] for x in entry_points(g) if x in of]
    order = [k for col in layers(mods, starts) for k in col] if mod_ix else []
    mod_chg = {mod_ix[k]: changed_label(c) for k, c in change_counts(rec, of, mods, depth_of(g)).items() if k in mod_ix}
    return {
        "root": str(g.meta.get("project_root", "")).replace("\\", "/").rstrip("/"),
        "commit": g.meta.get("source_commit") or "",
        "vault": vault_name,
        "warn": incomplete(g) or "",
        "warnFiles": [f"{f}: {e}" for f, e in ((g.meta.get("parse") or {}).get("errors") or {}).items()][:20],
        "nodes": nodes, "R": R, "L": L,
        "entries": entries, "never": never, "classes": classes, "shaders": shaders,
        "start": ix.get(start) if start else None,
        "math": math,
        "changes": changes, "removed": removed, "moved": moved, "changeBase": rec.get("base", ""),
        "modules": [mod_ix[k] for k in order], "modChanges": mod_chg,
        "startModule": mod_ix.get(of.get(start)) if start else None,
    }


def render_html(data: dict) -> str:
    template = resources.files("code_tograph").joinpath("viewer.html").read_text(encoding="utf-8")
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    # "<" only occurs inside JSON strings; escaping it keeps "</script>" or
    # "<!--" in a name from ending the data block
    payload = payload.replace("<", "\\u003c")
    return template.replace(PLACEHOLDER, payload, 1)


def html_for_vault(g: Graph, paths: dict[str, str], diag: Diagrams, vault: Path) -> str:
    return render_html(build_data(g, paths, diag, vault.resolve().name))
