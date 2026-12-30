"""Ergonomic Agent-first CLI entrypoint for `rk` (`research-claims-kit v3`)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from .bind import check_docs_drift, run_audit, run_bind
from .blob import blob_add, blob_gc, blob_restore
from .claims import (
    compute_impact,
    create_claim,
    evaluate_all_claims,
    load_claims,
    render_and_write_indices,
    resolve_question,
    scan_paper_refs,
    supersede_claim,
)
from .config import atomic_write_text, find_repo_root, load_config
from .gate import run_check
from .hook import install_hook, remove_hook
from .provenance import BlindLockError, run_step_or_command
from .status import check_runs_status, format_dag_ascii


def _emit(payload: Any, *, as_json: bool, text: str) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(text)


def _refresh_indices(root: Path, cfg: Any) -> None:
    claims, _ = load_claims(root, cfg)
    rstat = check_runs_status(root, cfg)
    evals = evaluate_all_claims(root, cfg, claims, rstat)
    render_and_write_indices(root, cfg, claims, evals, rstat)


def _cmd_init(root: Path, args: argparse.Namespace) -> int:
    storage = args.storage
    rk_yaml = root / "rk.yaml"
    if not rk_yaml.exists() or args.force:
        atomic_write_text(
            rk_yaml,
            f"""# research-claims-kit v3 (`rk`) project configuration
project_scope: ""
out_of_scope: []

claims_dir: claims
runs_dir: runs
paper_dir: paper
generated_dir: paper/generated
storage: {storage}   # git_only (default for papers) | blob (large-data base repos)

excluded_paths:
  - work
source_paths:
  - exp
  - src
  - code
  - pipeline

# Optional repeatable single-step recipes (`rk run <step>`)
steps: {{}}

# Optional forward paper metric bindings (`rk bind` -> paper/generated/metrics.tex)
bindings: {{}}

# Optional preregistered completeness contract
expected_matrix: []
""",
        )
    (root / "claims").mkdir(parents=True, exist_ok=True)
    (root / "runs").mkdir(parents=True, exist_ok=True)

    # Copy AGENTS.rk.md & claim template if bundled in repo template dir
    pkg_root = Path(__file__).resolve().parents[2]
    tpl_dir = pkg_root / "template"
    if (tpl_dir / "AGENTS.rk.md").is_file() and (not (root / "AGENTS.rk.md").exists() or args.force):
        atomic_write_text(root / "AGENTS.rk.md", (tpl_dir / "AGENTS.rk.md").read_text(encoding="utf-8"))
    if (tpl_dir / "claims" / "_template.md").is_file() and (not (root / "claims" / "_template.md").exists() or args.force):
        atomic_write_text(root / "claims" / "_template.md", (tpl_dir / "claims" / "_template.md").read_text(encoding="utf-8"))

    gi = root / ".gitignore"
    gi_lines = gi.read_text(encoding="utf-8").splitlines() if gi.is_file() else []
    for entry in ("/.rk/blobs/", "/work/", "__pycache__/", "*.py[cod]"):
        if entry not in gi_lines:
            gi_lines.append(entry)
    atomic_write_text(gi, "\n".join(gi_lines) + "\n")

    cfg = load_config(root)
    _refresh_indices(root, cfg)

    hook_msg = ""
    if args.hook:
        hp = install_hook(root)
        hook_msg = f", hook installed at {hp}"

    _emit(
        {"ok": True, "root": str(root), "storage": storage, "hook": bool(args.hook)},
        as_json=args.json,
        text=f"Initialized rk v3 in {root} (storage={storage}{hook_msg}).",
    )
    return 0


def _cmd_run(root: Path, cfg: Any, args: argparse.Namespace) -> int:
    raw_cmd: list[str] = list(args.command or [])
    if raw_cmd and raw_cmd[0] == "--":
        raw_cmd = raw_cmd[1:]
    cmd_arg: list[str] | None = raw_cmd if raw_cmd else None
    try:
        manifest = run_step_or_command(
            root,
            cfg,
            run_id=args.run_id,
            cmd=cmd_arg,
            inputs=args.inputs or [],
            outputs=args.outputs or [],
            deps=args.deps or [],
            blind=args.blind,
            allow_retest=args.allow_retest,
            retest_reason=args.retest_reason or "",
            cascade=args.cascade,
            full_hash=args.full_hash,
        )
    except BlindLockError as exc:
        _emit({"ok": False, "error": str(exc)}, as_json=args.json, text=f"BLOCKED: {exc}")
        return 2
    except Exception as exc:
        _emit({"ok": False, "error": str(exc)}, as_json=args.json, text=f"ERROR: {exc}")
        return 1

    seal_s = "SEALED" if manifest["sealed"] else "UNSEALED (dirty/incomplete)"
    n_code = len(manifest.get("code_deps") or {})
    n_out = len(manifest.get("outputs") or {})
    summary = (
        f"[rk run] {manifest['run_id']}: exit={manifest['exit_code']} | {seal_s} | "
        f"wall={manifest['wall_s']}s | code_deps={n_code} | outputs={n_out} -> {cfg.runs_dir}/{manifest['run_id']}.manifest.json"
    )
    _emit(manifest, as_json=args.json, text=summary)
    return 0 if manifest["exit_code"] == 0 else int(manifest["exit_code"])


def _cmd_status(root: Path, cfg: Any, args: argparse.Namespace) -> int:
    statuses = check_runs_status(root, cfg, run_ids=args.ids or None, full_hash=args.full_hash)
    if args.dag:
        all_st = check_runs_status(root, cfg, full_hash=args.full_hash)
        txt = format_dag_ascii(all_st, args.ids or None)
        _emit({k: v.to_dict() for k, v in statuses.items()}, as_json=args.json, text=txt)
        return 0

    lines: list[str] = []
    any_bad = False
    for rid, st in statuses.items():
        if st.state != "fresh":
            any_bad = True
        reason_s = f" — {'; '.join(st.reasons)}" if st.reasons else ""
        lines.append(f"  {rid:28s} [{st.state:9s}]{reason_s}")
    if not lines:
        lines.append("  (no runs recorded yet; execute via `rk run <id> -- <cmd>`)")

    _emit(
        {
            "ok": not any_bad,
            "runs": {k: v.to_dict() for k, v in statuses.items()},
        },
        as_json=args.json,
        text="\n".join(lines),
    )
    return 1 if any_bad else 0


def _cmd_check(root: Path, cfg: Any, args: argparse.Namespace) -> int:
    rep = run_check(root, cfg, strict=args.strict, all_code=args.all_code, full_hash=args.full_hash)
    lines = [
        f"[rk check] passed={rep['passed']} | errors={rep['errors']} | warnings={rep['warnings']} | "
        f"claims={rep['n_claims']} | runs={rep['n_runs']} | ast_files={rep['n_ast_files_scanned']}"
    ]
    for f in rep["findings"]:
        tag = "ERR " if f["severity"] == "error" else "WARN"
        lines.append(f"  [{tag}] ({f['category']}) {f['target']}: {f['message']}")
    _emit(rep, as_json=args.json, text="\n".join(lines))
    return 0 if rep["passed"] else 1


def _cmd_index(root: Path, cfg: Any, args: argparse.Namespace) -> int:
    claims, _ = load_claims(root, cfg)
    rstat = check_runs_status(root, cfg, full_hash=args.full_hash)
    evals = evaluate_all_claims(root, cfg, claims, rstat)
    sp, fp = render_and_write_indices(root, cfg, claims, evals, rstat)
    _emit(
        {"ok": True, "short": str(sp), "full": str(fp), "claims": len(claims), "runs": len(rstat)},
        as_json=args.json,
        text=f"Updated {sp.name} and {fp.name} ({len(claims)} claims, {len(rstat)} runs).",
    )
    return 0


def _cmd_claim(root: Path, cfg: Any, args: argparse.Namespace) -> int:
    sub = args.claim_cmd
    if sub == "new":
        kind = args.kind_opt or args.kind_pos
        stmt = args.statement_opt or args.statement_pos
        if not kind or not stmt:
            print("ERROR: `rk claim new` requires KIND (D|C|Q) and STATEMENT.", file=sys.stderr)
            return 2
        try:
            cl = create_claim(
                root,
                cfg,
                kind=kind,
                statement=stmt,
                scope=args.scope or "",
                basis=args.basis,
                source=args.source or [],
                targets=args.target or [],
                depends_on=args.depends_on or [],
                evidence=args.evidence or [],
                runs=args.run or [],
                refs=args.ref or [],
                paper=args.paper,
                body=args.body or "",
                explicit_id=args.id,
            )
        except Exception as exc:
            _emit({"ok": False, "error": str(exc)}, as_json=args.json, text=f"ERROR: {exc}")
            return 1
        _refresh_indices(root, cfg)
        _emit(
            {"ok": True, "id": cl.id, "path": str(cl.path)},
            as_json=args.json,
            text=f"Created {cl.id} -> {cl.path.relative_to(root).as_posix()}",
        )
        return 0

    if sub == "show":
        claims, _ = load_claims(root, cfg)
        rstat = check_runs_status(root, cfg)
        evals = evaluate_all_claims(root, cfg, claims, rstat)
        paper_refs = scan_paper_refs(root, cfg)
        out_items: list[dict[str, Any]] = []
        lines: list[str] = []
        missing: list[str] = []
        for cid in args.ids:
            if cid not in claims:
                missing.append(cid)
                continue
            cl = claims[cid]
            ev = evals[cid]
            item = {
                "id": cl.id,
                "kind": cl.kind,
                "status": ev.status,
                "basis": cl.basis,
                "statement": cl.statement,
                "scope": cl.scope,
                "reasons": ev.reasons,
                "assumed_sources": ev.assumed_sources,
                "residual_sources": ev.residual_sources,
                "open_questions": ev.open_questions,
                "paper": cl.paper or paper_refs.get(cid, []),
            }
            out_items.append(item)
            lines.append(f"=== {cl.id} [{ev.status}] ===")
            lines.append(f"  statement: {cl.statement}")
            if cl.basis:
                lines.append(f"  basis    : {cl.basis}" + (f" ({', '.join(cl.source)})" if cl.source else ""))
            if cl.scope:
                lines.append(f"  scope    : {cl.scope}")
            if ev.reasons:
                lines.append(f"  reasons  : {'; '.join(ev.reasons)}")
            if ev.assumed_sources:
                lines.append(f"  assumed  : {', '.join(ev.assumed_sources)}")
            if ev.residual_sources:
                lines.append(f"  residual : {', '.join(ev.residual_sources)}")
        if missing:
            lines.append(f"NOT FOUND: {', '.join(missing)}")
        _emit({"items": out_items, "missing": missing}, as_json=args.json, text="\n".join(lines))
        return 1 if missing else 0

    if sub == "resolve":
        try:
            cl = resolve_question(
                root,
                cfg,
                args.q_id,
                args.status_opt or args.status_pos,
                resolved_by=args.by or [],
                evidence=args.evidence or [],
                note=args.note or "",
            )
        except Exception as exc:
            _emit({"ok": False, "error": str(exc)}, as_json=args.json, text=f"ERROR: {exc}")
            return 1
        _refresh_indices(root, cfg)
        _emit(
            {"ok": True, "id": cl.id, "status": cl.explicit_status},
            as_json=args.json,
            text=f"Updated {cl.id} -> status={cl.explicit_status}",
        )
        return 0

    if sub == "supersede":
        try:
            old_cl, new_cl, imp = supersede_claim(
                root,
                cfg,
                args.old_id,
                args.new_arg,
                scope=args.scope or "",
                basis=args.basis,
                depends_on=args.depends_on or [],
                evidence=args.evidence or [],
            )
        except Exception as exc:
            _emit({"ok": False, "error": str(exc)}, as_json=args.json, text=f"ERROR: {exc}")
            return 1
        _refresh_indices(root, cfg)
        txt = (
            f"Superseded {old_cl.id} -> {new_cl.id} ({new_cl.path.relative_to(root).as_posix()})\n"
            f"  direct downstream to migrate: {', '.join(imp['direct_downstream']) or '(none)'}"
        )
        _emit({"ok": True, "old_id": old_cl.id, "new_id": new_cl.id, "impact": imp}, as_json=args.json, text=txt)
        return 0

    if sub == "impact":
        claims, _ = load_claims(root, cfg)
        imp = compute_impact(root, cfg, claims, args.ids, max_depth=args.max_depth)
        lines = [
            f"Impact of {', '.join(imp['seeds'])}:",
            f"  direct downstream    : {', '.join(imp['direct_downstream']) or '(none)'}",
            f"  transitive downstream: {', '.join(imp['transitive_downstream']) or '(none)'}",
            f"  shared-run peers     : {', '.join(imp['shared_run_peers']) or '(none)'}",
            f"  cross-repo downstream: {', '.join(imp['cross_repo_downstream']) or '(none)'}",
        ]
        _emit(imp, as_json=args.json, text="\n".join(lines))
        return 0

    return 2


def _cmd_bind(root: Path, cfg: Any, args: argparse.Namespace) -> int:
    if args.check_doc:
        rep = check_docs_drift(root, cfg, [Path(x) for x in args.check_doc])
        lines = [f"[rk bind --check-doc] ok={rep['ok']} | checked={rep['checked_docs']} | issues={len(rep['issues'])}"]
        for iss in rep["issues"]:
            lines.append(f"  {iss['file']}:L{iss['line']} [{iss['kind']}] {iss['detail']}")
        _emit(rep, as_json=args.json, text="\n".join(lines))
        return 0 if rep["ok"] else 1

    rep = run_bind(root, cfg, strict=args.strict)
    lines = [
        f"[rk bind] ok={rep['ok']} | exported {rep['count']} macros -> {rep['tex_path']} & {rep['json_path']}"
    ]
    for e in rep["errors"]:
        lines.append(f"  [ERR] {e}")
    _emit(rep, as_json=args.json, text="\n".join(lines))
    return 0 if rep["ok"] else 1


def _cmd_audit(root: Path, cfg: Any, args: argparse.Namespace) -> int:
    rep = run_audit(
        root,
        cfg,
        claim_ids=args.ids or None,
        paper_only=args.paper,
        diff_ref=args.diff,
        all_funcs=args.all_funcs,
    )
    lines = [
        f"[rk audit] claims={len(rep['claims_audited'])} | runs={len(rep['runs_touched'])} | "
        f"uncovered_runs={len(rep['uncovered_runs'])} | code_files={len(rep['files'])}"
    ]
    if rep["uncovered_runs"]:
        lines.append(f"  uncovered runs: {', '.join(rep['uncovered_runs'])}")
    for fr in rep["files"]:
        lines.append(f"  {fr['file']} (funcs={fr['n_funcs']}, uncovered={fr['n_uncovered']})")
        if not args.summary:
            for fn in fr["uncovered"]:
                cstr = f" consts={fn['consts']}" if fn["consts"] else ""
                lines.append(f"    - L{fn['lineno']} {fn['func']}{cstr}")
    _emit(rep, as_json=args.json, text="\n".join(lines))
    return 0


def _cmd_blob(root: Path, cfg: Any, args: argparse.Namespace) -> int:
    if args.blob_cmd == "add":
        try:
            res = blob_add(root, cfg, args.path)
        except Exception as exc:
            _emit({"ok": False, "error": str(exc)}, as_json=args.json, text=f"ERROR: {exc}")
            return 1
        _emit(res, as_json=args.json, text=f"Stored blob -> {res['pointer']} ({res['size']/1e6:.2f} MB)")
        return 0
    if args.blob_cmd == "restore":
        res = blob_restore(root, cfg, args.paths or None)
        _emit(
            res,
            as_json=args.json,
            text=f"Restored {len(res['restored'])} item(s); missing={len(res['missing_blobs'])}",
        )
        return 0 if res["ok"] else 1
    if args.blob_cmd == "gc":
        res = blob_gc(root, cfg, dry_run=args.dry_run)
        mode = "DRY-RUN " if args.dry_run else ""
        _emit(
            res,
            as_json=args.json,
            text=f"[{mode}rk blob gc] removed={res['removed_blobs']} ({res['reclaimed_bytes']/1e6:.2f} MB), kept={res['kept_blobs']}",
        )
        return 0
    return 2


def _cmd_hook(root: Path, args: argparse.Namespace) -> int:
    if args.remove:
        ok = remove_hook(root)
        _emit({"ok": ok, "removed": ok}, as_json=args.json, text="Removed rk pre-commit hook." if ok else "No rk hook found.")
        return 0
    hp = install_hook(root)
    _emit({"ok": True, "path": str(hp)}, as_json=args.json, text=f"Installed rk pre-commit hook at {hp}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    root_common = argparse.ArgumentParser(add_help=False)
    root_common.add_argument("-C", "--root", default=None, help="Repository root directory")
    root_common.add_argument("--json", action="store_true", default=False, help="Emit machine-readable JSON output")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-C", "--root", default=argparse.SUPPRESS, help="Repository root directory")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")

    p = argparse.ArgumentParser(
        prog="rk",
        description="research-claims-kit v3: provenance-first research claims, falsification gates, and paper binding",
        parents=[root_common],
    )
    sub = p.add_subparsers(dest="subcmd", required=True)

    # init
    sp = sub.add_parser("init", parents=[common], help="Initialize rk v3 in a repository")
    sp.add_argument("--storage", choices=["git_only", "blob"], default="git_only")
    sp.add_argument("--hook", action="store_true", help="Also install managed git pre-commit hook")
    sp.add_argument("--force", action="store_true", help="Overwrite existing template files")

    # run
    sp = sub.add_parser("run", parents=[common], help="Execute an experiment with runtime provenance sealing")
    sp.add_argument("run_id", help="Run or step ID (matches rk.yaml steps or ad-hoc name)")
    sp.add_argument("--in", dest="inputs", action="append", default=[], help="Input file/dir path (repeatable)")
    sp.add_argument("--out", dest="outputs", action="append", default=[], help="Output file/dir path (repeatable)")
    sp.add_argument("--dep", dest="deps", action="append", default=[], help="Extra non-Python code dep (repeatable)")
    sp.add_argument("--blind", default=None, help="Blind split key guarded by out-of-repo atomic lock")
    sp.add_argument("--allow-retest", action="store_true", help="Explicitly authorize touching an already-used blind split")
    sp.add_argument("--retest-reason", default="", help="Mandatory reason when --allow-retest is used")
    sp.add_argument("--cascade", action="store_true", help="Explicitly rebuild stale upstream recipe steps first")
    sp.add_argument("--full-hash", action="store_true", help="Force full SHA-256 even on files > large_file_mb")
    sp.add_argument("command", nargs="*", help="Command to execute after `--` (optional if in rk.yaml steps)")

    # status
    sp = sub.add_parser("status", parents=[common], help="Lock-free staleness check and run dependency DAG")
    sp.add_argument("ids", nargs="*", help="Optional specific run IDs")
    sp.add_argument("--dag", action="store_true", help="Render ASCII dependency DAG (supports multiple IDs)")
    sp.add_argument("--full-hash", action="store_true")

    # check
    sp = sub.add_parser("check", parents=[common], help="Run claims, provenance, full-JSON sentinel/rank, and AST gates")
    sp.add_argument("--strict", action="store_true", help="Fail on warnings, unsealed runs, or open questions")
    sp.add_argument("--all-code", action="store_true", help="Scan all Python files in source_paths, not just imported code_deps")
    sp.add_argument("--full-hash", action="store_true")

    # index
    sp = sub.add_parser("index", parents=[common], help="Regenerate RESEARCH.md and RESEARCH_ALL.md")
    sp.add_argument("--full-hash", action="store_true")

    # claim
    sp_c = sub.add_parser("claim", parents=[common], help="Manage D-/C-/Q- claims")
    csub = sp_c.add_subparsers(dest="claim_cmd", required=True)

    c_new = csub.add_parser("new", parents=[common], help="Create a new D-, C-, or Q- claim")
    c_new.add_argument("kind_pos", nargs="?", default=None, help="D | C | Q")
    c_new.add_argument("statement_pos", nargs="?", default=None, help="One-sentence claim statement")
    c_new.add_argument("--kind", dest="kind_opt", default=None)
    c_new.add_argument("--statement", dest="statement_opt", default=None)
    c_new.add_argument("--id", default=None)
    c_new.add_argument("--basis", choices=["external", "empirical", "assumed"], default=None)
    c_new.add_argument("--source", action="append", default=[])
    c_new.add_argument("--target", action="append", default=[])
    c_new.add_argument("--scope", default="")
    c_new.add_argument("--depends-on", action="append", default=[])
    c_new.add_argument("--evidence", action="append", default=[])
    c_new.add_argument("--run", action="append", default=[])
    c_new.add_argument("--ref", action="append", default=[])
    c_new.add_argument("--paper", default=None)
    c_new.add_argument("--body", default="")

    c_show = csub.add_parser("show", parents=[common], help="Show one or more claims")
    c_show.add_argument("ids", nargs="+")

    c_res = csub.add_parser("resolve", parents=[common], help="Update a Q- question status")
    c_res.add_argument("q_id")
    c_res.add_argument("status_pos", nargs="?", default=None, choices=["open", "resolved", "residual_risk"])
    c_res.add_argument("--status", dest="status_opt", choices=["open", "resolved", "residual_risk"], default=None)
    c_res.add_argument("--by", "--resolved-by", dest="by", action="append", default=[])
    c_res.add_argument("--evidence", action="append", default=[])
    c_res.add_argument("--note", default="")

    c_sup = csub.add_parser("supersede", parents=[common], help="1-step supersede OLD_ID with a new statement or existing NEW_ID")
    c_sup.add_argument("old_id")
    c_sup.add_argument("new_arg", help="Either a brand-new statement string or an existing claim ID")
    c_sup.add_argument("--scope", default="")
    c_sup.add_argument("--basis", choices=["external", "empirical", "assumed"], default=None)
    c_sup.add_argument("--depends-on", action="append", default=[])
    c_sup.add_argument("--evidence", action="append", default=[])

    c_imp = csub.add_parser("impact", parents=[common], help="Compute downstream impact for one or more IDs")
    c_imp.add_argument("ids", nargs="+")
    c_imp.add_argument("--max-depth", type=int, default=10)

    # bind
    sp = sub.add_parser("bind", parents=[common], help="Export metrics.tex/json from sealed runs or check doc drift")
    sp.add_argument("--strict", action="store_true", help="Require all bound runs to be sealed")
    sp.add_argument("--check-doc", nargs="+", default=None, help="Check document files for retired IDs or lingering old numbers")

    # audit
    sp = sub.add_parser("audit", parents=[common], help="Extract real imported functions & constants backing claims")
    sp.add_argument("ids", nargs="*")
    sp.add_argument("--paper", action="store_true")
    sp.add_argument("--diff", default=None, help="Restrict to files changed since git REF")
    sp.add_argument("--summary", action="store_true")
    sp.add_argument("--all-funcs", action="store_true")

    # blob
    sp_b = sub.add_parser("blob", parents=[common], help="Optional large-file content-addressed store (with small-file guard & GC)")
    bsub = sp_b.add_subparsers(dest="blob_cmd", required=True)
    b_add = bsub.add_parser("add", parents=[common], help="Store large file/dir and create .rkblob pointer")
    b_add.add_argument("path")
    b_res = bsub.add_parser("restore", parents=[common], help="Restore workspace files from .rkblob pointers")
    b_res.add_argument("paths", nargs="*")
    b_gc = bsub.add_parser("gc", parents=[common], help="Reclaim unreferenced blobs")
    b_gc.add_argument("--dry-run", action="store_true")

    # hook
    sp = sub.add_parser("hook", parents=[common], help="Install or remove managed git pre-commit hook")
    sp.add_argument("--remove", action="store_true")

    return p


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    passthrough: list[str] = []
    if "--" in raw_argv:
        split_idx = raw_argv.index("--")
        parse_argv = raw_argv[:split_idx]
        passthrough = raw_argv[split_idx + 1 :]
    else:
        parse_argv = raw_argv

    parser = build_parser()
    args = parser.parse_args(parse_argv)
    if passthrough:
        existing = list(getattr(args, "command", None) or [])
        args.command = existing + passthrough
    if not hasattr(args, "json"):
        args.json = False
    if not hasattr(args, "root"):
        args.root = None
    root = find_repo_root(args.root)

    if args.subcmd == "init":
        return _cmd_init(root, args)
    if args.subcmd == "hook":
        return _cmd_hook(root, args)

    cfg = load_config(root)
    if args.subcmd == "run":
        return _cmd_run(root, cfg, args)
    if args.subcmd == "status":
        return _cmd_status(root, cfg, args)
    if args.subcmd == "check":
        return _cmd_check(root, cfg, args)
    if args.subcmd == "index":
        return _cmd_index(root, cfg, args)
    if args.subcmd == "claim":
        return _cmd_claim(root, cfg, args)
    if args.subcmd == "bind":
        return _cmd_bind(root, cfg, args)
    if args.subcmd == "audit":
        return _cmd_audit(root, cfg, args)
    if args.subcmd == "blob":
        return _cmd_blob(root, cfg, args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
