"""Compact text queries over graph.json, for the /code-tograph skill.

    code-tograph-query [--graph <vault or graph.json>] <command> ...

Commands: overview, find, callers, callees, members, path, flow, impact,
changes, modules, unused, math, status.
Without --graph, the vault named in the nearest .code_tograph.toml is used.

Exit codes (the same for every command):
  0  answered, with results
  1  answered, but the answer is empty: no matches (find), no callers /
     callees (callers, callees, flow, impact), no path, no formulas (math)
  2  could not answer: unknown or ambiguous name, no graph, bad settings
overview, unused, members and status always exit 0 when they run.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from collections import deque
from pathlib import Path, PurePosixPath

from .config import find_config, load_config
from .changes import affected, by_folder, explain, git_changes, moved_words, summary as change_summary
from .modules import build_modules, change_counts, changed_label, cycles, depth_of, size_words
from .analysis import class_fan_in, entry_points, fan_in, fan_out, incomplete, is_shader_entry, never_called, shader_loads
from .freshness import check
from .diagrams import Diagrams
from .glsl_extract import COMPILED_EXTS
from .model import Edge, Graph, Node, site_label, site_where
from .names import Names
from .vault_writer import note_paths

FLOW = ("calls", "defines_lambda")
# path / flow / impact also follow inferred run-time dispatch ([[dispatch]] rules)
REACH = (*FLOW, "dispatches", "loads_shader")


# ---------------------------------------------------------------------------
# names


def resolve(g: Graph, name: str) -> list[Node]:
    """Nodes matching ``name``: id, display name, qualified name ('.' or '::'),
    vault note name, or bare name; case-insensitive as a last resort."""
    if name in g.nodes:
        return [g.nodes[name]]
    names = Names(g)
    notes = {PurePosixPath(p).name: nid for nid, p in note_paths(g).items()}
    lambda_alt = name.replace("/", " / ") if " / " not in name else name
    for exact in (True, False):
        def eq(a: str, b: str) -> bool:
            return a == b if exact else a.lower() == b.lower()

        for test in (
            lambda n: eq(names(n.id), name) or eq(names(n.id), lambda_alt),
            lambda n: eq(n.attrs.get("qualified", ""), name.replace(".", "::")),
            lambda n: any(eq(k, name) for k, v in notes.items() if v == n.id),
            lambda n: eq(n.name, name) and n.kind != "class",
            lambda n: n.kind == "shader" and _shader_named(n, name, eq),
        ):
            hits = [n for n in g.nodes.values() if n.kind != "formula" and test(n)]
            if hits:
                return sorted(hits, key=lambda n: n.id)
    return []


def _shader_named(n: Node, name: str, eq) -> bool:
    """A shader by its path, a trailing part of it (``shaders/x.frag`` for
    ``assets/shaders/x.frag``) or its compiled name (``x.frag.spv``)."""
    path = (n.file or "").replace("\\", "/")
    want = name.replace("\\", "/").strip("/")
    paths = [path]
    if want.lower().endswith(COMPILED_EXTS):
        want = want.rsplit(".", 1)[0]
        paths.append(path.rsplit(".", 1)[0])  # x.vs.cso is x.vs or x.vs.hlsl
    if not want or not path:
        return False
    return any(eq(p, want) or eq(p[-len(want) - 1:], "/" + want) for p in paths)


def _one(g: Graph, name: str, out) -> Node | None:
    hits = resolve(g, name)
    if len(hits) == 1:
        return hits[0]
    names = Names(g)
    if not hits:
        print(f"no symbol named '{name}' (try: find {name.split('::')[-1]})", file=out)
    else:
        print(f"'{name}' is ambiguous; use one of:", file=out)
        for n in hits:
            print(f"  {names(n.id)}  [{n.kind}] {_loc(n)}", file=out)
    return None


def _loc(n: Node) -> str:
    return f"{n.file}:{n.line}" if n.file else "(external)"


def _sites(e: Edge, fold: bool = False) -> str:
    """``L12, L15``; with ``fold``, more than 3 sites -> ``L12, L15, … (+18)``."""
    sites = [site_label(s) for s in e.sites]
    if fold and len(sites) > 3:
        return f"{sites[0]}, {sites[1]}, … (+{len(sites) - 2})"
    return ", ".join(sites)


def _shader_of(g: Graph, n: Node) -> Node | None:
    """The shader a node stands for: itself, or the shader whose
    entry point it is."""
    if n.kind == "shader":
        return n
    if is_shader_entry(n) and n.attrs.get("shader") in g.nodes:
        return g.nodes[n.attrs["shader"]]
    return None


def _externals_note(g: Graph) -> str:
    mode = g.meta.get("externals")  # absent in older graphs
    what = {"vulkan": "calls into std and other non-Vulkan libraries",
            "none": "library calls"}.get(mode, "library calls (depending on the externals setting)")
    return f"({what} and calls through std::function / function pointers are not recorded)"


def _ordered(g: Graph, nid: str) -> list[Edge]:
    return sorted(g.out_edges(nid, FLOW), key=lambda e: (e.attrs.get("order", 0), e.dst))


# ---------------------------------------------------------------------------
# commands


def cmd_find(g: Graph, args, out) -> int:
    names = Names(g)
    pat = args.pattern.lower()
    hits = sorted((names(n.id), n) for n in g.nodes.values()
                  if n.kind in ("function", "lambda", "class", "external", "formula", "shader")
                  and pat in names(n.id).lower())
    for disp, n in hits[: args.limit]:
        print(f"{disp}  [{n.kind}] {_loc(n)}", file=out)
    if len(hits) > args.limit:
        print(f"... {len(hits) - args.limit} more", file=out)
    if not hits:
        print(f"no matches for '{args.pattern}'", file=out)
    return 0 if hits else 1


def cmd_callers(g: Graph, args, out) -> int:
    n = _one(g, args.name, out)
    if n is None:
        return 2
    names = Names(g)
    print(f"{names(n.id)}  {_loc(n)}", file=out)
    edges = g.in_edges(n.id, ["calls"])
    if n.kind == "lambda":
        print(f"  defined in {names(n.attrs.get('parent', ''))} L{n.line}", file=out)
    for e in sorted(edges, key=lambda e: names(e.src)):
        src = g.nodes.get(e.src)
        print(f"  <- {names(e.src)}  {src.file if src else '?'} {_sites(e)}", file=out)
    runs = g.in_edges(n.id, ["dispatches"])
    for e in sorted(runs, key=lambda e: names(e.src)):
        print(f"  <- {names(e.src)}  [via registry {e.attrs.get('via', '?')}, inferred]", file=out)
    # a shader (or its stage's main) is "called" by the C++ that loads it
    shader = _shader_of(g, n)
    loads = [] if shader is None else shader_loads(g, shader.id) if n.kind == "shader" \
        else g.in_edges(n.id, ["loads_shader"]) or g.in_edges(shader.id, ["loads_shader"])
    for e in sorted(loads, key=lambda e: names(e.src)):
        src = g.nodes.get(e.src)
        where = ", ".join(site_where(src.file if src else None, s) for s in e.sites)
        via = f"  [through {e.attrs['class']}]" if e.attrs.get("class") else ""
        what = f"  -> {g.nodes[e.dst].name}" if n.kind == "shader" and e.dst != n.id else ""
        print(f"  <- loaded by {names(e.src)}  {where}{via}{what}", file=out)
    incl = g.in_edges(shader.id, ["includes"]) if shader else []
    for e in sorted(incl, key=lambda e: names(e.src)):
        print(f"  <- included by {names(e.src)}", file=out)
    # calls without a target that use this name: in a template, or in code that did not parse
    maybe = [at for name, at in g.meta.get("unresolved_calls") or [] if name == n.name]
    if maybe:
        more = f", … (+{len(maybe) - 5})" if len(maybe) > 5 else ""
        print(f"  ? maybe also at {', '.join(maybe[:5])}{more}  [same name, target not resolved]", file=out)
    if not edges and not runs and not loads and not incl:
        if shader is not None:
            print(f"  (no C++ string naming {names(shader.id)} and no shader including it was found; "
                  "a path built at run time is not seen)", file=out)
        else:
            print("  (no callers found)" if maybe or incomplete(g) else "  (no callers in the project)", file=out)
        return 1
    return 0


def cmd_callees(g: Graph, args, out) -> int:
    n = _one(g, args.name, out)
    if n is None:
        return 2
    names = Names(g)
    print(f"{names(n.id)}  {_loc(n)}", file=out)
    calls, runs = _ordered(g, n.id), _dispatched(g, n.id)
    for i, e in enumerate(calls, 1):
        tag = " [lambda]" if e.relation == "defines_lambda" else ""
        ext = " [external]" if g.nodes.get(e.dst) and g.nodes[e.dst].kind == "external" else ""
        print(f"  {i}. {names(e.dst)}{tag}{ext}  {_sites(e)}", file=out)
    for e in runs:
        print(f"  ~ {names(e.dst)}  [via registry {e.attrs.get('via', '?')}, inferred: may run]", file=out)
    note = None if g.meta.get("externals") == "all" else _externals_note(g)
    if not calls and not runs:
        print("  (calls nothing that was recorded)" if note else "  (calls nothing)", file=out)
    if note and (runs or not calls):
        print(f"  {note}", file=out)
    return 0 if calls or runs else 1


def _dispatched(g: Graph, nid: str) -> list[Edge]:
    return sorted(g.out_edges(nid, ["dispatches"]),
                  key=lambda e: (g.nodes[e.dst].file or "", g.nodes[e.dst].line or 0, e.dst))


def _paths(g: Graph, a: str, b: str, rels, limit: int) -> list[list[Edge]]:
    """Shortest chains a -> b over ``rels`` (BFS keeping every predecessor
    at the shortest distance), at most ``limit`` of them."""
    dist = {a: 0}
    preds: dict[str, list[Edge]] = {}
    q = deque([a])
    while q:
        cur = q.popleft()
        if cur == b:
            continue
        for e in g.out_edges(cur, rels):
            d = dist[cur] + 1
            if e.dst not in dist:
                dist[e.dst] = d
                q.append(e.dst)
            if dist[e.dst] == d:
                preds.setdefault(e.dst, []).append(e)
    paths: list[list[Edge]] = []
    if b not in dist:
        return paths

    def back(node: str, acc: list[Edge]) -> None:
        if len(paths) >= limit:
            return
        if node == a:
            paths.append(list(reversed(acc)))
            return
        for e in sorted(preds.get(node, []), key=lambda e: e.src):
            back(e.src, acc + [e])

    back(b, [])
    return paths


def _hop(names: Names, e: Edge) -> str:
    if e.relation == "dispatches":
        how = "via registry"
    elif e.relation == "defines_lambda":
        # a lambda is created (often registered) here; it does not run here
        site = _sites(e).split(",")[0]
        how = "defines lambda" + (f", {site}" if site else "")
    else:
        how = ("loads shader, " if e.relation == "loads_shader" else "") + _sites(e).split(",")[0]
    return f" -> {names(e.dst)} ({how})"


def cmd_path(g: Graph, args, out) -> int:
    a, b = _one(g, args.src, out), _one(g, args.dst, out)
    if a is None or b is None:
        return 2
    names = Names(g)
    rels = ("calls", "dispatches") if args.calls_only else REACH
    paths = _paths(g, a.id, b.id, rels, args.max)
    if not paths:
        what = "calls / inferred dispatch" if args.calls_only else "calls"
        print(f"no path through {what} from {names(a.id)} to {names(b.id)}", file=out)
        return 1
    for p in paths:
        print(names(a.id) + "".join(_hop(names, e) for e in p), file=out)
    if args.calls_only or not any(e.relation == "defines_lambda" for p in paths for e in p):
        return 0
    # The shortest chain goes through where a lambda is *defined*; when it
    # runs is a different chain (calls and inferred registry dispatch only).
    runs = _paths(g, a.id, b.id, ("calls", "dispatches"), args.max)
    if runs:
        print("runs through (calls and inferred dispatch only):", file=out)
        for p in runs:
            print("  " + names(a.id) + "".join(_hop(names, e) for e in p), file=out)
    else:
        print("(\"defines lambda\" = created there, not run there; no chain of calls / inferred dispatch "
              "reaches it: it runs later through a function pointer or std::function a [[dispatch]] rule "
              "can describe)", file=out)
    return 0

def cmd_flow(g: Graph, args, out) -> int:
    n = _one(g, args.name, out)
    if n is None:
        return 2
    names = Names(g)
    print(f"{names(n.id)}  {_loc(n)}", file=out)
    seen = {n.id}
    # getters / accessors are left out like in the notes and the viewer
    trivial = Diagrams(g, {}).is_trivial

    def walk(nid: str, depth: int) -> None:
        ext = getters = 0
        pad = "  " * depth
        for i, e in enumerate(_ordered(g, nid), 1):
            dst = g.nodes.get(e.dst)
            if dst is not None and dst.kind == "external" and args.no_external:
                ext += 1
                continue
            if not args.getters and trivial(e.dst):
                getters += 1
                continue
            tag = " [lambda]" if e.relation == "defines_lambda" else ""
            again = e.dst in seen
            more = " (see above)" if again and _ordered(g, e.dst) else ""
            print(f"{pad}{i}. {names(e.dst)}{tag}  {_sites(e, fold=True)}{more}", file=out)
            if not again and depth < args.depth:
                seen.add(e.dst)
                walk(e.dst, depth + 1)
        if ext or getters:
            parts = ([f"{getters} getter call{'s' if getters > 1 else ''} (--getters)"] if getters else []) + \
                    ([f"{ext} external call{'s' if ext > 1 else ''}"] if ext else [])
            print(f"{pad}({', '.join(parts)} not shown; numbers keep the call order)", file=out)
        for e in _dispatched(g, nid):
            again = e.dst in seen
            print(f"{pad}~ {names(e.dst)}  [via registry, inferred]{' (see above)' if again else ''}", file=out)
            if not again and depth < args.depth:
                seen.add(e.dst)
                walk(e.dst, depth + 1)

    if not _ordered(g, n.id) and not _dispatched(g, n.id):
        print("  (calls nothing)", file=out)
        return 1
    walk(n.id, 1)
    return 0


def cmd_impact(g: Graph, args, out) -> int:
    n = _one(g, args.name, out)
    if n is None:
        return 2
    names = Names(g)
    dist = {n.id: 0}
    q = deque([n.id])
    while q:
        cur = q.popleft()
        if dist[cur] >= args.depth:
            continue
        ups = [e.src for e in g.in_edges(cur, ["calls", "dispatches", "loads_shader"])]
        node = g.nodes.get(cur)
        if node is not None and node.kind == "lambda":
            ups.append(node.attrs.get("parent", ""))  # a lambda affects where it is defined
        for u in ups:
            if u and u not in dist:
                dist[u] = dist[cur] + 1
                q.append(u)
    levels: dict[int, list[str]] = {}
    for nid, d in dist.items():
        if d:
            levels.setdefault(d, []).append(names(nid))
    print(f"{names(n.id)}: {len(dist) - 1} transitive callers", file=out)
    for d in sorted(levels):
        items = sorted(levels[d])
        print(f"  distance {d} ({len(items)}):", file=out)
        for x in items[: args.limit]:
            print(f"    {x}", file=out)
        if len(items) > args.limit:
            print(f"    ... {len(items) - args.limit} more", file=out)
    found = len(dist) > 1
    # Registrars and dispatchers also affect code downstream of them: the
    # callables registered through a registrar and run later by a dispatcher.
    qualified = n.attrs.get("qualified") or n.name
    registered = sorted((x for x in g.nodes.values()
                         if x.kind == "lambda" and x.attrs.get("registered_by") == qualified),
                        key=lambda x: (x.file or "", x.line or 0, x.id))
    if registered:
        found = True
        print(f"  registered through it ({len(registered)}; changing how it stores them affects when they run):",
              file=out)
        for x in registered[: args.limit]:
            by = sorted({names(e.src) for e in g.in_edges(x.id, ["dispatches"])})
            run = f"  [run by {', '.join(by)}, inferred]" if by else ""
            print(f"    {names(x.id)}  {_loc(x)}{run}", file=out)
        if len(registered) > args.limit:
            print(f"    ... {len(registered) - args.limit} more", file=out)
    runs = _dispatched(g, n.id)
    if runs:
        found = True
        print(f"  runs through the registry ({len(runs)}, inferred):", file=out)
        for e in runs[: args.limit]:
            print(f"    {names(e.dst)}  {_loc(g.nodes[e.dst])}", file=out)
        if len(runs) > args.limit:
            print(f"    ... {len(runs) - args.limit} more", file=out)
    return 0 if found else 1


def cmd_modules(g: Graph, args, out) -> int:
    """The skeleton: modules (folders) with their size and dependencies."""
    mods, of = build_modules(g, args.depth)
    chg = change_counts(g.meta.get("changes"), of, mods, args.depth or depth_of(g))
    names = Names(g)
    label = lambda k: mods[k].label if k in mods else k

    def listing(counts: dict, name=label, key=None) -> str:
        items = sorted(((x, n) for x, n in counts.items() if n), key=key or (lambda kv: (-kv[1], kv[0])))
        text = ", ".join(f"{name(x)} {n}" for x, n in items[:args.top])
        return text + (f", ... {len(items) - args.top} more" if len(items) > args.top else "")

    split = any(m.split for m in mods.values())
    print(f"{len(mods)} modules (folders {args.depth or g.meta.get('module_depth') or 2} levels below src/ "
          "or include/; (root) = files right in src/ or the project"
          + ("; X.* = files X.h / X.cpp split off a large folder" if split else "")
          + "); -> calls into, <- called from", file=out)
    for k, m in mods.items():
        mark = changed_label(chg.get(k))
        print(f"{m.label}  ({size_words(m)})" + (f"  [{mark}]" if mark else ""), file=out)
        if any(m.calls(x) for x in m.uses):
            print(f"  -> {listing({x: m.calls(x) for x in m.uses})}", file=out)
        if m.loads:
            print(f"  loads: {listing(m.loads)}", file=out)
        if any(m.called_by(x) for x in m.used_by):
            print(f"  <- {listing({x: m.called_by(x) for x in m.used_by})}", file=out)
        if m.loaded_by:
            print(f"  <- loaded by {listing(m.loaded_by)}", file=out)
        if args.entry and m.entry:
            by = lambda kv: (-kv[1], names(kv[0]))
            called = {x: n for x, n in m.entry.items() if g.nodes[x].kind != "shader"}
            loaded = {x: n for x, n in m.entry.items() if g.nodes[x].kind == "shader"}
            if called:
                print("  called from outside: " + listing(called, names, by), file=out)
            if loaded:
                print("  loaded from outside: " + listing(loaded, names, by), file=out)
    cyc = cycles(mods)
    if cyc:
        text = "; ".join(f"{label(a)} -> {label(b)} {x}, back {y}" for a, b, x, y in cyc[:args.top])
        print(f"cycles (modules calling each other): {text}" + (f"; ... {len(cyc) - args.top} more" if len(cyc) > args.top else ""),
              file=out)
    return 0


_MARK = {"added": "+", "modified": "~", "removed": "-"}


def cmd_changes(g: Graph, args, out) -> int:
    """Functions changed since the previous build (or a git ref), by folder,
    and the unchanged functions calling them."""
    if args.since:
        try:
            rec = git_changes(g, g.meta.get("project_root", "."), args.since)
        except ValueError as e:
            print(str(e), file=out)
            return 2
    else:
        rec = g.meta.get("changes")
        if not rec:
            print("no change record yet: it is made when a build replaces an earlier graph "
                  "(or use --since <git ref>)", file=out)
            return 1
    items = rec.get("items") or []
    print(change_summary(rec), file=out)
    why = explain(rec, live=bool(args.since))
    if why:
        print(f"({why})", file=out)
    shown = 0
    for folder, files in by_folder(items).items():
        n = sum(len(v) for v in files.values())
        print(f"{folder}/  ({n})", file=out)
        for file, its in files.items():
            print(f"  {PurePosixPath(file).name}", file=out)
            for i in its:
                shown += 1
                if shown > args.limit:
                    continue
                calls = []
                if i.get("calls_added"):
                    calls.append("+" + ", +".join(i["calls_added"]))
                if i.get("calls_removed"):
                    calls.append("-" + ", -".join(i["calls_removed"]))
                extra = f"  calls {'; '.join(calls)}" if calls else ""
                at = f"  L{i['line']}" if i.get('line') else ''
                mv = f"  ({moved_words(i)})" if i.get("moved_from") else ""
                print(f"    {_MARK[i['status']]} {i['name']}{at}{mv}{extra}", file=out)
    if shown > args.limit:
        print(f"... {shown - args.limit} more (--limit)", file=out)
    if items:
        names = Names(g)
        aff = affected(g, items)
        if aff:
            print(f"calling a changed function, unchanged themselves ({len(aff)}; `impact <fn>` goes further):",
                  file=out)
            for nid in aff[: args.limit]:
                print(f"  {names(nid)}  {_loc(g.nodes[nid])}", file=out)
            if len(aff) > args.limit:
                print(f"  ... {len(aff) - args.limit} more", file=out)
    return 0 if items else 1


def cmd_overview(g: Graph, args, out) -> int:
    """A text map of the codebase: entry points, hubs, classes, shaders."""
    names = Names(g)
    s = g.stats()
    print(f"{s.get('function', 0)} functions, {s.get('lambda', 0)} lambdas, {s.get('class', 0)} classes, "
          f"{s.get('shader', 0)} shaders, {s.get('formula', 0)} formulas, {s.get('edge:calls', 0)} calls"
          + (f", {s['edge:dispatches']} inferred dispatch edges" if s.get("edge:dispatches") else ""), file=out)
    print("entry points:", file=out)
    for nid in entry_points(g):
        print(f"  {names(nid)}  {_loc(g.nodes[nid])}", file=out)
    nc = never_called(g)
    unused = sum(1 for _, why in nc if why is None)
    print(f"never called: {len(nc)} ({unused} possibly unused, {len(nc) - unused} called implicitly); "
          "see `unused`", file=out)
    top = args.top

    def ranked(title: str, counts: dict[str, int], what: str) -> None:
        items = sorted(counts.items(), key=lambda kv: (-kv[1], names(kv[0])))[:top]
        if items:
            print(f"{title}:", file=out)
            for nid, c in items:
                print(f"  {c:4} {what}  {names(nid)}", file=out)

    ranked("most called (distinct callers)", fan_in(g), "callers")
    ranked("biggest coordinators (distinct project callees)", fan_out(g), "callees")
    ranked("classes most called from outside", class_fan_in(g), "calls  ")
    classes = sorted((n for n in g.nodes.values() if n.kind == "class"),
                     key=lambda n: (-len(n.attrs.get("methods", [])), names(n.id)))
    print(f"classes by size ({len(classes)}):", file=out)
    for c in classes[:top]:
        print(f"  {len(c.attrs.get('methods', [])):4} methods  {names(c.id)}  {_loc(c)}", file=out)
    shaders = sorted(n.id for n in g.nodes.values() if n.kind == "shader")
    if shaders:
        loaded = {g.nodes[e.dst].attrs.get("shader", e.dst) for e in g.edges.values() if e.relation == "loads_shader"}
        print(f"shaders: {len(shaders)} ({len(loaded)} loaded from C++)", file=out)
    return 0


def cmd_unused(g: Graph, args, out) -> int:
    names = Names(g)
    nc = never_called(g)
    maybe = [nid for nid, why in nc if why is None]
    implicit = [(nid, why) for nid, why in nc if why is not None]
    print(f"possibly unused ({len(maybe)}): defined, never called in the parsed code, not an entry point", file=out)
    for nid in maybe[: args.limit]:
        print(f"  {names(nid)}  {_loc(g.nodes[nid])}", file=out)
    if len(maybe) > args.limit:
        print(f"  ... {len(maybe) - args.limit} more", file=out)
    print(f"called implicitly ({len(implicit)}):", file=out)
    for nid, why in implicit[: args.limit]:
        print(f"  {names(nid)}  {_loc(g.nodes[nid])}  [{why}]", file=out)
    if len(implicit) > args.limit:
        print(f"  ... {len(implicit) - args.limit} more", file=out)
    print("not seen by the static graph: calls through function pointers / std::function, "
          "virtual overrides, code outside the parsed translation units; "
          "list extra roots under entry_points in .code_tograph.toml", file=out)
    return 0


def cmd_members(g: Graph, args, out) -> int:
    hits = [n for n in resolve(g, args.name) if n.kind == "class"]
    if len(hits) != 1:
        if not hits:
            print(f"no class named '{args.name}'", file=out)
            return 2
        print(f"'{args.name}' is ambiguous: " + ", ".join(f"{n.attrs.get('qualified')} {_loc(n)}" for n in hits),
              file=out)
        return 2
    c = hits[0]
    names = Names(g)
    fi = fan_in(g)
    methods = sorted((g.nodes[m] for m in c.attrs.get("methods", []) if m in g.nodes),
                     key=lambda m: (m.file or "", m.line or 0, m.id))
    print(f"{names(c.id)}  {_loc(c)}: {len(methods)} methods", file=out)
    for m in methods:
        k = fi.get(m.id, 0)
        print(f"  {names(m.id)}  {_loc(m)}  ({k} caller{'' if k == 1 else 's'})", file=out)
    return 0


def cmd_math(g: Graph, args, out) -> int:
    names = Names(g)
    formulas = sorted((n for n in g.nodes.values() if n.kind == "formula"), key=lambda n: n.id)
    if not formulas:
        print("no @math formulas in the graph", file=out)
        return 1  # an empty answer, like find / callers / path
    for f in formulas:
        print(f"{names(f.id)}: {f.attrs.get('title', '')}  ({f.attrs.get('defined_at', '?')})", file=out)
        for line in (f.attrs.get("latex") or "").splitlines():
            print(f"  $ {line}", file=out)
        code = f.attrs.get("var_code") or {}
        for sym, meaning in (f.attrs.get("vars") or {}).items():
            c = f" = {code[sym]}" if sym in code else ""
            print(f"  {sym}{c}: {meaning}", file=out)
        impl = [names(e.src) for e in g.in_edges(f.id, ["implements"])]
        uses = [names(e.src) for e in g.in_edges(f.id, ["uses_formula"])]
        print(f"  implemented by: {', '.join(sorted(impl)) or '(unattached)'}", file=out)
        if uses:
            print(f"  used by: {', '.join(sorted(uses))}", file=out)
    return 0


def _git(root: str, *a: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", root, *a], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def cmd_status(g: Graph, args, out) -> int:
    root = str(g.meta.get("project_root", ""))
    graph_commit = g.meta.get("source_commit")
    print(f"graph: {g.meta.get('generated_at', '?')} from {root} at {graph_commit or '?'}", file=out)
    warn = incomplete(g)
    if warn:
        print(f"{warn}:", file=out)
        errors = g.meta["parse"]["errors"]
        for k, e in list(errors.items())[:20]:
            print(f"  {k}: {e}", file=out)
        if len(errors) > 20:
            print(f"  ... {len(errors) - 20} more", file=out)
    un = g.meta.get("unresolved_calls")
    if un:
        print(f"{len(un)} call{'s' if len(un) > 1 else ''} without a target (what a template calls depends on its "
              "type); `callers` lists those using the same name", file=out)
    f = check(g.meta)
    if f is not None:
        n = len(g.meta["inputs"])
        if f.fresh:
            print(f"fresh: none of the {n} source files the graph was built from changed", file=out)
            return 0
        print(f"stale: {len(f.changed) + len(f.removed) + len(f.added)} of the graph's source files "
              "changed; rebuild with code-tograph (/code-tograph build)", file=out)
        for label, items in (("changed", f.changed), ("removed", f.removed), ("new shader", f.added)):
            for k in items[:20]:
                print(f"  {label}: {k}", file=out)
            if len(items) > 20:
                print(f"  ... {len(items) - 20} more {label}", file=out)
        return 0
    # graphs from before 0.2 have no snapshot: fall back to git
    head = _git(root, "rev-parse", "--short", "HEAD")
    if head is None:
        print("project is not a git repository (or has no commits): freshness unknown", file=out)
        return 0
    dirty = _git(root, "status", "--porcelain", "--untracked-files=no")
    now = head + ("-dirty" if dirty else "")
    if graph_commit == now and not dirty:
        print("fresh: graph matches HEAD", file=out)
    else:
        why = "work tree has uncommitted changes" if dirty else f"HEAD is now {now}"
        print(f"stale: {why}; rebuild with code-tograph (/code-tograph build)", file=out)
    return 0


# ---------------------------------------------------------------------------


def _load(graph_arg: str | None, out) -> Graph | None:
    if graph_arg:
        p = Path(graph_arg)
    else:
        cfg_path = find_config(Path.cwd())
        if cfg_path is None:
            print("no --graph given and no .code_tograph.toml found", file=out)
            return None
        try:
            cfg = load_config(cfg_path)
        except (OSError, ValueError) as e:
            # same message and exit code (2) as the build command
            print(f"code_tograph: {e}", file=sys.stderr)
            return None
        for w in cfg.warnings:
            print(f"code_tograph: warning: {w}", file=sys.stderr)
        p = cfg.vault
    if p.is_dir():
        p = p / "graph.json"
    if not p.is_file():
        print(f"{p} not found; build the graph first (code-tograph)", file=out)
        return None
    return Graph.from_json(p.read_text(encoding="utf-8"))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="code-tograph-query", description=__doc__.split("\n")[0])
    p.add_argument("--graph", help="vault dir or graph.json (default: from .code_tograph.toml)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("overview", help="entry points, most-called functions, classes, shaders")
    s.add_argument("--top", type=int, default=10)
    s.set_defaults(fn=cmd_overview)
    s = sub.add_parser("unused", help="functions nothing calls: possibly unused vs called implicitly")
    s.add_argument("--limit", type=int, default=60)
    s.set_defaults(fn=cmd_unused)
    s = sub.add_parser("members", help="methods of a class, with caller counts")
    s.add_argument("name")
    s.set_defaults(fn=cmd_members)
    s = sub.add_parser("find", help="symbols whose name contains PATTERN")
    s.add_argument("pattern")
    s.add_argument("--limit", type=int, default=40)
    s.set_defaults(fn=cmd_find)
    for name, fn, help_ in (("callers", cmd_callers, "who calls NAME, with call sites"),
                            ("callees", cmd_callees, "what NAME calls, in order")):
        s = sub.add_parser(name, help=help_)
        s.add_argument("name")
        s.set_defaults(fn=fn)
    s = sub.add_parser("path", help="shortest call chains SRC -> DST")
    s.add_argument("src")
    s.add_argument("dst")
    s.add_argument("--max", type=int, default=5)
    s.add_argument("--calls-only", action="store_true",
                   help="follow only calls and inferred dispatch, not where lambdas are defined")
    s.set_defaults(fn=cmd_path)
    s = sub.add_parser("flow", help="ordered callee tree of NAME")
    s.add_argument("name")
    s.add_argument("--depth", type=int, default=3)
    s.add_argument("--no-external", action="store_true")
    s.add_argument("--getters", action="store_true",
                   help="also list getters / accessors (call nothing, a few lines long); hidden by default")
    s.set_defaults(fn=cmd_flow)
    s = sub.add_parser("impact", help="transitive callers of NAME")
    s.add_argument("name")
    s.add_argument("--depth", type=int, default=6)
    s.add_argument("--limit", type=int, default=40)
    s.set_defaults(fn=cmd_impact)
    s = sub.add_parser("changes", help="functions changed since the previous build (or --since a git ref), "
                                       "by folder, and who calls them")
    s.add_argument("--since", metavar="REF", help="git ref to compare the work tree with (e.g. main, HEAD~3)")
    s.add_argument("--limit", type=int, default=80)
    s.set_defaults(fn=cmd_changes)
    s = sub.add_parser("modules", help="the skeleton: modules (folders), their size and dependencies")
    s.add_argument("--depth", type=int, default=None, help="folder levels per module (default: from the build, 2)")
    s.add_argument("--top", type=int, default=6, help="dependencies listed per module")
    s.add_argument("--entry", action="store_true", help="also list the functions other modules call")
    s.set_defaults(fn=cmd_modules)
    s = sub.add_parser("math", help="formulas and where they are implemented")
    s.set_defaults(fn=cmd_math)
    s = sub.add_parser("status", help="is the graph up to date with the project's HEAD?")
    s.set_defaults(fn=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out = sys.stdout
    g = _load(args.graph, out)
    if g is None:
        return 2
    rc = args.fn(g, args, out)
    warn = incomplete(g)
    # after every answer about calls; `status` has the details
    if warn and rc != 2 and args.cmd not in ("status", "find", "math"):
        print(f"warning: {warn} (`status` lists them)", file=out)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
