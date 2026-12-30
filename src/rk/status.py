"""Lock-free millisecond stale detection and automatic run dependency DAG (`rk status`)."""
from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any, Sequence

from .config import RKConfig, fingerprint_path, sha256_file_full
from .provenance import load_all_manifests


@dataclasses.dataclass
class RunStatus:
    run_id: str
    state: str  # "fresh" | "stale" | "unsealed" | "failed" | "never_run"
    reasons: list[str]
    manifest: dict[str, Any] | None
    upstream_runs: list[str] = dataclasses.field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "state": self.state,
            "reasons": self.reasons,
            "upstream_runs": self.upstream_runs,
            "sealed": bool(self.manifest.get("sealed")) if self.manifest else False,
            "git_sha": (self.manifest.get("git") or {}).get("sha") if self.manifest else None,
            "blind_touch_count": ((self.manifest.get("blind") or {}).get("touch_count", 0)) if self.manifest else 0,
        }


def infer_run_dag(cfg: RKConfig, manifests: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    """Infer upstream run dependencies purely from output -> input path overlap (zero manual DAG)."""
    out_owner: dict[str, str] = {}
    for rid, m in manifests.items():
        for op in (m.get("outputs") or {}).keys():
            out_owner[op.rstrip("/")] = rid
    for sname, sp in cfg.steps.items():
        for op in sp.outputs:
            out_owner.setdefault(op.rstrip("/"), sname)

    all_ids = sorted(set(manifests.keys()) | set(cfg.steps.keys()))
    edges: dict[str, list[str]] = {}
    for rid in all_ids:
        inps: set[str] = set()
        if rid in manifests:
            inps |= set((manifests[rid].get("inputs") or {}).keys())
        if rid in cfg.steps:
            inps |= set(cfg.steps[rid].inputs)
        ups: set[str] = set()
        for inp in inps:
            inp_n = inp.rstrip("/")
            for op, owner in out_owner.items():
                if owner != rid and (inp_n == op or inp_n.startswith(op + "/")):
                    ups.add(owner)
        edges[rid] = sorted(ups)
    return edges


def check_runs_status(
    root: Path,
    cfg: RKConfig,
    *,
    run_ids: Sequence[str] | None = None,
    full_hash: bool = False,
) -> dict[str, RunStatus]:
    """Compare all recorded `runs/*.manifest.json` against current files (lock-free)."""
    manifests = load_all_manifests(root, cfg)
    dag = infer_run_dag(cfg, manifests)
    all_ids = sorted(set(manifests.keys()) | set(cfg.steps.keys()))
    target_ids = list(run_ids) if run_ids else all_ids

    # First evaluate direct (local) freshness for all runs so transitive staleness propagates
    local_status: dict[str, RunStatus] = {}
    for rid in all_ids:
        m = manifests.get(rid)
        if m is None:
            local_status[rid] = RunStatus(
                run_id=rid,
                state="never_run",
                reasons=["no runs/<id>.manifest.json found"],
                manifest=None,
                upstream_runs=dag.get(rid, []),
            )
            continue

        reasons: list[str] = []
        exit_code = int(m.get("exit_code", 0))
        if exit_code != 0:
            reasons.append(f"last run exited with code {exit_code}")

        # 1. Code dependencies (always full SHA-256)
        for rel, expected_sha in (m.get("code_deps") or {}).items():
            fp = root / rel
            if not fp.is_file():
                reasons.append(f"code dep missing: {rel}")
            else:
                cur_sha = sha256_file_full(fp)
                if cur_sha != expected_sha:
                    reasons.append(f"code dep modified: {rel}")

        # 2. Inputs (match hash_mode recorded in manifest unless --full-hash forced)
        for rel, meta in (m.get("inputs") or {}).items():
            fp = (root / rel).resolve() if not Path(rel).is_absolute() else Path(rel).resolve()
            if not meta.get("exists", True):
                continue
            want_full = full_hash or (meta.get("hash_mode") == "sha256")
            cur = fingerprint_path(fp, large_file_mb=cfg.large_file_mb, full_hash=want_full)
            if not cur["exists"]:
                reasons.append(f"input missing: {rel}")
            elif cur["sha256"] != meta.get("sha256"):
                reasons.append(f"input modified: {rel}")

        # 3. Outputs
        for rel, meta in (m.get("outputs") or {}).items():
            fp = (root / rel).resolve() if not Path(rel).is_absolute() else Path(rel).resolve()
            want_full = full_hash or (meta.get("hash_mode") == "sha256")
            cur = fingerprint_path(fp, large_file_mb=cfg.large_file_mb, full_hash=want_full)
            if not cur["exists"]:
                reasons.append(f"output missing: {rel}")
            elif cur["sha256"] != meta.get("sha256"):
                reasons.append(f"output modified: {rel}")

        # 4. Step recipe drift (if defined in rk.yaml)
        if rid in cfg.steps and cfg.steps[rid].cmd and cfg.steps[rid].cmd != m.get("cmd"):
            reasons.append("rk.yaml step cmd changed")

        if m.get("mutated_during_run"):
            reasons.append(f"code mutated mid-run: {', '.join(m['mutated_during_run'])}")

        if exit_code != 0:
            state = "failed"
        elif reasons:
            state = "stale"
        elif not bool(m.get("sealed", False)):
            reasons.append("unsealed (ran on dirty git working tree)")
            state = "unsealed"
        else:
            state = "fresh"

        local_status[rid] = RunStatus(
            run_id=rid,
            state=state,
            reasons=reasons,
            manifest=m,
            upstream_runs=dag.get(rid, []),
        )

    # Propagate upstream staleness transitively
    def _propagate(rid: str, visiting: set[str]) -> RunStatus:
        st = local_status[rid]
        if rid in visiting:
            return st
        visiting.add(rid)
        for up in st.upstream_runs:
            if up in local_status:
                ust = _propagate(up, visiting)
                if ust.state in ("stale", "failed", "never_run"):
                    msg = f"upstream run '{up}' is {ust.state}"
                    if msg not in st.reasons:
                        st.reasons.append(msg)
                    if st.state in ("fresh", "unsealed"):
                        st.state = "stale"
        visiting.remove(rid)
        return st

    for rid in all_ids:
        _propagate(rid, set())

    result: dict[str, RunStatus] = {}
    for rid in target_ids:
        if rid in local_status:
            result[rid] = local_status[rid]
        else:
            result[rid] = RunStatus(
                run_id=rid,
                state="never_run",
                reasons=[f"unknown run '{rid}' (not in runs/ or rk.yaml steps)"],
                manifest=None,
                upstream_runs=[],
            )
    return result


def format_dag_ascii(
    statuses: dict[str, RunStatus],
    target_ids: Sequence[str] | None = None,
) -> str:
    """Render clean multi-target ASCII dependency tree (fixes `dvc dag` multi-arg error)."""
    roots = list(target_ids) if target_ids else sorted(statuses.keys())
    lines: list[str] = []

    def _walk(rid: str, indent: int, seen: set[str]) -> None:
        st = statuses.get(rid)
        tag = f"[{st.state}]" if st else "[unknown]"
        prefix = "  " * indent + ("└─ " if indent > 0 else "")
        if rid in seen:
            lines.append(f"{prefix}{rid} {tag} (seen)")
            return
        seen.add(rid)
        lines.append(f"{prefix}{rid} {tag}")
        if st:
            for up in st.upstream_runs:
                _walk(up, indent + 1, set(seen))

    for r in roots:
        _walk(r, 0, set())
    return "\n".join(lines) if lines else "(no runs or steps defined)"
