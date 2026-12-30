"""Falsification gates (`rk check`): graph integrity, full-JSON sentinel/rank audit, and zero-config AST scanner."""
from __future__ import annotations

import ast
import dataclasses
import fnmatch
import json
import re
from pathlib import Path
from typing import Any

from .claims import (
    COMMIT_RE,
    ID_RE,
    VALID_D_BASIS,
    VALID_DC_EXPLICIT_STATUS,
    VALID_Q_STATUS,
    XREPO_ID_RE,
    Claim,
    EvalState,
    evaluate_all_claims,
    load_claims,
    resolve_json_key,
    scan_paper_refs,
    split_metric_spec,
)
from .config import RKConfig, rel_posix
from .provenance import load_all_manifests, read_blind_ledger_counts
from .status import RunStatus, check_runs_status

RANK_CLAIM_RE = re.compile(r"(?:#1\b|排名第一|居\s*#?1|第一名|最优|全组最佳|rank\s*1\b|beats\s+all)", re.I)
LOWER_IS_BETTER_RE = re.compile(
    r"(?:cost|loss|err|error|mae|rmse|mse|r1u|r2|risk|miss|fail|latency|wall|ms|sec|time|gap|drift|viol)",
    re.I,
)
ALLOW_RE = re.compile(r"#\s*rk:\s*allow\(([^)]+)\)")


@dataclasses.dataclass
class Finding:
    severity: str  # "error" | "warning"
    category: str  # "claims" | "provenance" | "json_gate" | "rank_gate" | "ast_gate" | "matrix"
    target: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "severity": self.severity,
            "category": self.category,
            "target": self.target,
            "message": self.message,
        }


# ---------------------------------------------------------------------------
# 1. Zero-Config AST Anti-Silent Scanner
# ---------------------------------------------------------------------------

def _line_allowed(lines: list[str], lineno: int, rule_id: str) -> bool:
    for ln in (lineno, lineno - 1):
        if 1 <= ln <= len(lines):
            m = ALLOW_RE.search(lines[ln - 1])
            if m:
                allowed = {x.strip() for x in m.group(1).split(",")}
                if rule_id in allowed or "*" in allowed:
                    return True
    return False


def _handler_has_counter_or_log(body: list[ast.stmt]) -> bool:
    for node in ast.walk(ast.Module(body=body, type_ignores=[])):
        if isinstance(node, ast.AugAssign):
            return True
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
            if name in ("append", "add", "warning", "error", "exception", "info", "print", "warn"):
                return True
    return False


def _is_fig_script(rel: str, globs: list[str]) -> bool:
    for g in globs:
        if fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(Path(rel).name, g):
            return True
    return False


def scan_python_file_ast(root: Path, fp: Path, cfg: RKConfig) -> list[Finding]:
    rel = rel_posix(fp, root)
    arules = cfg.ast_rules or {}
    enabled = set(arules.get("enabled") or [])
    truth_syms = set(arules.get("truth_symbols") or [])
    fig_globs = list(arules.get("fig_script_globs") or [])

    try:
        src = fp.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
    except SyntaxError as exc:
        return [Finding("error", "ast_gate", rel, f"Python syntax error at line {exc.lineno}: {exc.msg}")]
    except Exception as exc:
        return [Finding("error", "ast_gate", rel, f"Failed to read/parse {rel}: {exc}")]

    lines = src.splitlines()
    findings: list[Finding] = []
    is_fig = _is_fig_script(rel, fig_globs)

    for node in ast.walk(tree):
        # Rule 1 & 2: silent-except-pass & silent-except-continue
        if isinstance(node, ast.ExceptHandler):
            is_broad = node.type is None or (
                isinstance(node.type, ast.Name) and node.type.id in ("Exception", "BaseException")
            )
            if is_broad and len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                if "silent-except-pass" in enabled and not _line_allowed(lines, node.lineno, "silent-except-pass"):
                    findings.append(
                        Finding("warning", "ast_gate", f"{rel}:L{node.lineno}", "silent `except Exception: pass`")
                    )
            if is_broad and any(isinstance(s, ast.Continue) for s in node.body):
                if (
                    "silent-except-continue" in enabled
                    and not _handler_has_counter_or_log(node.body)
                    and not _line_allowed(lines, node.lineno, "silent-except-continue")
                ):
                    findings.append(
                        Finding(
                            "warning",
                            "ast_gate",
                            f"{rel}:L{node.lineno}",
                            "silent `except Exception: continue` without failure counter or logging",
                        )
                    )
            # Rule 4a: truth-fallback inside except block
            if "truth-fallback" in enabled and truth_syms:
                for sub in ast.walk(node):
                    sym = sub.attr if isinstance(sub, ast.Attribute) else (sub.id if isinstance(sub, ast.Name) else None)
                    if sym in truth_syms and not _line_allowed(lines, getattr(sub, "lineno", node.lineno), "truth-fallback"):
                        findings.append(
                            Finding(
                                "error",
                                "ast_gate",
                                f"{rel}:L{getattr(sub, 'lineno', node.lineno)}",
                                f"truth fallback `{sym}` inside except handler",
                            )
                        )
                        break

        # Rule 4b: truth-fallback in ternary `x if cond else ...V_true`
        if isinstance(node, ast.IfExp) and "truth-fallback" in enabled and truth_syms:
            for sub in ast.walk(node.orelse):
                sym = sub.attr if isinstance(sub, ast.Attribute) else (sub.id if isinstance(sub, ast.Name) else None)
                if sym in truth_syms and not _line_allowed(lines, node.lineno, "truth-fallback"):
                    findings.append(
                        Finding(
                            "error",
                            "ast_gate",
                            f"{rel}:L{node.lineno}",
                            f"truth fallback `{sym}` in ternary else-branch",
                        )
                    )
                    break

        # Rule 3: sigsegv-swallow (`returncode in (-11, 139)` or `returncode == -11/139`)
        if isinstance(node, ast.Compare) and "sigsegv-swallow" in enabled:
            left_txt = ast.unparse(node.left) if hasattr(ast, "unparse") else ""
            if "returncode" in left_txt:
                consts: set[int] = set()
                for comp in node.comparators:
                    for sub in ast.walk(comp):
                        if isinstance(sub, ast.Constant) and isinstance(sub.value, int):
                            consts.add(sub.value)
                        elif (
                            isinstance(sub, ast.UnaryOp)
                            and isinstance(sub.op, ast.USub)
                            and isinstance(sub.operand, ast.Constant)
                            and isinstance(sub.operand.value, int)
                        ):
                            consts.add(-sub.operand.value)
                if (-11 in consts or 139 in consts) and not _line_allowed(lines, node.lineno, "sigsegv-swallow"):
                    findings.append(
                        Finding(
                            "error",
                            "ast_gate",
                            f"{rel}:L{node.lineno}",
                            "swallowing SIGSEGV exit code (-11 / 139) on subprocess returncode",
                        )
                    )

        # Rule 5: hardcoded-fig-metric in plot scripts
        if is_fig and "hardcoded-fig-metric" in enabled:
            if isinstance(node, ast.Call):
                fn = node.func
                fname = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
                # Writing json/csv from a figure script
                if fname in ("write_text", "dump", "to_csv") and not _line_allowed(lines, node.lineno, "hardcoded-fig-metric"):
                    call_s = ast.unparse(node) if hasattr(ast, "unparse") else ""
                    if ".json" in call_s or ".csv" in call_s:
                        findings.append(
                            Finding(
                                "warning",
                                "ast_gate",
                                f"{rel}:L{node.lineno}",
                                "figure script writes JSON/CSV metric file (keep plotting read-only)",
                            )
                        )
                # Literal ratio/percentage string like "36/36 (100%)" inside ax.text/title/annotate
                if fname in ("text", "annotate", "set_title", "suptitle"):
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            if re.search(r"\b\d+/\d+\b|\b\d+\.\d+%", arg.value):
                                if not _line_allowed(lines, node.lineno, "hardcoded-fig-metric"):
                                    findings.append(
                                        Finding(
                                            "warning",
                                            "ast_gate",
                                            f"{rel}:L{node.lineno}",
                                            f"hardcoded metric literal in plot call: {arg.value[:60]!r}",
                                        )
                                    )

    return findings


def _collect_ast_target_files(
    root: Path,
    cfg: RKConfig,
    manifests: dict[str, dict[str, Any]],
    *,
    all_code: bool = False,
) -> list[Path]:
    ignore_globs = list((cfg.ast_rules or {}).get("ignore_globs") or [])

    def _ignored(rel: str) -> bool:
        return any(fnmatch.fnmatch(rel, g) for g in ignore_globs)

    files: set[Path] = set()
    # Always scan all Python files actually imported by runs/*.manifest.json
    for m in manifests.values():
        for rel in (m.get("code_deps") or {}).keys():
            if rel.endswith(".py") and not _ignored(rel):
                fp = root / rel
                if fp.is_file():
                    files.add(fp.resolve())

    # Always scan figure scripts in source_paths
    fig_globs = list((cfg.ast_rules or {}).get("fig_script_globs") or [])
    for sp in cfg.source_paths:
        base = root / sp
        if base.is_dir():
            for fp in base.rglob("*.py"):
                rel = rel_posix(fp, root)
                if _ignored(rel):
                    continue
                if all_code or _is_fig_script(rel, fig_globs):
                    files.add(fp.resolve())
        elif base.is_file() and base.suffix == ".py":
            rel = rel_posix(base, root)
            if not _ignored(rel) and (all_code or _is_fig_script(rel, fig_globs)):
                files.add(base.resolve())
    return sorted(files)


# ---------------------------------------------------------------------------
# 2. Full-JSON Falsification Sentinel & Rank Honesty Gate
# ---------------------------------------------------------------------------

def _scan_json_sentinels(
    data: Any,
    fail_bool_keys: set[str],
    fail_count_res: list[re.Pattern[str]],
    prefix: str = "",
) -> list[tuple[str, Any]]:
    hits: list[tuple[str, Any]] = []
    if isinstance(data, dict):
        for k, v in data.items():
            if k == "_provenance":
                continue
            path = f"{prefix}.{k}" if prefix else str(k)
            if k in fail_bool_keys and v is False:
                hits.append((path, v))
            elif isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                if any(rx.match(k) for rx in fail_count_res):
                    hits.append((path, v))
            elif isinstance(v, (dict, list)):
                hits.extend(_scan_json_sentinels(v, fail_bool_keys, fail_count_res, path))
    elif isinstance(data, list):
        for idx, item in enumerate(data):
            if isinstance(item, (dict, list)):
                hits.extend(_scan_json_sentinels(item, fail_bool_keys, fail_count_res, f"{prefix}[{idx}]"))
    return hits


def _check_rank_honesty(
    claim: Claim,
    data: Any,
    key_expr: str,
    higher_is_better: bool | None,
) -> Finding | None:
    """Verify if a `#1` / `best` claim actually ranks #1 across sibling methods in the JSON."""
    parts = key_expr.split(".")
    if len(parts) < 2:
        return None
    # Pattern: `<container>.<method_name>.<metric_name>` (or `<method_name>.<metric_name>`)
    metric_key = parts[-1]
    method_key = parts[-2]
    container_expr = ".".join(parts[:-2])
    try:
        container = resolve_json_key(data, container_expr) if container_expr else data
    except Exception:
        return None
    if not isinstance(container, dict) or method_key not in container:
        return None

    siblings: dict[str, float] = {}
    for sname, sdict in container.items():
        if isinstance(sdict, dict) and metric_key in sdict:
            v = sdict[metric_key]
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                siblings[str(sname)] = float(v)
    if len(siblings) < 2 or method_key not in siblings:
        return None

    hib = higher_is_better if higher_is_better is not None else (not bool(LOWER_IS_BETTER_RE.search(metric_key)))
    mine = siblings[method_key]
    better = [
        (k, v)
        for k, v in siblings.items()
        if k != method_key and ((v > mine + 1e-12) if hib else (v < mine - 1e-12))
    ]
    if better:
        better.sort(key=lambda x: x[1], reverse=hib)
        top_name, top_val = better[0]
        direction = "higher-is-better" if hib else "lower-is-better"
        return Finding(
            "error",
            "rank_gate",
            claim.id,
            f"claim asserts #1/best on '{method_key}.{metric_key}'={mine}, "
            f"but sibling '{top_name}'={top_val} beats it ({direction}; real rank #{len(better) + 1}/{len(siblings)})",
        )
    return None


def _check_json_thresholds(
    claim_id: str,
    file_rel: str,
    data: Any,
    thresholds: list[dict[str, Any]],
) -> list[Finding]:
    out: list[Finding] = []
    for th in thresholds:
        fglob = str(th.get("file_glob", "*"))
        if not fnmatch.fnmatch(file_rel, fglob):
            continue
        kpat = re.compile(str(th.get("key_pattern", "$^")))
        op = str(th.get("op", "<="))
        limit = float(th.get("limit", 0.0))

        def _walk(obj: Any, prefix: str = "") -> None:
            if isinstance(obj, dict):
                for k, v in obj.items():
                    p = f"{prefix}.{k}" if prefix else str(k)
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and kpat.match(k):
                        viol = (
                            (op == "<=" and v > limit)
                            or (op == "<" and v >= limit)
                            or (op == ">=" and v < limit)
                            or (op == ">" and v <= limit)
                        )
                        if viol:
                            out.append(
                                Finding(
                                    "warning",
                                    "json_gate",
                                    f"{claim_id} ({file_rel}:{p})",
                                    f"threshold gate violated: {p}={v} fails `{op} {limit}`",
                                )
                            )
                    elif isinstance(v, (dict, list)):
                        _walk(v, p)
            elif isinstance(obj, list):
                for idx, it in enumerate(obj):
                    if isinstance(it, (dict, list)):
                        _walk(it, f"{prefix}[{idx}]")

        _walk(data)
    return out


# ---------------------------------------------------------------------------
# 3. Master `run_check` Orchestrator
# ---------------------------------------------------------------------------

def run_check(
    root: Path,
    cfg: RKConfig,
    *,
    strict: bool = False,
    all_code: bool = False,
    full_hash: bool = False,
) -> dict[str, Any]:
    findings: list[Finding] = []
    claims, parse_errs = load_claims(root, cfg)
    for pe in parse_errs:
        findings.append(Finding("error", "claims", "claims/", pe))

    manifests = load_all_manifests(root, cfg)
    run_statuses = check_runs_status(root, cfg, full_hash=full_hash)
    evals = evaluate_all_claims(root, cfg, claims, run_statuses)
    paper_refs = scan_paper_refs(root, cfg)

    # Active Q targets map (any Q targeting claim counts as acknowledging/tracking issues on it)
    q_targets: dict[str, list[Claim]] = {}
    for cl in claims.values():
        if cl.kind == "Q":
            for t in cl.targets:
                q_targets.setdefault(t, []).append(cl)

    # 1) Claim graph & Assurance 2.0 integrity
    run_ev_counts: dict[str, int] = {}
    for cid, cl in sorted(claims.items()):
        if not ID_RE.match(cid):
            findings.append(Finding("error", "claims", cid, "invalid ID format (expected D-/C-/Q-NNN)"))
        if not cl.statement:
            findings.append(Finding("error", "claims", cid, "missing statement"))
        if cl.kind in ("D", "C") and cl.explicit_status not in (None, *VALID_DC_EXPLICIT_STATUS):
            findings.append(
                Finding("error", "claims", cid, f"do not hand-write status '{cl.explicit_status}' on {cl.kind}- claims")
            )
        if cl.kind == "D":
            if cl.basis not in VALID_D_BASIS:
                findings.append(Finding("error", "claims", cid, f"D- requires basis in {sorted(VALID_D_BASIS)}"))
            elif cl.explicit_status not in VALID_DC_EXPLICIT_STATUS:
                if cl.basis == "external" and not cl.source and not any(XREPO_ID_RE.match(d.id) for d in cl.depends_on):
                    findings.append(Finding("error", "claims", cid, "D-(external) requires `source` or cross-repo dependency"))
                if cl.basis == "empirical" and not cl.evidence and not cl.depends_on:
                    findings.append(Finding("error", "claims", cid, "D-(empirical) requires `evidence` or `depends_on`"))
        elif cl.kind == "Q":
            qst = cl.explicit_status or "open"
            if qst not in VALID_Q_STATUS:
                findings.append(Finding("error", "claims", cid, f"invalid Q- status '{qst}'"))
            if not cl.targets:
                findings.append(Finding("error", "claims", cid, "Q- requires non-empty `targets`"))
            for t in cl.targets:
                if t == cid:
                    findings.append(Finding("error", "claims", cid, "Q- cannot target itself"))
                elif t not in claims:
                    findings.append(Finding("error", "claims", cid, f"Q- target '{t}' does not exist"))
            if qst == "resolved":
                if not cl.resolved_by and not cl.evidence:
                    findings.append(Finding("error", "claims", cid, "resolved Q- requires `resolved_by` or `evidence`"))
                for rb in cl.resolved_by:
                    if rb == cid:
                        findings.append(Finding("error", "claims", cid, "Q- cannot resolve itself"))
                    elif not (rb in claims or COMMIT_RE.match(rb)):
                        findings.append(Finding("warning", "claims", cid, f"resolved_by '{rb}' is neither a claim ID nor commit SHA"))
            if qst == "open":
                findings.append(Finding("warning", "claims", cid, f"open question blocks {', '.join(cl.targets)}"))

        # Check depends_on
        for d in cl.depends_on:
            if not d.why:
                findings.append(Finding("warning", "claims", cid, f"depends_on '{d.id}' missing `why`"))
            xm = XREPO_ID_RE.match(d.id)
            if xm:
                if not d.commit or not COMMIT_RE.match(d.commit):
                    findings.append(Finding("error", "claims", cid, f"cross-repo dep '{d.id}' requires 7-40 hex `commit`"))
            elif d.id not in claims:
                findings.append(Finding("error", "claims", cid, f"dangling dependency '{d.id}'"))

        if cl.explicit_status in VALID_DC_EXPLICIT_STATUS:
            continue

        # Paper-cited gate (no excluded_paths like work/, must be sealed)
        is_paper = bool(cl.paper or cid in paper_refs)
        ev_state = evals[cid]
        if cl.kind == "C" and ev_state.status in ("pending", "challenged"):
            sev = "error" if (is_paper or strict) else "warning"
            findings.append(Finding(sev, "claims", cid, f"claim is {ev_state.status}: {'; '.join(ev_state.reasons[:3])}"))

        for ev in cl.evidence:
            if ev.run:
                run_ev_counts[ev.run] = run_ev_counts.get(ev.run, 0) + 1
                m = manifests.get(ev.run)
                if m is None:
                    findings.append(Finding("error", "provenance", cid, f"referenced run '{ev.run}' has no manifest in {cfg.runs_dir}/"))
                else:
                    if not m.get("sealed", False):
                        sev = "error" if (is_paper or strict) else "warning"
                        findings.append(
                            Finding(sev, "provenance", cid, f"run '{ev.run}' is unsealed (git_dirty={m.get('git', {}).get('dirty')})")
                        )
                    if is_paper:
                        # Check excluded_paths (e.g. work/)
                        for cdep in (m.get("code_deps") or {}).keys():
                            if any(cdep.startswith(ep.rstrip("/") + "/") or cdep == ep for ep in cfg.excluded_paths):
                                findings.append(
                                    Finding("error", "provenance", cid, f"paper-cited claim uses excluded code path '{cdep}' in run '{ev.run}'")
                                )
            if is_paper and ev.metric:
                frel, _ = split_metric_spec(ev.metric)
                if any(frel.startswith(ep.rstrip("/") + "/") for ep in cfg.excluded_paths):
                    findings.append(Finding("error", "provenance", cid, f"paper-cited claim uses excluded metric path '{frel}'"))

        # 2) Full-JSON falsification sentinel + threshold + rank honesty gate
        jg = cfg.json_gates or {}
        fail_bools = set(jg.get("fail_bool_keys") or [])
        fail_res = [re.compile(p) for p in (jg.get("fail_count_patterns") or [])]
        thresholds = list(jg.get("thresholds") or [])
        rank_enabled = bool(jg.get("rank_check_enabled", True))
        wants_rank = bool(RANK_CLAIM_RE.search(cl.statement))

        scanned_files: set[str] = set()
        for ev in cl.evidence:
            if not ev.metric:
                continue
            frel, kexpr = split_metric_spec(ev.metric)
            fp = (root / frel).resolve() if not Path(frel).is_absolute() else Path(frel).resolve()
            if not fp.is_file() or fp.suffix.lower() != ".json":
                continue
            try:
                jdata = json.loads(fp.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                findings.append(Finding("error", "json_gate", f"{cid} ({frel})", f"corrupt JSON: {exc}"))
                continue

            if frel not in scanned_files:
                scanned_files.add(frel)
                sentinels = _scan_json_sentinels(jdata, fail_bools, fail_res)
                for spath, sval in sentinels:
                    if any(d in spath for d in cl.disclosed):
                        continue
                    if cid in q_targets:
                        continue
                    findings.append(
                        Finding(
                            "warning",
                            "json_gate",
                            f"{cid} ({frel})",
                            f"undisclosed JSON failure sentinel `{spath}={sval}` (add a Q- or `disclosed: [{spath}]`)",
                        )
                    )
                for tf in _check_json_thresholds(cid, frel, jdata, thresholds):
                    if not any(d in tf.target for d in cl.disclosed) and cid not in q_targets:
                        findings.append(tf)

            if rank_enabled and (wants_rank or ev.rank_check) and kexpr:
                rf = _check_rank_honesty(cl, jdata, kexpr, ev.rank_higher_is_better)
                if rf is not None:
                    findings.append(rf)

    # Aggregate run warning
    for rid, cnt in sorted(run_ev_counts.items()):
        if cnt > cfg.aggregate_run_warn_threshold:
            findings.append(
                Finding(
                    "warning",
                    "provenance",
                    rid,
                    f"run '{rid}' backs {cnt} evidence items (>{cfg.aggregate_run_warn_threshold}); consider splitting",
                )
            )

    # Blind-retest visibility check
    blind_ledger = read_blind_ledger_counts(root)
    for bkey, entries in sorted(blind_ledger.items()):
        if len(entries) > 1:
            findings.append(
                Finding(
                    "warning",
                    "provenance",
                    f"blind:{bkey}",
                    f"blind split '{bkey}' touched {len(entries)}x (retest reason: {entries[-1].get('retest_reason')})",
                )
            )

    # 3) Expected-matrix preregistration contract
    for spec in cfg.expected_matrix:
        if not isinstance(spec, dict):
            continue
        mname = str(spec.get("name", "matrix"))
        frel = str(spec.get("file", ""))
        fp = root / frel
        if not fp.is_file():
            findings.append(Finding("error", "matrix", mname, f"expected_matrix file missing: {frel}"))
            continue
        try:
            jdata = json.loads(fp.read_text(encoding="utf-8"))
        except Exception as exc:
            findings.append(Finding("error", "matrix", mname, f"cannot parse {frel}: {exc}"))
            continue
        for rk in (spec.get("required_keys") or []):
            try:
                resolve_json_key(jdata, str(rk))
            except Exception:
                findings.append(Finding("error", "matrix", mname, f"missing required key '{rk}' in {frel}"))
        for mk, min_v in (spec.get("min_counts") or {}).items():
            try:
                v = resolve_json_key(jdata, str(mk))
                if float(v) < float(min_v):
                    findings.append(
                        Finding("error", "matrix", mname, f"denominator shrinkage: '{mk}'={v} < min {min_v} in {frel}")
                    )
            except Exception:
                findings.append(Finding("error", "matrix", mname, f"min_counts key '{mk}' missing in {frel}"))

    # 4) Zero-config AST anti-silent scan over real imported code + fig scripts
    ast_files = _collect_ast_target_files(root, cfg, manifests, all_code=all_code)
    for fp in ast_files:
        findings.extend(scan_python_file_ast(root, fp, cfg))

    n_err = sum(1 for f in findings if f.severity == "error")
    n_warn = sum(1 for f in findings if f.severity == "warning")
    passed = (n_err == 0) and ((not strict) or n_warn == 0)

    return {
        "passed": passed,
        "strict": strict,
        "errors": n_err,
        "warnings": n_warn,
        "n_claims": len(claims),
        "n_runs": len(run_statuses),
        "n_ast_files_scanned": len(ast_files),
        "findings": [f.to_dict() for f in findings],
    }
