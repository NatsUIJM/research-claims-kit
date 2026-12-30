"""Optional content-addressed large-file blob store (`rk blob`) with small-file guard and safe GC."""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any, Sequence

from .config import RKConfig, atomic_write_json, rel_posix, sha256_file_full
from .provenance import load_all_manifests

BLOB_SCHEMA = "rk-blob/v3"


def blob_store_dir(root: Path) -> Path:
    return root / ".rk" / "blobs" / "sha256"


def blob_object_path(root: Path, sha: str) -> Path:
    return blob_store_dir(root) / sha[:2] / sha[2:]


def _copy_cow(src: Path, dst: Path) -> None:
    """Copy using zero-overhead CoW clonefile on macOS APFS or hardlink/copy fallback."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        return
    if platform.system() == "Darwin":
        rc = subprocess.run(["cp", "-c", str(src), str(dst)], capture_output=True).returncode
        if rc == 0:
            return
    try:
        os.link(src, dst)
        return
    except OSError:
        pass
    shutil.copy2(src, dst)


def _ensure_gitignored(root: Path, rel_entry: str) -> None:
    gi = root / ".gitignore"
    entry = "/" + rel_entry.lstrip("/")
    existing = gi.read_text(encoding="utf-8").splitlines() if gi.is_file() else []
    if entry not in existing and rel_entry not in existing:
        existing.append(entry)
        gi.write_text("\n".join(existing) + "\n", encoding="utf-8")


def blob_add(root: Path, cfg: RKConfig, target: Path | str) -> dict[str, Any]:
    """Store a large file or small-enough directory in `.rk/blobs/` and emit a Git-tracked `.rkblob` pointer."""
    fp = (root / target).resolve() if not Path(target).is_absolute() else Path(target).resolve()
    if not fp.exists():
        raise FileNotFoundError(f"Blob target does not exist: {target}")
    rel = rel_posix(fp, root)

    if fp.is_file():
        sha = sha256_file_full(fp)
        size = fp.stat().st_size
        _copy_cow(fp, blob_object_path(root, sha))
        pointer = {
            "schema": BLOB_SCHEMA,
            "kind": "file",
            "path": rel,
            "size": size,
            "sha256": sha,
        }
    else:
        entries: list[dict[str, Any]] = []
        total_size = 0
        for r, dirs, fns in os.walk(fp):
            dirs[:] = sorted(d for d in dirs if d not in (".git", "__pycache__", ".rk"))
            for fn in sorted(fns):
                if fn == ".DS_Store" or fn.endswith((".pyc", ".pyo")):
                    continue
                sub = Path(r) / fn
                entries.append({"rel": sub.relative_to(fp).as_posix(), "path": sub})
                if len(entries) > cfg.blob_max_dir_files:
                    raise ValueError(
                        f"REFUSED blob add on directory '{rel}': exceeds small-file guard "
                        f"({len(entries)} > {cfg.blob_max_dir_files} files). "
                        f"Pack it into a .parquet or .tar.zst archive first to prevent cache explosion."
                    )
        manifest_files: list[dict[str, Any]] = []
        for item in entries:
            sub = item["path"]
            sha = sha256_file_full(sub)
            sz = sub.stat().st_size
            total_size += sz
            _copy_cow(sub, blob_object_path(root, sha))
            manifest_files.append({"rel": item["rel"], "size": sz, "sha256": sha})
        pointer = {
            "schema": BLOB_SCHEMA,
            "kind": "dir",
            "path": rel,
            "n_files": len(manifest_files),
            "size": total_size,
            "files": manifest_files,
        }

    ptr_path = Path(str(fp) + ".rkblob")
    atomic_write_json(ptr_path, pointer)
    _ensure_gitignored(root, rel)
    return {"pointer": rel_posix(ptr_path, root), **pointer}


def blob_restore(root: Path, cfg: RKConfig, targets: Sequence[str] | None = None) -> dict[str, Any]:
    """Restore files from `.rk/blobs/` using `.rkblob` pointers with SHA-256 verification."""
    if targets:
        ptrs = [
            (root / (t if t.endswith(".rkblob") else f"{t}.rkblob")).resolve()
            for t in targets
        ]
    else:
        ptrs = sorted(p for p in root.rglob("*.rkblob") if ".git" not in p.parts and ".rk" not in p.parts)

    restored: list[str] = []
    missing_blobs: list[str] = []
    for pp in ptrs:
        if not pp.is_file():
            missing_blobs.append(str(pp))
            continue
        import json

        meta = json.loads(pp.read_text(encoding="utf-8"))
        dst_base = root / meta["path"]
        if meta["kind"] == "file":
            obj = blob_object_path(root, meta["sha256"])
            if not obj.is_file():
                missing_blobs.append(f"{meta['path']} ({meta['sha256'][:12]})")
                continue
            if dst_base.is_file() and sha256_file_full(dst_base) == meta["sha256"]:
                continue
            if dst_base.exists():
                dst_base.unlink()
            _copy_cow(obj, dst_base)
            restored.append(meta["path"])
        elif meta["kind"] == "dir":
            for finfo in meta.get("files", []):
                obj = blob_object_path(root, finfo["sha256"])
                dst = dst_base / finfo["rel"]
                if not obj.is_file():
                    missing_blobs.append(f"{meta['path']}/{finfo['rel']} ({finfo['sha256'][:12]})")
                    continue
                if dst.is_file() and sha256_file_full(dst) == finfo["sha256"]:
                    continue
                if dst.exists():
                    dst.unlink()
                _copy_cow(obj, dst)
            restored.append(meta["path"])

    return {"ok": len(missing_blobs) == 0, "restored": restored, "missing_blobs": missing_blobs}


def blob_gc(root: Path, cfg: RKConfig, *, dry_run: bool = False) -> dict[str, Any]:
    """Safely reclaim unreferenced zombie blobs not cited by any `.rkblob` or `runs/*.manifest.json`."""
    import json

    referenced: set[str] = set()
    for pp in root.rglob("*.rkblob"):
        if ".git" in pp.parts or ".rk" in pp.parts:
            continue
        try:
            meta = json.loads(pp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Refusing blob gc: unreadable/corrupt pointer {pp}: {exc}") from exc
        if meta.get("kind") == "file" and meta.get("sha256"):
            referenced.add(str(meta["sha256"]))
        elif meta.get("kind") == "dir":
            for f in meta.get("files", []):
                if f.get("sha256"):
                    referenced.add(str(f["sha256"]))

    for m in load_all_manifests(root, cfg).values():
        for sec in ("inputs", "outputs"):
            for info in (m.get(sec) or {}).values():
                if isinstance(info, dict) and info.get("sha256"):
                    referenced.add(str(info["sha256"]))

    sdir = blob_store_dir(root)
    if not sdir.is_dir():
        return {"dry_run": dry_run, "removed_blobs": 0, "reclaimed_bytes": 0, "kept_blobs": 0}

    removed = 0
    reclaimed = 0
    kept = 0
    for ab in sorted(sdir.iterdir()):
        if not ab.is_dir():
            continue
        for obj in sorted(ab.iterdir()):
            if not obj.is_file():
                continue
            sha = ab.name + obj.name
            if sha in referenced:
                kept += 1
            else:
                sz = obj.stat().st_size
                reclaimed += sz
                removed += 1
                if not dry_run:
                    obj.unlink()
        if not dry_run and not any(ab.iterdir()):
            ab.rmdir()

    return {
        "dry_run": dry_run,
        "removed_blobs": removed,
        "reclaimed_bytes": reclaimed,
        "kept_blobs": kept,
    }
