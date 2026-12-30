"""Assurance 2.0 claim model (D-/C-/Q-), metric resolver, cross-repo bridge, impact, and index renderer."""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import math
import re
import subprocess
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Sequence

import yaml

from .config import RKConfig, atomic_write_text, git_info, load_config
from .provenance import read_blind_ledger_counts
from .status import RunStatus, check_runs_status

ID_RE = re.compile(r"^([DCQ])-(\d{3,})$")
XREPO_ID_RE = re.compile(r"^([A-Za-z0-9_.-]+):([DCQ]-\d{3,})$")
COMMIT_RE = re.compile(r"^[0-9a-f]{7,40}$")
TEX_REF_RE = re.compile(r"(?<!\\)%([DCQ]-\d{3,})\b")
TEX_SEC_RE = re.compile(r"\\(?:sub)*section\*?\{([^}]+)\}")

VALID_D_BASIS = {"external", "empirical", "assumed"}
VALID_Q_STATUS = {"open", "resolved", "residual_risk"}
VALID_DC_EXPLICIT_STATUS = {"superseded", "retracted"}


@dataclasses.dataclass
class EvidenceItem:
    run: str
    metric: str
    value: str
    macro: str | None = None
    rank_higher_is_better: bool | None = None
    rank_check: bool = False


@dataclasses.dataclass
class DepItem:
    id: str
    why: str
    commit: str | None = None


@dataclasses.dataclass
class Claim:
    id: str
    kind: str  # "D" | "C" | "Q"
    path: Path
    statement: str
    scope: str = ""
    basis: str | None = None
    source: list[str] = dataclasses.field(default_factory=list)
    explicit_status: str | None = None
    targets: list[str] = dataclasses.field(default_factory=list)
    resolved_by: list[str] = dataclasses.field(default_factory=list)
    depends_on: list[DepItem] = dataclasses.field(default_factory=list)
    evidence: list[EvidenceItem] = dataclasses.field(default_factory=list)
    runs: list[str] = dataclasses.field(default_factory=list)
    refs: list[str] = dataclasses.field(default_factory=list)
    disclosed: list[str] = dataclasses.field(default_factory=list)
    supersedes: str | None = None
    paper: str | None = None
    body: str = ""
    raw_frontmatter: dict[str, Any] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class EvalState:
    claim_id: str
    status: str  # "supported" | "conditional" | "challenged" | "pending" | "superseded" | "retracted" | "open" | "resolved" | "residual_risk"
    reasons: list[str] = dataclasses.field(default_factory=list)
    assumed_sources: list[str] = dataclasses.field(default_factory=list)
    residual_sources: list[str] = dataclasses.field(default_factory=list)
    open_questions: list[str] = dataclasses.field(default_factory=list)
    metric_drifts: list[str] = dataclasses.field(default_factory=list)
    stale_runs: list[str] = dataclasses.field(default_factory=list)
    unsealed_runs: list[str] = dataclasses.field(default_factory=list)


def _as_str_list(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, list):
        return [str(x) for x in v if x is not None and str(x).strip()]
    s = str(v).strip()
    return [s] if s else []


def parse_claim_file(path: Path) -> Claim:
    txt = path.read_text(encoding="utf-8")
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", txt, re.S)
    if not m:
        raise ValueError(f"{path.name}: missing YAML frontmatter delimited by ---")
    fm = yaml.safe_load(m.group(1))
    if not isinstance(fm, dict):
        raise ValueError(f"{path.name}: YAML frontmatter must be a mapping")
    body = m.group(2).strip()

    cid = str(fm.get("id") or path.stem).strip()
    km = ID_RE.match(cid)
    kind = km.group(1) if km else cid.split("-")[0]

    deps: list[DepItem] = []
    for d in (fm.get("depends_on") or []):
        if isinstance(d, dict):
            deps.append(
                DepItem(
                    id=str(d.get("id", "")).strip(),
                    why=str(d.get("why", "")).strip(),
                    commit=str(d["commit"]).strip() if d.get("commit") is not None else None,
                )
            )
        elif isinstance(d, str):
            deps.append(DepItem(id=d.strip(), why=""))

    evs: list[EvidenceItem] = []
    for e in (fm.get("evidence") or []):
        if isinstance(e, dict):
            r_id = str(e.get("run") or e.get("stage") or "").strip()
            evs.append(
                EvidenceItem(
                    run=r_id,
                    metric=str(e.get("metric", "")).strip(),
                    value="" if e.get("value") is None else str(e.get("value")),
                    macro=str(e["macro"]).strip() if e.get("macro") else None,
                    rank_higher_is_better=(
                        bool(e["rank_higher_is_better"]) if "rank_higher_is_better" in e and e["rank_higher_is_better"] is not None else None
                    ),
                    rank_check=bool(e.get("rank_check", False)),
                )
            )

    exp_status = str(fm["status"]).strip() if fm.get("status") is not None else None
    runs_decl = _as_str_list(fm.get("runs") or fm.get("stages"))

    return Claim(
        id=cid,
        kind=kind,
        path=path,
        statement=str(fm.get("statement", "") or "").strip(),
        scope=str(fm.get("scope", "") or "").strip(),
        basis=str(fm["basis"]).strip() if fm.get("basis") is not None else None,
        source=_as_str_list(fm.get("source")),
        explicit_status=exp_status,
        targets=_as_str_list(fm.get("targets")),
        resolved_by=_as_str_list(fm.get("resolved_by")),
        depends_on=deps,
        evidence=evs,
        runs=runs_decl,
        refs=_as_str_list(fm.get("refs")),
        disclosed=_as_str_list(fm.get("disclosed")),
        supersedes=str(fm["supersedes"]).strip() if fm.get("supersedes") else None,
        paper=str(fm["paper"]).strip() if fm.get("paper") else None,
        body=body,
        raw_frontmatter=fm,
    )


def load_claims(root: Path, cfg: RKConfig) -> tuple[dict[str, Claim], list[str]]:
    cdir = root / cfg.claims_dir
    claims: dict[str, Claim] = {}
    errors: list[str] = []
    if not cdir.is_dir():
        return claims, errors
    for p in sorted(cdir.glob("*.md")):
        if p.name.startswith("_"):
            continue
        try:
            cl = parse_claim_file(p)
        except Exception as exc:
            errors.append(f"parse error in {p.name}: {exc}")
            continue
        if cl.id != p.stem:
            errors.append(f"{p.name}: frontmatter id '{cl.id}' does not match filename '{p.stem}'")
        if cl.id in claims:
            errors.append(f"duplicate claim id: {cl.id}")
        claims[cl.id] = cl
    return claims, errors


# ---------------------------------------------------------------------------
# Metric Key Resolution & Snapshot Value Comparison
# ---------------------------------------------------------------------------

def split_metric_spec(spec: str) -> tuple[str, str]:
    """Split `path/to/file.json:key.path` into `(file_rel, key_expr)`."""
    if ":" not in spec:
        return spec.strip(), ""
    file_part, key_part = spec.split(":", 1)
    return file_part.strip(), key_part.strip()


def resolve_json_key(data: Any, key_expr: str) -> Any:
    """Resolve dotted key (with greedy longest-key match for dots in keys), JSON Pointer (`/...`), or `len(path)`."""
    expr = key_expr.strip()
    if not expr:
        return data
    if expr.startswith("len(") and expr.endswith(")"):
        inner = resolve_json_key(data, expr[4:-1])
        if hasattr(inner, "__len__"):
            return len(inner)
        raise KeyError(f"len() target is not sized: {expr}")

    # RFC 6901 JSON Pointer
    if expr.startswith("/"):
        cur = data
        for raw_tok in expr[1:].split("/"):
            tok = raw_tok.replace("~1", "/").replace("~0", "~")
            if isinstance(cur, dict) and tok in cur:
                cur = cur[tok]
            elif isinstance(cur, list) and tok.isdigit() and int(tok) < len(cur):
                cur = cur[int(tok)]
            else:
                raise KeyError(f"JSON Pointer segment not found: {tok} in {expr}")
        return cur

    # Greedy dotted traversal supporting keys containing literal dots (e.g. `alpha=1.0x`)
    parts = expr.split(".")
    cur = data
    i = 0
    while i < len(parts):
        if isinstance(cur, dict):
            matched = False
            for j in range(len(parts), i, -1):
                cand = ".".join(parts[i:j])
                if cand in cur:
                    cur = cur[cand]
                    i = j
                    matched = True
                    break
            if not matched:
                raise KeyError(f"key '{'.'.join(parts[i:])}' not found in {expr}")
        elif isinstance(cur, list):
            if parts[i].isdigit() and int(parts[i]) < len(cur):
                cur = cur[int(parts[i])]
                i += 1
            else:
                raise KeyError(f"list index '{parts[i]}' out of range in {expr}")
        else:
            raise KeyError(f"cannot descend into non-container at '{parts[i]}' in {expr}")
    return cur


def load_metric_value(root: Path, metric_spec: str) -> tuple[bool, Any, str]:
    file_rel, key_expr = split_metric_spec(metric_spec)
    fp = (root / file_rel).resolve() if not Path(file_rel).is_absolute() else Path(file_rel).resolve()
    if not fp.is_file():
        return False, None, f"metric file missing: {file_rel}"
    try:
        if fp.suffix.lower() in (".yaml", ".yml"):
            data = yaml.safe_load(fp.read_text(encoding="utf-8"))
        else:
            data = json.loads(fp.read_text(encoding="utf-8"))
        val = resolve_json_key(data, key_expr)
        return True, val, ""
    except Exception as exc:
        return False, None, f"metric resolve failed ({metric_spec}): {exc}"


def values_match(expected_str: str, actual: Any) -> bool:
    """Compare snapshot string against actual metric value using half-ULP decimal tolerance."""
    exp = str(expected_str).strip()
    if isinstance(actual, bool):
        return exp.lower() == ("true" if actual else "false")
    if actual is None:
        return exp.lower() in ("none", "null", "")
    if isinstance(actual, (int, float)):
        if not math.isfinite(float(actual)):
            return exp.lower() == str(actual).lower()
        clean = exp.rstrip("%").replace(",", "").strip()
        try:
            d_exp = Decimal(clean)
        except InvalidOperation:
            return exp == str(actual)
        # Half-ULP tolerance based on decimal places written in expected string
        exponent = d_exp.as_tuple().exponent
        if isinstance(exponent, int):
            tol = 0.5 * (10.0 ** exponent) + 1e-12
        else:
            tol = 1e-9
        return abs(float(actual) - float(d_exp)) <= tol
    return exp == str(actual).strip()


# ---------------------------------------------------------------------------
# Paper Reference Scanner (`%C-012` in `.tex`)
# ---------------------------------------------------------------------------

def scan_paper_refs(root: Path, cfg: RKConfig) -> dict[str, list[str]]:
    """Scan `paper_dir` for LaTeX `%C-012` annotations and record section locations."""
    pdir = root / cfg.paper_dir
    refs: dict[str, list[str]] = {}
    if not pdir.is_dir():
        return refs
    for tf in sorted(pdir.rglob("*.tex")):
        rel = tf.relative_to(root).as_posix()
        cur_sec = rel
        for lineno, line in enumerate(tf.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1):
            msec = TEX_SEC_RE.search(line)
            if msec:
                cur_sec = f"{rel} §{msec.group(1).strip()}"
            for cid in TEX_REF_RE.findall(line):
                loc = f"{cur_sec} (L{lineno})"
                refs.setdefault(cid, []).append(loc)
    return refs


# ---------------------------------------------------------------------------
# Cross-Repo Bridge & Full State Evaluation
# ---------------------------------------------------------------------------

def _eval_upstream_ref(
    root: Path,
    cfg: RKConfig,
    alias: str,
    cid: str,
    pinned_commit: str | None,
) -> tuple[str, list[str], list[str], list[str]]:
    """Return `(status, reasons, assumed_sources, residual_sources)` for a cross-repo dependency."""
    rel_up = cfg.links_upstreams.get(alias)
    if not rel_up:
        return "pending", [f"unknown upstream alias '{alias}' (register in rk.yaml links.upstreams)"], [], []
    up_root = (root / rel_up).resolve()
    if not up_root.is_dir():
        return "pending", [f"upstream repo missing: {rel_up}"], [], []

    up_cfg = load_config(up_root)
    up_git = git_info(up_root)
    reasons: list[str] = []
    if pinned_commit:
        head_sha = up_git.get("sha") or ""
        if not head_sha.startswith(pinned_commit):
            reasons.append(f"upstream {alias} HEAD ({head_sha[:8]}) != pinned commit {pinned_commit[:8]}")

    up_claims, up_errs = load_claims(up_root, up_cfg)
    if up_errs or cid not in up_claims:
        reasons.append(f"upstream claim {alias}:{cid} not found")
        return "pending", reasons, [], []

    up_runs = check_runs_status(up_root, up_cfg)
    up_evals = evaluate_all_claims(up_root, up_cfg, up_claims, up_runs)
    ue = up_evals[cid]
    assumed = [f"{alias}:{x}" for x in ue.assumed_sources]
    residual = [f"{alias}:{x}" for x in ue.residual_sources]
    if reasons:
        return "pending", reasons, assumed, residual
    return ue.status, [f"{alias}:{r}" for r in ue.reasons], assumed, residual


def evaluate_all_claims(
    root: Path,
    cfg: RKConfig,
    claims: dict[str, Claim],
    run_statuses: dict[str, RunStatus],
) -> dict[str, EvalState]:
    """Compute Assurance 2.0 status for every D-/C-/Q- node with taint & challenge propagation."""
    # Map target_id -> list of Q claims
    q_by_target: dict[str, list[Claim]] = {}
    for cl in claims.values():
        if cl.kind == "Q":
            for tgt in cl.targets:
                q_by_target.setdefault(tgt, []).append(cl)

    memo: dict[str, EvalState] = {}

    def _eval(cid: str, stack: set[str]) -> EvalState:
        if cid in memo:
            return memo[cid]
        cl = claims[cid]
        if cid in stack:
            return EvalState(claim_id=cid, status="pending", reasons=["dependency cycle detected"])

        # Questions (Q-)
        if cl.kind == "Q":
            qst = cl.explicit_status or "open"
            st = EvalState(claim_id=cid, status=qst)
            if qst == "residual_risk":
                st.residual_sources.append(cid)
            memo[cid] = st
            return st

        # Explicit superseded / retracted
        if cl.explicit_status in VALID_DC_EXPLICIT_STATUS:
            st = EvalState(claim_id=cid, status=cl.explicit_status)
            memo[cid] = st
            return st

        stack.add(cid)
        reasons: list[str] = []
        assumed: list[str] = []
        residual: list[str] = []
        open_qs: list[str] = []
        drifts: list[str] = []
        stale_runs: list[str] = []
        unsealed_runs: list[str] = []

        if cl.kind == "D" and cl.basis == "assumed":
            assumed.append(cid)

        # Direct questions on this claim
        for q in q_by_target.get(cid, []):
            qst = q.explicit_status or "open"
            if qst == "open":
                open_qs.append(q.id)
                reasons.append(f"open challenge {q.id}: {q.statement[:80]}")
            elif qst == "residual_risk":
                residual.append(q.id)

        # Check own evidence & runs
        for ev in cl.evidence:
            if ev.run:
                rst = run_statuses.get(ev.run)
                if rst is None or rst.state == "never_run":
                    stale_runs.append(ev.run)
                    reasons.append(f"run '{ev.run}' missing manifest")
                elif rst.state in ("stale", "failed"):
                    stale_runs.append(ev.run)
                    reasons.append(f"run '{ev.run}' is {rst.state}: {'; '.join(rst.reasons[:2])}")
                elif rst.state == "unsealed":
                    unsealed_runs.append(ev.run)
            if ev.metric:
                ok, actual, err = load_metric_value(root, ev.metric)
                if not ok:
                    drifts.append(err)
                    reasons.append(err)
                elif ev.value != "" and not values_match(ev.value, actual):
                    msg = f"metric drift {ev.metric}: expected '{ev.value}', got '{actual}'"
                    drifts.append(msg)
                    reasons.append(msg)

        # Check declared runs on D- nodes (even without metric evidence)
        for rid in cl.runs:
            if rid in run_statuses and run_statuses[rid].state in ("stale", "failed"):
                if rid not in stale_runs:
                    stale_runs.append(rid)
                    reasons.append(f"declared run '{rid}' is {run_statuses[rid].state}")

        # Check dependencies
        dep_challenged = False
        dep_pending = False
        for dep in cl.depends_on:
            xm = XREPO_ID_RE.match(dep.id)
            if xm:
                ust, ureasons, uass, ures = _eval_upstream_ref(root, cfg, xm.group(1), xm.group(2), dep.commit)
                assumed.extend(uass)
                residual.extend(ures)
                if ust == "challenged":
                    dep_challenged = True
                    reasons.append(f"upstream {dep.id} is challenged")
                elif ust not in ("supported", "conditional"):
                    dep_pending = True
                    reasons.extend(ureasons or [f"upstream {dep.id} is {ust}"])
                continue

            if dep.id not in claims:
                dep_pending = True
                reasons.append(f"missing dependency '{dep.id}'")
                continue
            dst = _eval(dep.id, stack)
            assumed.extend(dst.assumed_sources)
            residual.extend(dst.residual_sources)
            if dst.status == "challenged":
                dep_challenged = True
                open_qs.extend(dst.open_questions)
                reasons.append(f"dependency {dep.id} is challenged")
            elif dst.status in ("superseded", "retracted", "pending"):
                dep_pending = True
                reasons.append(f"dependency {dep.id} is {dst.status}")

        stack.remove(cid)

        # Determine final status
        has_support = bool(cl.evidence or cl.depends_on or (cl.kind == "D" and cl.basis in ("external", "assumed")))
        if open_qs or dep_challenged:
            final_status = "challenged"
        elif dep_pending or stale_runs or drifts or (not has_support):
            final_status = "pending"
            if not has_support and not reasons:
                reasons.append("no evidence or dependencies")
        elif assumed or residual:
            final_status = "conditional"
        else:
            final_status = "supported"

        st = EvalState(
            claim_id=cid,
            status=final_status,
            reasons=list(dict.fromkeys(reasons)),
            assumed_sources=sorted(set(assumed)),
            residual_sources=sorted(set(residual)),
            open_questions=sorted(set(open_qs)),
            metric_drifts=drifts,
            stale_runs=sorted(set(stale_runs)),
            unsealed_runs=sorted(set(unsealed_runs)),
        )
        memo[cid] = st
        return st

    for cid in sorted(claims.keys()):
        _eval(cid, set())
    return memo


# ---------------------------------------------------------------------------
# Impact Analysis
# ---------------------------------------------------------------------------

def compute_impact(
    root: Path,
    cfg: RKConfig,
    claims: dict[str, Claim],
    seed_ids: Sequence[str],
    *,
    max_depth: int = 10,
) -> dict[str, Any]:
    """Compute reverse downstream impact, shared-run peers, and cross-repo downstreams."""
    rev_deps: dict[str, list[str]] = {}
    run_to_claims: dict[str, list[str]] = {}
    for cid, cl in claims.items():
        if cl.explicit_status in VALID_DC_EXPLICIT_STATUS:
            continue
        for d in cl.depends_on:
            rev_deps.setdefault(d.id, []).append(cid)
        for ev in cl.evidence:
            if ev.run:
                run_to_claims.setdefault(ev.run, []).append(cid)
        for rid in cl.runs:
            run_to_claims.setdefault(rid, []).append(cid)

    # Expand starting frontier (for Q- include its targets)
    frontier: list[tuple[str, int]] = []
    for sid in seed_ids:
        if sid in claims and claims[sid].kind == "Q":
            for t in claims[sid].targets:
                frontier.append((t, 1))
        frontier.append((sid, 0))

    visited: dict[str, int] = {}
    while frontier:
        cur, depth = frontier.pop(0)
        if cur in visited and visited[cur] <= depth:
            continue
        visited[cur] = depth
        if depth >= max_depth:
            continue
        for child in sorted(rev_deps.get(cur, [])):
            frontier.append((child, depth + 1))

    direct = sorted(c for c, d in visited.items() if d == 1 and c not in seed_ids)
    transitive = sorted(c for c, d in visited.items() if d > 1 and c not in seed_ids)

    # Shared-run peers
    seed_runs: set[str] = set()
    for sid in seed_ids:
        if sid in claims:
            seed_runs |= {ev.run for ev in claims[sid].evidence if ev.run} | set(claims[sid].runs)
    shared_run_peers = sorted(
        {c for r in seed_runs for c in run_to_claims.get(r, []) if c not in seed_ids and c not in visited}
    )

    # Cross-repo downstream scan
    cross_downstream: list[str] = []
    for alias, rel_dn in cfg.links_downstreams.items():
        dn_root = (root / rel_dn).resolve()
        if not dn_root.is_dir():
            continue
        dn_cfg = load_config(dn_root)
        dn_claims, _ = load_claims(dn_root, dn_cfg)
        for dcid, dcl in dn_claims.items():
            for dep in dcl.depends_on:
                for sid in seed_ids:
                    if dep.id.endswith(f":{sid}"):
                        cross_downstream.append(f"{alias}:{dcid}")

    return {
        "seeds": list(seed_ids),
        "direct_downstream": direct,
        "transitive_downstream": transitive,
        "shared_run_peers": shared_run_peers,
        "cross_repo_downstream": sorted(set(cross_downstream)),
    }


# ---------------------------------------------------------------------------
# Lifecycle Mutations (new / resolve / supersede)
# ---------------------------------------------------------------------------

def _state_path(root: Path, cfg: RKConfig) -> Path:
    return root / cfg.claims_dir / "_state.yaml"


def allocate_next_id(root: Path, cfg: RKConfig, kind: str, claims: dict[str, Claim]) -> str:
    kind = kind.upper()
    if kind not in ("D", "C", "Q"):
        raise ValueError(f"Invalid claim kind '{kind}'; expected D, C, or Q.")
    st_p = _state_path(root, cfg)
    hw: dict[str, int] = {"D": 0, "C": 0, "Q": 0}
    if st_p.is_file():
        loaded = yaml.safe_load(st_p.read_text(encoding="utf-8")) or {}
        if isinstance(loaded, dict):
            for k in ("D", "C", "Q"):
                hw[k] = int(loaded.get("high_water", loaded).get(k, 0))
    for cid in claims:
        m = ID_RE.match(cid)
        if m and m.group(1) == kind:
            hw[kind] = max(hw[kind], int(m.group(2)))
    hw[kind] += 1
    atomic_write_text(st_p, yaml.safe_dump({"high_water": hw}, sort_keys=True, allow_unicode=True))
    return f"{kind}-{hw[kind]:03d}"


def _dump_claim_markdown(fm: dict[str, Any], body: str) -> str:
    # Preserve clean key ordering
    key_order = [
        "id", "basis", "source", "status", "targets", "resolved_by",
        "statement", "scope", "runs", "refs", "depends_on", "evidence",
        "disclosed", "supersedes", "paper",
    ]
    ordered: dict[str, Any] = {}
    for k in key_order:
        if k in fm and fm[k] is not None:
            ordered[k] = fm[k]
    for k, v in fm.items():
        if k not in ordered and v is not None:
            ordered[k] = v
    y = yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True, width=100)
    b = body.strip()
    return f"---\n{y}---\n{b}\n" if b else f"---\n{y}---\n"


def parse_dep_arg(raw: str) -> dict[str, Any]:
    """Parse `ID:why` or `alias:ID@commit:why`."""
    parts = raw.split(":", 1)
    if len(parts) == 2 and XREPO_ID_RE.match(raw.split("@")[0]):
        # alias:C-001@sha:why
        left, rest = raw.split("@", 1) if "@" in raw else (raw, "")
        if ":" in rest:
            sha, why = rest.split(":", 1)
            return {"id": left.strip(), "commit": sha.strip(), "why": why.strip()}
        return {"id": left.strip(), "commit": rest.strip() or None, "why": ""}
    if len(parts) == 2:
        return {"id": parts[0].strip(), "why": parts[1].strip()}
    return {"id": raw.strip(), "why": ""}


def parse_evidence_arg(raw: str) -> dict[str, Any]:
    """Parse `RUN:FILE:KEY:VALUE` (handles `FILE:KEY` containing `:` carefully)."""
    # Split first `:` -> run; last `:` -> value; middle -> file:key
    first = raw.find(":")
    last = raw.rfind(":")
    if first == -1 or last == first:
        raise ValueError(f"Invalid evidence format '{raw}'; expected RUN:FILE:KEY:VALUE")
    run_id = raw[:first].strip()
    val = raw[last + 1 :].strip()
    metric = raw[first + 1 : last].strip()
    return {"run": run_id, "metric": metric, "value": val}


def create_claim(
    root: Path,
    cfg: RKConfig,
    *,
    kind: str,
    statement: str,
    scope: str = "",
    basis: str | None = None,
    source: Sequence[str] = (),
    targets: Sequence[str] = (),
    depends_on: Sequence[str] = (),
    evidence: Sequence[str] = (),
    runs: Sequence[str] = (),
    refs: Sequence[str] = (),
    paper: str | None = None,
    body: str = "",
    explicit_id: str | None = None,
) -> Claim:
    claims, _ = load_claims(root, cfg)
    kind = kind.upper()
    cid = explicit_id.strip() if explicit_id else allocate_next_id(root, cfg, kind, claims)
    if cid in claims:
        raise ValueError(f"Claim '{cid}' already exists.")

    fm: dict[str, Any] = {"id": cid}
    if kind == "D":
        if basis not in VALID_D_BASIS:
            raise ValueError(f"D- claim requires --basis in {sorted(VALID_D_BASIS)}")
        fm["basis"] = basis
        if source:
            fm["source"] = list(source) if len(source) > 1 else source[0]
    elif kind == "Q":
        fm["status"] = "open"
        if not targets:
            raise ValueError("Q- claim requires at least one --target ID")
        fm["targets"] = list(targets)

    fm["statement"] = statement.strip()
    if scope:
        fm["scope"] = scope.strip()
    if runs:
        fm["runs"] = list(runs)
    if refs:
        fm["refs"] = list(refs)
    if kind != "Q":
        fm["depends_on"] = [parse_dep_arg(x) for x in depends_on]
        fm["evidence"] = [parse_evidence_arg(x) for x in evidence]
    elif evidence:
        fm["evidence"] = [parse_evidence_arg(x) for x in evidence]
    if paper:
        fm["paper"] = paper.strip()

    out_p = root / cfg.claims_dir / f"{cid}.md"
    atomic_write_text(out_p, _dump_claim_markdown(fm, body))
    return parse_claim_file(out_p)


def resolve_question(
    root: Path,
    cfg: RKConfig,
    q_id: str,
    new_status: str,
    *,
    resolved_by: Sequence[str] = (),
    evidence: Sequence[str] = (),
    note: str = "",
) -> Claim:
    if new_status not in VALID_Q_STATUS:
        raise ValueError(f"Invalid Q status '{new_status}'; expected one of {sorted(VALID_Q_STATUS)}")
    claims, _ = load_claims(root, cfg)
    if q_id not in claims:
        raise ValueError(f"Question '{q_id}' not found.")
    cl = claims[q_id]
    if cl.kind != "Q":
        raise ValueError(f"'{q_id}' is not a Q- question.")

    fm = dict(cl.raw_frontmatter)
    fm["status"] = new_status
    rby = list(dict.fromkeys([*cl.resolved_by, *resolved_by]))
    evs = list(fm.get("evidence") or []) + [parse_evidence_arg(x) for x in evidence]
    if new_status == "resolved":
        if not rby and not evs:
            raise ValueError("Resolving a Q- as 'resolved' requires --by <ID|commit> or --evidence.")
        if q_id in rby:
            raise ValueError("A Q- cannot list itself in resolved_by.")
    if rby:
        fm["resolved_by"] = rby
    if evs:
        fm["evidence"] = evs
    body = cl.body
    if note.strip():
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        body = (body + f"\n\n[{stamp} {new_status}] {note.strip()}").strip()

    atomic_write_text(cl.path, _dump_claim_markdown(fm, body))
    return parse_claim_file(cl.path)


def supersede_claim(
    root: Path,
    cfg: RKConfig,
    old_id: str,
    new_id_or_statement: str,
    *,
    scope: str = "",
    basis: str | None = None,
    depends_on: Sequence[str] = (),
    evidence: Sequence[str] = (),
) -> tuple[Claim, Claim, dict[str, Any]]:
    """1-step ergonomic supersede: accepts either an existing NEW_ID or a brand-new statement string!"""
    claims, _ = load_claims(root, cfg)
    if old_id not in claims:
        raise ValueError(f"Claim '{old_id}' not found.")
    old_cl = claims[old_id]
    if old_cl.kind == "Q":
        raise ValueError("Use `rk claim resolve` for Q- items, not supersede.")

    # Decide whether 2nd arg is an existing claim ID or a new statement
    if ID_RE.match(new_id_or_statement.strip()) and new_id_or_statement.strip() in claims:
        new_cl = claims[new_id_or_statement.strip()]
        new_fm = dict(new_cl.raw_frontmatter)
        new_fm["supersedes"] = old_id
        atomic_write_text(new_cl.path, _dump_claim_markdown(new_fm, new_cl.body))
        new_cl = parse_claim_file(new_cl.path)
    else:
        eff_basis = basis or old_cl.basis
        eff_scope = scope or old_cl.scope
        eff_deps = list(depends_on) if depends_on else [
            (f"{d.id}@{d.commit}:{d.why}" if d.commit else f"{d.id}:{d.why}") for d in old_cl.depends_on
        ]
        new_cl = create_claim(
            root,
            cfg,
            kind=old_cl.kind,
            statement=new_id_or_statement,
            scope=eff_scope,
            basis=eff_basis,
            source=old_cl.source,
            depends_on=eff_deps,
            evidence=evidence,
            runs=old_cl.runs,
            paper=old_cl.paper,
        )
        new_fm = dict(new_cl.raw_frontmatter)
        new_fm["supersedes"] = old_id
        atomic_write_text(new_cl.path, _dump_claim_markdown(new_fm, new_cl.body))
        new_cl = parse_claim_file(new_cl.path)

    old_fm = dict(old_cl.raw_frontmatter)
    old_fm["status"] = "superseded"
    atomic_write_text(old_cl.path, _dump_claim_markdown(old_fm, old_cl.body))
    old_cl = parse_claim_file(old_cl.path)

    claims_updated, _ = load_claims(root, cfg)
    imp = compute_impact(root, cfg, claims_updated, [old_id])
    return old_cl, new_cl, imp


# ---------------------------------------------------------------------------
# Index Rendering (`RESEARCH.md` & `RESEARCH_ALL.md`)
# ---------------------------------------------------------------------------

def render_and_write_indices(
    root: Path,
    cfg: RKConfig,
    claims: dict[str, Claim],
    evals: dict[str, EvalState],
    run_statuses: dict[str, RunStatus],
) -> tuple[Path, Path]:
    """Atomically write short `RESEARCH.md` and full table `RESEARCH_ALL.md`."""
    paper_refs = scan_paper_refs(root, cfg)
    blind_ledger = read_blind_ledger_counts(root)

    # Counts
    d_active = [c for c in claims.values() if c.kind == "D" and c.explicit_status not in VALID_DC_EXPLICIT_STATUS]
    c_active = [c for c in claims.values() if c.kind == "C" and c.explicit_status not in VALID_DC_EXPLICIT_STATUS]
    q_all = [c for c in claims.values() if c.kind == "Q"]
    retired = [c for c in claims.values() if c.explicit_status in VALID_DC_EXPLICIT_STATUS]

    c_counts = {s: sum(1 for c in c_active if evals[c.id].status == s) for s in ("supported", "conditional", "challenged", "pending")}
    q_counts = {s: sum(1 for q in q_all if evals[q.id].status == s) for s in ("open", "resolved", "residual_risk")}

    # Reverse impact count for risk exposure
    dep_counts: dict[str, int] = {}
    for c in c_active:
        for src in evals[c.id].assumed_sources + evals[c.id].residual_sources:
            dep_counts[src] = dep_counts.get(src, 0) + 1

    lines: list[str] = [
        "# Research Status Index",
        "",
        "> Auto-generated by `rk index` (do NOT hand-edit). Read this page on session start; full table in `RESEARCH_ALL.md`.",
        "",
        "## Scope Boundaries",
        "",
        f"- **In scope**: {cfg.project_scope or '(not set in rk.yaml)'}",
        f"- **Out of scope**: {'; '.join(cfg.out_of_scope) if cfg.out_of_scope else '(none)'}",
        "",
        "## Action Required (Blocking / Attention)",
        "",
    ]

    pending_lines: list[str] = []
    # Open Q-
    for q in sorted(q_all, key=lambda x: x.id):
        if evals[q.id].status == "open":
            pending_lines.append(f"- **OPEN {q.id}** (targets {', '.join(q.targets)}): {q.statement}")
    # Challenged / pending C/D
    for cl in sorted(d_active + c_active, key=lambda x: x.id):
        ev = evals[cl.id]
        if ev.status in ("challenged", "pending"):
            pending_lines.append(f"- **{ev.status.upper()} {cl.id}**: {'; '.join(ev.reasons[:3])}")
        elif ev.unsealed_runs:
            pending_lines.append(f"- **UNSEALED RUNS on {cl.id}**: {', '.join(ev.unsealed_runs)} (ran on dirty git tree)")
    # Blind retest warnings (>1 touch)
    for bkey, entries in sorted(blind_ledger.items()):
        if len(entries) > 1:
            last = entries[-1]
            pending_lines.append(
                f"- **BLIND RETEST WARNING `{bkey}`**: touched **{len(entries)}x** "
                f"(last run=`{last.get('run_id')}`, reason=`{last.get('retest_reason')}`)"
            )
    # Stale / failed runs
    for rid, rst in sorted(run_statuses.items()):
        if rst.state in ("stale", "failed"):
            pending_lines.append(f"- **RUN `{rid}` [{rst.state}]**: {'; '.join(rst.reasons[:2])}")

    if pending_lines:
        lines.extend(pending_lines)
    else:
        lines.append("- None (all active runs fresh/sealed and 0 open questions).")

    lines.extend(["", "## Assumed Decisions & Residual Risks", ""])
    risk_lines: list[str] = []
    for d in sorted(d_active, key=lambda x: x.id):
        if d.basis == "assumed":
            n_aff = dep_counts.get(d.id, 0)
            risk_lines.append(f"- **Assumed {d.id}** (affects {n_aff} conclusions): {d.statement} [scope: {d.scope}]")
    for q in sorted(q_all, key=lambda x: x.id):
        if evals[q.id].status == "residual_risk":
            n_aff = dep_counts.get(q.id, 0)
            risk_lines.append(f"- **Residual Risk {q.id}** (targets {', '.join(q.targets)}, affects {n_aff}): {q.statement}")
    if risk_lines:
        lines.extend(risk_lines)
    else:
        lines.append("- None.")

    n_fresh = sum(1 for r in run_statuses.values() if r.state == "fresh")
    n_runs = len(run_statuses)
    lines.extend([
        "",
        "## Summary",
        "",
        f"- **Decisions (D-)**: {len(d_active)} active "
        f"(external {sum(1 for d in d_active if d.basis=='external')}, "
        f"empirical {sum(1 for d in d_active if d.basis=='empirical')}, "
        f"assumed {sum(1 for d in d_active if d.basis=='assumed')})",
        f"- **Claims (C-)**: {len(c_active)} active "
        f"(supported {c_counts['supported']}, conditional {c_counts['conditional']}, "
        f"challenged {c_counts['challenged']}, pending {c_counts['pending']})",
        f"- **Questions (Q-)**: {len(q_all)} total "
        f"(open {q_counts['open']}, resolved {q_counts['resolved']}, residual_risk {q_counts['residual_risk']})",
        f"- **Retired**: {len(retired)} | **Runs**: {n_fresh}/{n_runs} fresh & sealed | **Storage**: `{cfg.storage}`",
        "",
    ])

    short_p = root / "RESEARCH.md"
    atomic_write_text(short_p, "\n".join(lines))

    # Full table RESEARCH_ALL.md
    full_lines = [
        "# Research Claims Full Table",
        "",
        "> Auto-generated by `rk index` (do NOT hand-edit).",
        "",
        "| ID | Kind | Status | Basis/Targets | Runs | Paper | Statement |",
        "| :--- | :---: | :---: | :--- | :--- | :--- | :--- |",
    ]
    for cid in sorted(claims.keys()):
        cl = claims[cid]
        ev = evals[cid]
        bt = cl.basis or (", ".join(cl.targets) if cl.targets else "-")
        rlist = sorted({e.run for e in cl.evidence if e.run} | set(cl.runs))
        plocs = paper_refs.get(cid, [])
        pstr = cl.paper or ("; ".join(plocs[:2]) if plocs else "-")
        stmt = cl.statement.replace("|", "\\|")
        full_lines.append(
            f"| {cid} | {cl.kind} | `{ev.status}` | {bt} | {', '.join(rlist) or '-'} | {pstr} | {stmt} |"
        )
    full_lines.append("")
    full_p = root / "RESEARCH_ALL.md"
    atomic_write_text(full_p, "\n".join(full_lines))
    return short_p, full_p
