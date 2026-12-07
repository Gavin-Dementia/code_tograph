"""CLI entry point: code-tograph (or python -m code_tograph) --build-dir <dir> --vault <dir>

Settings can also come from .code_tograph.toml (see code_tograph/config.py): given
with --config, or found in the current directory or a parent. Arguments on
the command line override it.

Exit codes: 0 vault written, 2 bad input (no compile_commands.json, bad
root), 3 extraction produced nothing usable, 4 vault could not be written,
5 vault written but @math tags have errors (e.g. a slug defined twice).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from .config import find_config, load_config
from .cpp_extract import DEFAULT_EXCLUDE, EXTERNALS_MODES, ExtractOptions, extract
from .glsl_extract import GlslOptions, extract_glsl, link_shader_loads
from .math_tags import apply_math_tags
from .vault_writer import write_vault

KNOWN_LIMITS = [
    "Calls through function pointers / std::function are not resolved; lambdas show where they are registered.",
    "Virtual calls point at the declared method, not every override.",
    "Calls produced by macros are attributed to the expansion site.",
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


def default_root(build_dir: Path) -> Path:
    top = _git(build_dir, "rev-parse", "--show-toplevel")
    return Path(top) if top else build_dir.parent


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="code-tograph", description=__doc__.split("\n")[0])
    p.add_argument("--config", type=Path, help="settings file (default: nearest .code_tograph.toml)")
    p.add_argument("--build-dir", type=Path, help="dir containing compile_commands.json")
    p.add_argument("--vault", type=Path, help="output Obsidian vault folder")
    p.add_argument("--root", type=Path, help="target project root (default: git top-level of --build-dir)")
    p.add_argument("--glsl", action="append", default=[], help="GLSL source dir, repeatable (also the #include search path)")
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
    p.add_argument("--graph-only", type=Path, metavar="FILE", help="write graph.json to FILE and skip the vault")
    p.add_argument("--warn-only", action="store_true",
                   help="always exit 0 (failures become warnings); used when run on every build")
    return p


def apply_config(args: argparse.Namespace) -> str | None:
    """Fill unset arguments from .code_tograph.toml. Returns an error or None."""
    path = args.config
    if path is None and (args.build_dir is None or args.vault is None):
        path = find_config(Path.cwd())
    if path is not None:
        try:
            cfg = load_config(path)
        except (OSError, ValueError) as e:
            return str(e)
        args.build_dir = args.build_dir or cfg.build_dir
        args.vault = args.vault or cfg.vault
        args.root = args.root or cfg.root
        args.glsl = args.glsl or [str(x) for x in cfg.glsl]
        args.only = args.only or cfg.only
        args.externals = args.externals or cfg.externals
        args.exclude = args.exclude or cfg.exclude
        args.extra_arg = args.extra_arg or cfg.extra_args
        args.jobs = args.jobs or cfg.jobs
    args.externals = args.externals or "vulkan"
    if args.build_dir is None or args.vault is None:
        return "--build-dir and --vault are required (or a .code_tograph.toml)"
    return None


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    err = apply_config(args)
    if err:
        print(f"code_tograph: {err}", file=sys.stderr)
        rc = 2
    else:
        rc = run(args)
    if rc and args.warn_only:
        print(f"code_tograph: warning: vault not updated (exit code {rc}); the build itself is fine",
              file=sys.stderr)
        return 0
    return rc


def run(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    build_dir = args.build_dir.resolve()
    root = (args.root or default_root(build_dir)).resolve()
    if not root.is_dir():
        print(f"code_tograph: project root {root} is not a directory", file=sys.stderr)
        return 2
    opts = ExtractOptions(root=root, exclude=tuple(args.exclude or DEFAULT_EXCLUDE),
                          externals=args.externals, only=args.only,
                          extra_args=args.extra_arg)
    cache = None if args.no_cache else args.vault.resolve() / ".code_tograph" / "cache"
    try:
        graph, report = extract(build_dir, opts, jobs=args.jobs, cache_dir=cache,
                                low_priority=not args.normal_priority)
    except FileNotFoundError as e:
        print(f"code_tograph: {e}", file=sys.stderr)
        return 2

    for f in report.failed:
        print(f"code_tograph: libclang could not load {f}", file=sys.stderr)
    for f, errs in report.errors.items():
        print(f"code_tograph: {f}: {len(errs)} error(s)", file=sys.stderr)
        for e in errs[:5]:
            print(f"    {e}", file=sys.stderr)
        if len(errs) > 5:
            print(f"    ... {len(errs) - 5} more", file=sys.stderr)
    total = report.parsed + report.cached
    if total == 0 or (report.failed and len(report.failed) == total):
        print("code_tograph: no translation unit could be parsed (check --root / --only)", file=sys.stderr)
        return 3

    if args.glsl:
        sgraph, sreport = extract_glsl(GlslOptions(root=root, dirs=[Path(d) for d in args.glsl],
                                                   externals=args.externals))
        graph.merge(sgraph)
        for f, lines in sreport.parse_errors.items():
            print(f"code_tograph: {f}: recovered from parse errors at lines "
                  f"{', '.join(map(str, lines))} (check its notes)", file=sys.stderr)
        for f, names in sreport.missed_functions.items():
            print(f"code_tograph: {f}: functions not extracted: {', '.join(names)}", file=sys.stderr)
        for inc in sreport.unresolved_includes:
            print(f"code_tograph: unresolved {inc}", file=sys.stderr)
        for literal, where in link_shader_loads(graph):
            print(f"code_tograph: {where}: \"{literal}\" matches no shader file", file=sys.stderr)
    else:
        n = len(link_shader_loads(graph))  # drops the unresolvable spv: placeholders
        if n:
            print(f"code_tograph: {n} .spv references not linked (no --glsl)", file=sys.stderr)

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
        "limits": KNOWN_LIMITS,
    })

    try:
        if args.graph_only:
            args.graph_only.parent.mkdir(parents=True, exist_ok=True)
            args.graph_only.write_text(graph.to_json(), encoding="utf-8")
            wrote = ""
        else:
            w = write_vault(graph, args.vault)
            wrote = f", notes: {w.written} written / {w.unchanged} unchanged / {w.deleted} deleted / {w.orphaned} orphaned"
    except OSError as e:
        print(f"code_tograph: writing output failed: {e}", file=sys.stderr)
        return 4

    s = graph.stats()
    print(f"{s.get('function', 0)} functions, {s.get('lambda', 0)} lambdas, {s.get('edge:calls', 0)} calls, "
          f"{s.get('class', 0)} classes, {s.get('shader', 0)} shaders, {math.formulas} formulas, "
          f"{report.parsed} TUs parsed / {report.cached} cached, "
          f"{len(report.errors)} TUs with errors{wrote} ({time.monotonic() - t0:.1f}s)")
    return 5 if math.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
