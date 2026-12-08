"""What changed in the code, at function level (see docs/design.md).

Two baselines:

* **previous build** (default): every function / lambda carries a hash of its
  source lines (``body_hash``); the new graph is compared with the previous
  ``graph.json``: functions added, removed, modified (body or calls changed).
  A build that changes nothing keeps the previous record, so highlights stay
  until the code changes again.
* **a git ref** (``--since <ref>`` / ``changes_since``): ``git diff`` hunks
  between the ref and the work tree, mapped onto the graph's function line
  ranges. Cheap (no second graph), but deleted functions are not listed.

The result is a plain dict stored as ``graph.meta["changes"]``::

    {"mode": "build" | "git", "base": "...", "items": [
        {"id", "status": "added" | "modified" | "removed", "name", "file", "line",
         "calls_added": [names], "calls_removed": [names]}], "note": "..."}
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path, PurePosixPath

from .model import Graph, Node
from .names import Names

TRACKED = ("function", "lambda")
CALL_RELS = ("calls", "loads_shader")
STATUS_ORDER = {"added": 0, "modified": 1, "removed": 2}
_LAMBDA_LINE = re.compile(r"lambda@\d+(?::\d+)?")


def _tracked(n: Node) -> bool:
    return n.kind in TRACKED and n.defined and bool(n.file) and bool(n.line)


# ---------------------------------------------------------------------------
# body hashes


def add_body_hashes(g: Graph, root: Path | str) -> None:
    """``body_hash`` on every defined function / lambda: its source lines,
    trailing whitespace ignored, so moving a function does not change it."""
    root = Path(root)
    cache: dict[str, list[str] | None] = {}
    for n in g.nodes.values():
        if not _tracked(n):
            continue
        if n.file not in cache:
            p = Path(n.file) if Path(n.file).is_absolute() else root / n.file
            try:
                cache[n.file] = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                cache[n.file] = None
        lines = cache[n.file]
        if lines is None:
            continue
        body = "\n".join(x.rstrip() for x in lines[n.line - 1:(n.end_line or n.line)])
        n.attrs["body_hash"] = hashlib.sha1(body.encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------------------
# previous build -> this build


def _item(names: Names, n: Node, status: str, **kw) -> dict:
    return {"id": n.id, "status": status, "name": names(n.id), "file": n.file, "line": n.line, **kw}


def _stable_keys(g: Graph) -> dict[str, str]:
    """Node id -> key that survives edits elsewhere in the file. Lambda ids
    contain their line (``parent#lambda@42``), so one line inserted above
    would turn every lambda below into "removed + added"; a lambda is keyed
    by its parent's key, its label (line numbers taken out) and its rank
    among the parent's lambdas with that label."""
    keys: dict[str, str] = {}
    groups: dict[tuple[str, str], list[Node]] = {}
    for n in g.nodes.values():
        if n.kind == "lambda":
            label = _LAMBDA_LINE.sub("lambda", str(n.attrs.get("label", n.name)))
            groups.setdefault((n.attrs.get("parent", ""), label), []).append(n)
    rank: dict[str, tuple[str, str, int]] = {}
    for (parent, label), ns in groups.items():
        for k, n in enumerate(sorted(ns, key=lambda n: (n.line or 0, n.id))):
            rank[n.id] = (parent, label, k)

    def key(nid: str, depth: int = 0) -> str:
        if nid in keys:
            return keys[nid]
        if nid in rank and depth < 20:
            parent, label, k = rank[nid]
            keys[nid] = f"{key(parent, depth + 1)}#lambda[{label}]#{k}"
        else:
            keys[nid] = nid
        return keys[nid]

    for nid in g.nodes:
        key(nid)
    return keys


def diff_graphs(old: Graph, new: Graph) -> dict:
    """Function-level changes from ``old`` to ``new``."""
    on, nn = Names(old), Names(new)
    ko, kn = _stable_keys(old), _stable_keys(new)
    old_f = {ko[k]: v for k, v in old.nodes.items() if _tracked(v)}
    new_f = {kn[k]: v for k, v in new.nodes.items() if _tracked(v)}
    name_of = {**{ko[k]: on(k) for k in old.nodes}, **{kn[k]: nn(k) for k in new.nodes}}
    # callees by stable key, one pass over the edges
    out_old: dict[str, set[str]] = {}
    out_new: dict[str, set[str]] = {}
    for g, keys, out in ((old, ko, out_old), (new, kn, out_new)):
        for e in g.edges.values():
            if e.relation in CALL_RELS:
                out.setdefault(keys.get(e.src, e.src), set()).add(keys.get(e.dst, e.dst))
    hashes = any("body_hash" in n.attrs for n in old_f.values())
    items: list[dict] = []
    for key, n in new_f.items():
        if key not in old_f:
            items.append(_item(nn, n, "added"))
            continue
        o = old_f[key]
        before, after = out_old.get(key, set()), out_new.get(key, set())
        body = (o.attrs.get("body_hash") is not None and n.attrs.get("body_hash") is not None
                and o.attrs["body_hash"] != n.attrs["body_hash"])
        if body or before != after:
            items.append(_item(nn, n, "modified",
                               calls_added=sorted(name_of.get(x, x) for x in after - before),
                               calls_removed=sorted(name_of.get(x, x) for x in before - after)))
    for key, o in old_f.items():
        if key not in new_f:
            items.append(_item(on, o, "removed"))
    base = old.meta.get("generated_at") or "?"
    if old.meta.get("source_commit"):
        base += f" @ {old.meta['source_commit']}"
    rec = {"mode": "build", "base": f"previous build ({base})", "items": _sorted(items)}
    if not hashes:
        rec["note"] = ("the previous graph has no body hashes (older version): only added / removed "
                       "functions and changed calls are detected this time")
    return rec


def build_changes(old: Graph | None, new: Graph) -> dict | None:
    """The record to store in the new graph: the diff, or the previous
    record when nothing changed (highlights stay until the next change)."""
    if old is None:
        return None
    rec = diff_graphs(old, new)
    if rec["items"]:
        return rec
    prev = old.meta.get("changes")
    return prev if prev and prev.get("mode") == "build" else None


# ---------------------------------------------------------------------------
# git ref -> work tree

_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _git(root: Path, *args: str) -> tuple[int, str, str]:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)
    return r.returncode, r.stdout, r.stderr


# a removed line that starts a function definition (unindented, no ';'):
# "void Foo::bar(int x)", "static float helper(", "vec3 tonemap(vec3 c) {"
_DEF_LINE = re.compile(r"^(?:[A-Za-z_][\w:<>,*&\s]*?[\s*&])?((?:[A-Za-z_]\w*::)*~?[A-Za-z_]\w*)\s*\([^;]*$")
CODE_EXTS = {".c", ".cc", ".cpp", ".cxx", ".c++", ".h", ".hh", ".hpp", ".hxx", ".inl", ".ipp", ".tpp",
             ".glsl", ".vert", ".frag", ".comp", ".geom", ".tesc", ".tese", ".mesh", ".task",
             ".rgen", ".rchit", ".rahit", ".rmiss", ".rint", ".rcall"}
_NOT_DEF = {"if", "for", "while", "switch", "return", "else", "do", "sizeof", "static_assert", "case",
            "decltype", "alignof", "delete", "new", "throw", "using", "typedef", "define", "include"}


def _removed_defs(line: str) -> str | None:
    """Name of the function a removed diff line defines, else None."""
    m = _DEF_LINE.match(line)
    if not m or line.rstrip().endswith(";") or "=" in line.split("(")[0]:
        return None
    name = m.group(1)
    words = line.split("(")[0].split()
    if len(words) < 2 and "::" not in name:
        return None  # "foo(" alone is a call, not a definition
    if words[0] in _NOT_DEF or name.split("::")[-1] in _NOT_DEF:
        return None
    return name


def _diff_ranges(text: str) -> tuple[dict[str, list[tuple[int, int, str]]], set[str]]:
    """``git diff -U0`` -> {path: [(start, end, kind)]}, new files. Ranges are
    in the new file's lines; kind: "add" (only new lines), "del" (lines
    removed after ``start``), "mod" (lines replaced)."""
    ranges, new_files, _ = _parse_diff(text)
    return ranges, new_files


def _parse_diff(text: str):
    """-> ranges, new files, [(old path, name)] of definitions on removed lines."""
    ranges: dict[str, list[tuple[int, int, str]]] = {}
    new_files: set[str] = set()
    removed: list[tuple[str, str]] = []
    cur: str | None = None
    old: str | None = None
    was_new = False
    in_hunk = False
    for line in text.splitlines():
        if line.startswith("diff --git"):
            in_hunk = False
        elif line.startswith("-") and in_hunk and old and PurePosixPath(old).suffix.lower() in CODE_EXTS:
            name = _removed_defs(line[1:])
            if name:
                removed.append((old, name))
        elif line.startswith("--- "):
            p = line[4:].strip()
            was_new = p == "/dev/null"
            old = None if was_new else p[2:] if p.startswith("a/") else p
        elif line.startswith("+++ "):
            p = line[4:].strip()
            cur = None if p == "/dev/null" else p[2:] if p.startswith("b/") else p
            if cur and was_new:
                new_files.add(cur)
        elif line.startswith("@@") and (cur or old):
            in_hunk = True
            m = _HUNK.match(line)
            if m and cur is None:
                continue  # file deleted: only its removed lines matter
            if m:
                old_count = int(m.group(1) if m.group(1) is not None else 1)
                start, count = int(m.group(2)), int(m.group(3) if m.group(3) is not None else 1)
                if count == 0:
                    ranges.setdefault(cur, []).append((start, start, "del"))  # deleted after `start`
                else:
                    ranges.setdefault(cur, []).append((start, start + count - 1, "add" if old_count == 0 else "mod"))
    return ranges, new_files, removed


def git_changes(g: Graph, root: Path | str, ref: str) -> dict:
    """Functions of ``g`` touched between ``ref`` and the work tree.
    Raises ValueError when git cannot answer."""
    root = Path(root)
    rc, sha, err = _git(root, "rev-parse", "--short", ref)
    if rc != 0:
        raise ValueError(f"git cannot resolve '{ref}' in {root}: {err.strip() or 'not a git repository?'}")
    rc, text, err = _git(root, "diff", "--unified=0", "--no-color", "--no-ext-diff", "--relative", ref, "--")
    if rc != 0:
        raise ValueError(f"git diff {ref} failed: {err.strip()}")
    ranges, new_files, removed_defs = _parse_diff(text)
    rc, untracked, _ = _git(root, "ls-files", "--others", "--exclude-standard")
    if rc == 0:
        new_files |= {x.strip() for x in untracked.splitlines() if x.strip()}
    names = Names(g)
    items = []
    for n in g.nodes.values():
        if not _tracked(n):
            continue
        lo, hi = n.line, n.end_line or n.line
        if n.file in new_files:
            items.append(_item(names, n, "added"))
            continue
        touched = whole = False
        for a, b, kind in ranges.get(n.file, []):
            if kind == "del":
                hit = lo <= a < hi
            else:
                hit = a <= hi and b >= lo
                # a function lying wholly in inserted lines is new
                whole = whole or (kind == "add" and a <= lo and b >= hi)
            touched = touched or hit
        if touched:
            items.append(_item(names, n, "added" if whole else "modified"))
    # a lambda inside a changed function is part of that change; list the function only
    changed = {i["id"] for i in items}
    items = [i for i in items
             if not (g.nodes[i["id"]].kind == "lambda" and g.nodes[i["id"]].attrs.get("parent") in changed)]
    # deleted: a definition on a removed line whose name the graph no longer has
    present = {n.attrs.get("qualified") or n.name for n in g.nodes.values() if _tracked(n)}
    present |= {q.split("::")[-1] for q in present if "::" not in q}
    seen = set()
    for path, name in removed_defs:
        if name in present or (path, name) in seen:
            continue
        seen.add((path, name))
        items.append({"id": f"removed:{path}:{name}", "status": "removed", "name": name, "file": path,
                      "line": None})
    return {"mode": "git", "base": f"{ref} ({sha.strip()})", "items": _sorted(items),
            "note": "deleted functions are read from the diff's removed lines (definitions starting a line); "
                    "the default, build-to-build record finds them from the graph"}


# ---------------------------------------------------------------------------


def _sorted(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda i: (i.get("file") or "", STATUS_ORDER[i["status"]], i.get("line") or 0,
                                        i["name"]))


def folder_of(file: str | None) -> str:
    if not file:
        return "(no file)"
    parent = str(PurePosixPath(file).parent)
    return "." if parent in ("", ".") else parent


def by_folder(items: list[dict]) -> dict[str, dict[str, list[dict]]]:
    """{folder: {file: [items]}}, both sorted."""
    out: dict[str, dict[str, list[dict]]] = {}
    for i in items:
        out.setdefault(folder_of(i.get("file")), {}).setdefault(i.get("file") or "?", []).append(i)
    return {f: dict(sorted(files.items())) for f, files in sorted(out.items())}


def affected(g: Graph, items: list[dict]) -> list[str]:
    """Unchanged functions that call (or run) a changed one: what to re-check."""
    changed = {i["id"] for i in items}

    def part_of_change(nid: str) -> bool:
        # a lambda belongs to its (changed) parent's change
        n = g.nodes.get(nid)
        while n is not None and n.kind == "lambda":
            if n.attrs.get("parent") in changed:
                return True
            n = g.nodes.get(n.attrs.get("parent", ""))
        return nid in changed

    out = set()
    for i in items:
        if i["status"] == "removed" or i["id"] not in g.nodes:
            continue
        for e in g.in_edges(i["id"], ["calls", "dispatches"]):
            if e.src in g.nodes and not part_of_change(e.src):
                out.add(e.src)
    return sorted(out)


def summary(rec: dict) -> str:
    items = rec.get("items") or []
    counts = {s: sum(1 for i in items if i["status"] == s) for s in STATUS_ORDER}
    folders = len({folder_of(i.get("file")) for i in items})
    parts = [f"{c} {s}" for s, c in counts.items() if c]
    return (", ".join(parts) or "no changes") + (f" in {folders} folder{'s' if folders != 1 else ''}"
                                                 if items else "") + f" since {rec.get('base', '?')}"
