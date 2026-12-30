"""Runtime provenance wrapper (`rk run`), automatic Python `sys.modules` capture, and out-of-repo blind lock."""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

from .config import (
    RKConfig,
    StepSpec,
    atomic_write_json,
    environment_fingerprint,
    find_repo_root,
    fingerprint_path,
    git_info,
    load_config,
    rel_posix,
    sha256_file_full,
)

MANIFEST_SCHEMA = "rk-manifest/v3"

_SITECUSTOMIZE_CODE = r'''
import atexit, json, os, sys
from pathlib import Path

# Chain any existing sitecustomize if present later on sys.path
_this_dir = str(Path(__file__).resolve().parent)
for _p in list(sys.path):
    if _p and os.path.abspath(_p) != _this_dir:
        _cand = os.path.join(_p, "sitecustomize.py")
        if os.path.isfile(_cand):
            try:
                exec(compile(open(_cand, "rb").read(), _cand, "exec"), {"__file__": _cand, "__name__": "sitecustomize"})
            except Exception:
                pass
            break

_cap_file = os.environ.get("RK_CAPTURE_MODULES_FILE")
_repo_root = os.environ.get("RK_REPO_ROOT")

def _rk_dump_modules():
    if not _cap_file or not _repo_root:
        return
    try:
        root_p = Path(_repo_root).resolve()
        mods = set()
        for m in list(sys.modules.values()):
            f = getattr(m, "__file__", None)
            if not f or not isinstance(f, str):
                continue
            try:
                fp = Path(f).resolve()
            except Exception:
                continue
            if not fp.is_file():
                continue
            if fp.suffix not in (".py", ".so", ".pyd"):
                continue
            try:
                rel = fp.relative_to(root_p).as_posix()
            except ValueError:
                continue
            parts = rel.split("/")
            if any(x in parts for x in (".venv", "venv", "site-packages", "__pycache__", ".git", ".rk")):
                continue
            mods.add(rel)
        # Also include __main__ script if inside repo
        if sys.argv and sys.argv[0]:
            try:
                sp = Path(sys.argv[0]).resolve()
                if sp.is_file():
                    rel = sp.relative_to(root_p).as_posix()
                    mods.add(rel)
            except Exception:
                pass
        if mods:
            with open(_cap_file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(sorted(mods)) + "\n")
    except Exception:
        pass

atexit.register(_rk_dump_modules)
'''


class BlindLockError(RuntimeError):
    """Raised when an already-consumed blind test split is accessed without explicit retest authorization."""


def default_blind_ledger_path() -> Path:
    env_p = os.environ.get("RK_BLIND_LEDGER")
    if env_p:
        return Path(env_p).expanduser().resolve()
    return (Path.home() / ".local" / "state" / "rk" / "blind_ledger.jsonl").resolve()


def _repo_identity(root: Path, ginfo: dict[str, Any]) -> str:
    rc = ginfo.get("root_commit")
    if rc:
        return f"{root.name}@{rc[:12]}"
    return f"{root.name}@{hashlib.sha256(str(root.resolve()).encode('utf-8')).hexdigest()[:12]}"


def acquire_blind_touch(
    root: Path,
    ginfo: dict[str, Any],
    *,
    run_id: str,
    blind_key: str,
    argv: Sequence[str],
    allow_retest: bool = False,
    retest_reason: str = "",
) -> dict[str, Any]:
    """Atomically check & record a blind split touch in the out-of-repo ledger BEFORE data access."""
    ledger_path = default_blind_ledger_path()
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = ledger_path.with_suffix(".lock")
    repo_id = _repo_identity(root, ginfo)
    canonical_key = f"{repo_id}::{blind_key.strip()}"

    with lock_path.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            prev_entries: list[dict[str, Any]] = []
            if ledger_path.is_file():
                for line in ledger_path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if rec.get("canonical_key") == canonical_key:
                        prev_entries.append(rec)

            touch_index = len(prev_entries) + 1
            if touch_index > 1:
                if not allow_retest:
                    prev_ts = prev_entries[-1].get("timestamp", "?")
                    prev_run = prev_entries[-1].get("run_id", "?")
                    raise BlindLockError(
                        f"REFUSED blind split touch #{touch_index} for '{blind_key}' "
                        f"(already touched {len(prev_entries)}x; last run='{prev_run}' at {prev_ts}). "
                        f"Pass --allow-retest --retest-reason '...' ONLY with explicit approval."
                    )
                if not retest_reason.strip():
                    raise BlindLockError("--allow-retest requires a non-empty --retest-reason.")

            entry = {
                "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
                "canonical_key": canonical_key,
                "repo_id": repo_id,
                "blind_key": blind_key.strip(),
                "touch_count": touch_index,
                "run_id": run_id,
                "git_sha": ginfo.get("sha"),
                "git_dirty": bool(ginfo.get("dirty")),
                "argv": list(argv),
                "retest_reason": retest_reason.strip() if touch_index > 1 else "",
            }
            with ledger_path.open("a", encoding="utf-8") as afh:
                afh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                afh.flush()
                os.fsync(afh.fileno())
            return {
                "blind_key": blind_key.strip(),
                "canonical_key": canonical_key,
                "touch_count": touch_index,
                "ledger_path": str(ledger_path),
                "retest_reason": entry["retest_reason"],
            }
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


def read_blind_ledger_counts(root: Path, ginfo: dict[str, Any] | None = None) -> dict[str, list[dict[str, Any]]]:
    """Read all ledger entries belonging to this repository keyed by blind_key."""
    ledger_path = default_blind_ledger_path()
    if not ledger_path.is_file():
        return {}
    gi = ginfo if ginfo is not None else git_info(root)
    repo_id = _repo_identity(root, gi)
    out: dict[str, list[dict[str, Any]]] = {}
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("repo_id") == repo_id:
            bk = str(rec.get("blind_key", ""))
            out.setdefault(bk, []).append(rec)
    return out


def _detect_code_files_from_argv(root: Path, argv: Sequence[str], excluded: set[str]) -> set[str]:
    """Automatically detect in-repo script/source files mentioned on the command line."""
    found: set[str] = set()
    code_exts = {".py", ".m", ".sh", ".R", ".jl", ".cpp", ".c", ".h", ".hpp", ".sql"}
    for tok in argv:
        if tok.startswith("-") or len(tok) > 260:
            continue
        # Handle `-m pkg.mod` style Python module invocations
        cand = Path(tok)
        fp = (root / cand).resolve() if not cand.is_absolute() else cand.resolve()
        if fp.is_file() and fp.suffix in code_exts:
            try:
                rel = fp.relative_to(root.resolve()).as_posix()
                if rel not in excluded:
                    found.add(rel)
            except ValueError:
                pass
    # Also check `-m module.name`
    for idx, tok in enumerate(argv):
        if tok == "-m" and idx + 1 < len(argv):
            mod = argv[idx + 1]
            rel_py = mod.replace(".", "/") + ".py"
            if (root / rel_py).is_file():
                found.add(rel_py)
            rel_pkg = mod.replace(".", "/") + "/__init__.py"
            if (root / rel_pkg).is_file():
                found.add(rel_pkg)
    return found


def _expand_dep_paths(root: Path, dep_specs: Sequence[str]) -> set[str]:
    files: set[str] = set()
    for ds in dep_specs:
        p = (root / ds).resolve() if not Path(ds).is_absolute() else Path(ds).resolve()
        if p.is_file():
            files.add(rel_posix(p, root))
        elif p.is_dir():
            for r, dirs, fns in os.walk(p):
                dirs[:] = sorted(d for d in dirs if d not in (".git", "__pycache__", ".venv", "venv"))
                for fn in sorted(fns):
                    fp = Path(r) / fn
                    if fp.suffix in (".pyc", ".pyo") or fn == ".DS_Store":
                        continue
                    files.add(rel_posix(fp, root))
    return files


def manifest_path(root: Path, cfg: RKConfig, run_id: str) -> Path:
    return root / cfg.runs_dir / f"{run_id}.manifest.json"


def load_manifest(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_all_manifests(root: Path, cfg: RKConfig) -> dict[str, dict[str, Any]]:
    rdir = root / cfg.runs_dir
    if not rdir.is_dir():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for p in sorted(rdir.glob("*.manifest.json")):
        try:
            data = load_manifest(p)
            rid = str(data.get("run_id") or p.name.removesuffix(".manifest.json"))
            out[rid] = data
        except (OSError, json.JSONDecodeError):
            continue
    return out


def run_step_or_command(
    root: Path,
    cfg: RKConfig,
    *,
    run_id: str,
    cmd: str | Sequence[str] | None = None,
    inputs: Sequence[str] = (),
    outputs: Sequence[str] = (),
    deps: Sequence[str] = (),
    blind: str | None = None,
    allow_retest: bool = False,
    retest_reason: str = "",
    cascade: bool = False,
    full_hash: bool = False,
) -> dict[str, Any]:
    """Execute a step or ad-hoc command with automatic runtime provenance sealing."""
    step: StepSpec | None = cfg.steps.get(run_id)
    if cmd is None:
        if step is None or not step.cmd:
            raise ValueError(f"Run '{run_id}' has no command provided and is not defined in rk.yaml steps.")
        cmd_str = step.cmd
        use_shell = True
        argv_display = shlex.split(cmd_str)
    elif isinstance(cmd, str):
        cmd_str = cmd
        use_shell = True
        argv_display = shlex.split(cmd_str)
    else:
        argv_display = [str(x) for x in cmd]
        cmd_str = shlex.join(argv_display)
        use_shell = False

    all_inputs = list(dict.fromkeys([*(step.inputs if step else []), *inputs]))
    all_outputs = list(dict.fromkeys([*(step.outputs if step else []), *outputs]))
    all_deps = list(dict.fromkeys([*(step.deps if step else []), *deps]))
    eff_blind = blind or (step.blind if step else None)

    # Optional explicit --cascade: rebuild stale upstream recipe steps first
    if cascade and step is not None:
        from .status import check_runs_status

        st_map = check_runs_status(root, cfg, full_hash=full_hash)
        out_owner: dict[str, str] = {}
        for sname, sp in cfg.steps.items():
            for op in sp.outputs:
                out_owner[op.rstrip("/")] = sname
        for inp in all_inputs:
            inp_norm = inp.rstrip("/")
            for op, owner in out_owner.items():
                if owner != run_id and (inp_norm == op or inp_norm.startswith(op + "/")):
                    ost = st_map.get(owner)
                    if ost is None or ost.state != "fresh":
                        run_step_or_command(
                            root,
                            cfg,
                            run_id=owner,
                            cascade=True,
                            full_hash=full_hash,
                        )

    # Pre-run provenance snapshot: ignore declared outputs of this run & known recipe steps (they are hashed explicitly!)
    known_outs: set[str] = set(all_outputs)
    for sp in cfg.steps.values():
        known_outs.update(sp.outputs)
    for m_prev in load_all_manifests(root, cfg).values():
        known_outs.update((m_prev.get("outputs") or {}).keys())
    ginfo = git_info(root, ignore_paths=known_outs)
    blind_record: dict[str, Any] | None = None
    if eff_blind:
        blind_record = acquire_blind_touch(
            root,
            ginfo,
            run_id=run_id,
            blind_key=eff_blind,
            argv=argv_display,
            allow_retest=allow_retest,
            retest_reason=retest_reason,
        )

    pre_inputs: dict[str, dict[str, Any]] = {}
    for inp in all_inputs:
        fp = (root / inp).resolve() if not Path(inp).is_absolute() else Path(inp).resolve()
        key = rel_posix(fp, root)
        pre_inputs[key] = fingerprint_path(fp, large_file_mb=cfg.large_file_mb, full_hash=full_hash)

    out_set_rel = {rel_posix((root / o).resolve() if not Path(o).is_absolute() else Path(o).resolve(), root) for o in all_outputs}
    pre_code_files = _expand_dep_paths(root, all_deps) | _detect_code_files_from_argv(root, argv_display, out_set_rel)
    pre_code_hashes = {
        rel: sha256_file_full(root / rel) for rel in sorted(pre_code_files) if (root / rel).is_file()
    }

    started_at = dt.datetime.now(dt.timezone.utc).isoformat()
    t0 = time.perf_counter()

    # Prepare automatic Python sys.modules capture via temporary sitecustomize.py
    with tempfile.TemporaryDirectory(prefix="rk_cap_") as tmpd:
        tmp_path = Path(tmpd)
        (tmp_path / "sitecustomize.py").write_text(_SITECUSTOMIZE_CODE, encoding="utf-8")
        cap_file = tmp_path / "captured_modules.jsonl"

        env = dict(os.environ)
        prev_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{tmp_path}{os.pathsep}{prev_pp}" if prev_pp else str(tmp_path)
        env["RK_CAPTURE_MODULES_FILE"] = str(cap_file)
        env["RK_REPO_ROOT"] = str(root.resolve())
        env["RK_RUN_ID"] = run_id

        proc = subprocess.run(
            cmd_str if use_shell else argv_display,
            shell=use_shell,
            cwd=str(root),
            env=env,
        )
        exit_code = int(proc.returncode)

        captured_mods: set[str] = set()
        if cap_file.is_file():
            for line in cap_file.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    arr = json.loads(line)
                    if isinstance(arr, list):
                        for m in arr:
                            if isinstance(m, str) and m not in out_set_rel:
                                captured_mods.add(m)
                except json.JSONDecodeError:
                    continue

    wall_s = round(time.perf_counter() - t0, 4)
    finished_at = dt.datetime.now(dt.timezone.utc).isoformat()

    # Verify no pre-run code dep mutated during execution
    all_code_files = sorted(pre_code_files | captured_mods)
    post_code_hashes: dict[str, str] = {}
    mutated_files: list[str] = []
    for rel in all_code_files:
        fp = root / rel
        if fp.is_file():
            h = sha256_file_full(fp)
            post_code_hashes[rel] = h
            if rel in pre_code_hashes and pre_code_hashes[rel] != h:
                mutated_files.append(rel)

    # Also verify git dirty didn't cover any code file that was modified
    code_dirty_files = [f for f in ginfo.get("dirty_files", []) if f in post_code_hashes]

    post_outputs: dict[str, dict[str, Any]] = {}
    missing_outputs: list[str] = []
    for op in all_outputs:
        fp = (root / op).resolve() if not Path(op).is_absolute() else Path(op).resolve()
        key = rel_posix(fp, root)
        info = fingerprint_path(fp, large_file_mb=cfg.large_file_mb, full_hash=full_hash)
        post_outputs[key] = info
        if not info["exists"]:
            missing_outputs.append(key)

    sealed = (
        exit_code == 0
        and (not ginfo["dirty"])
        and (len(mutated_files) == 0)
        and (len(missing_outputs) == 0)
    )

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "run_id": run_id,
        "cmd": cmd_str,
        "argv": argv_display,
        "exit_code": exit_code,
        "sealed": sealed,
        "started_at": started_at,
        "finished_at": finished_at,
        "wall_s": wall_s,
        "git": ginfo,
        "env": environment_fingerprint(root),
        "blind": blind_record,
        "mutated_during_run": mutated_files,
        "dirty_code_deps": code_dirty_files,
        "code_deps": post_code_hashes,
        "inputs": pre_inputs,
        "outputs": post_outputs,
        "missing_outputs": missing_outputs,
    }

    mp = manifest_path(root, cfg, run_id)
    atomic_write_json(mp, manifest)
    return manifest


class RunContext:
    """In-process Python context manager for native provenance sealing without CLI wrapping."""

    def __init__(
        self,
        run_id: str,
        *,
        inputs: Sequence[str] = (),
        outputs: Sequence[str] = (),
        deps: Sequence[str] = (),
        blind: str | None = None,
        allow_retest: bool = False,
        retest_reason: str = "",
        root: Path | str | None = None,
        full_hash: bool = False,
    ) -> None:
        self.run_id = run_id
        self.root = find_repo_root(root)
        self.cfg = load_config(self.root)
        self.inputs = list(inputs)
        self.outputs = list(outputs)
        self.deps = list(deps)
        self.blind = blind
        self.allow_retest = allow_retest
        self.retest_reason = retest_reason
        self.full_hash = full_hash
        self.manifest: dict[str, Any] | None = None
        self._t0 = 0.0
        self._started_at = ""
        self._ginfo: dict[str, Any] = {}
        self._blind_record: dict[str, Any] | None = None
        self._pre_inputs: dict[str, dict[str, Any]] = {}

    def __enter__(self) -> "RunContext":
        self._ginfo = git_info(self.root, ignore_paths=set(self.outputs))
        if self.blind:
            self._blind_record = acquire_blind_touch(
                self.root,
                self._ginfo,
                run_id=self.run_id,
                blind_key=self.blind,
                argv=sys.argv,
                allow_retest=self.allow_retest,
                retest_reason=self.retest_reason,
            )
        for inp in self.inputs:
            fp = (self.root / inp).resolve() if not Path(inp).is_absolute() else Path(inp).resolve()
            self._pre_inputs[rel_posix(fp, self.root)] = fingerprint_path(
                fp, large_file_mb=self.cfg.large_file_mb, full_hash=self.full_hash
            )
        self._started_at = dt.datetime.now(dt.timezone.utc).isoformat()
        self._t0 = time.perf_counter()
        return self

    def stamp(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Attach runtime provenance header directly onto a result JSON dict before saving."""
        payload["_provenance"] = {
            "schema": MANIFEST_SCHEMA,
            "run_id": self.run_id,
            "git_sha": self._ginfo.get("sha"),
            "git_dirty": bool(self._ginfo.get("dirty")),
            "argv": list(sys.argv),
            "host": environment_fingerprint(self.root)["host"],
            "started_at": self._started_at,
            "blind": self._blind_record,
        }
        return payload

    def save_json(self, rel_output: str, payload: dict[str, Any]) -> Path:
        """Stamp provenance onto `payload`, write atomically, and register `rel_output`."""
        self.stamp(payload)
        if rel_output not in self.outputs:
            self.outputs.append(rel_output)
        out_p = (self.root / rel_output).resolve() if not Path(rel_output).is_absolute() else Path(rel_output).resolve()
        atomic_write_json(out_p, payload)
        return out_p

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        wall_s = round(time.perf_counter() - self._t0, 4)
        finished_at = dt.datetime.now(dt.timezone.utc).isoformat()
        exit_code = 0 if exc_type is None else 1

        # Capture loaded in-repo Python modules directly
        out_set = {rel_posix((self.root / o).resolve(), self.root) for o in self.outputs}
        mods: set[str] = _expand_dep_paths(self.root, self.deps)
        root_res = self.root.resolve()
        for m in list(sys.modules.values()):
            f = getattr(m, "__file__", None)
            if not f or not isinstance(f, str):
                continue
            try:
                fp = Path(f).resolve()
                if fp.is_file() and fp.suffix in (".py", ".so", ".pyd"):
                    rel = fp.relative_to(root_res).as_posix()
                    if not any(x in rel.split("/") for x in (".venv", "venv", "site-packages", "__pycache__", ".git", ".rk")):
                        if rel not in out_set:
                            mods.add(rel)
            except (OSError, ValueError):
                continue

        code_hashes = {rel: sha256_file_full(self.root / rel) for rel in sorted(mods) if (self.root / rel).is_file()}
        post_outputs: dict[str, dict[str, Any]] = {}
        missing_outputs: list[str] = []
        for op in self.outputs:
            fp = (self.root / op).resolve() if not Path(op).is_absolute() else Path(op).resolve()
            key = rel_posix(fp, self.root)
            info = fingerprint_path(fp, large_file_mb=self.cfg.large_file_mb, full_hash=self.full_hash)
            post_outputs[key] = info
            if not info["exists"]:
                missing_outputs.append(key)

        sealed = (exit_code == 0) and (not self._ginfo.get("dirty")) and (len(missing_outputs) == 0)
        self.manifest = {
            "schema": MANIFEST_SCHEMA,
            "run_id": self.run_id,
            "cmd": shlex.join(sys.argv),
            "argv": list(sys.argv),
            "exit_code": exit_code,
            "sealed": sealed,
            "started_at": self._started_at,
            "finished_at": finished_at,
            "wall_s": wall_s,
            "git": self._ginfo,
            "env": environment_fingerprint(self.root),
            "blind": self._blind_record,
            "mutated_during_run": [],
            "dirty_code_deps": [f for f in self._ginfo.get("dirty_files", []) if f in code_hashes],
            "code_deps": code_hashes,
            "inputs": self._pre_inputs,
            "outputs": post_outputs,
            "missing_outputs": missing_outputs,
        }
        atomic_write_json(manifest_path(self.root, self.cfg, self.run_id), self.manifest)


def run_context(
    run_id: str,
    *,
    inputs: Sequence[str] = (),
    outputs: Sequence[str] = (),
    deps: Sequence[str] = (),
    blind: str | None = None,
    allow_retest: bool = False,
    retest_reason: str = "",
    root: Path | str | None = None,
    full_hash: bool = False,
) -> RunContext:
    return RunContext(
        run_id,
        inputs=inputs,
        outputs=outputs,
        deps=deps,
        blind=blind,
        allow_retest=allow_retest,
        retest_reason=retest_reason,
        root=root,
        full_hash=full_hash,
    )


def seal_json(
    run_id: str,
    rel_output: str,
    payload: dict[str, Any],
    *,
    inputs: Sequence[str] = (),
    deps: Sequence[str] = (),
    root: Path | str | None = None,
) -> Path:
    """One-liner helper to stamp provenance onto `payload`, save JSON, and write manifest."""
    with run_context(run_id, inputs=inputs, outputs=[rel_output], deps=deps, root=root) as ctx:
        return ctx.save_json(rel_output, payload)
