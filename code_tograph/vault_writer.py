"""Write the graph as an Obsidian vault (see docs/design.md).

One note per function / lambda / class / external / shader / formula;
calls are ``[[wikilinks]]`` so Obsidian's Graph view draws them as arrows.
Only notes marked ``code_tograph: generated`` are ever rewritten or removed,
and everything after the ``<!-- code_tograph:user -->`` marker is carried
over on regeneration.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from .analysis import entry_points, incomplete, never_called, shader_loads
from .changes import affected, by_folder, explain, moved_words, summary as change_summary
from .modules import (build_modules, canvas as modules_canvas, change_counts, changed_label, edge_words,
                      depth_of, module_for, note_name as module_note)
from .diagrams import DiagramOptions, Diagrams
from .fileio import write_atomic
from .html_view import FILENAME as VIEWER, html_for_vault
from .model import Graph, Node, site_label
from .names import function_suffixes

MARKER = "<!-- code_tograph:user -->"
DEFAULT_USER = "\n\n## My notes\n\n"
GENERATED = "code_tograph: generated"
ORPHANED = "code_tograph: orphaned"
MAX_NAME = 80  # per path segment; Windows paths stop at 260 characters

# managed top-level dirs: empty dirs left behind here are removed
MANAGED_DIRS = ("code", "formulas", "modules")


@dataclass
class WriteReport:
    written: int = 0
    unchanged: int = 0
    deleted: int = 0
    orphaned: int = 0
    canvases_written: int = 0
    canvases_kept: int = 0  # edited by the user, left alone


# ---------------------------------------------------------------------------
# names


_NAME_MAP = str.maketrans({
    "<": "(", ">": ")", "[": "(", "]": ")", "*": "ptr", "\"": "'", "|": "-", "?": "",
    ":": ".", "#": "", "^": "", "/": "-", "\\": "-", "\n": " ", "\t": " ",
})


def sanitize(s: str) -> str:
    s = s.replace("::", ".").translate(_NAME_MAP)
    s = re.sub(r"\s+", " ", s).strip().rstrip(".")
    return s or "_"


def cap(s: str, limit: int = MAX_NAME) -> str:
    """Shorten to ``limit`` characters, keeping names unique with a hash."""
    if len(s) <= limit:
        return s
    h = hashlib.sha1(s.encode()).hexdigest()[:8]
    return f"{s[:limit - 10].rstrip()}~{h}"


def _params_suffix(n: Node) -> str:
    params = [re.sub(r"\s*([*&])", r"\1", p) for p in n.attrs.get("params", [])]
    return f"({', '.join(params)})"


def _folder_and_base(g: Graph, n: Node) -> tuple[str, str]:
    a = n.attrs
    if n.kind == "class":
        c = sanitize(a.get("qualified", n.name))
        return f"code/cpp/{c}", c
    if n.kind == "function" and a.get("lang", "cpp") == "cpp":
        q = sanitize(a.get("qualified", n.name))
        cls = g.nodes.get(a.get("class", ""))
        if cls is not None:
            return f"code/cpp/{sanitize(cls.attrs.get('qualified', cls.name))}", q
        return "code/cpp/_free", q
    if n.kind == "function":  # shader code: "mesh.frag.main", shared helpers by plain name
        shader = sanitize(PurePosixPath(n.file or "_").name)
        return f"code/{a['lang']}/{shader}", sanitize(a.get("qualified", n.name))
    if n.kind == "shader":
        shader = sanitize(PurePosixPath(n.file or n.name).name)
        return f"code/{a.get('lang', 'glsl')}/{shader}", shader
    if n.kind == "formula":
        return "formulas", sanitize(n.id.removeprefix("math:"))
    if n.kind == "external":
        return f"code/external/{sanitize(a.get('origin', 'other'))}", sanitize(a.get("qualified", n.name))
    return f"code/{sanitize(n.kind)}", sanitize(n.name or n.id)


def note_paths(g: Graph) -> dict[str, str]:
    """node id -> vault-relative note path without '.md'. The file name is
    unique across the vault (case-insensitively), since [[links]] use it."""
    lambdas = [n for n in g.nodes.values() if n.kind == "lambda"]
    others = [n for n in g.nodes.values() if n.kind != "lambda"]
    base: dict[str, tuple[str, str]] = {n.id: _folder_and_base(g, n) for n in others}

    # overloads: same base name -> parameter suffix
    groups: dict[str, list[str]] = {}
    for nid, (_, b) in base.items():
        groups.setdefault(b.lower(), []).append(nid)
    for ids in groups.values():
        if len(ids) > 1:
            fns = sorted(i for i in ids if g.nodes[i].kind == "function")
            for nid, (_, quals) in function_suffixes(g, fns).items():
                folder, b = base[nid]
                base[nid] = (folder, sanitize(b + _params_suffix(g.nodes[nid]) + (" " + quals if quals else "")))

    # lambdas live next to their parent: <parent name>.<label>
    def lambda_base(n: Node, depth: int = 0) -> tuple[str, str]:
        parent = g.nodes.get(n.attrs.get("parent", ""))
        if parent is None or depth > 20:
            return "code/cpp/_free", sanitize(n.attrs.get("label", n.name))
        if parent.kind == "lambda":
            pf, pb = lambda_base(parent, depth + 1)
        else:
            pf, pb = base[parent.id]
        return pf, f"{pb}.{sanitize(n.attrs.get('label', n.name))}"

    for n in lambdas:
        base[n.id] = lambda_base(n)

    out: dict[str, str] = {}
    used: set[str] = {"index"}
    for nid in sorted(base, key=lambda i: (g.nodes[i].file or "", g.nodes[i].line or 0, i)):
        folder, b = base[nid]
        folder = "/".join(cap(seg) for seg in folder.split("/"))
        n = g.nodes[nid]
        name = cap(b)
        if name.lower() in used:
            name = cap(f"{b} @{PurePosixPath(n.file or '_').stem}.{n.line or 0}")
        k = 2
        while name.lower() in used:
            name = cap(f"{b} ~{k}")
            k += 1
        used.add(name.lower())
        out[nid] = f"{folder}/{name}"
    return out


# ---------------------------------------------------------------------------
# rendering

_YAML_SPECIAL = re.compile(r"[:{}\[\],&*#?|<>=!%@`\"'\\]|^\s|\s$|^-")


def _yaml(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    return json.dumps(s, ensure_ascii=False) if (not s or _YAML_SPECIAL.search(s)) else s


def _tag(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_/-]", "_", s.replace("::", "/")).strip("_") or "_"


def _frontmatter(fields: list[tuple[str, object]]) -> str:
    lines = ["---", GENERATED]
    for k, v in fields:
        if v is None:
            continue
        if isinstance(v, list):
            lines.append(f"{k}: [{', '.join(_tag(str(x)) for x in v)}]")
        else:
            lines.append(f"{k}: {_yaml(v)}")
    lines.append("---")
    return "\n".join(lines) + "\n"


class _Renderer:
    def __init__(self, g: Graph, paths: dict[str, str], diagrams: Diagrams | None = None) -> None:
        self.g = g
        self.paths = paths
        self.diagrams = diagrams
        self.root = str(g.meta.get("project_root", "")).replace("\\", "/").rstrip("/")
        self.modules, self.module_of = build_modules(g)
        rec = g.meta.get("changes") or {}
        self.change_base = rec.get("base", "")
        self.changed = {i["id"]: i for i in rec.get("items") or [] if i["status"] != "removed"}
        self.module_changes = change_counts(rec, self.module_of, self.modules, depth_of(g))
        self.removed_in = {}
        for i in rec.get("items") or []:
            if i["status"] == "removed":
                key = module_for(i.get("file"), self.modules, depth_of(g))
                if key is not None:
                    self.removed_in.setdefault(key, []).append(i)

    def change_callout(self, nid: str) -> str:
        i = self.changed.get(nid)
        if i is None:
            return ""
        what = "Added" if i["status"] == "added" else "Modified"
        lines = [f"\n> [!warning] {what} since {self.change_base}"]
        if i.get("moved_from"):
            lines.append(f"> {moved_words(i)} (`{i.get('moved_from_file')}`)")
        if i.get("calls_added"):
            lines.append("> now also calls: " + ", ".join(f"`{x}`" for x in i["calls_added"]))
        if i.get("calls_removed"):
            lines.append("> no longer calls: " + ", ".join(f"`{x}`" for x in i["calls_removed"]))
        return "\n".join(lines) + "\n> See [[changes]].\n"

    def change_tags(self, nid: str) -> list[str]:
        return ["changed"] if nid in self.changed else []

    def link(self, nid: str) -> str:
        p = self.paths.get(nid)
        if p is None:
            n = self.g.nodes.get(nid)
            return f"`{n.name if n else nid}`"
        return f"[[{PurePosixPath(p).name}]]"

    def display(self, n: Node) -> str:
        if n.kind == "lambda":
            parent = self.g.nodes.get(n.attrs.get("parent", ""))
            return f"{self.display(parent) if parent else '?'} / {n.attrs.get('label', n.name)}"
        return n.attrs.get("qualified", n.name) or n.id

    def location(self, n: Node) -> str:
        if not n.file:
            return ""
        url = f"vscode://file/{quote(self.root + '/' + n.file, safe='/:')}:{n.line or 1}"
        span = f"L{n.line}" + (f"-{n.end_line}" if n.end_line and n.end_line != n.line else "")
        mod = self.module_of.get(n.id)
        where = f" · module {self.module_link(mod)}" if mod else ""
        return f"[open in VS Code]({url}) · `{n.file}` {span}{where}"

    @staticmethod
    def module_link(key: str) -> str:
        return f"[[{module_note(key)}|{key}]]"

    def render_module(self, key: str) -> str:
        """A module (folder) note: size, dependencies both ways, the
        functions other modules call (its interface), classes, files."""
        m = self.modules[key]
        chg = changed_label(self.module_changes.get(key))
        fm = _frontmatter([("id", f"module:{key}"), ("kind", "module"),
                           ("tags", ["module"] + (["changed"] if chg else []))])
        parts = [f"{len(m.functions)} functions"] + ([f"{len(m.classes)} class{'es' if len(m.classes) != 1 else ''}"] if m.classes else []) + (
            [f"{len(m.shaders)} shader{'s' if len(m.shaders) != 1 else ''}"] if m.shaders else []) + [f"{len(m.files)} file{'s' if len(m.files) != 1 else ''}"]
        body = f"# {key}\n\n{', '.join(parts)}.\n"
        changed = [x for x in m.functions if x in self.changed]
        removed = self.removed_in.get(key, [])
        if chg:
            body += f"\n> [!warning] {chg} since {self.change_base} - see [[changes]].\n"
        body += self.section("Depends on (calls into)", [
            f"- {self.module_link(k)} - {edge_words(m.calls(k), m.loads[k])}"
            for k, n in sorted(m.uses.items(), key=lambda kv: (-kv[1], kv[0]))])
        body += self.section("Used by", [
            f"- {self.module_link(k)} - {edge_words(m.called_by(k), m.loaded_by[k])}"
            for k, n in sorted(m.used_by.items(), key=lambda kv: (-kv[1], kv[0]))])
        entry = sorted(m.entry.items(), key=lambda kv: (-kv[1], self.paths.get(kv[0], kv[0])))
        body += self.section("Called from other modules", [
            f"- {self.link(x)} - {n}" for x, n in entry[:40]] + (
            [f"- ... {len(entry) - 40} more"] if len(entry) > 40 else []))
        body += self.section("Changed", [f"- {self.link(x)} ({self.changed[x]['status']})" for x in changed] + [
            f"- `{i['name']}` (removed, was in `{i.get('file')}`)" for i in removed])
        body += self.section("Classes", sorted(f"- {self.link(c)}" for c in m.classes))
        body += self.section("Shaders", sorted(f"- {self.link(s)}" for s in m.shaders))
        body += self.section("Files", [f"- `{f}`" for f in sorted(m.files)])
        return fm + body

    def ordered_out(self, nid: str) -> list[str]:
        edges = self.g.out_edges(nid, ["calls", "defines_lambda"])
        edges.sort(key=lambda e: (e.attrs.get("order", 0), e.dst))
        lines = []
        for i, e in enumerate(edges, 1):
            sites = ", ".join(site_label(s) for s in e.sites)
            extra = " (lambda)" if e.relation == "defines_lambda" else ""
            lines.append(f"{i}. {self.link(e.dst)}{extra}" + (f" - {sites}" if sites else ""))
        return lines

    def callers(self, nid: str) -> list[str]:
        out = []
        for e in self.g.in_edges(nid, ["calls"]):
            src = self.g.nodes.get(e.src)
            where = PurePosixPath(src.file).name + " " if src is not None and src.file else ""
            sites = ", ".join(site_label(s) for s in e.sites)
            out.append((PurePosixPath(self.paths.get(e.src, e.src)).name.lower(),
                        f"- {self.link(e.src)}" + (f" - {where}{sites}" if sites else "")))
        return [line for _, line in sorted(out)]

    def shader_loads(self, nid: str) -> list[str]:
        out = []
        for e in self.g.out_edges(nid, ["loads_shader"]):
            sites = ", ".join(site_label(s) for s in e.sites)
            out.append(f"- loads {self.link(e.dst)}" + (f" - {sites}" if sites else ""))
        return sorted(out)

    def loaded_by(self, nid: str) -> list[str]:
        edges = shader_loads(self.g, nid) if self.g.nodes[nid].kind == "shader" else self.g.in_edges(nid, ["loads_shader"])
        return sorted({f"- {self.link(e.src)}" + (f" (through {e.attrs['class']})" if e.attrs.get("class") else "")
                       for e in edges})

    def dispatched(self, nid: str, incoming: bool = False) -> list[str]:
        if incoming:
            edges = self.g.in_edges(nid, ["dispatches"])
            return sorted(f"- {self.link(e.src)} (via {e.attrs.get('via', '?')})" for e in edges)
        edges = self.g.out_edges(nid, ["dispatches"])
        return sorted(f"- {self.link(e.dst)} (via {e.attrs.get('via', '?')})" for e in edges)

    def symbols(self, f: Node) -> list[str]:
        code = f.attrs.get("var_code") or {}
        return [f"- ${k}$" + (f" (`{code[k]}`)" if k in code else "") + (f": {v}" if v else "")
                for k, v in (f.attrs.get("vars") or {}).items()]

    def formulas(self, nid: str) -> list[str]:
        """One folded callout per formula: the link, the LaTeX and the
        symbols, so the note shows the math without opening the formula."""
        out = []
        for e in self.g.out_edges(nid, ["implements", "uses_formula"]):
            verb = "implements" if e.relation == "implements" else "uses"
            f = self.g.nodes.get(e.dst)
            link = self.link(e.dst)
            title = (f.attrs.get("title") or "").replace("|", "/").replace("]", ")") if f else ""
            if title and link.startswith("[[") and link.endswith("]]"):
                link = f"{link[:-2]}|{title}]]"  # show the title, link to the note
            lines = [f"> [!math]- {verb} {link}"]
            latex = (f.attrs.get("latex") or "").strip() if f else ""
            if latex:
                lines += ["> $$"] + [f"> {x}" for x in latex.splitlines()] + ["> $$"]
            if f is not None:
                lines += [f"> {x}" for x in self.symbols(f)]
            out.append((verb != "implements", e.dst, "\n".join(lines)))
        return ["\n\n".join(x for *_, x in sorted(out))] if out else []

    def flow(self, kind: str, nid: str) -> str:
        if self.diagrams is None:
            return ""
        fn = {"function": self.diagrams.function_flow, "lambda": self.diagrams.function_flow,
              "class": self.diagrams.class_overview, "shader": self.diagrams.shader_overview}[kind]
        return self.section("Flow" if kind in ("function", "lambda") else "Overview", fn(nid))

    @staticmethod
    def section(title: str, lines: list[str]) -> str:
        return f"\n## {title}\n" + "\n".join(lines) + "\n" if lines else ""

    # ---- per kind ----
    def render(self, nid: str) -> str:
        n = self.g.nodes[nid]
        fn = getattr(self, f"_render_{n.kind}", self._render_generic)
        return fn(n)

    def _render_function(self, n: Node) -> str:
        a = n.attrs
        lang = a.get("lang", "cpp")
        cls = self.g.nodes.get(a.get("class", ""))
        shader = self.g.nodes.get(a.get("shader", ""))
        tags = [lang] + ([cls.attrs.get("qualified", cls.name)] if cls else [])
        tags += [shader.name] if shader else []
        if not n.defined:
            tags.append("declaration")
        tags += self.change_tags(n.id)
        fm = _frontmatter([
            ("id", n.id), ("kind", "function"), ("lang", lang), ("file", n.file), ("line", n.line),
            ("signature", a.get("signature")), ("tags", tags),
        ])
        body = f"# {self.display(n)}\n" + self.change_callout(n.id)
        if a.get("signature"):
            body += f"\n`{a['signature']}`\n"
        loc = self.location(n)
        if cls is not None:
            loc += (" · " if loc else "") + f"class {self.link(cls.id)}"
        if shader is not None:
            loc += (" · " if loc else "") + f"shader {self.link(shader.id)}"
        if "entry" in a:
            loc += f" · entry point ({a['entry']})"
        if loc:
            body += f"\n{loc}\n"
        if not n.defined:
            body += "\n> Only a declaration was seen (definition not in the parsed sources).\n"
        body += self.flow(n.kind, n.id)
        body += self.section("Calls (in order)", self.ordered_out(n.id))
        body += self.section("Called by", self.callers(n.id))
        body += self.section("May run (via registry, inferred)", self.dispatched(n.id))
        body += self.section("Loads shaders", self.shader_loads(n.id))
        body += self.section("Loaded by", self.loaded_by(n.id))
        body += self.section("Formulas", self.formulas(n.id))
        return fm + body

    def _render_lambda(self, n: Node) -> str:
        parent = n.attrs.get("parent", "")
        fm = _frontmatter([
            ("id", n.id), ("kind", "lambda"), ("lang", n.attrs.get("lang", "cpp")), ("file", n.file),
            ("line", n.line), ("tags", [n.attrs.get("lang", "cpp"), "lambda"] + self.change_tags(n.id)),
        ])
        body = (f"# {self.display(n)}\n" + self.change_callout(n.id)
                + f"\nDefined in {self.link(parent)} - L{n.line}\n")
        loc = self.location(n)
        if loc:
            body += f"\n{loc}\n"
        body += self.flow(n.kind, n.id)
        body += self.section("Calls (in order)", self.ordered_out(n.id))
        body += self.section("Called by", self.callers(n.id))
        body += self.section("Run by (via registry, inferred)", self.dispatched(n.id, incoming=True))
        body += self.section("Loads shaders", self.shader_loads(n.id))
        body += self.section("Formulas", self.formulas(n.id))
        return fm + body

    def _render_class(self, n: Node) -> str:
        fm = _frontmatter([
            ("id", n.id), ("kind", "class"), ("file", n.file), ("line", n.line),
            ("tags", ["cpp", "class"]),
        ])
        body = f"# {self.display(n)}\n"
        loc = self.location(n)
        if loc:
            body += f"\n{loc}\n"
        methods = [self.g.nodes[m] for m in n.attrs.get("methods", []) if m in self.g.nodes]
        methods.sort(key=lambda m: (m.file or "", m.line or 0, m.id))
        body += self.flow("class", n.id)
        body += self.section("Loads shaders", self.shader_loads(n.id))
        body += self.section("Methods", [f"- {self.link(m.id)}" for m in methods])
        return fm + body

    def _render_external(self, n: Node) -> str:
        origin = n.attrs.get("origin", "other")
        fm = _frontmatter([("id", n.id), ("kind", "external"), ("origin", origin),
                           ("tags", ["external", origin])])
        body = f"# {self.display(n)}\n\nExternal ({origin}).\n"
        body += self.section("Called by", self.callers(n.id))
        return fm + body

    def _render_shader(self, n: Node) -> str:
        fm = _frontmatter([("id", n.id), ("kind", "shader"), ("stage", n.attrs.get("stage")),
                           ("file", n.file), ("tags", [n.attrs.get("lang", "glsl"), "shader"])])
        body = f"# {n.file or n.name}\n"
        loc = self.location(n)
        if loc:
            body += f"\n{loc}\n"
        body += self.flow("shader", n.id)
        body += self.section("Includes", [f"- {self.link(e.dst)}" for e in self.g.out_edges(n.id, ["includes"])])
        body += self.section("Included by", [f"- {self.link(e.src)}" for e in self.g.in_edges(n.id, ["includes"])])
        body += self.section("Loaded by", self.loaded_by(n.id))
        fns = sorted((m for m in self.g.nodes.values() if m.kind == "function" and m.file == n.file),
                     key=lambda m: m.line or 0)
        body += self.section("Functions", [f"- {self.link(m.id)}" for m in fns])
        return fm + body

    def _render_formula(self, n: Node) -> str:
        a = n.attrs
        fm = _frontmatter([("id", n.id), ("kind", "formula"), ("defined_at", a.get("defined_at")),
                           ("tags", ["formula"])])
        body = f"# {a.get('title') or n.name}\n\n$$\n{a.get('latex', '')}\n$$\n"
        vars_ = a.get("vars") or {}
        if vars_:
            body += self.section("Symbols", self.symbols(n))
        body += self.section("Implemented by", [f"- {self.link(e.src)}" for e in self.g.in_edges(n.id, ["implements"])])
        body += self.section("Used by", [f"- {self.link(e.src)}" for e in self.g.in_edges(n.id, ["uses_formula"])])
        return fm + body

    def _render_generic(self, n: Node) -> str:
        fm = _frontmatter([("id", n.id), ("kind", n.kind), ("file", n.file), ("line", n.line)])
        return fm + f"# {self.display(n)}\n"

    def render_changes(self) -> str:
        """changes.md: what changed, by folder and file, linked to the notes."""
        rec = self.g.meta.get("changes") or {}
        items = rec.get("items") or []
        fm = _frontmatter([("id", "changes"), ("kind", "changes"), ("tags", ["changes"])])
        body = "# Changes\n\n"
        if not rec:
            return fm + body + "No change record yet: the next build that replaces this graph makes one.\n"
        body += f"{change_summary(rec)}.\n"
        if explain(rec):
            body += f"\n> {explain(rec)}\n"
        body += ("\nChanged notes are tagged `#changed` (coloured in Graph view) and start with an "
                 "*Added* / *Modified* callout; the viewer marks their boxes.\n")
        mark = {"added": "added", "modified": "modified", "removed": "removed"}
        for folder, files in by_folder(items).items():
            n = sum(len(v) for v in files.values())
            body += f"\n## {folder}/ ({n})\n"
            for file, its in files.items():
                body += f"\n### {PurePosixPath(file).name}\n"
                for i in its:
                    who = self.link(i["id"]) if i["status"] != "removed" and i["id"] in self.g.nodes \
                        else f"`{i['name']}`"
                    calls = []
                    if i.get("calls_added"):
                        calls.append("calls +" + ", +".join(f"`{x}`" for x in i["calls_added"]))
                    if i.get("calls_removed"):
                        calls.append("calls -" + ", -".join(f"`{x}`" for x in i["calls_removed"]))
                    if i.get("moved_from"):
                        calls.insert(0, moved_words(i))
                    body += f"- **{mark[i['status']]}** {who}" + (f" L{i['line']}" if i.get('line') else "") + (
                        f" ({'; '.join(calls)})" if calls else "") + "\n"
        aff = affected(self.g, items)
        body += self.section("Unchanged, but calling a changed function",
                             [f"- {self.link(x)}" for x in aff[:200]])
        return fm + body

    def render_index(self) -> str:
        g = self.g
        # no timestamp here: index.md only changes when the graph does
        fm = _frontmatter([("id", "index"), ("kind", "index"), ("source_commit", g.meta.get("source_commit"))])
        stats = g.stats()
        body = "# Code graph\n\n"
        body += f"Project: `{g.meta.get('project_root', '?')}` at commit `{g.meta.get('source_commit', '?')}`.\n"
        rec = g.meta.get("changes")
        if rec:
            body += f"\nChanges: {change_summary(rec)} - see [[changes]].\n"
        warn = incomplete(g)
        if warn:
            body += f"\n> [!warning] {warn}\n> `code-tograph-query status` lists the files.\n"
        if self.modules:
            body += self.section("Modules (folders)", [
                f"- {self.module_link(k)} - {len(m.functions)} functions"
                + (f" - **{changed_label(self.module_changes[k])}**" if k in self.module_changes else "")
                for k, m in self.modules.items()] + (
                ["", "Dependencies between them: `overview/Modules.canvas`."] if self.diagrams is not None else []))
        if self.diagrams is not None:
            body += (f"\nInteractive call-flow viewer: [{VIEWER}]({VIEWER}) "
                     "(opens in your browser; works offline).\n")
        if stats:
            rows = [f"| {k} | {v} |" for k, v in sorted(stats.items())]
            body += self.section("Contents", ["| kind | count |", "|---|---|"] + rows)
        entries = entry_points(g)
        body += self.section("Entry points", [f"- {self.link(i)}" for i in entries])
        nc = never_called(g)
        maybe = [f"- {self.link(i)}" for i, why in nc if why is None]
        implicit = [f"- {self.link(i)} ({why})" for i, why in nc if why is not None]
        body += self.section("Never called: possibly unused", maybe[:200] + (
            [f"- ... and {len(maybe) - 200} more"] if len(maybe) > 200 else []))
        body += self.section("Never called: called implicitly", implicit[:200])
        classes = sorted((n for n in g.nodes.values() if n.kind == "class"), key=lambda n: self.display(n).lower())
        body += self.section("Classes", [f"- {self.link(n.id)}" for n in classes])
        limits = g.meta.get("limits") or []
        body += self.section("Known limits", [f"- {x}" for x in limits])
        return fm + body


# ---------------------------------------------------------------------------
# reading existing notes


def _read_generated(path: Path) -> tuple[str | None, str] | None:
    """-> (id, user part) for a note we generated, else None."""
    try:
        text = path.read_text(encoding="utf-8-sig")  # -sig: an editor may add a BOM (U3)
    except (OSError, UnicodeDecodeError):
        return None
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 4)
    if end < 0:
        return None
    head = text[4:end].split("\n")
    if GENERATED not in head:
        return None
    nid = None
    for line in head:
        if line.startswith("id: "):
            v = line[4:]
            nid = json.loads(v) if v.startswith('"') else v
    i = text.find(MARKER)
    user = text[i + len(MARKER):] if i >= 0 else DEFAULT_USER
    return nid, user


def _has_user_content(user: str) -> bool:
    return user.strip() != DEFAULT_USER.strip()


OBSIDIAN_GRAPH = {
    "collapse-filter": False,
    "search": "-tag:#external",
    "showTags": False,
    "showAttachments": False,
    "hideUnresolved": True,
    "showOrphans": True,
    "collapse-color-groups": False,
    "colorGroups": [
        {"query": "path:code/cpp", "color": {"a": 1, "rgb": 5431473}},
        {"query": "path:code/glsl OR path:code/hlsl", "color": {"a": 1, "rgb": 14725458}},
        {"query": "path:formulas", "color": {"a": 1, "rgb": 11621088}},
        {"query": "path:code/external", "color": {"a": 1, "rgb": 9408399}},
    ],
    "collapse-display": False,
    "showArrow": True,
    "textFadeMultiplier": 0,
    "nodeSizeMultiplier": 1,
    "lineSizeMultiplier": 1,
    "collapse-forces": True,
}


def _write_if_changed(path: Path, text: str) -> bool:
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except (OSError, UnicodeDecodeError):
        pass
    write_atomic(path, text)  # graph.json cut short would break every query (U9)
    return True


def _to_orphaned(vault: Path, p: Path) -> None:
    """Move ``p`` into ``_orphaned/`` under a free name; a note we generated
    is marked as orphaned, any other file is moved as it is."""
    dest = vault / "_orphaned" / p.name
    k = 2
    while dest.exists():
        dest = vault / "_orphaned" / f"{p.stem} ~{k}{p.suffix}"
        k += 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        text = p.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        text = None
    if text is not None and GENERATED in text:
        with open(dest, "w", encoding="utf-8", newline="\n") as f:
            f.write(text.replace(GENERATED, ORPHANED, 1))
        p.unlink()
    else:
        p.replace(dest)


CANVAS_STATE = ".code_tograph/canvas.json"


def _sha(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _write_canvases(vault: Path, boards: dict[str, str], report: WriteReport) -> None:
    """Write overview boards, but never over a board the user has rearranged:
    a board is replaced only if it still has the exact content we last wrote."""
    state_path = vault / CANVAS_STATE
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    # boards from older versions (e.g. renamed ones): drop them if untouched
    for rel in [r for r in state if r not in boards]:
        p = vault / rel
        try:
            untouched = _sha(p.read_text(encoding="utf-8")) == state[rel]
        except (OSError, UnicodeDecodeError):
            untouched = not p.exists()
        if untouched:
            p.unlink(missing_ok=True)
            del state[rel]
    for rel, text in boards.items():
        p = vault / rel
        if p.exists():
            try:
                current = _sha(p.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                current = None
            if current != state.get(rel):
                report.canvases_kept += 1
                continue
        if _write_if_changed(p, text):
            report.canvases_written += 1
        state[rel] = _sha(text)
    _write_if_changed(state_path, json.dumps(state, indent=1, sort_keys=True) + "\n")


# changed notes first: Obsidian uses the first colour group that matches
CHANGED_GROUP = {"query": "tag:#changed", "color": {"a": 1, "rgb": 16733525}}


def _obsidian_graph_settings(path: Path) -> None:
    """Write Obsidian's Graph view settings once; afterwards only add the
    #changed colour group if missing (the user may have edited the rest)."""
    if not path.exists():
        cfg = dict(OBSIDIAN_GRAPH)
        cfg["colorGroups"] = [CHANGED_GROUP] + OBSIDIAN_GRAPH["colorGroups"]
        _write_if_changed(path, json.dumps(cfg, indent=2))
        return
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    groups = cfg.get("colorGroups")
    if isinstance(groups, list) and not any(isinstance(x, dict) and x.get("query") == CHANGED_GROUP["query"]
                                            for x in groups):
        cfg["colorGroups"] = [CHANGED_GROUP] + groups
        _write_if_changed(path, json.dumps(cfg, indent=2))


def write_vault(g: Graph, vault: Path | str, diagrams: DiagramOptions | None = None) -> WriteReport:
    vault = Path(vault)
    vault.mkdir(parents=True, exist_ok=True)
    report = WriteReport()

    # existing generated notes
    old_by_id: dict[str, tuple[Path, str]] = {}
    old_by_path: dict[str, tuple[str | None, str]] = {}
    for p in vault.rglob("*.md"):
        rel = p.relative_to(vault).as_posix()
        if rel.startswith((".obsidian/", "_orphaned/", ".")):
            continue
        info = _read_generated(p)
        if info is None:
            continue
        nid, user = info
        old_by_path[rel] = (nid, user)
        if nid is not None:
            old_by_id[nid] = (p, user)

    paths = note_paths(g)
    opts = diagrams or DiagramOptions()
    diag = Diagrams(g, paths, opts) if opts.enabled else None
    r = _Renderer(g, paths, diag)
    new: dict[str, tuple[str, str]] = {f"{p}.md": (nid, r.render(nid)) for nid, p in paths.items()}
    new["index.md"] = ("index", r.render_index())
    if g.meta.get("changes"):
        new["changes.md"] = ("changes", r.render_changes())
    for key in r.modules:
        new[f"modules/{module_note(key)}.md"] = (f"module:{key}", r.render_module(key))

    old_paths_lower = {k.lower() for k in old_by_path}
    for rel, (nid, text) in new.items():
        if rel.lower() not in old_paths_lower and (vault / rel).is_file():
            # a file we did not write (or cannot read) is in the way: keep it (U3)
            _to_orphaned(vault, vault / rel)
            report.orphaned += 1
        user = None
        if nid in old_by_id:
            user = old_by_id[nid][1]
        elif rel in old_by_path:
            user = old_by_path[rel][1]
        full = text + "\n" + MARKER + (user if user is not None else DEFAULT_USER)
        if _write_if_changed(vault / rel, full):
            report.written += 1
        else:
            report.unchanged += 1

    new_ids = {nid for nid, _ in new.values()}
    new_paths_lower = {k.lower() for k in new}
    for rel, (nid, user) in old_by_path.items():
        if rel.lower() in new_paths_lower:
            continue
        p = vault / rel
        if nid not in new_ids and _has_user_content(user):
            _to_orphaned(vault, p)
            report.orphaned += 1
        else:
            p.unlink()
            report.deleted += 1

    for top in MANAGED_DIRS:
        d = vault / top
        if d.is_dir():
            for sub, _, _ in sorted(os.walk(d), key=lambda t: -len(t[0])):
                if not os.listdir(sub):
                    os.rmdir(sub)

    if diag is not None:
        boards = diag.canvases()
        if len(r.modules) > 1:
            starts = [r.module_of[x] for x in entry_points(g) if x in r.module_of]
            boards["overview/Modules.canvas"] = modules_canvas(r.modules, starts, changed=r.module_changes)
        _write_canvases(vault, boards, report)
        _write_if_changed(vault / VIEWER, html_for_vault(g, paths, diag, vault))
    _write_if_changed(vault / "graph.json", g.to_json())
    _obsidian_graph_settings(vault / ".obsidian" / "graph.json")
    return report

