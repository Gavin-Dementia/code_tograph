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
from datetime import datetime
from pathlib import Path, PurePosixPath

from . import __version__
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


HASH_SCHEME = "code"  # body_hash ignores comments and blank lines


def strip_comments(text: str) -> str:
    """``text`` without C / C++ / GLSL comments (``//``, ``/* */``); string and
    character literals are kept, and so are line breaks (line numbers stay)."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif c == "/" and nxt == "*":
            j = text.find("*/", i + 2)
            end = n if j < 0 else j + 2
            out.append("\n" * text.count("\n", i, end) or " ")
            i = end
        elif c == '"' or (c == "'" and not (i and (text[i - 1].isalnum() or text[i - 1] == "_"))):
            j = i + 1  # a literal (a ' right after a digit is a separator: 1'000)
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _code_lines(text: str) -> list[str]:
    """Lines that carry code: comments removed, blank lines dropped."""
    return [x.rstrip() for x in strip_comments(text).splitlines() if x.strip()]


def add_body_hashes(g: Graph, root: Path | str) -> None:
    """``body_hash`` on every defined function / lambda: its source lines
    without comments, blank lines and trailing whitespace, so moving a
    function or editing its comments does not change it."""
    g.meta["hash_scheme"] = HASH_SCHEME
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
        body = "\n".join(_code_lines("\n".join(lines[n.line - 1:(n.end_line or n.line)])))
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
    same_scheme = old.meta.get("hash_scheme") == new.meta.get("hash_scheme")
    items: list[dict] = []
    for key, n in new_f.items():
        if key not in old_f:
            items.append(_item(nn, n, "added"))
            continue
        o = old_f[key]
        before, after = out_old.get(key, set()), out_new.get(key, set())
        body = (same_scheme and o.attrs.get("body_hash") is not None and n.attrs.get("body_hash") is not None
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
    def same_body(r: dict, a: dict) -> bool | None:
        x, y = old.nodes[r["id"]].attrs.get("body_hash"), new.nodes[a["id"]].attrs.get("body_hash")
        return x == y if (same_scheme and x and y) else None

    kinds = {**{k: v.kind for k, v in old.nodes.items()}, **{k: v.kind for k, v in new.nodes.items()}}
    items = pair_moves(items, same_body, kinds)
    rec = {"mode": "build", "base": f"previous build ({base})", "items": _sorted(items)}
    if hashes and not same_scheme:
        rec["note"] = ("the previous graph hashed function bodies differently (older version): only added / "
                       "removed functions and changed calls are detected this time")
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
    return prev or None  # a --since record stays too: nothing it describes has changed


# ---------------------------------------------------------------------------
# git ref -> work tree

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)")


def _git(root: Path, *args: str) -> tuple[int, str, str]:
    try:
        # core.quotePath=false: paths as UTF-8, not quoted octal escapes (U1)
        r = subprocess.run(["git", "-C", str(root), "-c", "core.quotePath=false", *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)
    return r.returncode, r.stdout, r.stderr


# a removed line that starts a function definition (no ';'):
# "void Foo::bar(int x)", "static float helper(", "vec3 tonemap(vec3 c) {"
_DEF_LINE = re.compile(r"^(?:[A-Za-z_][\w:<>,*&\s]*?[\s*&])?((?:[A-Za-z_]\w*::)*~?[A-Za-z_]\w*)\s*\([^;]*$")
# indented (a method in a class body, a function in a namespace): the whole
# parameter list on the line, so a statement split over lines is not taken
# for one: "    bool active() const", "    void reset() override {", "    int n() { return n_; }"
_INDENTED_DEF = re.compile(r"^\s+(?:[A-Za-z_][\w:<>,*&\s]*?[\s*&])?(~?[A-Za-z_]\w*)\s*\([^;()]*(?:\([^;()]*\)[^;()]*)*\)"
                           r"\s*(?:const|volatile|override|final|noexcept|&&?|\s)*(?:->[^;{]*)?(?:\{.*)?$")
_CLASS_HEAD = re.compile(r"^\s*(?:template\s*<.*>\s*)?(?:class|struct)\s+(?:alignas\s*\([^)]*\)\s*)?([A-Za-z_]\w*)")
CODE_EXTS = {".c", ".cc", ".cpp", ".cxx", ".c++", ".h", ".hh", ".hpp", ".hxx", ".inl", ".ipp", ".tpp",
             ".glsl", ".vert", ".frag", ".comp", ".geom", ".tesc", ".tese", ".mesh", ".task",
             ".rgen", ".rchit", ".rahit", ".rmiss", ".rint", ".rcall"}
_NOT_DEF = {"if", "for", "while", "switch", "return", "else", "do", "sizeof", "static_assert", "case",
            "decltype", "alignof", "delete", "new", "throw", "using", "typedef", "define", "include",
            "co_return", "co_await", "co_yield"}


def _diff_path(p: str) -> str:
    """A path from a ``---`` / ``+++`` line. git puts a path with a tab, a
    quote or a backslash (or, with core.quotePath, any non-ASCII byte) in
    quotes with C escapes, octal for the bytes; undo that."""
    p = p.rstrip("\t\r\n ")
    if len(p) < 2 or not (p[0] == p[-1] == '"'):
        return p
    esc = {"n": 10, "t": 9, "r": 13, "a": 7, "b": 8, "f": 12, "v": 11}
    out, s, i = bytearray(), p[1:-1], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            octal = s[i + 1:i + 4]
            if len(octal) == 3 and all(ch in "01234567" for ch in octal):
                out.append(int(octal, 8) & 0xFF)
                i += 4
                continue
            nxt = s[i + 1]
            out += bytes([esc[nxt]]) if nxt in esc else nxt.encode("utf-8")
            i += 2
            continue
        out += c.encode("utf-8")
        i += 1
    return out.decode("utf-8", errors="replace")


def _removed_defs(line: str) -> str | None:
    """Name of the function a removed diff line defines, else None. An
    indented definition (a method in a class body) gives the bare name."""
    indented = line[:1].isspace()
    m = (_INDENTED_DEF if indented else _DEF_LINE).match(line)
    if not m or line.rstrip().endswith(";") or "=" in line.split("(")[0]:
        return None
    name = m.group(1)
    words = line.split("(")[0].split()
    if len(words) < 2 and "::" not in name:
        return None  # "foo(" alone is a call, not a definition
    if words[0] in _NOT_DEF or name.split("::")[-1] in _NOT_DEF:
        return None
    return name


def _class_head(line: str) -> str | None:
    """``Foo`` for a line opening ``class Foo`` / ``struct Foo`` (not a
    forward declaration, not ``enum class``)."""
    m = _CLASS_HEAD.match(line)
    if not m or "enum" in line.split(m.group(1))[0]:
        return None
    rest = line[m.end():]
    if ";" in rest and ("{" not in rest or rest.index(";") < rest.index("{")):
        return None
    return m.group(1)


def _enclosing_class(text: str, line: int) -> str | None:
    """``Outer::Inner`` when line ``line`` (1-based) of ``text`` is inside a
    class / struct body, else None. Braces are counted with comments removed."""
    stack: list[str | None] = []
    pending: str | None = None
    for i, ln in enumerate(strip_comments(text).splitlines(), 1):
        if i >= line:
            break
        head = _class_head(ln)
        if head:
            pending = head
        for c in ln:
            if c == "{":
                stack.append(pending)
                pending = None
            elif c == "}":
                if stack:
                    stack.pop()
            elif c == ";":
                pending = None
    names = [s for s in stack if s]
    return "::".join(names) if names else None


def _diff_ranges(text: str) -> tuple[dict[str, list[tuple[int, int, str]]], set[str]]:
    """``git diff -U0`` -> {path: [(start, end, kind)]}, new files. Ranges are
    in the new file's lines; kind: "add" (only new lines), "del" (lines
    removed after ``start``), "mod" (lines replaced). A hunk that only
    changes comments or blank lines is left out."""
    ranges, new_files, _ = _parse_diff(text)
    return ranges, new_files


def _parse_diff(text: str, old_text=None):
    """-> ranges, new files, [(old path, name)] of definitions on removed lines.
    An indented definition is qualified by its class: from ``old_text(path)``
    (the file as it was at the ref) when given, else from the hunk header."""
    ranges: dict[str, list[tuple[int, int, str]]] = {}
    new_files: set[str] = set()
    removed: list[tuple[str, str]] = []
    cur: str | None = None
    old: str | None = None
    was_new = False
    hunk: dict | None = None  # the open hunk: its range, its - / + lines

    def close() -> None:
        nonlocal hunk
        if hunk and hunk["range"] and _code_lines("\n".join(hunk["minus"])) != _code_lines("\n".join(hunk["plus"])):
            ranges.setdefault(hunk["path"], []).append(hunk["range"])
        hunk = None

    olds: dict[str, str | None] = {}

    def qualify(path: str, name: str, old_line: int, context: str) -> str:
        cls = None
        if old_text is not None:
            if path not in olds:
                olds[path] = old_text(path)
            if olds[path] is not None:
                cls = _enclosing_class(olds[path], old_line)
        else:
            cls = _class_head(context)
        return f"{cls}::{name}" if cls else name

    for line in text.splitlines():
        if line.startswith("diff --git"):
            close()
        elif hunk is not None and line.startswith("-"):
            hunk["minus"].append(line[1:])
            if old and PurePosixPath(old).suffix.lower() in CODE_EXTS:
                name = _removed_defs(line[1:])
                if name:
                    if "::" not in name and line[1:2].isspace():
                        name = qualify(old, name, hunk["old_line"], hunk["context"])
                    removed.append((old, name))
            hunk["old_line"] += 1
        elif hunk is not None and line.startswith("+"):
            hunk["plus"].append(line[1:])
        elif line.startswith("--- "):
            p = _diff_path(line[4:])
            was_new = p == "/dev/null"
            old = None if was_new else p[2:] if p.startswith("a/") else p
        elif line.startswith("+++ "):
            p = _diff_path(line[4:])
            cur = None if p == "/dev/null" else p[2:] if p.startswith("b/") else p
            if cur and was_new:
                new_files.add(cur)
        elif line.startswith("@@") and (cur or old):
            close()
            m = _HUNK.match(line)
            if not m:
                continue
            old_start, old_count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
            start, count = int(m.group(3)), int(m.group(4) if m.group(4) is not None else 1)
            rng = None  # file deleted: only its removed lines matter
            if cur is not None:
                rng = ((start, start, "del") if count == 0  # deleted after `start`
                       else (start, start + count - 1, "add" if old_count == 0 else "mod"))
            hunk = {"path": cur, "range": rng, "minus": [], "plus": [], "old_line": old_start,
                    "context": m.group(5).strip()}
    close()
    return ranges, new_files, removed


def git_changes(g: Graph, root: Path | str, ref: str) -> dict:
    """Functions of ``g`` touched between ``ref`` and the work tree.
    Raises ValueError when git cannot answer."""
    root = Path(root)
    rc, sha, err = _git(root, "rev-parse", "--short", ref)
    if rc != 0:
        raise ValueError(f"git cannot resolve '{ref}' in {root}: {err.strip() or 'not a git repository?'}")
    # fixed a/ b/ prefixes: the user's diff.mnemonicPrefix / diff.noprefix would change them (U2)
    rc, text, err = _git(root, "diff", "--unified=0", "--no-color", "--no-ext-diff", "--relative",
                         "--src-prefix=a/", "--dst-prefix=b/", ref, "--")
    if rc != 0:
        raise ValueError(f"git diff {ref} failed: {err.strip()}")

    def old_text(path: str) -> str | None:
        rc, out, _ = _git(root, "show", f"{ref}:./{path}")
        return out if rc == 0 else None

    ranges, new_files, removed_defs = _parse_diff(text, old_text)
    rc, untracked, _ = _git(root, "ls-files", "-z", "--others", "--exclude-standard")
    if rc == 0:
        new_files |= {x for x in untracked.split("\0") if x}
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
    qualified = {n.attrs.get("qualified") or n.name for n in g.nodes.values() if _tracked(n)}
    present = set(qualified)
    present |= {q.split("::")[-1] for q in qualified if "::" not in q}
    # "Cls::m" from a class body also matches "ns::Cls::m"
    present |= {q.split("::", k)[-1] for q in qualified for k in range(1, q.count("::"))}
    short_in_file = {(n.file, n.name) for n in g.nodes.values() if _tracked(n)}
    seen = set()
    for path, name in removed_defs:
        if name in present or (path, name) in seen:
            continue
        if "::" not in name and (path, name) in short_in_file:
            continue  # a bare method name still defined in that file
        seen.add((path, name))
        items.append({"id": f"removed:{path}:{name}", "status": "removed", "name": name, "file": path,
                      "line": None})
    items = pair_moves(items, kinds={k: v.kind for k, v in g.nodes.items()})
    return {"mode": "git", "ref": ref, "base": f"{ref} ({sha.strip()})", "items": _sorted(items),
            "made_at": datetime.now().isoformat(timespec="seconds"), "version": __version__}


def refresh_git_record(prev: dict, g: Graph, root: Path | str) -> dict:
    """A ``--since`` record kept by a build: redone with the same ref, so it
    follows the work tree and this version of the code. When git cannot
    answer any more (ref gone), the old record, marked ``stale``."""
    ref = prev.get("ref") or (prev.get("base") or "").split(" (")[0]
    try:
        return git_changes(g, root, ref)
    except ValueError as e:
        return {**prev, "ref": ref, "stale": str(e).splitlines()[0] if str(e) else "git failed"}


GIT_REMOVED = "removed functions are read from the diff's removed lines"


def _when(iso: str | None) -> str:
    return (iso or "?")[:16].replace("T", " ")


def explain(rec: dict, live: bool = False) -> str | None:
    """The line saying what a record is, from its kind (not stored, so an
    older record is described as this version sees it). ``live``: made just
    now by ``changes --since``."""
    if rec.get("mode") != "git":
        return rec.get("note")
    if live:
        return GIT_REMOVED
    ref = rec.get("ref") or (rec.get("base") or "?").split(" (")[0]
    if rec.get("stale"):
        return (f"since {ref}: could not be recomputed at the last build ({rec['stale']}); "
                f"this is the record made {_when(rec.get('made_at'))}")
    if not rec.get("made_at"):
        return f"since {ref}: made by an older version; the next build recomputes it"
    return f"since {ref}, recomputed at each build (last: {_when(rec.get('made_at'))}); {GIT_REMOVED}"


# ---------------------------------------------------------------------------


def _split_name(name: str) -> tuple[str, str]:
    """``A::B::f(int)`` -> (``A::B``, ``f``)."""
    q = name.split("(")[0]
    return (q.rsplit("::", 1)[0], q.rsplit("::", 1)[1]) if "::" in q else ("", q)


def pair_moves(items: list[dict], same_body=None, kinds: dict[str, str] | None = None) -> list[dict]:
    """A removed and an added function with the same bare name, in another
    class or file, read as one move: the added item gets ``moved_from`` (and
    ``same_body``: True / False, None when unknown), the removed one goes.
    Only when that name is removed once and added once; a different
    signature in the same class and file is not a move."""
    def fn(i: dict) -> bool:
        return (kinds or {}).get(i["id"], "function") == "function"

    rem: dict[str, list[dict]] = {}
    add: dict[str, list[dict]] = {}
    for i in items:
        if i["status"] in ("removed", "added") and fn(i):
            (rem if i["status"] == "removed" else add).setdefault(_split_name(i["name"])[1], []).append(i)
    gone: set[int] = set()
    out = []
    for i in items:
        if i["status"] == "added" and fn(i):
            short = _split_name(i["name"])[1]
            r = rem.get(short, [])
            if len(r) == 1 and len(add[short]) == 1 and (
                    _split_name(r[0]["name"])[0] != _split_name(i["name"])[0] or r[0].get("file") != i.get("file")):
                i = {**i, "moved_from": r[0]["name"], "moved_from_file": r[0].get("file"),
                     "same_body": same_body(r[0], i) if same_body else None}
                gone.add(id(r[0]))
        out.append(i)
    return [i for i in out if id(i) not in gone]


def moved_words(i: dict) -> str:
    """``moved from A::f, same body`` / ``likely moved from A::f[, body changed]``;
    "likely" unless the code is known to be the same."""
    if not i.get("moved_from"):
        return ""
    if i.get("same_body") is True:
        return f"moved from {i['moved_from']}, same body"
    return f"likely moved from {i['moved_from']}" + (", body changed" if i.get("same_body") is False else "")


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
    moved = sum(1 for i in items if i.get("moved_from"))
    parts = [f"{c} {s}" + (f" ({moved} moved)" if s == "added" and moved else "") for s, c in counts.items() if c]
    return (", ".join(parts) or "no changes") + (f" in {folders} folder{'s' if folders != 1 else ''}"
                                                 if items else "") + f" since {rec.get('base', '?')}"
