"""Configuration loading, repository root discovery, Git inspection, and deterministic hashing."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

DEFAULT_IGNORED_NAMES = {
    ".git",
    ".DS_Store",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    ".rk",
}

DEFAULT_AST_RULES: dict[str, Any] = {
    "enabled": [
        "silent-except-pass",
        "silent-except-continue",
        "sigsegv-swallow",
        "truth-fallback",
        "hardcoded-fig-metric",
    ],
    "truth_symbols": [
        "V_true",
        "y_true",
        "L_n1_true",
        "conv_true",
    ],
    "fig_script_globs": [
        "**/make_*fig*.py",
        "**/plot_*.py",
    ],
    "ignore_globs": [
        "tests/**",
        "**/test_*.py",
        "work/**",
        "_archive/**",
    ],
}

DEFAULT_JSON_GATES: dict[str, Any] = {
    "fail_bool_keys": [
        "passed",
        "ok",
        "gate0_passed",
        "all_finite",
        "strict_pass",
    ],
    "fail_count_patterns": [
        r"^n_.*fail.*$",
        r"^n_.*err.*$",
        r"^n_dropped$",
        r"^n_skipped$",
        r"^n_diverged$",
        r"^n_nonconv_dropped$",
    ],
    "thresholds": [],
    "rank_check_enabled": True,
}


@dataclasses.dataclass
class StepSpec:
    name: str
    cmd: str
    inputs: list[str] = dataclasses.field(default_factory=list)
    outputs: list[str] = dataclasses.field(default_factory=list)
    deps: list[str] = dataclasses.field(default_factory=list)
    blind: str | None = None
    desc: str = ""


@dataclasses.dataclass
class BindingSpec:
    name: str
    metric: str
    run: str | None = None
    fmt: str | None = None
    scale: float = 1.0
    suffix: str = ""


@dataclasses.dataclass
class RKConfig:
    project_scope: str = ""
    out_of_scope: list[str] = dataclasses.field(default_factory=list)
    claims_dir: str = "claims"
    runs_dir: str = "runs"
    paper_dir: str = "paper"
    generated_dir: str = "paper/generated"
    storage: str = "git_only"  # "git_only" | "blob"
    blob_max_dir_files: int = 1000
    large_file_mb: float = 50.0
    excluded_paths: list[str] = dataclasses.field(default_factory=lambda: ["work"])
    source_paths: list[str] = dataclasses.field(default_factory=lambda: ["exp", "src", "code", "pipeline"])
    audit_ignore_funcs: list[str] = dataclasses.field(
        default_factory=lambda: ["parse_args", "_build_parser", "build_parser"]
    )
    audit_ignore_paths: list[str] = dataclasses.field(default_factory=list)
    expected_matrix: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    ast_rules: dict[str, Any] = dataclasses.field(default_factory=lambda: copy_dict(DEFAULT_AST_RULES))
    json_gates: dict[str, Any] = dataclasses.field(default_factory=lambda: copy_dict(DEFAULT_JSON_GATES))
    steps: dict[str, StepSpec] = dataclasses.field(default_factory=dict)
    bindings: dict[str, BindingSpec] = dataclasses.field(default_factory=dict)
    links_upstreams: dict[str, str] = dataclasses.field(default_factory=dict)
    links_downstreams: dict[str, str] = dataclasses.field(default_factory=dict)
    aggregate_run_warn_threshold: int = 25


def copy_dict(d: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(d))


def find_repo_root(start: Path | str | None = None) -> Path:
    """Locate repository root by searching upwards for `rk.yaml`, `claims/`, or `.git`."""
    cur = Path(start).resolve() if start is not None else Path.cwd().resolve()
    if cur.is_file():
        cur = cur.parent
    candidates = [cur, *cur.parents]
    for d in candidates:
        if (d / "rk.yaml").is_file():
            return d
    for d in candidates:
        if (d / "claims").is_dir():
            return d
    for d in candidates:
        if (d / ".git").exists():
            return d
    return cur


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy_dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(root: Path) -> RKConfig:
    cfg_path = root / "rk.yaml"
    raw: dict[str, Any] = {}
    if cfg_path.is_file():
        loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw = loaded

    cfg = RKConfig(
        project_scope=str(raw.get("project_scope", "") or ""),
        out_of_scope=[str(x) for x in (raw.get("out_of_scope") or [])],
        claims_dir=str(raw.get("claims_dir", "claims")),
        runs_dir=str(raw.get("runs_dir", "runs")),
        paper_dir=str(raw.get("paper_dir", "paper")),
        generated_dir=str(raw.get("generated_dir", "paper/generated")),
        storage=str(raw.get("storage", "git_only")),
        blob_max_dir_files=int(raw.get("blob_max_dir_files", 1000)),
        large_file_mb=float(raw.get("large_file_mb", 50.0)),
        excluded_paths=[str(x) for x in (raw.get("excluded_paths", ["work"]) or [])],
        source_paths=[str(x) for x in (raw.get("source_paths", ["exp", "src", "code", "pipeline"]) or [])],
        audit_ignore_funcs=[
            str(x) for x in (raw.get("audit_ignore_funcs", ["parse_args", "_build_parser", "build_parser"]) or [])
        ],
        audit_ignore_paths=[str(x) for x in (raw.get("audit_ignore_paths") or [])],
        expected_matrix=list(raw.get("expected_matrix") or []),
        ast_rules=_deep_merge(DEFAULT_AST_RULES, raw.get("ast_rules") or {}),
        json_gates=_deep_merge(DEFAULT_JSON_GATES, raw.get("json_gates") or {}),
        aggregate_run_warn_threshold=int(raw.get("aggregate_run_warn_threshold", 25)),
    )

    for sname, sraw in (raw.get("steps") or {}).items():
        if not isinstance(sraw, dict):
            continue
        cfg.steps[str(sname)] = StepSpec(
            name=str(sname),
            cmd=str(sraw.get("cmd", "")),
            inputs=[str(x) for x in (sraw.get("in") or sraw.get("inputs") or [])],
            outputs=[str(x) for x in (sraw.get("out") or sraw.get("outputs") or [])],
            deps=[str(x) for x in (sraw.get("deps") or [])],
            blind=str(sraw["blind"]) if sraw.get("blind") else None,
            desc=str(sraw.get("desc", "")),
        )

    for bname, braw in (raw.get("bindings") or {}).items():
        if isinstance(braw, str):
            cfg.bindings[str(bname)] = BindingSpec(name=str(bname), metric=braw)
        elif isinstance(braw, dict):
            cfg.bindings[str(bname)] = BindingSpec(
                name=str(bname),
                metric=str(braw.get("metric", "")),
                run=str(braw["run"]) if braw.get("run") else None,
                fmt=str(braw["fmt"]) if braw.get("fmt") else None,
                scale=float(braw.get("scale", 1.0)),
                suffix=str(braw.get("suffix", "")),
            )

    # Cross-repo links (either in rk.yaml `links:` or claims/_links.yaml)
    links_raw = raw.get("links") or {}
    links_file = root / cfg.claims_dir / "_links.yaml"
    if not links_raw and links_file.is_file():
        loaded_links = yaml.safe_load(links_file.read_text(encoding="utf-8"))
        if isinstance(loaded_links, dict):
            links_raw = loaded_links
    cfg.links_upstreams = {str(k): str(v) for k, v in (links_raw.get("upstreams") or {}).items()}
    cfg.links_downstreams = {str(k): str(v) for k, v in (links_raw.get("downstreams") or {}).items()}
    return cfg


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n")


def rel_posix(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return os.path.relpath(path.resolve(), root.resolve()).replace("\\", "/")


def _is_ignored(path: Path) -> bool:
    for part in path.parts:
        if part in DEFAULT_IGNORED_NAMES:
            return True
    if path.suffix in (".pyc", ".pyo"):
        return True
    return False


def sha256_file_full(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def sha256_file_sampled(path: Path, sample_bytes: int = 65536) -> str:
    """Fast O(1) content fingerprint for multi-GB datasets: size + head/mid/tail 64KB chunks."""
    size = path.stat().st_size
    h = hashlib.sha256()
    h.update(f"sampled_64k:{size}:".encode("ascii"))
    with path.open("rb") as fh:
        h.update(fh.read(sample_bytes))
        if size > sample_bytes * 2:
            fh.seek(max(0, (size // 2) - (sample_bytes // 2)))
            h.update(fh.read(sample_bytes))
        if size > sample_bytes:
            fh.seek(max(0, size - sample_bytes))
            h.update(fh.read(sample_bytes))
    return h.hexdigest()


def fingerprint_path(
    path: Path,
    *,
    large_file_mb: float = 50.0,
    full_hash: bool = False,
) -> dict[str, Any]:
    """Deterministically fingerprint a file or directory."""
    if not path.exists():
        return {"exists": False, "kind": "missing", "size": 0, "n_files": 0, "hash_mode": "missing", "sha256": None}

    threshold_bytes = int(max(1.0, large_file_mb) * 1024 * 1024)
    if path.is_file():
        size = path.stat().st_size
        if (not full_hash) and size > threshold_bytes:
            return {
                "exists": True,
                "kind": "file",
                "size": size,
                "n_files": 1,
                "hash_mode": "sampled_64k",
                "sha256": sha256_file_sampled(path),
            }
        return {
            "exists": True,
            "kind": "file",
            "size": size,
            "n_files": 1,
            "hash_mode": "sha256",
            "sha256": sha256_file_full(path),
        }

    # Directory: deterministic sorted hash over non-ignored files
    tree = hashlib.sha256()
    total_size = 0
    n_files = 0
    used_sampled = False
    entries: list[tuple[str, Path]] = []
    for root_dir, dirs, files in os.walk(path):
        dirs[:] = sorted(d for d in dirs if d not in DEFAULT_IGNORED_NAMES)
        for fn in sorted(files):
            fp = Path(root_dir) / fn
            if _is_ignored(fp):
                continue
            rel = fp.relative_to(path).as_posix()
            entries.append((rel, fp))
    entries.sort(key=lambda x: x[0])

    for rel, fp in entries:
        size = fp.stat().st_size
        total_size += size
        n_files += 1
        if (not full_hash) and size > threshold_bytes:
            fh_hex = sha256_file_sampled(fp)
            mode = "sampled_64k"
            used_sampled = True
        else:
            fh_hex = sha256_file_full(fp)
            mode = "sha256"
        tree.update(f"{rel}\0{size}\0{mode}\0{fh_hex}\n".encode("utf-8"))

    return {
        "exists": True,
        "kind": "dir",
        "size": total_size,
        "n_files": n_files,
        "hash_mode": "sampled_64k" if used_sampled else "sha256",
        "sha256": tree.hexdigest(),
    }


def _git(root: Path, *args: str, keep_leading: bool = False) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=15,
        )
        out = proc.stdout.rstrip("\r\n") if keep_leading else proc.stdout.strip()
        return proc.returncode, out
    except Exception:
        return 1, ""


def git_info(root: Path, *, ignore_paths: set[str] | None = None) -> dict[str, Any]:
    """Return structured Git provenance for `root`."""
    rc, top = _git(root, "rev-parse", "--show-toplevel")
    if rc != 0 or not top:
        return {
            "is_git": False,
            "sha": None,
            "root_commit": None,
            "branch": None,
            "dirty": True,
            "dirty_files": [],
            "diff_sha256": None,
        }
    _, sha = _git(root, "rev-parse", "HEAD")
    _, root_commits = _git(root, "rev-list", "--max-parents=0", "HEAD")
    root_commit = root_commits.splitlines()[0].strip() if root_commits else None
    _, branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    _, porcelain = _git(root, "status", "--porcelain=v1", "--untracked-files=all", keep_leading=True)

    ignore_set = ignore_paths or set()
    dirty_files: list[str] = []
    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        p = line[3:].strip()
        if " -> " in p:
            p = p.split(" -> ", 1)[1].strip()
        p = p.strip('"')
        # Ignore generated indices, rk manifests, and explicitly declared run output paths
        if p in ignore_set or p in ("RESEARCH.md", "RESEARCH_ALL.md"):
            continue
        if any(p == ig.rstrip("/") or p.startswith(ig.rstrip("/") + "/") for ig in ignore_set):
            continue
        if p.startswith("runs/") and p.endswith(".manifest.json"):
            continue
        dirty_files.append(p)

    dirty = len(dirty_files) > 0
    diff_sha: str | None = None
    if dirty:
        _, diff_txt = _git(root, "diff", "HEAD")
        diff_sha = hashlib.sha256((diff_txt + "\n" + "\n".join(sorted(dirty_files))).encode("utf-8")).hexdigest()[:16]

    return {
        "is_git": True,
        "sha": sha or None,
        "root_commit": root_commit,
        "branch": branch or None,
        "dirty": dirty,
        "dirty_files": sorted(dirty_files),
        "diff_sha256": diff_sha,
    }


def environment_fingerprint(root: Path) -> dict[str, Any]:
    env_fp: dict[str, Any] = {
        "host": platform.node(),
        "os": f"{platform.system()}-{platform.machine()}",
        "python": platform.python_version(),
    }
    for fname in ("uv.lock", "pyproject.toml"):
        fp = root / fname
        if fp.is_file():
            env_fp[f"{fname}_sha256"] = sha256_file_full(fp)[:16]
    return env_fp
