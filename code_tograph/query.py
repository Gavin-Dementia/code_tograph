"""Compact text queries over graph.json, for the /code-tograph skill.

    code-tograph-query [--graph <vault or graph.json>] <command> ...

Commands: find, callers, callees, path, flow, impact, math, status.
Without --graph, the vault named in the nearest .code_tograph.toml is used.
Exit codes: 0 ok, 1 nothing found, 2 bad name / ambiguous / no graph.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from collections import deque
from pathlib import Path, PurePosixPath

from .config import find_config, load_config
from .model import Edge, Graph, Node
from .vault_writer import note_paths

FLOW = ("calls", "defines_lambda")


# ---------------------------------------------------------------------------
# names


class Names:
    """Display names: qualified, '(params)' for overloads, 'parent / label'
    for lambdas."""

    def __init__(self, g: Graph) -> None:
        self.g = g
        counts: dict[str, int] = {}
        for n in g.nodes.values():
            if n.kind == "function":
                q = n.attrs.get("qualified", n.name)
                counts[q] = counts.get(q, 0) + 1
        self._overloaded = {q for q, c in counts.items() if c > 1}

    def __call__(self, nid: str) -> str:
        n = self.g.nodes.get(nid)
        if n is None:
            return nid
        if n.kind == "lambda":
            return f"{self(n.attrs.get('parent', ''))} / {n.attrs.get('label', n.name)}"
        q = n.attrs.get("qualified") or n.name or n.id
        if n.kind == "formula":
            return n.id.removeprefix("math:")
        if n.kind == "function" and q in self._overloaded:
            return f"{q}({', '.join(n.attrs.get('params', []))})"
        return q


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
        ):
            hits = [n for n in g.nodes.values() if n.kind != "formula" and test(n)]
            if hits:
                return sorted(hits, key=lambda n: n.id)
    return []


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


def _sites(e: Edge) -> str:
    return ", ".join(f"L{s}" for s in e.sites)


def _ordered(g: Graph, nid: str) -> list[Edge]:
    return sorted(g.out_edges(nid, FLOW), key=lambda e: (e.attrs.get("order", 0), e.dst))


# ---------------------------------------------------------------------------
# commands


def cmd_find(g: Graph, args, out) -> int:
    names = Names(g)
    pat = args.pattern.lower()
    hits = sorted((names(n.id), n) for n in g.nodes.values()
                  if n.kind in ("function", "lambda", "class", "external", "formula")
                  and pat in names(n.id).lower())
    for disp, n in hits[: args.limit]:
        print(f"{disp}  [{n.kind}] {_loc(n)}", file=out)
    if len(hits) > args.limit:
        print(f"... {len(hits) - args.limit} more", file=out)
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
    if not edges:
        print("  (no callers in the project)", file=out)
    return 0


def cmd_callees(g: Graph, args, out) -> int:
    n = _one(g, args.name, out)
    if n is None:
        return 2
    names = Names(g)
    print(f"{names(n.id)}  {_loc(n)}", file=out)
    for i, e in enumerate(_ordered(g, n.id), 1):
        tag = " [lambda]" if e.relation == "defines_lambda" else ""
        ext = " [external]" if g.nodes.get(e.dst) and g.nodes[e.dst].kind == "external" else ""
        print(f"  {i}. {names(e.dst)}{tag}{ext}  {_sites(e)}", file=out)
    return 0


def cmd_path(g: Graph, args, out) -> int:
    a, b = _one(g, args.src, out), _one(g, args.dst, out)
    if a is None or b is None:
        return 2
    # BFS keeping every predecessor at the shortest distance
    dist = {a.id: 0}
    preds: dict[str, list[Edge]] = {}
    q = deque([a.id])
    while q:
        cur = q.popleft()
        if cur == b.id:
            continue
        for e in g.out_edges(cur, FLOW):
            d = dist[cur] + 1
            if e.dst not in dist:
                dist[e.dst] = d
                q.append(e.dst)
            if dist[e.dst] == d:
                preds.setdefault(e.dst, []).append(e)
    names = Names(g)
    if b.id not in dist:
        print(f"no call path from {names(a.id)} to {names(b.id)}", file=out)
        return 1
    paths: list[list[Edge]] = []

    def back(node: str, acc: list[Edge]) -> None:
        if len(paths) >= args.max:
            return
        if node == a.id:
            paths.append(list(reversed(acc)))
            return
        for e in preds.get(node, []):
            back(e.src, acc + [e])

    back(b.id, [])
    for p in paths:
        print(names(a.id) + "".join(f" -> {names(e.dst)} ({_sites(e).split(',')[0]})" for e in p), file=out)
    return 0


def cmd_flow(g: Graph, args, out) -> int:
    n = _one(g, args.name, out)
    if n is None:
        return 2
    names = Names(g)
    print(f"{names(n.id)}  {_loc(n)}", file=out)
    seen = {n.id}

    def walk(nid: str, depth: int) -> None:
        for i, e in enumerate(_ordered(g, nid), 1):
            dst = g.nodes.get(e.dst)
            if dst is not None and dst.kind == "external" and args.no_external:
                continue
            tag = " [lambda]" if e.relation == "defines_lambda" else ""
            again = e.dst in seen
            more = " (see above)" if again and _ordered(g, e.dst) else ""
            print(f"{'  ' * depth}{i}. {names(e.dst)}{tag}  {_sites(e)}{more}", file=out)
            if not again and depth < args.depth:
                seen.add(e.dst)
                walk(e.dst, depth + 1)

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
        ups = [e.src for e in g.in_edges(cur, ["calls"])]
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
    return 0


def cmd_math(g: Graph, args, out) -> int:
    names = Names(g)
    formulas = sorted((n for n in g.nodes.values() if n.kind == "formula"), key=lambda n: n.id)
    if not formulas:
        print("no @math formulas in the graph", file=out)
        return 1
    for f in formulas:
        print(f"{names(f.id)}: {f.attrs.get('title', '')}  ({f.attrs.get('defined_at', '?')})", file=out)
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
        p = load_config(cfg_path).vault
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
    s.set_defaults(fn=cmd_path)
    s = sub.add_parser("flow", help="ordered callee tree of NAME")
    s.add_argument("name")
    s.add_argument("--depth", type=int, default=3)
    s.add_argument("--no-external", action="store_true")
    s.set_defaults(fn=cmd_flow)
    s = sub.add_parser("impact", help="transitive callers of NAME")
    s.add_argument("name")
    s.add_argument("--depth", type=int, default=6)
    s.add_argument("--limit", type=int, default=40)
    s.set_defaults(fn=cmd_impact)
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
    return args.fn(g, args, out)


if __name__ == "__main__":
    raise SystemExit(main())
