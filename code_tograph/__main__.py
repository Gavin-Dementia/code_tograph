"""CLI entry point: code-tograph (or python -m code_tograph) --build-dir <dir> --vault <dir>

Settings can also come from .code_tograph.toml (see code_tograph/config.py): given
with --config, or found in the current directory or a parent. Arguments on
the command line override it.

Exit codes: 0 vault written, 2 bad input (no compile_commands.json, bad
root), 3 extraction produced nothing usable, 4 vault could not be written,
5 vault written but @math tags have errors (e.g. a slug defined twice),
6 vault written but more than half of the C++ files had parse errors.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from .analysis import incomplete
from .config import find_config, load_config
from .cpp_extract import DEFAULT_EXCLUDE, EXTERNALS_MODES, ExtractOptions, extract
from .glsl_extract import GlslOptions, extract_glsl, link_shader_loads
from .math_tags import apply_math_tags
from .diagrams import DiagramOptions
from .dispatch import apply_dispatch
from .fileio import write_atomic
from .freshness import snapshot
from .model import Graph
from .vault_writer import write_vault
from .changes import add_body_hashes, build_changes, git_changes, refresh_git_record, summary as change_summary

KNOWN_LIMITS = [
    "Calls through function pointers / std::function are not resolved; lambdas show where they are registered "
    "(a [[dispatch]] rule in .code_tograph.toml adds inferred 'may run' edges).",
    "Virtual calls point at the declared method, not every override.",
    "Calls produced by macros are attributed to the expansion site.",
    "Calls in a template that depend on its type have no target; `status` counts them.",
]


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def source_commit(root: Path) -> str | None:
    head = _git(root, "rev-parse", "--short", "HEAD")
    if head is None:
        return None
    dirty = _git(root, "status", "--porcelain", "--untracked-files=no")
    return head + ("-dirty" if dirty else "")


def _rel(root: Path, p: Path) -> str:
    try:
        return p.resolve().relative_to(root).as_posix()
    except ValueError:
        return p.resolve().as_posix()


def default_root(build_dir: Path) -> Path:
    top = _git(build_dir, "rev-parse", "--show-toplevel")
    return Path(top) if top else build_dir.parent


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="code-tograph", description=__doc__.split("\n")[0])
    p.add_argument("--config", type=Path, help="settings file (default: nearest .code_tograph.toml)")
    p.add_argument("--build-dir", type=Path, help="dir containing compile_commands.json")
    p.add_argument("--vault", type=Path, help="output Obsidian vault folder")
    p.add_argument("--root", type=Path, help="target project root (default: git top-level of --build-dir)")
    p.add_argument("--shaders", "--glsl", dest="glsl", action="append", default=[],
                   help="GLSL / HLSL source dir, repeatable (also the #include search path)")
    p.add_argument("--shader-path", action="append", default=[], metavar="PREFIX=DIR",
                   help="folder behind a virtual #include path, repeatable (e.g. /Engine=C:/UE/Engine/Shaders)")
    p.add_argument("--externals", choices=EXTERNALS_MODES, default=None,
                   help="which calls leaving the project become nodes (default: vulkan)")
    p.add_argument("--exclude", action="append", default=None,
                   help=f"dir name to skip, repeatable (default: {', '.join(DEFAULT_EXCLUDE)})")
    p.add_argument("--only", action="append", default=[],
                   help="project-relative path prefix to restrict to, repeatable (e.g. src/vulkan/frame)")
    p.add_argument("--extra-arg", action="append", default=[],
                   help="extra compiler argument for every TU, repeatable (e.g. -DSOME_MACRO)")
    p.add_argument("--jobs", "-j", type=int, default=None, help="parallel parse workers (default: half the logical cores)")
    p.add_argument("--normal-priority", action="store_true",
                   help="run parse workers at normal priority (default: below normal)")
    p.add_argument("--no-cache", action="store_true", help="re-parse every translation unit")
    p.add_argument("--diagrams", action=argparse.BooleanOptionalAction, default=None,
                   help="Mermaid flowcharts in notes and overview/ canvases (default: on)")
    p.add_argument("--show-trivial", dest="hide_trivial", action="store_false", default=None,
                   help="draw getters and other trivial functions in the flowcharts too")
    p.add_argument("--changes-since", metavar="REF", default=None,
                   help="mark functions changed since this git ref (default: since the previous build)")
    p.add_argument("--module-depth", type=int, default=None,
                   help="folder levels per module, after src/ or include/ (default: 2)")
    p.add_argument("--graph-only", type=Path, metavar="FILE", help="write graph.json to FILE and skip the vault")
    p.add_argument("--all-errors", action="store_true", help="print every C++ parse error, not the first 20")
    p.add_argument("--warn-only", action="store_true",
                   help="always exit 0 (failures become warnings); used when run on every build")
    return p


def _print_errors(errors: dict[str, list[str]], limit: int | None = 20) -> None:
    """Each error once: one in a header comes back in every file including it."""
    files: dict[str, list[str]] = {}
    for f, errs in errors.items():
        for e in dict.fromkeys(errs):
            files.setdefault(e, []).append(f)
    if not files:
        return
    print(f"code_tograph: {len(files)} different error{'s' if len(files) > 1 else ''} in {len(errors)} "
          f"file{'s' if len(errors) > 1 else ''}:", file=sys.stderr)
    for e, fs in sorted(files.items(), key=lambda x: -len(x[1]))[:limit]:
        print(f"    {e}  [{fs[0] if len(fs) == 1 else f'{len(fs)} files'}]", file=sys.stderr)
    if limit is not None and len(files) > limit:
        print(f"    ... {len(files) - limit} more; --all-errors prints them", file=sys.stderr)


def apply_config(args: argparse.Namespace) -> str | None:
    """Fill unset arguments from .code_tograph.toml. Returns an error or None."""
    bad = [x for x in args.shader_path if "=" not in x]
    if bad:
        return f"--shader-path {bad[0]}: expected PREFIX=DIR, e.g. /Engine=C:/UE/Engine/Shaders"
    args.shader_paths = {k: Path(v) for k, v in (x.split("=", 1) for x in args.shader_path)}
    path = args.config
    if path is None and (args.build_dir is None or args.vault is None):
        path = find_config(Path.cwd())
    if path is not None:
        try:
            cfg = load_config(path)
        except (OSError, ValueError) as e:
            return str(e)
        for w in cfg.warnings:
            print(f"code_tograph: warning: {w}", file=sys.stderr)
        args.build_dir = args.build_dir or cfg.build_dir
        args.vault = args.vault or cfg.vault
        args.root = args.root or cfg.root
        args.glsl = args.glsl or [str(x) for x in cfg.glsl]
        args.shader_paths = {**cfg.shader_paths, **args.shader_paths}
        args.only = args.only or cfg.only
        args.externals = args.externals or cfg.externals
        args.exclude = args.exclude or cfg.exclude
        args.extra_arg = args.extra_arg or cfg.extra_args
        args.jobs = args.jobs or cfg.jobs
        if args.diagrams is None:
            args.diagrams = cfg.diagrams
        if args.hide_trivial is None:
            args.hide_trivial = cfg.hide_trivial
        args.dispatch = cfg.dispatch
        args.entry_points = cfg.entry_points
        args.changes_since = args.changes_since or cfg.changes_since
        args.module_depth = args.module_depth or cfg.module_depth
    args.externals = args.externals or "vulkan"
    if args.build_dir is None or args.vault is None:
        return "--build-dir and --vault are required (or a .code_tograph.toml; `code-tograph init` suggests one)"
    return None


def serve(argv: list[str]) -> int:
    """Serve the vault on 127.0.0.1 so a browser (or a browser tool that
    cannot open file:// URLs) can load code_tograph.html."""
    import functools
    import http.server

    p = argparse.ArgumentParser(prog="code-tograph serve", description=serve.__doc__.split("\n")[0])
    p.add_argument("--vault", type=Path, help="vault folder (default: from .code_tograph.toml)")
    p.add_argument("--port", type=int, default=8765)
    args = p.parse_args(argv)
    vault = args.vault
    if vault is None:
        cfg = find_config(Path.cwd())
        if cfg is None:
            print("code_tograph: give --vault or run inside a project with .code_tograph.toml", file=sys.stderr)
            return 2
        try:
            vault = load_config(cfg).vault
        except (OSError, ValueError) as e:
            print(f"code_tograph: {e}", file=sys.stderr)
            return 2
    if not (vault / "code_tograph.html").is_file():
        print(f"code_tograph: {vault / 'code_tograph.html'} not found; run code-tograph first", file=sys.stderr)
        return 2
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(vault))
    with http.server.ThreadingHTTPServer(("127.0.0.1", args.port), handler) as httpd:
        print(f"viewer: http://127.0.0.1:{httpd.server_address[1]}/code_tograph.html  (Ctrl+C to stop)", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["init"]:
        from .init_cmd import main as init_main
        return init_main(argv[1:])
    if argv[:1] == ["serve"]:
        return serve(argv[1:])
    args = build_parser().parse_args(argv)
    err = apply_config(args)
    if err:
        print(f"code_tograph: {err}", file=sys.stderr)
        rc = 2
    else:
        rc = run(args)
    if rc and args.warn_only:
        what = "vault written, with the problems above" if rc in (5, 6) else "vault not updated"
        print(f"code_tograph: warning: {what} (exit code {rc}); the build itself is fine",
              file=sys.stderr)
        return 0
    return rc


def _changes(args: argparse.Namespace, graph: Graph, root: Path) -> dict | None:
    """The change record for this build: since a git ref if asked, else
    since the previous graph (None on the first build)."""
    since = getattr(args, "changes_since", None)
    if since:
        try:
            return git_changes(graph, root, since)
        except ValueError as e:
            print(f"code_tograph: warning: {e}; comparing with the previous build instead", file=sys.stderr)
    prev = args.graph_only if args.graph_only else Path(args.vault) / "graph.json"
    try:
        old = Graph.from_json(prev.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    old_rec = old.meta.get("changes") or {}
    rec = build_changes(old, graph)
    if rec is not None and rec is old.meta.get("changes") and rec.get("mode") == "git":
        rec = refresh_git_record(rec, graph, root)  # kept: redo it, the work tree or this version may differ
    elif rec is not None and old_rec.get("mode") == "git":
        # documented, but rarely read first (U4)
        print(f"changes: replaced the record since {old_rec.get('ref') or old_rec.get('base')} with the "
              "changes of this build; set changes_since in .code_tograph.toml to keep it")
    return rec


def run(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    build_dir = args.build_dir.resolve()  # or the file listing the compile commands
    commands = build_dir if build_dir.is_file() else build_dir / "compile_commands.json"
    root = (args.root or default_root(commands.parent)).resolve()
    if not root.is_dir():
        print(f"code_tograph: project root {root} is not a directory", file=sys.stderr)
        return 2
    opts = ExtractOptions(root=root, exclude=tuple(args.exclude or DEFAULT_EXCLUDE),
                          externals=args.externals, only=args.only,
                          extra_args=args.extra_arg, build_dir=commands.parent)
    cache = None if args.no_cache else args.vault.resolve() / ".code_tograph" / "cache"
    try:
        graph, report = extract(build_dir, opts, jobs=args.jobs, cache_dir=cache,
                                low_priority=not args.normal_priority)
    except FileNotFoundError as e:
        print(f"code_tograph: {e}", file=sys.stderr)
        print("code_tograph: `code-tograph init` lists the build directories and how to enable it",
              file=sys.stderr)
        return 2

    for w in report.warnings:
        print(f"code_tograph: warning: {w}", file=sys.stderr)
    for f in report.failed:
        print(f"code_tograph: libclang could not load {f}", file=sys.stderr)
    _print_errors(report.errors, None if args.all_errors else 20)
    total = report.parsed + report.cached
    if total == 0 or (report.failed and len(report.failed) == total):
        print("code_tograph: no translation unit could be parsed (check --root / --only)", file=sys.stderr)
        return 3

    inputs = set(report.inputs) | {str(commands)}
    if args.glsl:
        sgraph, sreport = extract_glsl(GlslOptions(root=root, dirs=[Path(d) for d in args.glsl],
                                                   externals=args.externals, paths=args.shader_paths))
        graph.merge(sgraph)
        inputs |= set(sreport.paths)
        for f, lines in sreport.parse_errors.items():
            print(f"code_tograph: {f}: {graph.nodes[f'shader:{f}'].attrs['lang'].upper()} the parser does not understand at line"
                  f"{'s' if len(lines) > 1 else ''} {', '.join(map(str, lines))}; "
                  "calls on those lines may be missing", file=sys.stderr)
        for f, names in sreport.missed_functions.items():
            print(f"code_tograph: {f}: functions not extracted: {', '.join(names)}", file=sys.stderr)
        for inc in sreport.unresolved_includes:
            print(f"code_tograph: unresolved {inc}", file=sys.stderr)
        for head, count in sorted(sreport.unmapped.items()):
            print(f"code_tograph: {count} #include{'s' if count > 1 else ''} of \"{head}/...\" not followed; to follow them, "
                  f"name its folder: shader_paths = {{ \"{head}\" = \"<folder>\" }}", file=sys.stderr)
        for literal, where, could_be in link_shader_loads(graph, args.shader_paths, root):
            what = f"could be any of {', '.join(could_be[:4])}{', ...' if len(could_be) > 4 else ''}" if could_be \
                else "matches no shader file"
            print(f"code_tograph: {where}: \"{literal}\" {what}", file=sys.stderr)
    else:
        n = len(link_shader_loads(graph))  # drops the unresolvable spv: placeholders
        if n:
            print(f"code_tograph: {n} compiled shader names not linked (no --shaders)", file=sys.stderr)

    disp = apply_dispatch(graph, getattr(args, "dispatch", None) or [])
    for w in disp.warnings:
        print(f"code_tograph: warning: {w}", file=sys.stderr)

    math = apply_math_tags(graph, root)
    for e in math.errors:
        print(f"code_tograph: error: {e}", file=sys.stderr)
    for w in math.warnings:
        print(f"code_tograph: warning: {w}", file=sys.stderr)
    graph.finalize()

    graph.meta.update({
        "project_root": root.as_posix(),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_commit": source_commit(root),
        # what "code-tograph-query status" compares against (see freshness.py)
        "inputs": snapshot(root, inputs),
        "glsl_dirs": sorted(_rel(root, Path(d)) for d in args.glsl),
        "entry_points": list(getattr(args, "entry_points", None) or []),
        "externals": args.externals,  # which library calls were recorded
        "module_depth": getattr(args, "module_depth", None) or 2,
        "limits": KNOWN_LIMITS,
        # so that answers can say what the graph is missing (analysis.incomplete)
        "parse": {"tus": total, "errors": {f: errs[0] for f, errs in sorted(report.errors.items())}},
        "unresolved_calls": report.unresolved,
    })
    add_body_hashes(graph, root)
    changes = _changes(args, graph, root)
    if changes is not None:
        graph.meta["changes"] = changes

    try:
        if args.graph_only:
            write_atomic(args.graph_only, graph.to_json())
            wrote = ""
        else:
            opts = DiagramOptions(enabled=args.diagrams is not False,
                                  hide_trivial=args.hide_trivial is not False)
            w = write_vault(graph, args.vault, diagrams=opts)
            wrote = f", notes: {w.written} written / {w.unchanged} unchanged / {w.deleted} deleted / {w.orphaned} orphaned" + (
                f", {w.canvases_kept} edited canvases kept" if w.canvases_kept else "") + (
                f", viewer: {Path(args.vault) / 'code_tograph.html'}" if opts.enabled else "")
    except OSError as e:
        print(f"code_tograph: writing output failed: {e}", file=sys.stderr)
        return 4

    s = graph.stats()
    print(f"{s.get('function', 0)} functions, {s.get('lambda', 0)} lambdas, {s.get('edge:calls', 0)} calls, "
          f"{s.get('class', 0)} classes, {s.get('shader', 0)} shaders, {math.formulas} formulas, "
          f"{report.parsed} TUs parsed / {report.cached} cached, "
          f"{len(report.errors)} TUs with errors{wrote} ({time.monotonic() - t0:.1f}s)")
    if changes is not None:
        print(f"changes: {change_summary(changes)}")
    if len(report.errors) * 2 > total:
        print(f"code_tograph: error: {incomplete(graph)}; fix the errors above, then build again", file=sys.stderr)
        return 6
    return 5 if math.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
