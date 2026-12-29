#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pyyaml>=6", "dvc>=3.50,<4"]
# ///
"""结论台账 v2（纯体系三：GSN / ISO 15026-2 / Assurance 2.0）：检查格式、反查依赖、纵向抽离、找过期证据、登记远端结果、生成索引、外部改稿进出、作业状态。

在研究仓库根目录运行（脚本头部已声明 PEP 723 依赖）：
  uv run -p 3.13 tools/claims.py check [--strict]
  uv run -p 3.13 tools/claims.py trace [ids...] [--paper] [--summary] [--diff REF] [--check-figs] [--no-stale] [--fast] [--all-funcs]
  uv run -p 3.13 tools/claims.py verify-doc <doc...> [--fail-on-stale-rev] [--json]
  uv run -p 3.13 tools/claims.py impact C-009 [--verbose] [--max-depth N]
  uv run -p 3.13 tools/claims.py stale [--fast] [--verbose]
  uv run -p 3.13 tools/claims.py index [--no-stale] [--fast]
  uv run -p 3.13 tools/claims.py show C-012 [--no-stale] [--fast]
  uv run -p 3.13 tools/claims.py ls [--status 待验证] [--kind C]
  uv run -p 3.13 tools/claims.py recent [-n 20]
  uv run -p 3.13 tools/claims.py new --kind D|C|Q --statement "..." [--basis external|empirical|assumed]
  uv run -p 3.13 tools/claims.py resolve Q-001 --status resolved|residual_risk [--resolved-by ID ...]
  uv run -p 3.13 tools/claims.py supersede C-009 C-021
  uv run -p 3.13 tools/claims.py sync-values [ids...] [--apply]
  uv run -p 3.13 tools/claims.py archive-reset _archive/v1
  uv run -p 3.13 tools/claims.py runinfo exp14 [--out .claims/runs/exp14.json]
  uv run -p 3.13 tools/claims.py accept exp14 [...] [--run <path>] [--force] [--strict-repo]
  uv run -p 3.13 tools/claims.py accept-lock remote.lock [stages...] [--run <path>] [--force]
  uv run -p 3.13 tools/claims.py attest-compat exp14 --test-cmd "..." --reason "..."
  uv run -p 3.13 tools/claims.py hook [--force] [--fast]
  uv run -p 3.13 tools/claims.py jobs
  uv run -p 3.13 tools/claims.py wait q3_train [--every 30] [--timeout 0] [--missing-limit 3]
  uv run -p 3.13 tools/claims.py export out/paper.zip [--tag name]
  uv run -p 3.13 tools/claims.py import 改过的包.zip [--base ref] [--note text]

三类节点：D-（决策/前提，必填 basis: external|empirical|assumed）、C-（结论）、Q-（独立质疑/反证）。
跨仓库：depends_on 可写 `id: 别名:C-012` 加 `commit: "十六进制提交号"`，别名在 claims/_links.yaml 登记。
结论的「已支撑 / 有条件支撑 / 受质疑 / 待验证」由工具按证据、依赖与质疑自动计算，不手写。
"""
from __future__ import annotations

import argparse
import ast
import difflib
import fnmatch
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, deque
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from typing import Iterable

try:
    import yaml
except ImportError:
    sys.exit(
        "缺少 pyyaml：请用 `uv run -p 3.13 tools/claims.py ...` 运行"
        "（不要在 uv run 后插入 python；若环境设置了 UV_PROJECT_ENVIRONMENT，请先 unset UV_PROJECT_ENVIRONMENT）"
    )


class _DvcYamlLoader(yaml.SafeLoader):
    """兼容 YAML 1.2 科学计数法（如 1e-09 / 1.0e9），与 DVC/ruamel.yaml 解析一致。"""


_DvcYamlLoader.yaml_implicit_resolvers = {
    k: list(v) for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_DvcYamlLoader.add_implicit_resolver(
    "tag:yaml.org,2002:float",
    re.compile(r"^[-+]?[0-9]+(?:\.[0-9]*)?[eE][-+]?[0-9]+$"),
    list("-+0123456789"),
)


def _yaml_load_dvc(text: str):
    return yaml.load(text, Loader=_DvcYamlLoader)

# ============================================================================
# 1. 默认常量与外部配置 (claims/_config.yaml)
# ============================================================================

CLAIMS_DIR = "claims"
PAPER_DIR = "paper"
PAPER_GLOB = "paper/**/*.tex"
INDEX_FILE = "RESEARCH.md"
INDEX_ALL_FILE = "RESEARCH_ALL.md"
LINKS_FILE = "claims/_links.yaml"
CONFIG_FILE = "claims/_config.yaml"
SOURCE_PATHS = ["code", "data", "params.yaml", "dvc.yaml"]
GENERATED_FILES: list[str] = []
RUNINFO_DIR = ".claims/runs"
REMOTE_ONLY_OK = True
AGGREGATE_STAGE_WARN_THRESHOLD = 25

BODY_MAX_LINES = 20
BASE_FILE = "CLAIMS_BASE.txt"
IMPORT_DIR = "imports"
RECENT_COMMITS = 20
HEAD_MAX_ITEMS = 10
STALE_LINE_CAP = 200
STALE_CAT_LIMIT = 3
STALE_FOLD_THRESHOLD = 4
FAST_HASH_MAX_BYTES = 1_048_576  # --fast 模式下 <= 1 MB 文件/小目录仍做 MD5，捕获同字节数代码改动
FAST_HASH_MAX_DIR_FILES = 500    # --fast 模式下目录依赖超过此文件数时不展开哈希
DVC_LOCK_BACKOFFS = (0.5, 1.5, 3.0)

JOBS_STATUS_CMD = ""
JOBS_PREFIX = ""
JOB_DONE = ("done", "completed", "succeeded")
JOB_TERMINAL = (
    "done", "completed", "succeeded", "failed",
    "canceled", "cancelled", "quarantined", "timeout",
)

RUNINFO_SCHEMA = "claims-kit-runinfo/v1"
HOOK_START = "# >>> research-claims-kit >>>"
HOOK_END = "# <<< research-claims-kit <<<"

BUILD_SUFFIXES = (
    ".aux", ".log", ".out", ".toc", ".lof", ".lot", ".fls", ".fdb_latexmk",
    ".synctex.gz", ".bbl", ".blg", ".bcf", ".run.xml", ".nav", ".snm", ".xdv",
)
BINARY_EXTENSIONS = frozenset({
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff",
    ".eps", ".svgz", ".zip", ".gz", ".tar", ".tgz", ".bz2", ".xz", ".zst", ".7z",
    ".rar", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".ttf", ".otf",
    ".woff", ".woff2", ".mp3", ".mp4", ".wav", ".avi", ".mov", ".npy", ".npz",
    ".pkl", ".pickle", ".pt", ".pth", ".onnx", ".h5", ".hdf5", ".parquet",
    ".feather", ".mat", ".bin", ".exe", ".dll", ".so", ".dylib", ".o", ".a", ".pyc",
})

STRENGTH_EN = re.compile(
    r"\b(significant(?:ly)?|all|any|every|always|never|none|no|not|only|must|cannot|"
    r"prove[sdn]?|guarantee[sd]?|optimal|best|worst|unrelated|irrelevant|consistently|"
    r"strictly|exactly|dominates?|outperforms?|fails?|may|might|could|likely|"
    r"suggests?|indicates?|appears?|bound)\b",
    re.I,
)
STRENGTH_ZH = (
    "显著", "全部", "所有", "一定", "必然", "证明", "最优", "无关",
    "无法", "不能", "不会", "总是", "从不", "上限", "下限", "可能", "表明",
)

ID_RE = re.compile(r"^[DCQ]-\d{3,}$")
TAG_RE = re.compile(r"(?<![A-Za-z0-9-])[DCQ]-\d{3,}(?!\d)")
EXT_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.\-]*):([DCQ]-\d{3,})$")
HEX_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
COMMENT_RE = re.compile(r"(?<!\\)(?:\\\\)*%(.*)$")
SECTION_RE = re.compile(r"\\(?:part|chapter|(?:sub)*section|paragraph)\*?(?:\[[^\]]*\])?\{([^}]*)\}")
NUMBER_RE = re.compile(r"(?<![A-Za-z\d.])(?:[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)(?:\s*\\?%)?")

BASES = ("external", "empirical", "assumed")
BASIS_CN = {
    "external": "外部背书",
    "empirical": "实证选定",
    "assumed": "暂定假设",
}
STATUSES = ("proposed", "supported", "retracted", "superseded")
Q_STATUSES = ("open", "resolved", "residual_risk", "retracted", "superseded")
INACTIVE = ("retracted", "superseded")
VALID_DEP_STATES = ("supported", "conditional", "decision", "decision_assumed")
STATUS_CN = {
    "proposed": "待验证",
    "supported": "已支撑",
    "conditional": "有条件支撑",
    "challenged": "受质疑",
    "retracted": "已撤回",
    "superseded": "已被替代",
    "decision": "决策",
    "decision_assumed": "暂定假设",
    "open": "未决质疑",
    "resolved": "已解决",
    "residual_risk": "残余风险",
}
ALLOWED_META_KEYS = frozenset({
    "id", "kind", "status", "statement", "scope",
    "basis", "source", "stages", "refs",
    "targets", "resolved_by",
    "depends_on", "evidence", "paper", "supersedes",
    "created", "updated", "tags", "note",
})
EXCLUDED_PATHS = ["work"]
TRACE_IGNORE_FUNCS = ["parse_args", "_build_parser"]
TRACE_CONST_DISPLAY_CAP = 50
TRIVIAL_CONSTANTS = frozenset({-1, 0, 1, 2, -1.0, 0.0, 1.0, 2.0, 0.5, 100, 100.0})
SKIP_HASH_DIRS = frozenset({"__pycache__", ".git", ".dvc"})
SKIP_HASH_SUFFIXES = (".pyc", ".pyo")
SKIP_HASH_NAMES = frozenset({".DS_Store"})


class DvcLockError(RuntimeError):
    """DVC 锁冲突重试耗尽时抛出，严禁写入过期结果或索引。"""


class JobsConfig:
    def __init__(
        self,
        status_cmd: str = "",
        prefix: str = "",
        done_states: tuple[str, ...] = JOB_DONE,
        terminal_states: tuple[str, ...] = JOB_TERMINAL,
    ):
        self.status_cmd = status_cmd
        self.prefix = prefix
        self.done_states = done_states
        self.terminal_states = terminal_states

    def effective_cmd(self) -> str:
        return os.environ.get("CLAIMS_JOBS_CMD", self.status_cmd or JOBS_STATUS_CMD)

    def effective_prefix(self) -> str:
        return os.environ.get("CLAIMS_JOBS_PREFIX", self.prefix or JOBS_PREFIX)


class Config:
    def __init__(
        self,
        claims_dir: str = CLAIMS_DIR,
        paper_dir: str = PAPER_DIR,
        source_paths: list[str] | None = None,
        generated_files: list[str] | None = None,
        runinfo_dir: str = RUNINFO_DIR,
        remote_only_ok: bool = REMOTE_ONLY_OK,
        aggregate_stage_warn_threshold: int = AGGREGATE_STAGE_WARN_THRESHOLD,
        jobs: JobsConfig | None = None,
        project_scope: str = "",
        out_of_scope: list[str] | None = None,
        excluded_paths: list[str] | None = None,
        trace_ignore_funcs: list[str] | None = None,
        trace_ignore_paths: list[str] | None = None,
        expected_matrix: list[dict] | None = None,
    ):
        self.claims_dir = claims_dir
        self.paper_dir = paper_dir
        self.source_paths = list(SOURCE_PATHS) if source_paths is None else list(source_paths)
        self.generated_files = list(GENERATED_FILES) if generated_files is None else list(generated_files)
        self.runinfo_dir = runinfo_dir
        self.remote_only_ok = remote_only_ok
        self.aggregate_stage_warn_threshold = aggregate_stage_warn_threshold
        self.jobs = jobs if jobs is not None else JobsConfig()
        self.project_scope = project_scope
        self.out_of_scope = list(out_of_scope) if out_of_scope is not None else []
        self.excluded_paths = list(EXCLUDED_PATHS) if excluded_paths is None else list(excluded_paths)
        self.trace_ignore_funcs = (
            list(TRACE_IGNORE_FUNCS) if trace_ignore_funcs is None else list(trace_ignore_funcs)
        )
        self.trace_ignore_paths = list(trace_ignore_paths) if trace_ignore_paths is not None else []
        self.expected_matrix = list(expected_matrix) if expected_matrix is not None else []

    @property
    def paper_glob(self) -> str:
        return f"{self.paper_dir.rstrip('/')}/**/*.tex"

    @property
    def links_file(self) -> str:
        return f"{self.claims_dir.rstrip('/')}/_links.yaml"

    @property
    def state_file(self) -> str:
        return f"{self.claims_dir.rstrip('/')}/_state.yaml"

    @property
    def attestations_file(self) -> str:
        return f"{self.claims_dir.rstrip('/')}/_attestations.yaml"


def load_config(root: Path, warnings: list[str] | None = None) -> Config:
    """加载可选的 claims/_config.yaml；缺失时使用干净默认值。"""
    cfg = Config()
    p = root / CONFIG_FILE
    if not p.exists():
        return cfg
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as ex:
        if warnings is not None:
            warnings.append(f"{CONFIG_FILE} 解析失败，已回退默认配置：{ex}")
        return cfg
    if raw is None:
        return cfg
    if not isinstance(raw, dict):
        if warnings is not None:
            warnings.append(f"{CONFIG_FILE} 顶层必须是键值对，已回退默认配置")
        return cfg

    if isinstance(raw.get("claims_dir"), str) and raw["claims_dir"].strip():
        cfg.claims_dir = raw["claims_dir"].strip()
    if isinstance(raw.get("paper_dir"), str) and raw["paper_dir"].strip():
        cfg.paper_dir = raw["paper_dir"].strip()
    if isinstance(raw.get("source_paths"), list):
        cfg.source_paths = [str(x).strip() for x in raw["source_paths"] if str(x).strip()]
    if isinstance(raw.get("generated_files"), list):
        cfg.generated_files = [norm_rel(str(x)) for x in raw["generated_files"] if str(x).strip()]
    if isinstance(raw.get("runinfo_dir"), str) and raw["runinfo_dir"].strip():
        cfg.runinfo_dir = raw["runinfo_dir"].strip()
    if isinstance(raw.get("remote_only_ok"), bool):
        cfg.remote_only_ok = raw["remote_only_ok"]
    if isinstance(raw.get("aggregate_stage_warn_threshold"), int) and raw["aggregate_stage_warn_threshold"] > 0:
        cfg.aggregate_stage_warn_threshold = raw["aggregate_stage_warn_threshold"]
    if isinstance(raw.get("project_scope"), str):
        cfg.project_scope = " ".join(raw["project_scope"].split())
    if isinstance(raw.get("out_of_scope"), list):
        cfg.out_of_scope = [" ".join(str(x).split()) for x in raw["out_of_scope"] if str(x).strip()]
    if isinstance(raw.get("excluded_paths"), list):
        cfg.excluded_paths = [norm_rel(str(x)) for x in raw["excluded_paths"] if str(x).strip()]
    if isinstance(raw.get("trace_ignore_funcs"), list):
        cfg.trace_ignore_funcs = [str(x).strip() for x in raw["trace_ignore_funcs"] if str(x).strip()]
    if isinstance(raw.get("trace_ignore_paths"), list):
        cfg.trace_ignore_paths = [norm_rel(str(x)) for x in raw["trace_ignore_paths"] if str(x).strip()]
    if isinstance(raw.get("expected_matrix"), list):
        cfg.expected_matrix = [x for x in raw["expected_matrix"] if isinstance(x, dict)]

    jraw = raw.get("jobs")
    if isinstance(jraw, dict):
        if isinstance(jraw.get("status_cmd"), str):
            cfg.jobs.status_cmd = jraw["status_cmd"]
        if isinstance(jraw.get("prefix"), str):
            cfg.jobs.prefix = jraw["prefix"]
        if isinstance(jraw.get("done_states"), list) and jraw["done_states"]:
            cfg.jobs.done_states = tuple(str(x) for x in jraw["done_states"] if str(x).strip())
        if isinstance(jraw.get("terminal_states"), list) and jraw["terminal_states"]:
            cfg.jobs.terminal_states = tuple(str(x) for x in jraw["terminal_states"] if str(x).strip())
    return cfg


# ============================================================================
# 2. 路径、子进程与通用工具函数
# ============================================================================

def norm_rel(p: str) -> str:
    s = str(p).strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.rstrip("/") or "."


def stage_slug(name: str) -> str:
    return name.replace("@", "-").replace("/", "-")


def same_path(a: Path, b: Path) -> bool:
    """兼容大小写不敏感文件系统（如 macOS APFS）的路径等价判断。"""
    if a.resolve() == b.resolve():
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def repo_key(p: Path) -> tuple[int, int] | Path:
    rp = p.resolve()
    try:
        st = rp.stat()
        return (st.st_dev, st.st_ino)
    except OSError:
        return rp


def path_overlaps(a: str, b: str) -> bool:
    na, nb = norm_rel(a), norm_rel(b)
    return na == nb or na.startswith(nb + "/") or nb.startswith(na + "/")


def run(cmd: list[str], root: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "DVC_NO_ANALYTICS": "1"}
    return subprocess.run(cmd, cwd=root, capture_output=True, text=True, env=env)


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return run(["git", *args], root)


def git_bytes(root: Path, *args: str) -> bytes:
    r = subprocess.run(["git", *args], cwd=root, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace").strip())
    return r.stdout


def git_files(root: Path, *args: str) -> list[str]:
    """git 的 -z 输出按 NUL 切开；非 ASCII 路径不会被转义。"""
    return [x for x in git(root, *args).stdout.split("\0") if x]


def _git_commit_exists(root: Path, rev: str) -> bool | None:
    """检查 rev 是否为当前 git 仓库真实存在的提交；非 git 目录返回 None。"""
    if git(root, "rev-parse", "--git-dir").returncode != 0:
        return None
    return git(root, "cat-file", "-e", f"{rev}^{{commit}}").returncode == 0


def _matches_ignore_path(rel: str, pat: str) -> bool:
    """支持目录/文件前缀匹配与 glob 通配符（如 **/make_*figs*.py）。"""
    nrel = norm_rel(rel)
    npat = norm_rel(pat)
    if not npat:
        return False
    if any(ch in npat for ch in "*?["):
        return fnmatch.fnmatch(nrel, npat) or PurePosixPath(nrel).match(npat)
    return path_overlaps(nrel, npat)


def dvc_cmd() -> list[str]:
    if importlib.util.find_spec("dvc"):
        return [sys.executable, "-m", "dvc"]
    if shutil.which("dvc"):
        return ["dvc"]
    sys.exit(
        "找不到 dvc：请用 `uv run -p 3.13 tools/claims.py ...` 运行"
        "（不要在 uv run 后插入 python；若环境设置了 UV_PROJECT_ENVIRONMENT，请先 unset UV_PROJECT_ENVIRONMENT）"
    )


def sources(root: Path, cfg: Config | None = None) -> list[str]:
    paths = cfg.source_paths if cfg is not None else SOURCE_PATHS
    return [p for p in paths if (root / p).exists()] or ["."]


def file_md5(path: Path, algo: str = "md5") -> str:
    h = hashlib.md5()
    if algo == "md5-dos2unix":
        data = path.read_bytes().replace(b"\r\n", b"\n")
        h.update(data)
        return h.hexdigest()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def dir_sha256(path: Path) -> str:
    h = hashlib.sha256()
    entries: list[tuple[str, Path]] = []
    for cur_root, dirnames, filenames in os.walk(path):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_HASH_DIRS)
        for fn in sorted(filenames):
            if fn in SKIP_HASH_NAMES or fn.endswith(SKIP_HASH_SUFFIXES):
                continue
            fp = Path(cur_root) / fn
            entries.append((fp.relative_to(path).as_posix(), fp))
    for rel, fp in sorted(entries):
        h.update(rel.encode("utf-8") + b"\0" + file_sha256(fp).encode("ascii") + b"\n")
    return h.hexdigest()


def path_digest(root: Path, rel: str) -> str:
    p = root / rel
    if not p.exists():
        return "missing"
    if p.is_file():
        return "file:" + file_sha256(p)
    if p.is_dir():
        return "dir:" + dir_sha256(p)
    return "other"


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def cell(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


@contextmanager
def _in_dvc_context(root: Path):
    """在解析后的仓库根目录内静默调用 DVC Python API。"""
    root_res = root.resolve()
    old_cwd = os.getcwd()
    old_analytics = os.environ.get("DVC_NO_ANALYTICS")
    os.environ["DVC_NO_ANALYTICS"] = "1"
    ui_obj = None
    old_enabled = None
    try:
        from dvc.ui import ui as _ui
        ui_obj = _ui
        old_enabled = getattr(_ui, "_enabled", None)
        if old_enabled is not None:
            _ui._enabled = False
    except Exception:
        pass
    os.chdir(root_res)
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            yield root_res
    finally:
        os.chdir(old_cwd)
        if ui_obj is not None and old_enabled is not None:
            ui_obj._enabled = old_enabled
        if old_analytics is None:
            os.environ.pop("DVC_NO_ANALYTICS", None)
        else:
            os.environ["DVC_NO_ANALYTICS"] = old_analytics


def find_root() -> Path:
    """从 cwd 向上查找 claims/ 或 .git；若不在仓库中则回退到脚本上两级目录（含 claims/ 时）。"""
    cwd = Path.cwd().resolve()
    for p in (cwd, *cwd.parents):
        if (p / CLAIMS_DIR).is_dir() or (p / ".git").exists():
            return p
    script_root = Path(__file__).resolve().parents[1]
    if (script_root / CLAIMS_DIR).is_dir():
        return script_root
    return cwd


# ============================================================================
# 3. 结论模型、加载与论文标注
# ============================================================================

def _str_list(val) -> list[str]:
    if val is None or val == "":
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if x is not None and str(x).strip()]
    s = str(val).strip()
    return [s] if s else []


class Claim:
    def __init__(self, cid: str, path: Path, meta: dict, body: str):
        self.id, self.path, self.meta, self.body = cid, path, meta, body
        self.computed: tuple[str, str] | None = None
        self.badges: dict[str, set[str]] = {}  # stage -> {"远端缓存", "回归等价豁免"}
        self.taints: dict[str, set[str]] = {"assumed": set(), "residual_risk": set()}
        self.open_questions: set[str] = set()

    @property
    def kind(self) -> str:
        return self.id.split("-", 1)[0]

    @property
    def status(self) -> str:
        return str(self.meta.get("status") or "").strip()

    @property
    def q_status(self) -> str:
        return self.status or "open"

    @property
    def basis(self) -> str:
        return str(self.meta.get("basis") or "").strip()

    @property
    def sources(self) -> list[str]:
        return _str_list(self.meta.get("source"))

    @property
    def declared_stages(self) -> list[str]:
        return _str_list(self.meta.get("stages"))

    @property
    def refs(self) -> list[str]:
        return _str_list(self.meta.get("refs"))

    @property
    def targets(self) -> list[str]:
        return _str_list(self.meta.get("targets"))

    @property
    def resolved_by(self) -> list[str]:
        return _str_list(self.meta.get("resolved_by"))

    @property
    def active(self) -> bool:
        return self.status not in INACTIVE

    @property
    def label(self) -> str:
        st = self.computed[0] if self.computed else (self.q_status if self.kind == "Q" else self.status)
        return STATUS_CN.get(st, st or "未计算")

    @property
    def statement(self) -> str:
        return " ".join(str(self.meta.get("statement") or "").split())

    @property
    def deps(self) -> list[dict]:
        raw = self.meta.get("depends_on") or []
        return [d for d in raw if isinstance(d, dict) and d.get("id")] if isinstance(raw, list) else []

    @property
    def evidence(self) -> list[dict]:
        raw = self.meta.get("evidence") or []
        return [e for e in raw if isinstance(e, dict) and e.get("stage")] if isinstance(raw, list) else []

    def stages(self) -> set[str]:
        return {str(e["stage"]) for e in self.evidence}


def split_frontmatter(text: str) -> tuple[str, str] | None:
    m = re.match(r"^---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)(.*)$", text, re.S)
    return (m.group(1), m.group(2)) if m else None


def head_meta(text: str) -> dict | None:
    parts = split_frontmatter(text)
    if parts is None:
        return None
    try:
        meta = yaml.safe_load(parts[0]) or {}
    except yaml.YAMLError:
        return None
    return meta if isinstance(meta, dict) else None


def load_claims(root: Path, errors: list[str], cfg: Config | None = None) -> dict[str, Claim]:
    claims_dir = cfg.claims_dir if cfg is not None else CLAIMS_DIR
    claims: dict[str, Claim] = {}
    folder = root / claims_dir
    if not folder.is_dir():
        errors.append(f"找不到 {claims_dir}/ 目录")
        return claims
    for p in sorted(folder.glob("*.md")):
        if p.name.startswith("_"):
            continue
        rel = p.relative_to(root)
        parts = split_frontmatter(p.read_text(encoding="utf-8"))
        if parts is None:
            errors.append(f"{rel}: 缺少 YAML 头（文件以 --- 开头，头部以 --- 结束）")
            continue
        try:
            meta = yaml.safe_load(parts[0]) or {}
        except yaml.YAMLError as e:
            errors.append(f"{rel}: YAML 解析失败：{e}")
            continue
        if not isinstance(meta, dict):
            errors.append(f"{rel}: YAML 头必须是键值对")
            continue
        cid = str(meta.get("id") or "").strip()
        if not ID_RE.match(cid):
            errors.append(
                f"{rel}: 编号「{cid}」不合格，v2 仅支持 D-（决策/前提）、C-（结论）、Q-（质疑/反证）"
            )
            continue
        if cid != p.stem:
            errors.append(f"{rel}: 编号 {cid} 与文件名不一致")
        if cid in claims:
            errors.append(f"{rel}: 编号 {cid} 重复（另见 {claims[cid].path.relative_to(root)}）")
            continue
        claims[cid] = Claim(cid, p, meta, parts[1])
    return claims


def paper_tags(root: Path, cfg: Config | None = None) -> dict[str, list[str]]:
    """LaTeX 注释里出现的编号 → ["paper/sec4.tex:37", ...]；转义的 \\% 不算注释，\\\\% 算注释。"""
    glob_pat = cfg.paper_glob if cfg is not None else PAPER_GLOB
    tags: dict[str, list[str]] = {}
    for p in sorted(root.glob(glob_pat)):
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            m = COMMENT_RE.search(line)
            if m:
                for cid in TAG_RE.findall(m.group(1)):
                    tags.setdefault(cid, []).append(f"{p.relative_to(root)}:{n}")
    return tags


def paper_sections(root: Path, cfg: Config | None = None) -> dict[str, list[str]]:
    """编号 → ["paper/sec4.tex#sec:method", ...]：支持 \\section 同行或下一行的 \\label{}。"""
    glob_pat = cfg.paper_glob if cfg is not None else PAPER_GLOB
    out: dict[str, list[str]] = {}
    for p in sorted(root.glob(glob_pat)):
        sec = "文件头"
        pending_label = False
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            m = SECTION_RE.search(line)
            if m:
                lab = re.search(r"\\label\{([^}]*)\}", line)
                if lab:
                    sec = lab.group(1)
                    pending_label = False
                else:
                    sec = " ".join(m.group(1).split())
                    pending_label = True
            elif pending_label:
                stripped = line.strip()
                if stripped and not stripped.startswith("%"):
                    lab = re.match(r"^\\label\{([^}]*)\}", stripped)
                    if lab:
                        sec = lab.group(1)
                    pending_label = False
            c = COMMENT_RE.search(line)
            for cid in TAG_RE.findall(c.group(1)) if c else []:
                loc = f"{p.relative_to(root)}#{sec}"
                if loc not in out.setdefault(cid, []):
                    out[cid].append(loc)
    return out


def anchors(c: Claim, tags: dict[str, list[str]]) -> list[str]:
    manual = c.meta.get("paper")
    if manual is None or manual == "":
        extra: list[str] = []
    elif isinstance(manual, list):
        extra = [str(x) for x in manual if x is not None and str(x).strip()]
    else:
        extra = [str(manual)]
    return tags.get(c.id, []) + extra


def successors(claims: dict[str, Claim]) -> dict[str, str]:
    """旧编号 → 写了 supersedes 的新编号。"""
    return {str(c.meta["supersedes"]): c.id for c in claims.values() if c.meta.get("supersedes")}


def find_cycles(claims: dict[str, Claim]) -> list[list[str]]:
    color: dict[str, int] = {}
    stack: list[str] = []
    cycles: list[list[str]] = []

    def visit(n: str) -> None:
        color[n] = 1
        stack.append(n)
        for d in claims[n].deps:
            m = str(d["id"])
            if m not in claims or m == n:
                continue
            if color.get(m) == 1:
                cycles.append(stack[stack.index(m):] + [m])
            elif m not in color:
                visit(m)
        stack.pop()
        color[n] = 2

    for n in sorted(claims):
        if n not in color:
            visit(n)
    return cycles


def local_dep_closure(claims: dict[str, Claim], seeds: Iterable[str]) -> set[str]:
    """给定一组条目编号，返回本仓库内沿 depends_on（及挂载其上的 Q- 质疑与 resolved_by）可达的审计闭包。"""
    seed_set = set(seeds)
    seen: set[str] = set()
    q: deque[str] = deque()

    def _push(x: str) -> None:
        if x in claims and x not in seen:
            seen.add(x)
            q.append(x)

    for s in seed_set:
        _push(s)
    while q:
        cid = q.popleft()
        c = claims[cid]
        for d in c.deps:
            _push(str(d["id"]))
        if c.kind == "Q":
            for r in c.resolved_by:
                _push(r)
            if cid in seed_set:
                for t in c.targets:
                    _push(t)
        # 凡指向当前节点的活跃 Q- 质疑一并拉入闭包，确保 show/trace 不漏检
        for qc in claims.values():
            if qc.kind == "Q" and qc.active and cid in qc.targets:
                _push(qc.id)
    return seen


def local_down(claims: dict[str, Claim], seed: str) -> set[str]:
    """seed 与本仓库内沿 depends_on（若 seed 为 Q- 则从其 targets 出发）反向能到的全部结论。"""
    rev: dict[str, list[str]] = {}
    for c in claims.values():
        for d in c.deps:
            rev.setdefault(str(d["id"]), []).append(c.id)
    initial = [t for t in claims[seed].targets if t in claims] if seed in claims and claims[seed].kind == "Q" else [seed]
    seen = set(initial)
    queue: deque[str] = deque(initial)
    while queue:
        for child in rev.get(queue.popleft(), []):
            if child not in seen:
                seen.add(child)
                queue.append(child)
    return seen


# ============================================================================
# 4. 指标解析与快照比较
# ============================================================================

def split_metric_spec(metric: str) -> tuple[str, str]:
    s = str(metric)
    if ":" not in s:
        raise LookupError(f"metric 格式无效（缺少冒号）：{s}")
    path, key = s.split(":", 1)
    return path, key


def _resolve_json_pointer(data, ptr: str):
    cur = data
    if ptr == "/":
        if isinstance(cur, dict) and "" in cur:
            return cur[""]
        raise KeyError(ptr)
    for raw_tok in ptr[1:].split("/"):
        tok = raw_tok.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and tok in cur:
            cur = cur[tok]
        elif isinstance(cur, list) and tok.isdigit() and int(tok) < len(cur):
            cur = cur[int(tok)]
        else:
            raise KeyError(ptr)
    return cur


def _resolve_dot_path(cur, rem: str):
    if rem == "":
        return cur
    if isinstance(cur, dict):
        if rem in cur:
            return cur[rem]
        idx = len(rem)
        while (idx := rem.rfind(".", 0, idx)) != -1:
            head, tail = rem[:idx], rem[idx + 1:]
            if head in cur:
                try:
                    return _resolve_dot_path(cur[head], tail)
                except KeyError:
                    pass
        raise KeyError(rem)
    if isinstance(cur, list):
        head, sep, tail = rem.partition(".")
        if head.isdigit() and int(head) < len(cur):
            nxt = cur[int(head)]
            return _resolve_dot_path(nxt, tail) if sep else nxt
        raise KeyError(rem)
    raise KeyError(rem)


def resolve_metric_key(data, key: str, source_label: str = "数据"):
    """解析指标键：支持 len(<inner>)、RFC 6901 JSON Pointer (/a/b) 与含小数点键名的点路径。"""
    k = str(key).strip()
    m_len = re.fullmatch(r"len\((.*)\)", k)
    if m_len:
        inner = m_len.group(1).strip()
        val = data if inner in ("", ".") else resolve_metric_key(data, inner, source_label)
        if not isinstance(val, (list, dict, str)):
            raise LookupError(f"{source_label} 中 {inner or '.'} 不可取 len（类型 {type(val).__name__}）")
        return len(val)
    try:
        if k.startswith("/"):
            return _resolve_json_pointer(data, k)
        return _resolve_dot_path(data, k)
    except KeyError:
        raise LookupError(f"{source_label} 中没有键 {key}") from None


def metric_value(root_or_data, metric_or_key: str):
    """兼容两种调用：metric_value(root: Path, "path:key") 或 metric_value(data: dict/list, "key")。"""
    if isinstance(root_or_data, (dict, list)):
        return resolve_metric_key(root_or_data, metric_or_key)
    root = Path(root_or_data)
    path, key = split_metric_spec(metric_or_key)
    f = root / path
    if not f.exists():
        raise LookupError(f"指标文件 {path} 不存在")
    text = f.read_text(encoding="utf-8")
    data = _yaml_load_dvc(text) if f.suffix.lower() in (".yaml", ".yml") else json.loads(text)
    return resolve_metric_key(data, key, path)


def same_as_snapshot(current, snapshot) -> bool:
    """比较当前指标与快照：布尔值大小写不敏感；数值按快照精度半步宽容差（兼容 HALF_UP 与 HALF_EVEN）。"""
    if isinstance(current, bool) or isinstance(snapshot, bool):
        return str(current).strip().lower() == str(snapshot).strip().lower()
    try:
        snap = Decimal(str(snapshot).strip())
        actual = Decimal(str(current).strip())
        exp = snap.as_tuple().exponent
        if not isinstance(exp, int) or not snap.is_finite() or not actual.is_finite():
            raise InvalidOperation
        step = Decimal(1).scaleb(exp)
        eps = min(Decimal("1e-12"), step * Decimal("1e-6"))
        return abs(actual - snap) <= Decimal("0.5") * step + eps
    except (InvalidOperation, TypeError, ValueError):
        return str(current).strip() == str(snapshot).strip()


# ============================================================================
# 5. DVC 图模型、批处理进程内状态、锁隔离、remote_only_ok 与 attest-compat
# ============================================================================

class StageInfo:
    def __init__(
        self,
        name: str,
        cmd: str | list[str],
        deps: list[str],
        params: dict[str, list[str]],
        outs: list[str],
        cache_false_outs: set[str],
        is_data_source: bool = False,
    ):
        self.name = name
        self.cmd = cmd
        self.deps = deps
        self.params = params
        self.outs = outs
        self.cache_false_outs = cache_false_outs
        self.is_data_source = is_data_source


def _load_yaml_file(path: Path) -> dict:
    if not path.exists():
        return {}
    data = _yaml_load_dvc(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _extract_param_list(raw_params) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for item in raw_params or []:
        if isinstance(item, str):
            out.setdefault("params.yaml", []).append(item)
        elif isinstance(item, dict):
            for pfile, keys in item.items():
                pf = norm_rel(str(pfile))
                if isinstance(keys, list):
                    out.setdefault(pf, []).extend(str(k) for k in keys)
                elif keys is None:
                    out.setdefault(pf, [])
                else:
                    out.setdefault(pf, []).append(str(keys))
    return out


def _extract_outs_list(stage_dict: dict) -> tuple[list[str], set[str]]:
    outs: list[str] = []
    cache_false: set[str] = set()
    for field_name in ("outs", "metrics", "plots"):
        for item in stage_dict.get(field_name) or []:
            if isinstance(item, str):
                outs.append(norm_rel(item))
            elif isinstance(item, dict):
                for k, opts in item.items():
                    nk = norm_rel(str(k))
                    outs.append(nk)
                    if isinstance(opts, dict) and opts.get("cache") is False:
                        cache_false.add(nk)
    return outs, cache_false


def _load_dvc_vars(root: Path, raw_dvc: dict) -> dict:
    """加载 params.yaml 与 dvc.yaml 的 vars（供纯 YAML 回退展开 ${...} 模板）。"""
    ctx: dict = {}
    params_path = root / "params.yaml"
    if params_path.exists():
        try:
            pdata = _yaml_load_dvc(params_path.read_text(encoding="utf-8"))
            if isinstance(pdata, dict):
                ctx.update(pdata)
        except (OSError, yaml.YAMLError):
            pass
    for item in raw_dvc.get("vars") or []:
        if isinstance(item, dict):
            ctx.update(item)
        elif isinstance(item, str):
            pfile = item.split(":", 1)[0]
            vp = root / pfile
            if vp.exists():
                try:
                    vdata = (
                        json.loads(vp.read_text(encoding="utf-8"))
                        if vp.suffix.lower() == ".json"
                        else _yaml_load_dvc(vp.read_text(encoding="utf-8"))
                    )
                    if isinstance(vdata, dict):
                        ctx.update(vdata)
                except (OSError, ValueError, yaml.YAMLError):
                    pass
    return ctx


def _lookup_template_var(ctx: dict, expr: str):
    cur = ctx
    for part in expr.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None, False
    return cur, True


def _expand_dvc_templates(obj, ctx: dict):
    if isinstance(obj, str):
        m_full = re.fullmatch(r"\$\{([^{}]+)\}", obj)
        if m_full:
            val, ok = _lookup_template_var(ctx, m_full.group(1).strip())
            if ok:
                return val
        def _repl(m: re.Match) -> str:
            val, ok = _lookup_template_var(ctx, m.group(1).strip())
            if not ok:
                return m.group(0)
            return json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list)) else str(val)
        return re.sub(r"\$\{([^{}]+)\}", _repl, obj)
    if isinstance(obj, list):
        return [_expand_dvc_templates(x, ctx) for x in obj]
    if isinstance(obj, dict):
        return {
            _expand_dvc_templates(k, ctx) if isinstance(k, str) else k: _expand_dvc_templates(v, ctx)
            for k, v in obj.items()
        }
    return obj


def _parse_dvc_yaml_pure(root: Path) -> dict[str, StageInfo]:
    """纯 YAML 解析 dvc.yaml（无 DVC 锁，作为非 DVC 仓库或无 dvc 包时的回退）。"""
    raw = _load_yaml_file(root / "dvc.yaml")
    stages_raw = raw.get("stages")
    if not isinstance(stages_raw, dict):
        return {}
    base_ctx = _load_dvc_vars(root, raw)
    result: dict[str, StageInfo] = {}
    for name, st in stages_raw.items():
        if not isinstance(st, dict):
            continue
        if "foreach" in st and isinstance(st.get("do"), dict):
            fe = _expand_dvc_templates(st["foreach"], base_ctx)
            items = list(fe.items()) if isinstance(fe, dict) else [(str(x), x) for x in fe] if isinstance(fe, list) else []
            for k, v in items:
                full_name = f"{name}@{k}"
                item_ctx = dict(base_ctx)
                item_ctx["key"] = k
                item_ctx["item"] = v
                expanded = _expand_dvc_templates(st["do"], item_ctx)
                outs, cf = _extract_outs_list(expanded)
                result[full_name] = StageInfo(
                    name=full_name,
                    cmd=expanded.get("cmd", ""),
                    deps=[norm_rel(str(d)) for d in (expanded.get("deps") or [])],
                    params=_extract_param_list(expanded.get("params")),
                    outs=outs,
                    cache_false_outs=cf,
                )
            continue
        expanded = _expand_dvc_templates(st, base_ctx)
        outs, cf = _extract_outs_list(expanded)
        result[str(name)] = StageInfo(
            name=str(name),
            cmd=expanded.get("cmd", ""),
            deps=[norm_rel(str(d)) for d in (expanded.get("deps") or [])],
            params=_extract_param_list(expanded.get("params")),
            outs=outs,
            cache_false_outs=cf,
        )
    return result


class DvcGraph:
    """dvc.yaml + dvc.lock 依赖图，提供零锁元数据、DAG 闭包和覆盖统计。"""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.has_dvc_yaml = (self.root / "dvc.yaml").exists()
        self.has_dvc_dir = (self.root / ".dvc").is_dir()
        self.stages: dict[str, StageInfo] = {}        # 所有节点（含 .dvc 数据源）
        self.named_stages: dict[str, StageInfo] = {}  # 仅 dvc.yaml 中的命名实验
        self.lock_stages: dict[str, dict] = {}
        self.upstreams: dict[str, set[str]] = {}
        self.load_error: str = ""
        self._load()

    def _load(self) -> None:
        lock_path = self.root / "dvc.lock"
        if lock_path.exists():
            try:
                lock_raw = _yaml_load_dvc(lock_path.read_text(encoding="utf-8")) or {}
                if isinstance(lock_raw, dict) and isinstance(lock_raw.get("stages"), dict):
                    self.lock_stages = lock_raw["stages"]
            except (OSError, yaml.YAMLError) as ex:
                self.load_error = f"dvc.lock 解析失败：{ex}"

        if not self.has_dvc_yaml:
            return

        loaded = False
        if self.has_dvc_dir and importlib.util.find_spec("dvc"):
            try:
                from dvc.repo import Repo
                def _rel_dvc_path(obj) -> str:
                    fs_p = getattr(obj, "fs_path", None)
                    if fs_p and os.path.isabs(str(fs_p)):
                        try:
                            rel = os.path.relpath(str(fs_p), str(self.root))
                            if not rel.startswith(".."):
                                return norm_rel(rel)
                        except ValueError:
                            pass
                    return norm_rel(str(obj.def_path))

                with _in_dvc_context(self.root):
                    with Repo(str(self.root)) as repo:
                        for s in repo.index.stages:
                            sname = getattr(s, "name", None)
                            if sname:
                                key = str(sname)
                            else:
                                spath = getattr(s, "path", None)
                                key = (
                                    norm_rel(os.path.relpath(str(spath), str(self.root)))
                                    if spath
                                    else str(s.addressing)
                                )
                            if key.startswith("dvc.yaml:"):
                                key = key[len("dvc.yaml:"):]
                            deps: list[str] = []
                            params: dict[str, list[str]] = {}
                            for d in s.deps:
                                if type(d).__name__ == "ParamsDependency":
                                    pf = _rel_dvc_path(d)
                                    params.setdefault(pf, []).extend(str(k) for k in (getattr(d, "params", None) or []))
                                else:
                                    deps.append(_rel_dvc_path(d))
                            outs: list[str] = []
                            cf: set[str] = set()
                            for o in s.outs:
                                no = _rel_dvc_path(o)
                                outs.append(no)
                                if not getattr(o, "use_cache", True):
                                    cf.add(no)
                            info = StageInfo(
                                name=key,
                                cmd=getattr(s, "cmd", "") or "",
                                deps=deps,
                                params=params,
                                outs=outs,
                                cache_false_outs=cf,
                                is_data_source=not bool(sname),
                            )
                            self.stages[key] = info
                            if sname:
                                self.named_stages[key] = info
                loaded = True
            except Exception as ex:
                if _is_dvc_lock_error(ex):
                    raise DvcLockError(str(ex)) from ex
                self.load_error = str(ex)

        if not loaded:
            try:
                pure = _parse_dvc_yaml_pure(self.root)
                self.stages.update(pure)
                self.named_stages.update(pure)
                if pure:
                    self.load_error = ""
            except Exception as ex:
                if not self.load_error:
                    self.load_error = f"dvc.yaml 解析失败：{ex}"

        # 构建 DAG 上游边：若 A 的 out 与 B 的 dep 路径重合或包含，则 A 是 B 的上游
        out_owners: list[tuple[str, str]] = []
        for sname, sinfo in self.stages.items():
            for o in sinfo.outs:
                out_owners.append((o, sname))
        for sname, sinfo in self.stages.items():
            ups: set[str] = set()
            for d in sinfo.deps:
                for o, owner in out_owners:
                    if owner != sname and path_overlaps(o, d):
                        ups.add(owner)
            self.upstreams[sname] = ups

    def closure(self, names: Iterable[str]) -> set[str]:
        seen: set[str] = set()
        q: deque[str] = deque()
        for n in names:
            if n in self.stages and n not in seen:
                seen.add(n)
                q.append(n)
        while q:
            cur = q.popleft()
            for u in self.upstreams.get(cur, ()):
                if u not in seen:
                    seen.add(u)
                    q.append(u)
        return seen

    def topo_order(self, subset: set[str]) -> list[str]:
        """上游在前的确定性拓扑序。"""
        indeg = {n: 0 for n in subset}
        children: dict[str, list[str]] = {n: [] for n in subset}
        for n in subset:
            for u in self.upstreams.get(n, ()):
                if u in subset:
                    children[u].append(n)
                    indeg[n] += 1
        ready = sorted(n for n, d in indeg.items() if d == 0)
        order: list[str] = []
        while ready:
            cur = ready.pop(0)
            order.append(cur)
            for ch in sorted(children[cur]):
                indeg[ch] -= 1
                if indeg[ch] == 0:
                    ready.append(ch)
                    ready.sort()
        for n in sorted(subset):
            if n not in order:
                order.append(n)
        return order

    def lock_out_entry(self, stage: str, rel_path: str) -> dict | None:
        nr = norm_rel(rel_path)
        for o in self.lock_stages.get(stage, {}).get("outs") or []:
            if isinstance(o, dict) and norm_rel(str(o.get("path", ""))) == nr:
                return o
        return None

    def lock_dep_entry(self, stage: str, rel_path: str) -> dict | None:
        nr = norm_rel(rel_path)
        for d in self.lock_stages.get(stage, {}).get("deps") or []:
            if isinstance(d, dict) and norm_rel(str(d.get("path", ""))) == nr:
                return d
        return None


def _is_dvc_lock_error(exc_or_text) -> bool:
    if isinstance(exc_or_text, DvcLockError):
        return True
    if isinstance(exc_or_text, BaseException):
        if type(exc_or_text).__name__ == "LockError":
            return True
        text = str(exc_or_text).lower()
    else:
        text = str(exc_or_text).lower()
    return any(tok in text for tok in ("unable to acquire lock", "lockerror", "failed to acquire lock", "failed to lock"))


def _normalize_status_keys(raw: dict) -> dict[str, list]:
    out: dict[str, list] = {}
    for k, v in raw.items():
        nk = k[len("dvc.yaml:"):] if k.startswith("dvc.yaml:") else k
        out[nk] = v if isinstance(v, list) else [v]
    return out


def describe_changes(changed: dict, verbose: bool = False) -> str:
    """确定性、按类别分组并受长度限制的 DVC 变更摘要（与 PYTHONHASHSEED 无关）。"""
    if not changed:
        return ""
    stage_names = sorted(changed.keys())
    shown_stages = stage_names if verbose else stage_names[:STALE_CAT_LIMIT]
    parts: list[str] = []
    for stage in shown_stages:
        raw_items = changed[stage]
        items_list = raw_items if isinstance(raw_items, list) else [raw_items]
        cats: dict[str, list[str]] = {}
        flags: list[str] = []
        for item in items_list:
            if isinstance(item, dict):
                for kind in sorted(item.keys()):
                    fs = item[kind]
                    bucket = cats.setdefault(str(kind), [])
                    if not isinstance(fs, dict):
                        bucket.append(f"{kind} {fs}")
                        continue
                    for p in sorted(fs.keys()):
                        s = fs[p]
                        if isinstance(s, dict):
                            for k in sorted(s.keys()):
                                bucket.append(f"{p}:{k} {s[k]}")
                        else:
                            bucket.append(f"{p} {s}")
            else:
                flags.append(str(item))
        # 固定类别顺序：changed deps -> changed outs -> 其余 dict 类别 -> 标志字符串
        cat_order = [k for k in ("changed deps", "changed outs") if k in cats] + sorted(
            k for k in cats if k not in ("changed deps", "changed outs")
        )
        rendered: list[str] = []
        for k in cat_order:
            entries = sorted(dict.fromkeys(cats[k]))
            if not verbose and len(entries) > STALE_CAT_LIMIT:
                rendered.extend(entries[:STALE_CAT_LIMIT])
                rendered.append(f"…共 {len(entries)} 项")
            else:
                rendered.extend(entries)
        uniq_flags = sorted(dict.fromkeys(flags))
        if not verbose and len(uniq_flags) > STALE_CAT_LIMIT:
            rendered.extend(uniq_flags[:STALE_CAT_LIMIT])
            rendered.append(f"…共 {len(uniq_flags)} 项")
        else:
            rendered.extend(uniq_flags)
        parts.append(f"{stage}（{'；'.join(rendered)}）")
    if not verbose and len(stage_names) > STALE_CAT_LIMIT:
        parts.append(f"…共 {len(stage_names)} 个 stage")
    text = "，".join(parts)
    if not verbose and len(text) > STALE_LINE_CAP:
        return text[:STALE_LINE_CAP - 1] + "…"
    return text


def load_attestations(root: Path, cfg: Config) -> dict[str, dict]:
    p = root / cfg.attestations_file
    if not p.exists():
        return {}
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_param_file(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text) if path.suffix.lower() == ".json" else _yaml_load_dvc(text)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, yaml.YAMLError):
        return {}


def _params_equal(a, b) -> bool:
    """递归比对参数值：区分 bool 与 int/float，兼容 YAML 1.2 数值。"""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_params_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_params_equal(x, y) for x, y in zip(a, b))
    return a == b


def _make_dvc_ignore_filter(root: Path):
    """零锁构造 DVC 忽略过滤器（遵循 .dvcignore）；无 dvc 包时返回 None。"""
    if not importlib.util.find_spec("dvc"):
        return None
    try:
        from dvc.fs import localfs
        from dvc.ignore import DvcIgnoreFilter
        return localfs, DvcIgnoreFilter(localfs, str(root))
    except Exception:
        return None


def _fast_dir_digest(root: Path, rel_dir: str, algo: str, ign_pair) -> tuple[str, int, int]:
    """按 DVC .dir 规范快速计算小目录哈希（超过阈值立即中止）。"""
    base = root / rel_dir
    base_str = str(base)
    files_to_hash: list[tuple[str, Path]] = []
    total_size = 0
    if ign_pair is not None:
        localfs, ign_filter = ign_pair
        walker = ign_filter.walk(localfs, base_str)
    else:
        def _fallback_walk():
            for cur_root, dirnames, filenames in os.walk(base_str):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_HASH_DIRS)
                yield cur_root, dirnames, [
                    fn for fn in sorted(filenames)
                    if fn not in SKIP_HASH_NAMES and not fn.endswith(SKIP_HASH_SUFFIXES)
                ]
        walker = _fallback_walk()

    for cur_root, _dirs, filenames in walker:
        for fn in filenames:
            fp = Path(cur_root) / fn
            try:
                sz = fp.stat().st_size
            except OSError:
                continue
            total_size += sz
            rel = os.path.relpath(str(fp), base_str).replace(os.sep, "/")
            files_to_hash.append((rel, fp))
            if len(files_to_hash) > FAST_HASH_MAX_DIR_FILES or total_size > FAST_HASH_MAX_BYTES:
                return "__EXCEEDED__", len(files_to_hash), total_size

    entries = [
        {"md5": file_md5(fp, algo), "relpath": rel}
        for rel, fp in sorted(files_to_hash, key=lambda x: x[0])
    ]
    payload = json.dumps(entries, sort_keys=True).encode("utf-8")
    return hashlib.md5(payload).hexdigest() + ".dir", len(entries), total_size


def _extract_param_snapshot(root: Path, params_map: dict[str, list[str]]) -> dict[str, dict]:
    snap: dict[str, dict] = {}
    for pfile in sorted(params_map.keys()):
        data = _read_param_file(root / pfile)
        keys = params_map[pfile]
        if not keys:
            snap[pfile] = data
            continue
        sub: dict = {}
        for k in sorted(keys):
            try:
                sub[k] = resolve_metric_key(data, k, pfile)
            except LookupError:
                sub[k] = "__MISSING__"
        snap[pfile] = sub
    return snap


def compute_stage_deps_hashes(root: Path, sinfo: StageInfo) -> dict[str, str]:
    """计算单个 stage 的所有文件/目录 deps 与声明 params 的当前工作区哈希。"""
    hashes: dict[str, str] = {}
    for d in sorted(sinfo.deps):
        hashes[d] = path_digest(root, d)
    if sinfo.params:
        psnap = _extract_param_snapshot(root, sinfo.params)
        for pf in sorted(psnap.keys()):
            payload = json.dumps(psnap[pf], sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
            hashes[f"params:{pf}"] = "param:" + hashlib.sha256(payload).hexdigest()
    return hashes


class DvcStatusCache:
    """每条命令最多一次进程内 DVC 批处理查询 + 内存 DAG 传递 + remote_only_ok + attest-compat。"""

    def __init__(self, root: Path, cfg: Config, fast: bool = False):
        self.root = root.resolve()
        self.cfg = cfg
        self.fast = fast
        self.graph = DvcGraph(self.root)
        self.attestations = load_attestations(self.root, cfg)
        self._queried: set[str] = set()
        self._raw_status: dict[str, list] = {}
        self._query_error: str = ""
        self._stage_eval: dict[str, tuple[str, list, set[str]]] = {}  # stage -> (state, stale_items, badges)

    def _fast_status(self, targets: list[str]) -> dict[str, list]:
        """不加 DVC 锁、不哈希大文件的快速检查（适合 pre-commit 与大仓库）。"""
        out: dict[str, list] = {}
        ign_pair = _make_dvc_ignore_filter(self.root)
        param_cache: dict[str, dict] = {}
        file_md5_cache: dict[tuple[str, str], str] = {}
        dir_digest_cache: dict[tuple[str, str], tuple[str, int, int]] = {}

        def _entry_modified(rel_path: str, lock_entry: dict) -> bool:
            fp = self.root / rel_path
            algo = str(lock_entry.get("hash") or "md5")
            l_md5 = str(lock_entry.get("md5") or "")
            l_size = lock_entry.get("size")
            if fp.is_file():
                sz = fp.stat().st_size
                if l_size is not None and sz != l_size:
                    return True
                if l_md5 and sz <= FAST_HASH_MAX_BYTES:
                    ck = (rel_path, algo)
                    if ck not in file_md5_cache:
                        file_md5_cache[ck] = file_md5(fp, algo)
                    return file_md5_cache[ck] != l_md5
                return False
            if fp.is_dir() and l_md5.endswith(".dir"):
                l_nfiles = lock_entry.get("nfiles")
                if (
                    l_size is not None
                    and l_size <= FAST_HASH_MAX_BYTES
                    and (l_nfiles is None or l_nfiles <= FAST_HASH_MAX_DIR_FILES)
                ):
                    ck = (rel_path, algo)
                    if ck not in dir_digest_cache:
                        dir_digest_cache[ck] = _fast_dir_digest(self.root, rel_path, algo, ign_pair)
                    got_md5, got_n, got_sz = dir_digest_cache[ck]
                    if got_md5 == "__EXCEEDED__":
                        return True
                    if (l_nfiles is not None and got_n != l_nfiles) or got_sz != l_size:
                        return True
                    return got_md5 != l_md5
            return False

        for st in targets:
            sinfo = self.graph.stages.get(st)
            if sinfo is None or sinfo.is_data_source:
                continue
            lock_st = self.graph.lock_stages.get(st)
            if not isinstance(lock_st, dict):
                out[st] = ["new"]
                continue
            items: list = []
            if str(lock_st.get("cmd") or "") != str(sinfo.cmd or ""):
                items.append("changed command")

            dep_diff: dict = {}
            # 1) 参数对比
            lock_params = lock_st.get("params") or {}
            all_pfiles = sorted(set(lock_params.keys()) | set(sinfo.params.keys()))
            for pf in all_pfiles:
                if pf not in param_cache:
                    param_cache[pf] = _read_param_file(self.root / pf)
                cur_data = param_cache[pf]
                locked_kv = lock_params.get(pf) if isinstance(lock_params.get(pf), dict) else {}
                declared_keys = set(sinfo.params.get(pf, [])) | set(locked_kv.keys())
                p_changes: dict[str, str] = {}
                for pk in sorted(declared_keys):
                    in_lock = pk in locked_kv
                    try:
                        cur_val = resolve_metric_key(cur_data, pk, pf)
                        in_cur = True
                    except LookupError:
                        cur_val = None
                        in_cur = False
                    if in_lock and not in_cur:
                        p_changes[pk] = "deleted"
                    elif not in_lock and in_cur:
                        p_changes[pk] = "new"
                    elif in_lock and in_cur and not _params_equal(cur_val, locked_kv[pk]):
                        p_changes[pk] = "modified"
                if p_changes:
                    dep_diff[pf] = p_changes

            # 2) 文件/目录依赖对比
            lock_deps = {
                norm_rel(str(d.get("path", ""))): d
                for d in (lock_st.get("deps") or [])
                if isinstance(d, dict) and d.get("path")
            }
            for dpath in sorted(set(sinfo.deps) | set(lock_deps.keys())):
                if dpath not in lock_deps:
                    dep_diff[dpath] = "new"
                    continue
                if dpath not in sinfo.deps:
                    dep_diff[dpath] = "deleted"
                    continue
                fp = self.root / dpath
                if not fp.exists():
                    dep_diff[dpath] = "deleted"
                    continue
                if _entry_modified(dpath, lock_deps[dpath]):
                    dep_diff[dpath] = "modified"
            if dep_diff:
                items.append({"changed deps": dep_diff})

            # 3) 输出/指标文件对比
            out_diff: dict[str, str] = {}
            for lo in lock_st.get("outs") or []:
                if not isinstance(lo, dict) or not lo.get("path"):
                    continue
                opath = norm_rel(str(lo["path"]))
                fp = self.root / opath
                if not fp.exists():
                    out_diff[opath] = "deleted"
                    continue
                if _entry_modified(opath, lo):
                    out_diff[opath] = "modified"
            if out_diff:
                items.append({"changed outs": out_diff})

            if items:
                out[st] = items
        return out

    def _query_dvc_inprocess(self, targets: list[str]) -> dict[str, list]:
        from dvc.repo import Repo
        for attempt in range(len(DVC_LOCK_BACKOFFS) + 1):
            try:
                with _in_dvc_context(self.root):
                    with Repo(str(self.root)) as repo:
                        raw = repo.status(targets=targets, with_deps=False)
                return _normalize_status_keys(raw or {})
            except Exception as ex:
                if _is_dvc_lock_error(ex):
                    if attempt < len(DVC_LOCK_BACKOFFS):
                        time.sleep(DVC_LOCK_BACKOFFS[attempt])
                        continue
                    raise DvcLockError(str(ex)) from ex
                raise
        return {}

    def _query_dvc_subprocess(self, targets: list[str]) -> dict[str, list]:
        cmd = dvc_cmd() + ["status", *targets, "--json"]
        for attempt in range(len(DVC_LOCK_BACKOFFS) + 1):
            r = run(cmd, self.root)
            if r.returncode == 0:
                try:
                    return _normalize_status_keys(json.loads(r.stdout or "{}"))
                except json.JSONDecodeError as ex:
                    raise RuntimeError(f"dvc status 输出无法解析：{r.stdout.strip()[:200]}") from ex
            err_text = (r.stderr or r.stdout).strip()
            if _is_dvc_lock_error(err_text):
                if attempt < len(DVC_LOCK_BACKOFFS):
                    time.sleep(DVC_LOCK_BACKOFFS[attempt])
                    continue
                raise DvcLockError(err_text[:300])
            raise RuntimeError(f"dvc status 失败：{err_text[:200]}")
        return {}

    def ensure_queried(self, stages: Iterable[str]) -> None:
        if not self.graph.has_dvc_yaml:
            return
        needed = self.graph.closure(stages)
        missing = sorted(s for s in needed if s not in self._queried and s in self.graph.stages)
        if not missing:
            return
        if self.fast or not self.graph.has_dvc_dir:
            res = self._fast_status(missing)
        elif importlib.util.find_spec("dvc"):
            try:
                res = self._query_dvc_inprocess(missing)
            except DvcLockError:
                raise
            except Exception as ex:
                self._query_error = f"dvc status 失败：{str(ex).strip()[:200]}"
                res = {}
        else:
            try:
                res = self._query_dvc_subprocess(missing)
            except DvcLockError:
                raise
            except Exception as ex:
                self._query_error = str(ex)
                res = {}
        self._raw_status.update(res)
        self._queried.update(missing)
        self._stage_eval.clear()

    def _eval_closure(self, root_stage: str) -> dict[str, tuple[str, list, set[str]]]:
        """对 root_stage 的整个上游闭包按拓扑序分类每个 stage：clean / remote_ok / attested / stale。"""
        closure = self.graph.closure([root_stage])
        order = self.graph.topo_order(closure)
        results: dict[str, tuple[str, list, set[str]]] = {}
        for u in order:
            if u in self._stage_eval:
                results[u] = self._stage_eval[u]
                continue
            raw_items = self._raw_status.get(u, [])
            if not raw_items:
                res = ("clean", [], set())
                self._stage_eval[u] = res
                results[u] = res
                continue

            sinfo = self.graph.stages.get(u)
            is_locked = u in self.graph.lock_stages
            hard_items: list = []
            dep_changes: dict = {}
            remote_only_items: list = []

            for item in raw_items:
                if not isinstance(item, dict):
                    hard_items.append(item)
                    continue
                for kind, val in item.items():
                    if kind == "changed outs" and isinstance(val, dict):
                        ro_outs = {p: s for p, s in val.items() if s in ("not in cache", "deleted")}
                        bad_outs = {p: s for p, s in val.items() if s not in ("not in cache", "deleted")}
                        if ro_outs:
                            remote_only_items.append({"changed outs": ro_outs})
                        if bad_outs:
                            hard_items.append({"changed outs": bad_outs})
                    elif kind == "changed deps" and isinstance(val, dict):
                        ro_deps: dict = {}
                        param_deps: dict = {}
                        file_deps: dict = {}
                        for dp, ds in val.items():
                            if isinstance(ds, dict):
                                param_deps[dp] = ds
                            elif ds == "deleted" and self._is_remote_upstream_out(u, dp, results):
                                ro_deps[dp] = ds
                            else:
                                file_deps[dp] = ds
                        if ro_deps:
                            remote_only_items.append({"changed deps": ro_deps})
                        if param_deps:
                            hard_items.append({"changed deps": param_deps})
                        if file_deps:
                            dep_changes.update(file_deps)
                    else:
                        hard_items.append({kind: val})

            badges: set[str] = set()
            # 检查回归等价豁免（仅允许豁免纯 changed deps）
            if dep_changes and not hard_items and sinfo is not None and not sinfo.is_data_source:
                att = self.attestations.get(u)
                if isinstance(att, dict) and isinstance(att.get("deps_hashes"), dict) and att["deps_hashes"]:
                    cur_hashes = compute_stage_deps_hashes(self.root, sinfo)
                    if cur_hashes == att["deps_hashes"]:
                        dep_changes = {}
                        badges.add("回归等价豁免")

            if dep_changes:
                hard_items.append({"changed deps": dep_changes})

            if hard_items:
                res = ("stale", hard_items, set())
            elif remote_only_items:
                if self.cfg.remote_only_ok and is_locked:
                    badges.add("远端缓存")
                    res = ("remote_ok", [], badges)
                else:
                    res = ("stale", remote_only_items, set())
            elif badges:
                res = ("attested", [], badges)
            else:
                res = ("clean", [], set())
            self._stage_eval[u] = res
            results[u] = res
        return results

    def _is_remote_upstream_out(self, stage: str, dep_path: str, evals: dict[str, tuple[str, list, set[str]]]) -> bool:
        """若缺失的 dep 是上游未真正过期的 stage 产物，且 dvc.lock md5 一致，则属于远端未拉取缓存。"""
        if not self.cfg.remote_only_ok:
            return False
        dep_lock = self.graph.lock_dep_entry(stage, dep_path)
        if not dep_lock or not dep_lock.get("md5"):
            return False
        for up in self.graph.upstreams.get(stage, ()):
            up_state = evals.get(up, ("stale", [], set()))[0]
            if up_state == "stale":
                continue
            up_out = self.graph.lock_out_entry(up, dep_path)
            if up_out and up_out.get("md5") == dep_lock.get("md5"):
                return True
        return False

    def check_stage(self, stage: str, verbose: bool = False) -> tuple[str, set[str], bool]:
        """返回 (过期原因字符串（空表示有效）, 徽章集合, 是否需要核验远端缓存指标)。"""
        if not self.graph.has_dvc_yaml:
            return f"仓库没有 dvc.yaml（引用了实验 {stage}）", set(), False
        if self._query_error:
            return self._query_error, set(), False
        if stage not in self.graph.stages:
            return f"实验 {stage} 不在 dvc.yaml 中", set(), False
        evals = self._eval_closure(stage)
        stale_map: dict[str, list] = {}
        badges: set[str] = set()
        uses_remote = False
        for u, (state, items, u_badges) in evals.items():
            badges |= u_badges
            if state == "stale":
                stale_map[u] = items
            elif state == "remote_ok":
                uses_remote = True
        if stale_map:
            return describe_changes(stale_map, verbose=verbose), set(), False
        return "", badges, uses_remote

    def verify_remote_metric(self, stage: str, metric_spec: str) -> str:
        """远端缓存模式下核验引用的指标文件在本地存在且校验和匹配 dvc.lock（或声明为 cache: false）。"""
        path_str, _ = split_metric_spec(metric_spec)
        nr = norm_rel(path_str)
        fp = self.root / nr
        if not fp.is_file():
            return f"远端缓存模式下指标文件 {nr} 本地不存在"
        lo = self.graph.lock_out_entry(stage, nr)
        if lo is not None and lo.get("md5"):
            actual_md5 = file_md5(fp, str(lo.get("hash") or "md5"))
            if actual_md5 != str(lo["md5"]):
                return f"指标文件 {nr} 本地校验和与 dvc.lock 不一致"
            return ""
        sinfo = self.graph.stages.get(stage)
        if sinfo is not None and nr in sinfo.cache_false_outs:
            return ""
        # 检查是否声明在同仓库任意已锁定 stage（兼容指标来自上游或未锁定 cache:false）
        if lo is None:
            for st_name in self.graph.lock_stages:
                other = self.graph.lock_out_entry(st_name, nr)
                if other is not None and other.get("md5"):
                    if file_md5(fp, str(other.get("hash") or "md5")) != str(other["md5"]):
                        return f"指标文件 {nr} 本地校验和与 dvc.lock 不一致"
                    return ""
        return f"指标文件 {nr} 未在 {stage} 的 dvc.lock 中记录校验和且未标为 cache: false"


def stale(
    root: Path,
    claims: dict[str, Claim],
    *,
    cfg: Config | None = None,
    dvc_cache: DvcStatusCache | None = None,
    target_ids: set[str] | None = None,
    fast: bool = False,
    verbose: bool = False,
) -> list[str]:
    """批处理检查目标结论（默认全部有效结论）的 DVC 过期与指标数值变化，按 (claim_id, stage) 去重。"""
    cfg = cfg or load_config(root)
    cache = dvc_cache or DvcStatusCache(root, cfg, fast=fast)
    targets = [
        c for c in sorted(claims.values(), key=lambda x: x.id)
        if c.active and (target_ids is None or c.id in target_ids)
    ]
    needed_stages = {st for c in targets for st in c.stages()}
    if needed_stages:
        cache.ensure_queried(needed_stages)

    found: list[str] = []
    stage_reason_cache: dict[str, tuple[str, set[str], bool]] = {}
    reported_stage: set[tuple[str, str]] = set()
    reported_metric: set[tuple[str, str]] = set()

    for c in targets:
        c.badges.clear()
        for e in c.evidence:
            st = str(e["stage"])
            if st not in stage_reason_cache:
                stage_reason_cache[st] = cache.check_stage(st, verbose=verbose)
            reason, badges, uses_remote = stage_reason_cache[st]

            metric, snap = e.get("metric"), e.get("value")
            if not reason and uses_remote and metric and ":" in str(metric):
                rm_err = cache.verify_remote_metric(st, str(metric))
                if rm_err:
                    reason = rm_err
                    badges = set()

            if reason:
                if (c.id, st) not in reported_stage:
                    reported_stage.add((c.id, st))
                    found.append(f"{c.id} 的证据 {st} 已过期：{reason}")
            elif badges:
                c.badges.setdefault(st, set()).update(badges)

            if not metric or snap is None or ":" not in str(metric):
                continue
            mkey = (c.id, str(metric))
            if mkey in reported_metric:
                continue
            reported_metric.add(mkey)
            try:
                cur = metric_value(root, str(metric))
            except (LookupError, OSError, ValueError, yaml.YAMLError) as ex:
                found.append(f"{c.id}: {ex}")
                continue
            if not same_as_snapshot(cur, snap):
                found.append(f"{c.id} 的数值已变：{metric} 论文写 {snap}，当前 {cur}")
    return found


# ============================================================================
# 6. 状态计算与跨仓库桥接 (Bridge)
# ============================================================================

class Status:
    """Assurance 2.0 三值传播 + 染色计算：
    - D-：external / empirical / assumed（挂证据过期或依赖未满足→proposed；挂未决质疑→challenged）
    - Q-：open / resolved（若解决证据过期或 resolved_by 未支撑则自动重开为 open）/ residual_risk
    - C-：challenged（受质疑）> proposed（待验证）> conditional（有条件支撑：含 assumed/residual_risk）> supported（已支撑）
    """

    def __init__(self, claims: dict[str, Claim], found: list[str] | None, ext=None, ext_detail=None):
        self.claims = claims
        self.ext = ext
        self.ext_detail = ext_detail
        self.memo: dict[str, tuple[str, str]] = {}
        self.taint_memo: dict[str, tuple[frozenset[str], frozenset[str], frozenset[str]]] = {}
        self.stale_ids: set[str] | None = (
            None if found is None else {m.group() for x in found if (m := re.match(r"[DCQ]-\d{3,}", x))}
        )
        self._target_qs: dict[str, list[str]] = {}
        self._q_affected_cache: dict[str, set[str]] = {}
        for cid, c in sorted(claims.items()):
            if c.kind == "Q" and c.active:
                for t in c.targets:
                    self._target_qs.setdefault(t, []).append(cid)

    def _q_affected(self, qid: str) -> set[str]:
        if qid not in self._q_affected_cache:
            self._q_affected_cache[qid] = local_down(self.claims, qid)
        return self._q_affected_cache[qid]

    def add_stale(self, found: list[str]) -> None:
        if self.stale_ids is None:
            self.stale_ids = set()
        for x in found:
            if m := re.match(r"[DCQ]-\d{3,}", x):
                self.stale_ids.add(m.group())
        self.memo.clear()
        self.taint_memo.clear()

    def _eval_q_inner(self, qid: str, seen: frozenset[str]) -> tuple[tuple[str, str], bool]:
        if qid in self.memo:
            return self.memo[qid], False
        q = self.claims[qid]
        hit_cycle = False
        if not q.active:
            r = (q.status, "")
        elif q.q_status == "open":
            r = ("open", "")
        elif q.q_status == "residual_risk":
            r = ("residual_risk", "")
        elif q.q_status == "resolved":
            if q.evidence and self.stale_ids is not None and qid in self.stale_ids:
                r = ("open", "解决证据已过期或数值已变（见 stale）")
            else:
                bad_res: list[str] = []
                affected = self._q_affected(qid)
                for rid in q.resolved_by:
                    if rid in self.claims:
                        rc = self.claims[rid]
                        if not rc.active:
                            bad_res.append(f"{rid}({STATUS_CN[rc.status]})")
                        elif rid in affected:
                            bad_res.append(f"{rid}(自指闭环)")
                        elif rid in seen:
                            hit_cycle = True
                            bad_res.append(f"{rid}(循环自指)")
                        else:
                            (rst, _), _, child_cyc = self._get_inner(rid, seen | {qid})
                            hit_cycle = hit_cycle or child_cyc
                            if rst not in VALID_DEP_STATES:
                                bad_res.append(f"{rid}({STATUS_CN.get(rst, rst)})")
                if bad_res:
                    r = ("open", f"解决依据未满足：{'、'.join(bad_res)}")
                else:
                    r = ("resolved", "")
        else:
            r = ("open", f"未知质疑状态 {q.q_status}")
        if not hit_cycle:
            self.memo[qid] = r
            self.taint_memo[qid] = (frozenset(), frozenset(), frozenset())
        if not seen or not hit_cycle:
            q.computed = r
        return r, hit_cycle

    def _eval_q(self, qid: str, seen: frozenset[str]) -> tuple[str, str]:
        return self._eval_q_inner(qid, seen)[0]

    def _fmt_taints(self, assumed: set[str], risks: set[str]) -> str:
        parts: list[str] = []
        if assumed:
            parts.append(f"依赖暂定假设 {'、'.join(sorted(assumed))}")
        if risks:
            parts.append(f"含残余风险 {'、'.join(sorted(risks))}")
        return "；".join(parts)

    def _get_inner(
        self, cid: str, seen: frozenset[str] = frozenset(),
    ) -> tuple[tuple[str, str], tuple[frozenset[str], frozenset[str], frozenset[str]], bool]:
        if cid in self.memo:
            return self.memo[cid], self.taint_memo[cid], False
        c = self.claims[cid]
        if c.kind == "Q":
            r, cyc = self._eval_q_inner(cid, seen)
            return r, (frozenset(), frozenset(), frozenset()), cyc
        if not c.active:
            r = (c.status, "")
            taint_empty = (frozenset(), frozenset(), frozenset())
            self.memo[cid] = r
            self.taint_memo[cid] = taint_empty
            c.computed = r
            c.taints = {"assumed": set(), "residual_risk": set()}
            c.open_questions = set()
            return r, taint_empty, False

        hit_cycle = False
        # 收集直接挂在本节点上的 Q-
        open_qs: set[str] = set()
        risk_qs: set[str] = set()
        for qid in self._target_qs.get(cid, ()):
            if qid in seen:
                hit_cycle = True
                continue
            (qst, _), child_cyc = self._eval_q_inner(qid, seen | {cid})
            hit_cycle = hit_cycle or child_cyc
            if qst == "open":
                open_qs.add(qid)
            elif qst == "residual_risk":
                risk_qs.add(qid)

        assumed_set: set[str] = set()
        if c.kind == "D" and c.basis == "assumed":
            assumed_set.add(cid)

        challenged_deps: list[str] = []
        bad_deps: list[str] = []
        other_errs: list[str] = []

        for x in c.deps:
            d = str(x["id"])
            if EXT_RE.match(d):
                if self.ext_detail is not None:
                    est, ewhy, e_ass, e_risk, e_oqs = self.ext_detail(x, seen)
                    assumed_set.update(e_ass)
                    risk_qs.update(e_risk)
                    open_qs.update(e_oqs)
                    if est == "challenged":
                        challenged_deps.append(f"{d}（{ewhy}）" if ewhy else d)
                    elif est not in VALID_DEP_STATES:
                        other_errs.append(ewhy or f"{d} 在上游未支撑")
                else:
                    ok, why = self.ext(x, seen) if self.ext else (False, f"{d} 的上游未读取")
                    if not ok:
                        other_errs.append(why)
            elif d not in self.claims:
                bad_deps.append(d)
            elif d in seen:
                hit_cycle = True
                bad_deps.append(d)
            elif self.claims[d].kind == "Q":
                bad_deps.append(d)
            else:
                (dst, _), (u_ass, u_risk, u_oqs), child_cyc = self._get_inner(d, seen | {cid})
                hit_cycle = hit_cycle or child_cyc
                assumed_set.update(u_ass)
                risk_qs.update(u_risk)
                if dst == "challenged":
                    open_qs.update(u_oqs)
                    q_tag = f"（{'、'.join(sorted(u_oqs))}）" if u_oqs else ""
                    challenged_deps.append(f"{d}{q_tag}")
                elif dst not in VALID_DEP_STATES:
                    bad_deps.append(d)

        is_stale = self.stale_ids is not None and cid in self.stale_ids

        if c.kind == "D":
            if open_qs or challenged_deps:
                c_parts: list[str] = []
                direct_only = [q for q in sorted(open_qs) if q in self._target_qs.get(cid, ())]
                if direct_only:
                    c_parts.append(f"存在未决质疑 {'、'.join(direct_only)}")
                if challenged_deps:
                    c_parts.append(f"依赖的 {'、'.join(challenged_deps)} 受质疑")
                r = ("challenged", "；".join(c_parts))
            elif c.evidence and is_stale:
                r = ("proposed", "证据过期或数值已变（见 stale）")
            elif bad_deps or other_errs:
                parts = ([f"依赖的 {'、'.join(bad_deps)} 未支撑"] if bad_deps else []) + other_errs
                r = ("proposed", "；".join(parts))
            elif c.basis == "empirical" and not c.evidence and not c.deps:
                r = ("proposed", "empirical 决策缺少证据或依赖")
            elif c.basis == "assumed":
                r = ("decision_assumed", self._fmt_taints(assumed_set - {cid}, risk_qs))
            else:
                r = ("decision", self._fmt_taints(assumed_set, risk_qs))
        else:
            # C- 结论：受质疑 > 待验证 > 有条件支撑 > 已支撑
            if open_qs or challenged_deps:
                c_parts = []
                direct_only = [q for q in sorted(open_qs) if q in self._target_qs.get(cid, ())]
                if direct_only:
                    c_parts.append(f"存在未决质疑 {'、'.join(direct_only)}")
                if challenged_deps:
                    c_parts.append(f"依赖的 {'、'.join(challenged_deps)} 受质疑")
                r = ("challenged", "；".join(c_parts))
            elif not c.evidence and not c.deps:
                r = ("proposed", "没有证据也没有依赖")
            elif is_stale:
                r = ("proposed", "证据过期或数值已变（见 stale）")
            elif bad_deps or other_errs:
                parts = ([f"依赖的 {'、'.join(bad_deps)} 未支撑"] if bad_deps else []) + other_errs
                r = ("proposed", "；".join(parts))
            elif assumed_set or risk_qs:
                r = ("conditional", self._fmt_taints(assumed_set, risk_qs))
            else:
                r = ("supported", "")

        taint_t = (frozenset(assumed_set), frozenset(risk_qs), frozenset(open_qs))
        if not hit_cycle:
            self.memo[cid] = r
            self.taint_memo[cid] = taint_t
        if not seen or not hit_cycle:
            c.computed = r
            c.taints = {"assumed": set(assumed_set), "residual_risk": set(risk_qs)}
            c.open_questions = set(open_qs)
        return r, taint_t, hit_cycle

    def get(self, cid: str, seen: frozenset = frozenset()) -> tuple[str, str]:
        return self._get_inner(cid, seen)[0]


def compute_status(claims: dict[str, Claim], found: list[str] | None, ext=None, ext_detail=None) -> Status:
    s = Status(claims, found, ext, ext_detail)
    for cid in sorted(claims):
        s.get(cid)
    return s


def load_links(root: Path, cfg: Config | None = None) -> tuple[dict[str, Path], dict[str, Path], list[str]]:
    links_file = cfg.links_file if cfg is not None else LINKS_FILE
    f = root / links_file
    if not f.exists():
        return {}, {}, []
    try:
        data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        return {}, {}, [f"{links_file} 解析失败：{e}"]
    if not isinstance(data, dict):
        return {}, {}, [f"{links_file} 必须是键值对，含 upstreams / downstreams"]
    out: list[dict[str, Path]] = []
    errs: list[str] = []
    for key in ("upstreams", "downstreams"):
        table = data.get(key) or {}
        if not isinstance(table, dict):
            errs.append(f"{links_file} 的 {key} 必须是「别名: 路径」表")
            table = {}
        bad = [str(k) for k in table if ":" in str(k) or not str(k).strip()]
        errs += [f"{links_file} 的别名「{k}」不能为空或含冒号" for k in bad]
        out.append({str(k): (root / str(v)).resolve() for k, v in table.items() if str(k) not in bad})
    return out[0], out[1], errs


class Bridge:
    """跨仓库桥接：严格十六进制提交锁定、按需子图 DVC 查询、APFS 大小写兼容、单次 stale 缓存。"""

    def __init__(
        self,
        root: Path,
        claims: dict[str, Claim] | None = None,
        with_stale: bool = False,
        registry: dict | None = None,
        *,
        cfg: Config | None = None,
        fast: bool = False,
        verbose: bool = False,
    ):
        self.root = root.resolve()
        self.cfg = cfg if cfg is not None else load_config(self.root)
        self.errors: list[str] = []
        self.claims = claims if claims is not None else load_claims(self.root, self.errors, self.cfg)
        self.up, self.down, errs = load_links(self.root, self.cfg)
        self.errors += errs
        self.with_stale = with_stale
        self.fast = fast
        self.verbose = verbose
        self.reg = registry if registry is not None else {"repos": {}, "visiting": set()}
        self.reg["repos"].setdefault(repo_key(self.root), self)
        self._dvc_cache: DvcStatusCache | None = None
        self._checked_ids: set[str] = set()
        self._status: Status | None = None
        self._meta: dict[tuple[str, str], dict | str] = {}

    @property
    def dvc_cache(self) -> DvcStatusCache:
        if self._dvc_cache is None:
            self._dvc_cache = DvcStatusCache(self.root, self.cfg, fast=self.fast)
        return self._dvc_cache

    def repo(self, path: Path) -> "Bridge":
        rk = repo_key(path)
        r = self.reg["repos"].get(rk)
        if r is not None:
            return r
        return Bridge(path, None, self.with_stale, self.reg, fast=self.fast, verbose=self.verbose)

    def ensure_stale_for(self, target_ids: set[str] | None = None) -> list[str] | None:
        """按需仅检查 target_ids 及其本仓依赖闭包的 DVC 过期，不重复跑已查过的结论。"""
        if not self.with_stale:
            if self._status is None:
                self._status = Status(self.claims, None, self.ext, self.ext_detail)
            return None
        scope = set(self.claims.keys()) if target_ids is None else local_dep_closure(self.claims, target_ids)
        missing = scope - self._checked_ids
        if self._status is None:
            self._status = Status(self.claims, [], self.ext, self.ext_detail)
        if not missing:
            return []
        self._checked_ids.update(missing)
        found = stale(
            self.root, self.claims, cfg=self.cfg, dvc_cache=self.dvc_cache,
            target_ids=missing, fast=self.fast, verbose=self.verbose,
        )
        self._status.add_stale(found)
        return found

    def status(self, target_ids: set[str] | None = None) -> Status:
        self.ensure_stale_for(target_ids)
        assert self._status is not None
        return self._status

    def meta_at(self, pin: str, cid: str) -> dict | str:
        key = (pin, cid)
        if key not in self._meta:
            if git(self.root, "cat-file", "-e", f"{pin}^{{commit}}").returncode != 0:
                self._meta[key] = f"上游 {self.root.name} 里没有提交 {pin}"
            else:
                r = git(self.root, "show", f"{pin}:{self.cfg.claims_dir}/{cid}.md")
                meta = head_meta(r.stdout) if r.returncode == 0 else None
                self._meta[key] = meta if meta is not None else f"上游提交 {pin[:8]} 里没有可读的 {cid}"
        return self._meta[key]

    def resolve(self, dep: dict) -> tuple["Bridge | None", str, str, str, str]:
        name = str(dep["id"])
        alias, cid = EXT_RE.match(name).groups()
        raw = dep.get("commit")
        pin = raw.strip() if isinstance(raw, str) else ""
        path = self.up.get(alias)
        links_file = self.cfg.links_file
        if path is None:
            return None, name, cid, pin, f"上游别名 {alias} 没有在 {links_file} 的 upstreams 里登记"
        if not path.is_dir() or git(path, "rev-parse", "--git-dir").returncode != 0:
            return None, name, cid, pin, f"上游 {alias}（{path}）不存在或不是 git 仓库"
        if raw not in (None, "") and not isinstance(raw, str):
            return None, name, cid, pin, f"{name} 的 commit 要加引号写成字符串（YAML 会把纯数字或 1e5 形式的提交号读成数字）"
        if not pin:
            return None, name, cid, pin, f"{name} 没写 commit（锁定的上游提交）"
        if not HEX_COMMIT_RE.fullmatch(pin):
            return None, name, cid, pin, f"{name} 的 commit「{pin}」必须是 7–40 位十六进制提交哈希，不能写分支名、HEAD 或 tag"
        return self.repo(path), name, cid, pin, ""

    def ext_detail(
        self, dep: dict, seen: frozenset = frozenset(),
    ) -> tuple[str, str, set[str], set[str], set[str]]:
        """返回 (上游状态, 原因, 跨仓assumed集合, 跨仓residual_risk集合, 跨仓open_q集合)。"""
        up, name, cid, pin, err = self.resolve(dep)
        if err or up is None:
            return "proposed", err, set(), set(), set()
        alias = name.split(":", 1)[0]
        old = up.meta_at(pin, cid)
        if isinstance(old, str):
            return "proposed", old, set(), set(), set()
        cur = up.claims.get(cid)
        if cur is None:
            return "proposed", f"{name} 在上游当前版本中已不存在", set(), set(), set()
        if not cur.active:
            return "proposed", f"{name} 在上游{STATUS_CN[cur.status]}", set(), set(), set()
        if cur.meta != old:
            return "proposed", f"{name} 在锁定提交 {pin[:8]} 之后改过", set(), set(), set()
        vkey = (repo_key(up.root), cid)
        if vkey in self.reg["visiting"]:
            return "proposed", f"{name} 跨仓库依赖成环", set(), set(), set()
        self.reg["visiting"].add(vkey)
        try:
            st_obj = up.status({cid})
            st, why = st_obj.get(cid)
            u_ass, u_risk, u_oqs = st_obj.taint_memo.get(cid, (frozenset(), frozenset(), frozenset()))
        finally:
            self.reg["visiting"].discard(vkey)
        pref_ass = {f"{alias}:{x}" if ":" not in x else x for x in u_ass}
        pref_risk = {f"{alias}:{x}" if ":" not in x else x for x in u_risk}
        pref_oqs = {f"{alias}:{x}" if ":" not in x else x for x in u_oqs}
        if st == "challenged":
            return "challenged", why, pref_ass, pref_risk, pref_oqs
        if st in VALID_DEP_STATES:
            return st, "", pref_ass, pref_risk, pref_oqs
        return "proposed", f"{name} 在上游未支撑（{why}）", pref_ass, pref_risk, pref_oqs

    def ext(self, dep: dict, seen: frozenset = frozenset()) -> tuple[bool, str]:
        st, why, _, _, _ = self.ext_detail(dep, seen)
        return (True, "") if st in VALID_DEP_STATES else (False, why)

    def ext_deps(self):
        for c in sorted(self.claims.values(), key=lambda c: c.id):
            for d in c.deps:
                if EXT_RE.match(str(d["id"])):
                    yield c, d

    def ext_stale(self) -> list[str]:
        found = []
        for c, d in self.ext_deps():
            if not c.active:
                continue
            up, name, cid, pin, err = self.resolve(d)
            if err or up is None:
                continue
            old, cur = up.meta_at(pin, cid), up.claims.get(cid)
            if isinstance(old, dict) and cur is not None and cur.meta != old:
                head = git(up.root, "rev-parse", "--short=8", "HEAD").stdout.strip()
                dirty = git(up.root, "status", "--porcelain", "--", f"{up.cfg.claims_dir}/{cid}.md").stdout.strip()
                where = "上游有未提交的改动" if dirty else f"上游当前提交 {head}"
                found.append(f"{c.id} 依赖的 {name} 在锁定提交 {pin[:8]} 之后改过（{where}）：核对后更新 commit")
        return found

    def check(self, errors: list[str], warnings: list[str]) -> None:
        errors += self.errors
        for alias, path in sorted(self.down.items()):
            if not path.is_dir():
                warnings.append(f"{self.cfg.links_file} 登记的下游 {alias}（{path}）不存在，impact 时会跳过")
        for c, d in self.ext_deps():
            up, name, cid, pin, err = self.resolve(d)
            if err or up is None:
                errors.append(f"{c.id}: {err}")
                continue
            old = up.meta_at(pin, cid)
            if isinstance(old, str):
                errors.append(f"{c.id}: {old}")
                continue
            cur = up.claims.get(cid)
            if cur is None:
                warnings.append(f"{c.id} 依赖的 {name} 在上游当前版本中已不存在，这条依赖需要复核")
            elif c.active and not cur.active:
                warnings.append(f"{c.id} 依赖的 {name} 在上游{STATUS_CN[cur.status]}，这条依赖需要复核")

    def describe(self, dep: dict) -> str:
        st, why, _, _, _ = self.ext_detail(dep)
        pin = str(dep.get("commit") or "")[:8]
        if st in ("supported", "decision"):
            return f"上游已支撑，锁定 {pin}"
        if st == "conditional":
            return f"上游有条件支撑，锁定 {pin}"
        if st == "decision_assumed":
            return f"上游暂定假设，锁定 {pin}"
        if st == "challenged":
            return f"上游受质疑：{why}"
        return f"上游不成立：{why}"

    def impact_down(self, affected: set[str], visited: frozenset | None = None) -> list[str]:
        visited = (visited or frozenset()) | {repo_key(self.root)}
        out: list[str] = []
        for alias, path in sorted(self.down.items()):
            if repo_key(path) in visited:
                continue
            if not path.is_dir():
                out += [f"## 下游仓库 {alias}", "", f"路径 {path} 不存在，未检查。", ""]
                continue
            dn = self.repo(path)
            names = {a for a, p in dn.up.items() if same_path(p, self.root)}
            out += [f"## 下游仓库 {alias}（{path}）", ""]
            if not names:
                out += [f"它的 {dn.cfg.links_file} 没有把本仓库登记为上游，未检查。", ""]
                continue
            route: dict[str, list[str]] = {}
            reason: dict[str, str] = {}
            queue: deque[str] = deque()
            for c in sorted(dn.claims.values(), key=lambda c: c.id):
                for d in c.deps:
                    m = EXT_RE.match(str(d["id"]))
                    if m and m.group(1) in names and m.group(2) in affected and c.id not in route:
                        route[c.id] = [str(d["id"]), c.id]
                        reason[c.id] = " ".join(str(d.get("why") or "").split())
                        queue.append(c.id)
            rev: dict[str, list[tuple[str, str]]] = {}
            for c in dn.claims.values():
                for d in c.deps:
                    rev.setdefault(str(d["id"]), []).append((c.id, " ".join(str(d.get("why") or "").split())))
            while queue:
                n = queue.popleft()
                for child, why in sorted(rev.get(n, [])):
                    if child not in route:
                        route[child] = route[n] + [child]
                        reason[child] = why
                        queue.append(child)
            if not route:
                out += ["没有结论引用本仓库的这些结论。", ""]
                continue
            for x in sorted(route, key=lambda x: (len(route[x]), x)):
                c = dn.claims[x]
                out += [
                    f"- {x}：{c.statement}",
                    f"  - 路径：{' → '.join(reversed(route[x]))}",
                    f"  - 依赖 {route[x][-2]} 的理由：{reason[x] or '未写'}",
                    f"  - 适用范围：{c.meta.get('scope') or '未写'}",
                ]
            out.append("")
            out += dn.impact_down(set(route), visited)
        return out


# ============================================================================
# 7. check、impact、show、ls、recent、index
# ============================================================================

def dvc_stages(root: Path, errors: list[str], graph: DvcGraph | None = None) -> set[str] | None:
    g = graph or DvcGraph(root)
    if not g.has_dvc_yaml:
        return None
    if g.load_error and not g.named_stages:
        errors.append(f"dvc.yaml 读取失败：{g.load_error[:300]}")
        return None
    return set(g.named_stages.keys())


def dvc_coverage(claims: dict[str, Claim], graph: DvcGraph) -> tuple[int, int]:
    locked = set(graph.lock_stages.keys())
    referenced = {st for c in claims.values() if c.active for st in c.stages()}
    return len(referenced & locked), len(locked)


def _check_expected_matrix(root: Path, cfg: Config, errors: list[str], warnings: list[str]) -> None:
    """可选的事前研究契约检查（expected_matrix）：防止缺算例、缺基线或静默样本缩水。"""
    if not cfg.expected_matrix:
        return
    for idx, item in enumerate(cfg.expected_matrix, 1):
        name = str(item.get("name") or f"matrix#{idx}").strip()
        raw_file = str(item.get("file") or "").strip()
        if not raw_file:
            errors.append(f"研究契约 {name}: 缺少 file 字段")
            continue
        fpath = norm_rel(raw_file)
        p = root / fpath
        if not p.is_file():
            errors.append(f"研究契约 {name}: 必交指标文件 {fpath} 不存在")
            continue
        try:
            text = p.read_text(encoding="utf-8")
            data = _yaml_load_dvc(text) if p.suffix.lower() in (".yaml", ".yml") else json.loads(text)
        except (OSError, ValueError, yaml.YAMLError) as ex:
            errors.append(f"研究契约 {name}: 读取 {fpath} 失败：{ex}")
            continue
        req_keys = item.get("required_keys") or []
        if isinstance(req_keys, list):
            for rk in req_keys:
                rk_s = str(rk).strip()
                if not rk_s:
                    continue
                try:
                    val = resolve_metric_key(data, rk_s, fpath)
                except LookupError:
                    errors.append(f"研究契约 {name}: 缺失必交指标键 {fpath}:{rk_s}")
                    continue
                if val is None or (isinstance(val, str) and not val.strip()):
                    errors.append(f"研究契约 {name}: 必交指标键 {fpath}:{rk_s} 为空")
        min_counts = item.get("min_counts") or {}
        if isinstance(min_counts, dict):
            for ck, min_v in min_counts.items():
                ck_s = str(ck).strip()
                try:
                    actual = resolve_metric_key(data, ck_s, fpath)
                except LookupError:
                    errors.append(f"研究契约 {name}: 缺失样本/分母计数字段 {fpath}:{ck_s}")
                    continue
                try:
                    if float(actual) < float(min_v):
                        errors.append(
                            f"研究契约 {name}: 样本/分母缩水 {fpath}:{ck_s} = {actual} < 契约下限 {min_v}"
                        )
                except (TypeError, ValueError):
                    errors.append(f"研究契约 {name}: 计数字段 {fpath}:{ck_s} = {actual!r} 非数值，无法与下限 {min_v} 比较")


def _check_dvcignore(root: Path, graph: DvcGraph, warnings: list[str]) -> None:
    if not graph.has_dvc_yaml:
        return
    has_dir_dep = False
    for sinfo in graph.named_stages.values():
        for dep in sinfo.deps:
            if (root / dep).is_dir():
                has_dir_dep = True
                break
        if has_dir_dep:
            break
    if not has_dir_dep:
        return
    ign = root / ".dvcignore"
    lines = [
        ln.strip() for ln in ign.read_text(encoding="utf-8", errors="replace").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ] if ign.exists() else []
    has_pycache = any("__pycache__" in ln for ln in lines)
    has_pyc = any("*.pyc" in ln or "*.py[cod]" in ln or "*.py[" in ln for ln in lines)
    if not (has_pycache and has_pyc):
        warnings.append("dvc.yaml 含目录依赖，建议在 .dvcignore 中忽略 __pycache__/ 与 *.py[cod]，避免字节码变动触发误过期")


def _matches_excluded(rel_path: str, excluded_paths: list[str]) -> str | None:
    np = norm_rel(rel_path)
    for ex in excluded_paths:
        nex = norm_rel(ex)
        if nex and (np == nex or np.startswith(nex + "/")):
            return nex
    return None


def _cmd_excluded_hits(cmd: str | list[str], excluded_paths: list[str]) -> list[str]:
    if not excluded_paths:
        return []
    text = " ".join(str(x) for x in cmd) if isinstance(cmd, list) else str(cmd or "")
    hits: list[str] = []
    for tok in re.findall(r"[A-Za-z0-9_.\-/]+", text):
        if _matches_excluded(tok, excluded_paths):
            nt = norm_rel(tok)
            if nt not in hits:
                hits.append(nt)
    return hits


def check(
    root: Path,
    claims: dict[str, Claim],
    tags: dict[str, list[str]],
    stages: set[str] | None,
    errors: list[str],
    warnings: list[str],
    *,
    cfg: Config | None = None,
    graph: DvcGraph | None = None,
) -> None:
    cfg = cfg or load_config(root)
    graph = graph or DvcGraph(root)
    succ = successors(claims)
    has_dvc = graph.has_dvc_yaml
    stage_ev_counts: Counter[str] = Counter()

    for c in sorted(claims.values(), key=lambda x: x.id):
        unknown_keys = sorted(k for k in c.meta.keys() if str(k) not in ALLOWED_META_KEYS)
        for uk in unknown_keys:
            warnings.append(f"{c.id}: 未知字段「{uk}」（请检查拼写）")
        if c.kind == "Q":
            if c.meta.get("status") is not None and c.status not in Q_STATUSES:
                errors.append(
                    f"{c.id}: 质疑 status「{c.status}」只能是 open / resolved / residual_risk / retracted / superseded"
                )
        else:
            if c.meta.get("status") is not None and c.status not in STATUSES:
                errors.append(f"{c.id}: status「{c.status}」只能不写，或写 retracted / superseded")
        if not c.statement:
            errors.append(f"{c.id}: 缺少 statement")

        # D- 决策/前提专属校验（GSN 封口依据 basis）
        if c.kind == "D":
            if c.basis not in BASES:
                errors.append(f"{c.id}: D- 必须写 basis，且只能是 external / empirical / assumed（当前「{c.basis or '未写'}」）")
            elif c.active:
                if c.basis == "external":
                    has_ext_dep = any(EXT_RE.match(str(d["id"])) for d in c.deps)
                    if not c.sources and not has_ext_dep:
                        errors.append(f"{c.id}: basis=external 必须提供 source（文献/教材/标准出处）或跨仓 depends_on")
                elif c.basis == "empirical":
                    if not c.evidence and not c.deps:
                        errors.append(f"{c.id}: basis=empirical 必须提供 evidence 或 depends_on")
                elif c.basis == "assumed":
                    if not str(c.meta.get("scope") or "").strip() and not c.body.strip():
                        warnings.append(f"{c.id}: basis=assumed 建议在 scope 或正文写明适用边界/失效条件")
            for st_decl in c.declared_stages:
                if stages is not None and st_decl not in stages:
                    warnings.append(f"{c.id}: stages 中声明的实验 {st_decl} 不在 dvc.yaml 中")

        # Q- 质疑/反证专属校验（Assurance 2.0 Defeater）
        if c.kind == "Q":
            raw_t = c.meta.get("targets")
            if not isinstance(raw_t, list) or not c.targets:
                errors.append(f"{c.id}: Q- 必须提供非空列表 targets（指向受质疑的 D-/C- 编号）")
            else:
                for tid in c.targets:
                    if tid == c.id:
                        errors.append(f"{c.id}: targets 不能指向自身")
                    elif tid not in claims:
                        errors.append(f"{c.id}: targets 中的 {tid} 不存在")
                    elif claims[tid].kind == "Q":
                        errors.append(f"{c.id}: targets 中的 {tid} 是质疑节点，建议直接指向对应 D-/C-")
            if c.active and c.q_status == "resolved":
                if not c.evidence and not c.resolved_by:
                    errors.append(f"{c.id}: status=resolved 必须提供 evidence 或 resolved_by（新条目编号或提交哈希，二者满足其一即可）")
                q_affected = local_down(claims, c.id)
                for rid in c.resolved_by:
                    if rid == c.id:
                        errors.append(f"{c.id}: resolved_by 不能指向自身")
                    elif rid in claims:
                        if rid in c.targets:
                            errors.append(
                                f"{c.id}: resolved_by 不能指向自身质疑目标 {rid}（会造成自指死锁；"
                                "原地修复请直接挂验证 evidence 或填真实修复提交哈希，不必重复填原条目）"
                            )
                        elif rid in q_affected:
                            errors.append(
                                f"{c.id}: resolved_by 中的 {rid} 位于被质疑目标的下游（会造成循环死锁；"
                                "原地修复请直接挂验证 evidence 或填真实修复提交哈希，或用独立新条目替代）"
                            )
                    elif HEX_COMMIT_RE.fullmatch(rid):
                        if _git_commit_exists(root, rid) is False:
                            errors.append(f"{c.id}: resolved_by 中的提交哈希「{rid}」在当前 git 仓库中不存在")
                    else:
                        errors.append(f"{c.id}: resolved_by 中的「{rid}」既不是现有条目编号，也不是 7–40 位提交哈希")

        raw = c.meta.get("depends_on") or []
        if not isinstance(raw, list) or len(raw) != len(c.deps):
            errors.append(f"{c.id}: depends_on 必须是列表，每项含 id 和 why")
        for d in c.deps:
            did = str(d["id"])
            if not str(d.get("why") or "").strip():
                errors.append(f"{c.id} → {did}: 依赖缺少 why")
            if EXT_RE.match(did):
                continue
            if ":" in did:
                errors.append(f"{c.id}: 依赖「{did}」格式不对，别的仓库的结论写成 别名:C-012")
            elif did == c.id:
                errors.append(f"{c.id}: 依赖了自己")
            elif did not in claims:
                errors.append(f"{c.id}: 依赖的 {did} 不存在")
            elif claims[did].kind == "Q":
                errors.append(f"{c.id}: 不能把质疑 {did} 写进 depends_on（质疑应通过 {did} 的 targets 挂载）")
            elif c.active and not claims[did].active:
                hint = f"（新版本 {succ[did]}）" if did in succ else ""
                warnings.append(f"{c.id} 依赖的 {did} {STATUS_CN[claims[did].status]}{hint}，这条依赖需要复核")
        raw = c.meta.get("evidence") or []
        if not isinstance(raw, list) or len(raw) != len(c.evidence):
            errors.append(f"{c.id}: evidence 必须是列表，每项至少含 stage")
        for e in c.evidence:
            st, metric = str(e["stage"]), e.get("metric")
            if c.active:
                stage_ev_counts[st] += 1
            if stages is None and not has_dvc:
                errors.append(f"{c.id}: 引用了实验 {st}，但仓库没有 dvc.yaml")
            elif stages is not None and st not in stages:
                errors.append(f"{c.id}: 实验 {st} 不在 dvc.yaml 中")
            if metric:
                if ":" not in str(metric):
                    errors.append(f"{c.id}: metric 应写成 文件路径:键，例如 results/exp14/metrics.json:summary.median")
                else:
                    mpath, _ = split_metric_spec(str(metric))
                    nmpath = norm_rel(mpath)
                    if e.get("value") is None:
                        warnings.append(f"{c.id}: {metric} 没有 value 快照，stale 无法比较数值")
                    elif not isinstance(e.get("value"), str):
                        warnings.append(f"{c.id}: value 建议加引号写成字符串，否则末尾的 0 会丢失")
                    if c.active and (root / nmpath).exists():
                        try:
                            metric_value(root, str(metric))
                        except (LookupError, OSError, ValueError, yaml.YAMLError) as ex:
                            errors.append(f"{c.id}: 指标 {metric} 解析失败：{ex}")
                    if c.active and st in graph.named_stages:
                        s_outs = graph.named_stages[st].outs
                        if s_outs and not any(path_overlaps(nmpath, o) for o in s_outs):
                            warnings.append(f"{c.id}: 指标文件 {nmpath} 未声明在实验 {st} 的 dvc.yaml outs/metrics 中")
        sup = c.meta.get("supersedes")
        if sup and str(sup) not in claims:
            errors.append(f"{c.id}: supersedes 的 {sup} 不存在")
        elif sup and claims[str(sup)].status != "superseded":
            warnings.append(f"{c.id} 替代了 {sup}，但 {sup} 的 status 还不是 superseded")
        if c.status == "superseded" and c.id not in succ:
            errors.append(f"{c.id}: 标为 superseded，但没有结论写 supersedes: {c.id}")
        if len(c.body.strip().splitlines()) > BODY_MAX_LINES:
            warnings.append(f"{c.id}: 正文超过 {BODY_MAX_LINES} 行，细节请移到 results/ 或提交信息")

    # 进论文结论自动门禁：禁止引用 excluded_paths（默认 work/）
    if cfg.excluded_paths:
        for c in sorted(claims.values(), key=lambda x: x.id):
            if not c.active or c.kind == "Q":
                continue
            if not anchors(c, tags):
                continue
            dep_ids = local_dep_closure(claims, {c.id})
            ev_stages: set[str] = set()
            bad_hits: list[str] = []
            for did in sorted(dep_ids):
                dc = claims[did]
                if dc.kind == "Q" and dc.q_status != "resolved":
                    continue
                for e in dc.evidence:
                    ev_stages.add(str(e["stage"]))
                    if e.get("metric") and ":" in str(e["metric"]):
                        mp, _ = split_metric_spec(str(e["metric"]))
                        if _matches_excluded(mp, cfg.excluded_paths):
                            bad_hits.append(norm_rel(mp))
                for rf in dc.refs:
                    rf_path = rf.split("::", 1)[0]
                    if _matches_excluded(rf_path, cfg.excluded_paths):
                        bad_hits.append(norm_rel(rf_path))
            for st_name in sorted(graph.closure(ev_stages)):
                sinfo = graph.stages.get(st_name)
                if not sinfo:
                    continue
                for pth in list(sinfo.deps) + list(sinfo.outs):
                    if _matches_excluded(pth, cfg.excluded_paths):
                        bad_hits.append(norm_rel(pth))
                bad_hits.extend(_cmd_excluded_hits(sinfo.cmd, cfg.excluded_paths))
            uniq_bad = sorted(set(bad_hits))
            if uniq_bad:
                sample = "、".join(uniq_bad[:3]) + ("…" if len(uniq_bad) > 3 else "")
                errors.append(
                    f"论文引用的 {c.id} 关联了排除探索路径（{sample}），进论文前须迁出 {'/'.join(cfg.excluded_paths)} 并纳入 DVC"
                )

    for st, cnt in sorted(stage_ev_counts.items()):
        if cnt > cfg.aggregate_stage_warn_threshold:
            warnings.append(
                f"实验 {st} 挂了 {cnt} 条有效证据（超过阈值 {cfg.aggregate_stage_warn_threshold}），建议按表/图拆分为独立 stage"
            )
    _check_dvcignore(root, graph, warnings)
    _check_expected_matrix(root, cfg, errors, warnings)

    for cycle in find_cycles(claims):
        errors.append("依赖成环：" + " → ".join(cycle))
    for cid, locs in sorted(tags.items()):
        if cid not in claims:
            errors.append(f"论文 {locs[0]} 标注的 {cid} 不存在")
        elif not claims[cid].active:
            warnings.append(f"论文 {'、'.join(locs)} 仍在引用{STATUS_CN[claims[cid].status]}的 {cid}")


def impact(
    claims: dict[str, Claim],
    tags: dict[str, list[str]],
    seed: str,
    *,
    verbose: bool = False,
    max_depth: int | None = None,
) -> list[str]:
    s = claims[seed]
    rev: dict[str, list[tuple[str, str]]] = {}
    for c in claims.values():
        for d in c.deps:
            rev.setdefault(str(d["id"]), []).append((c.id, " ".join(str(d.get("why") or "").split())))
    path: dict[str, list[str]] = {seed: [seed]}
    why: dict[str, str] = {}
    queue: deque[str] = deque()
    if s.kind == "Q":
        for tid in sorted(s.targets):
            if tid in claims and tid not in path:
                path[tid] = [seed, tid]
                why[tid] = f"被质疑 {seed} 直接挂载"
                queue.append(tid)
    else:
        queue.append(seed)
    truncated_depth = 0
    while queue:
        n = queue.popleft()
        cur_depth = len(path[n]) - 1
        for child, reason in sorted(rev.get(n, [])):
            if child not in path:
                if max_depth is not None and cur_depth >= max_depth:
                    truncated_depth += 1
                    continue
                path[child] = path[n] + [child]
                why[child] = reason
                queue.append(child)
    out = [f"# {seed} 的下游", "", f"{seed}（{s.label}）：{s.statement}", ""]
    down = sorted((x for x in path if x != seed), key=lambda x: (len(path[x]), x))
    if not down:
        out.append("没有结论通过 depends_on 依赖它。")
    else:
        out += [f"沿依赖图反向找到 {len(down)} 个受影响条目。A → B 表示 A 受 B 影响。是否仍成立由人判断。", ""]
        limit = len(down) if verbose else 20
        for x in down[:limit]:
            c = claims[x]
            out += [
                f"- {x}（{c.label}）：{c.statement}",
                f"  - 路径：{' → '.join(reversed(path[x]))}",
                f"  - 依赖 {path[x][-2]} 的理由：{why[x] or '未写'}",
                f"  - 适用范围：{c.meta.get('scope') or '未写'}",
                f"  - 论文位置：{'、'.join(anchors(c, tags)) or '未标注'}",
            ]
        if len(down) > limit:
            by_depth = Counter(len(path[x]) - 1 for x in down[limit:])
            summary = "，".join(f"深度 {d}: {n} 条" for d, n in sorted(by_depth.items()))
            out.append(f"- …另有 {len(down) - limit} 条下游（{summary}），加 `--verbose` 查看全部")
    if truncated_depth:
        out.append(f"- （已按 `--max-depth {max_depth}` 截断，尚有更深层依赖未展开）")
    shared = sorted(c.id for c in claims.values() if c.id not in path and c.stages() & s.stages())
    if shared:
        out += ["", "## 引用了同一实验的结论（不是依赖关系，仅供核对）", ""]
        s_limit = len(shared) if verbose else 15
        for x in shared[:s_limit]:
            c = claims[x]
            common = "、".join(sorted(c.stages() & s.stages()))
            out.append(f"- {x}（{c.label}）：{c.statement}；共用实验 {common}")
        if len(shared) > s_limit:
            out.append(f"- …另有 {len(shared) - s_limit} 条共用实验结论，加 `--verbose` 查看全部")

    # 同前提 / 跨仓关联条目回扫提示（防止上游前提证伪后漏扫同前提兄弟结论，如 Q-012）
    anchor_nodes: list[Claim] = [s]
    if s.kind == "Q":
        anchor_nodes = [claims[tid] for tid in sorted(s.targets) if tid in claims] or [s]
    shared_premises: set[str] = set()
    for an in anchor_nodes:
        for d in an.deps:
            did = str(d["id"])
            if ":" in did or (did in claims and claims[did].kind == "D"):
                shared_premises.add(did)
    if shared_premises:
        sibs: list[tuple[str, list[str]]] = []
        for c in sorted(claims.values(), key=lambda x: x.id):
            if not c.active or c.kind == "Q" or c.id in path:
                continue
            c_deps = {str(d["id"]) for d in c.deps}
            hit_p = sorted(c_deps & shared_premises)
            if hit_p:
                sibs.append((c.id, hit_p))
        if sibs:
            out += ["", "## 同前提/跨仓关联条目（证伪回扫提示，仅供核对）", ""]
            p_limit = len(sibs) if verbose else 15
            for cid, hit_p in sibs[:p_limit]:
                c = claims[cid]
                out.append(f"- {cid}（{c.label}）：{c.statement}；共依前提 {'、'.join(hit_p)}")
            if len(sibs) > p_limit:
                out.append(f"- …另有 {len(sibs) - p_limit} 条同前提关联条目，加 `--verbose` 查看全部")
    return out


def recent_claims(
    root: Path,
    claims: dict[str, Claim] | None = None,
    limit: int = RECENT_COMMITS,
    cfg: Config | None = None,
) -> list[str]:
    """最近 limit 个提交里改过、且目前仍有效的结论编号（新的在前，过滤已归档/删除/非活跃）。"""
    cfg = cfg or load_config(root)
    if claims is None:
        errs: list[str] = []
        claims = load_claims(root, errs, cfg)
    out: list[str] = []
    r = git(root, "log", f"-n{limit}", "--name-only", "--format=", "--", cfg.claims_dir)
    if r.returncode != 0:
        return out
    for f in r.stdout.split():
        cid = Path(f).stem
        if ID_RE.match(cid) and cid in claims and claims[cid].active and cid not in out:
            out.append(cid)
    return out


def _fold_stale_for_index(found: list[str]) -> list[str]:
    """高扇出同一 stage 过期时折叠为单行摘要，防止 RESEARCH.md 膨胀。"""
    pattern = re.compile(r"^([DCQ]-\d{3,}) 的证据 (\S+) 已过期：(.*)$")
    grouped: dict[tuple[str, str], list[str]] = {}
    others: list[tuple[int, str]] = []
    order_keys: list[tuple[str, str]] = []
    for idx, line in enumerate(found):
        m = pattern.match(line)
        if m:
            key = (m.group(2), m.group(3))
            if key not in grouped:
                order_keys.append(key)
            grouped.setdefault(key, []).append(m.group(1))
        else:
            others.append((idx, line))

    folded: list[str] = []
    for st, reason in order_keys:
        cids = grouped[(st, reason)]
        if len(cids) >= STALE_FOLD_THRESHOLD:
            sample = "、".join(cids[:3]) + "…"
            folded.append(f"实验 {st} 已过期（影响 {len(cids)} 条：{sample}）：{reason}")
        else:
            for cid in cids:
                folded.append(f"{cid} 的证据 {st} 已过期：{reason}")
    folded.extend(line for _, line in others)
    return folded


def index_head(
    root: Path,
    claims: dict[str, Claim],
    errors: list[str],
    warnings: list[str],
    found: list[str] | None,
    *,
    graph: DvcGraph | None = None,
    fast: bool = False,
    cfg: Config | None = None,
) -> str:
    """RESEARCH.md：会话开始只读这一页（范围边界 + 待处理 + 假设与残余风险暴露 + 概况）。"""
    cfg = cfg or load_config(root)
    lines = [
        "# 研究状态索引", "",
        f"> 由 `uv run -p 3.13 tools/claims.py index` 生成，不要手改。会话开始读这一页；全表在 `{INDEX_ALL_FILE}`，"
        "单条用 `claims.py show <编号>`，纵向复审用 `claims.py trace`，按条件列用 `claims.py ls`。", "",
    ]
    if cfg.project_scope or cfg.out_of_scope:
        lines += ["## 研究范围边界", ""]
        if cfg.project_scope:
            lines.append(f"- 核心范围：{cfg.project_scope}")
        if cfg.out_of_scope:
            lines.append(f"- 明确不做：{'；'.join(cfg.out_of_scope)}")
        lines.append("")

    open_q_items = [
        f"{c.id}（目标 {'、'.join(c.targets)}{'；' + c.computed[1] if c.computed and c.computed[1] else ''}）：{c.statement}"
        for c in sorted(claims.values(), key=lambda c: c.id)
        if c.kind == "Q" and c.active and c.computed and c.computed[0] == "open"
    ]
    challenged_items = [
        f"{c.id}（{c.computed[1]}）"
        for c in sorted(claims.values(), key=lambda c: c.id)
        if c.kind != "Q" and c.computed and c.computed[0] == "challenged"
    ]
    pending = [
        f"{c.id}（{c.computed[1]}）"
        for c in sorted(claims.values(), key=lambda c: c.id)
        if c.kind != "Q" and c.computed and c.computed[0] == "proposed"
    ]
    stale_items = _fold_stale_for_index(found) if found else []
    todo: list[str] = []
    for kind, items, cmd in (
        ("错误", errors, "check"),
        ("警告", warnings, "check"),
        ("未决质疑", open_q_items, "ls --kind Q --status 未决质疑"),
        ("受质疑", challenged_items, "ls --status 受质疑"),
        ("过期", stale_items, "stale"),
        ("待验证", pending, "ls --status 待验证"),
    ):
        for x in items[:HEAD_MAX_ITEMS]:
            txt = x if len(x) <= STALE_LINE_CAP else x[:STALE_LINE_CAP - 1] + "…"
            todo.append(f"- {kind}：{txt}")
        if len(items) > HEAD_MAX_ITEMS:
            todo.append(f"- {kind}：另有 {len(items) - HEAD_MAX_ITEMS} 条，用 `claims.py {cmd}` 看全部")
    if found is None:
        todo.append("- 本次生成用了 --no-stale，没有检查证据是否过期，状态未计入过期")
    elif fast:
        todo.append("- 本次生成用了 --fast（未对大文件做全量 DVC 哈希）")
    lines += ["## 待处理", ""] + (todo or ["- 无"])

    # 高可见度暴露区：所有活跃 assumed 假设与 residual_risk 残余风险
    exposures: list[str] = []
    for c in sorted(claims.values(), key=lambda x: x.id):
        if c.kind == "D" and c.active and c.basis == "assumed":
            affected_c = sum(
                1 for other in claims.values()
                if other.kind == "C" and other.active and c.id in other.taints.get("assumed", ())
            )
            sc = str(c.meta.get("scope") or "").strip()
            sc_txt = f" [边界: {sc}]" if sc else ""
            exposures.append(f"- 暂定假设 {c.id}（影响 {affected_c} 条结论）：{c.statement}{sc_txt}")
    for c in sorted(claims.values(), key=lambda x: x.id):
        if c.kind == "Q" and c.active and c.computed and c.computed[0] == "residual_risk":
            t_txt = "、".join(c.targets)
            exposures.append(f"- 残余风险 {c.id}（涉及 {t_txt}）：{c.statement}")
    lines += ["", "## 假设与残余风险暴露", ""] + (exposures or ["- 无"])

    n_d_basis = Counter(c.basis for c in claims.values() if c.kind == "D" and c.active)
    nd = sum(n_d_basis.values())
    n_c = Counter(c.computed[0] if c.computed else c.status for c in claims.values() if c.kind == "C" and c.active)
    nc_act = sum(n_c.values())
    n_q = Counter(c.computed[0] if c.computed else c.q_status for c in claims.values() if c.kind == "Q" and c.active)
    nq_act = sum(n_q.values())
    n_ret = sum(1 for c in claims.values() if c.status == "retracted")
    n_sup = sum(1 for c in claims.values() if c.status == "superseded")
    overview = [
        f"- 决策 {nd} 条（外部 {n_d_basis['external']}、实证 {n_d_basis['empirical']}、暂定假设 {n_d_basis['assumed']}）；"
        f"结论 {nc_act} 条（已支撑 {n_c['supported']}、有条件支撑 {n_c['conditional']}、受质疑 {n_c['challenged']}、待验证 {n_c['proposed']}）；"
        f"质疑 {nq_act} 条（未决 {n_q['open']}、已解决 {n_q['resolved']}、残余风险 {n_q['residual_risk']}）；"
        f"已撤回 {n_ret}、已被替代 {n_sup}",
    ]
    g = graph or DvcGraph(root)
    if g.has_dvc_yaml or g.lock_stages:
        cov, total_locked = dvc_coverage(claims, g)
        overview.append(f"- DVC 覆盖: 已引用 {cov} / 已锁定 {total_locked} 个 stage")
    lines += ["", "## 概况", ""] + overview
    return "\n".join(lines) + "\n"


def dep_label(d: dict) -> str:
    return f"{d['id']}@{str(d.get('commit') or '?')[:8]}" if EXT_RE.match(str(d["id"])) else str(d["id"])


def _stage_with_badges(c: Claim, st: str) -> str:
    b = sorted(c.badges.get(st, ()))
    return f"{st}（{'/'.join(b)}）" if b else st


def index(claims: dict[str, Claim], tags: dict[str, list[str]]) -> str:
    """RESEARCH_ALL.md：全表（D- 决策与前提 / C- 结论 / Q- 质疑与反证）。论文位置记到节，不记行号。"""
    succ = successors(claims)
    lines = [
        "# 结论全表", "",
        "> 由 `uv run -p 3.13 tools/claims.py index` 生成，不要手改。待处理与风险暴露在 RESEARCH.md。"
        "论文位置记到节；具体行号用 `claims.py show <编号>` 现查。",
    ]
    ordered = sorted(claims.values(), key=lambda c: c.id)

    # D- 决策与前提
    d_rows = [c for c in ordered if c.kind == "D" and c.active]
    lines += ["", "## 决策与前提（D-）", ""]
    if not d_rows:
        lines.append("（无）")
    else:
        lines += ["| 编号 | 依据 | 状态 | 内容 | 出处/依赖 | 证据 |", "|---|---|---|---|---|---|"]
        for c in d_rows:
            ev_str = ", ".join(_stage_with_badges(c, st) for st in sorted(c.stages())) or "—"
            src_dep = ", ".join(c.sources + [dep_label(d) for d in c.deps]) or "—"
            lines.append("| " + " | ".join([
                c.id, BASIS_CN.get(c.basis, c.basis or "未填"), c.label,
                cell(c.statement), cell(src_dep), ev_str,
            ]) + " |")

    # C- 结论
    c_rows = [c for c in ordered if c.kind == "C" and c.active]
    lines += ["", "## 结论（C-）", ""]
    if not c_rows:
        lines.append("（无）")
    else:
        lines += ["| 编号 | 状态 | 内容 | 依赖 | 证据 | 论文位置 |", "|---|---|---|---|---|---|"]
        for c in c_rows:
            ev_str = ", ".join(_stage_with_badges(c, st) for st in sorted(c.stages())) or "—"
            lines.append("| " + " | ".join([
                c.id, c.label, cell(c.statement),
                ", ".join(dep_label(d) for d in c.deps) or "—",
                ev_str,
                cell("、".join(anchors(c, tags))) or "—",
            ]) + " |")

    # Q- 质疑与反证
    q_rows = [c for c in ordered if c.kind == "Q" and c.active]
    lines += ["", "## 质疑与反证（Q-）", ""]
    if not q_rows:
        lines.append("（无）")
    else:
        lines += ["| 编号 | 状态 | 目标 | 内容 | 解决依据 |", "|---|---|---|---|---|"]
        for c in q_rows:
            res_parts = list(c.resolved_by) + [st for st in sorted(c.stages())]
            lines.append("| " + " | ".join([
                c.id, c.label, ", ".join(c.targets) or "—",
                cell(c.statement), cell(", ".join(res_parts)) or "—",
            ]) + " |")

    gone = [f"{c.id}→{succ[c.id]}" if c.id in succ else c.id for c in ordered if not c.active]
    lines += ["", "## 已撤回或已替代", "", "、".join(gone) or "（无）"]
    return "\n".join(lines) + "\n"


def show(claims: dict[str, Claim], tags: dict[str, list[str]], cid: str, br: Bridge | None = None) -> list[str]:
    c, succ = claims[cid], successors(claims)
    why = f"：{c.computed[1]}" if c.computed and c.computed[1] else ""
    out = [f"# {cid}（{c.label}{why}）", "", f"- 陈述：{c.statement}", f"- 适用范围：{c.meta.get('scope') or '未写'}"]
    if c.kind == "D":
        out.append(f"- 依据：{BASIS_CN.get(c.basis, c.basis or '未写')}（{c.basis or '未写'}）")
        if c.sources:
            out.append(f"- 来源：{'；'.join(c.sources)}")
        if c.declared_stages:
            out.append(f"- 覆盖实验：{'、'.join(c.declared_stages)}")
        if c.refs:
            out.append(f"- 代码锚点：{'、'.join(c.refs)}")
    if c.kind == "Q":
        out.append(f"- 目标：{'、'.join(c.targets) or '无'}")
        if c.resolved_by:
            out.append(f"- 解决依据：{'、'.join(c.resolved_by)}")
    if c.meta.get("supersedes"):
        out.append(f"- 替代了 {c.meta['supersedes']}")
    if cid in succ:
        out.append(f"- 已被 {succ[cid]} 替代")
    if c.kind != "Q":
        direct_qs = sorted(
            q.id for q in claims.values() if q.kind == "Q" and q.active and cid in q.targets
        )
        if direct_qs:
            q_desc = "、".join(f"{q}（{claims[q].label}）" for q in direct_qs)
            out.append(f"- 挂载质疑：{q_desc}")
        if c.taints.get("assumed") or c.taints.get("residual_risk"):
            t_parts: list[str] = []
            if c.taints.get("assumed"):
                t_parts.append(f"暂定假设 {'、'.join(sorted(c.taints['assumed']))}")
            if c.taints.get("residual_risk"):
                t_parts.append(f"残余风险 {'、'.join(sorted(c.taints['residual_risk']))}")
            out.append(f"- 风险染色：{'；'.join(t_parts)}")
        out.append("- 依赖：" + ("无" if not c.deps else ""))
        for d in c.deps:
            dc = claims.get(str(d["id"]))
            label = (br.describe(d) if br else "别的仓库") if EXT_RE.match(str(d["id"])) else (dc.label if dc else "不存在")
            out.append(f"  - {d['id']}（{label}）：{' '.join(str(d.get('why') or '').split()) or '未写理由'}")
    out.append("- 证据：" + ("无" if not c.evidence else ""))
    for e in c.evidence:
        st = str(e["stage"])
        b = sorted(c.badges.get(st, ()))
        badge_txt = f" [{'/'.join(b)}]" if b else ""
        out.append(f"  - {st}{badge_txt}：{e.get('metric') or '（无指标）'} = {e.get('value')}")
    if c.kind != "Q":
        down = sorted(x.id for x in claims.values() if any(str(d["id"]) == cid for d in x.deps))
        out += [
            f"- 直接下游：{'、'.join(down) or '无'}（全部下游用 impact）",
            f"- 论文位置：{'、'.join(anchors(c, tags)) or '未标注'}",
        ]
    return out + (["", c.body.strip()] if c.body.strip() else [])


def ls(
    claims: dict[str, Claim],
    status: str | None,
    kind: str | None,
    stage: str | None,
    text: str | None,
) -> list[str]:
    rows = []
    for c in sorted(claims.values(), key=lambda c: c.id):
        st = c.computed[0] if c.computed else (c.q_status if c.kind == "Q" else c.status)
        match_keys = {st, c.label}
        if c.kind == "D" and c.active and c.basis:
            match_keys.add(c.basis)
        if (
            (kind and not c.id.startswith(kind.upper() + "-"))
            or (status and status not in match_keys)
            or (stage and stage not in c.stages() and stage not in c.declared_stages)
            or (text and text not in c.statement)
        ):
            continue
        rows.append(f"{c.id}  {c.label}  {c.statement[:80]}")
    return rows


# ============================================================================
# 7b. trace：基于 dvc.yaml + Python AST 的纵向审查全景抽离（零日常手填税）
# ============================================================================

_MATLAB_FUNC_RE = re.compile(r"^\s*function\s+(?:[^=]+=\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:\(|$)")


def _extract_cmd_entries(root: Path, cmd: str | list[str]) -> list[str]:
    """从 dvc.yaml 的 cmd 字符串提取本仓存在的入口脚本（支持 python script.py / uv run ... script.py / -m pkg.mod）。"""
    text = " ".join(str(x) for x in cmd) if isinstance(cmd, list) else str(cmd or "")
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    entries: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "-m" and i + 1 < len(tokens):
            mod = tokens[i + 1].replace(".", "/")
            for cand in (f"{mod}.py", f"{mod}/__init__.py"):
                if (root / cand).is_file():
                    nc = norm_rel(cand)
                    if nc not in entries:
                        entries.append(nc)
                    break
            i += 2
            continue
        clean = tok.strip("'\"();&|")
        if clean.endswith((".py", ".m", ".sh", ".jl", ".R", ".r")) and (root / clean).is_file():
            nc = norm_rel(clean)
            if nc not in entries:
                entries.append(nc)
        i += 1
    return entries


def _is_trivial_num(val) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return True
    if val in TRIVIAL_CONSTANTS:
        return True
    if isinstance(val, int) and -10 <= val <= 10:
        return True
    return False


def _extract_node_constants(node: ast.AST) -> list[str]:
    """从单个函数或模块顶层 AST 提取非平凡数值字面量（跳过 range() 参数与常见平凡值）。"""
    skip_ids: set[int] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            fn = sub.func
            if isinstance(fn, ast.Name) and fn.id in ("range", "round", "len"):
                for a in sub.args:
                    skip_ids.add(id(a))
        elif isinstance(sub, ast.UnaryOp) and isinstance(sub.op, ast.USub) and isinstance(sub.operand, ast.Constant):
            if isinstance(sub.operand.value, (int, float)) and not isinstance(sub.operand.value, bool):
                skip_ids.add(id(sub.operand))
    found: list[str] = []
    seen: set[str] = set()
    for sub in ast.walk(node):
        if id(sub) in skip_ids:
            continue
        val = None
        if isinstance(sub, ast.UnaryOp) and isinstance(sub.op, ast.USub) and isinstance(sub.operand, ast.Constant):
            if isinstance(sub.operand.value, (int, float)) and not isinstance(sub.operand.value, bool):
                val = -sub.operand.value
        elif isinstance(sub, ast.Constant) and isinstance(sub.value, (int, float)) and not isinstance(sub.value, bool):
            val = sub.value
        if val is not None and not _is_trivial_num(val):
            s = format(val, ".12g") if isinstance(val, float) else str(val)
            if s not in seen:
                seen.add(s)
                found.append(s)
    return found


def _extract_calls_from_node(node: ast.AST) -> set[tuple[str | None, str]]:
    """返回 {(obj_name_or_None, func_or_symbol_name), ...}，覆盖直接调用与轻量高阶回调/分派符号引用。"""
    calls: set[tuple[str | None, str]] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            fn = sub.func
            if isinstance(fn, ast.Name):
                calls.add((None, fn.id))
            elif isinstance(fn, ast.Attribute):
                base = fn.value.id if isinstance(fn.value, ast.Name) else None
                calls.add((base, fn.attr))
        elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
            calls.add((None, sub.id))
        elif isinstance(sub, ast.Attribute) and isinstance(sub.ctx, ast.Load) and isinstance(sub.value, ast.Name):
            calls.add((sub.value.id, sub.attr))
    return calls


def _resolve_local_module(root: Path, cur_file: Path, module_name: str, level: int = 0) -> Path | None:
    stdlib = getattr(sys, "stdlib_module_names", frozenset())
    top_pkg = module_name.split(".", 1)[0] if module_name else ""
    if level == 0 and top_pkg in stdlib:
        return None
    bases: list[Path] = []
    if level > 0:
        base = cur_file.parent
        for _ in range(level - 1):
            base = base.parent
        bases.append(base)
    else:
        bases.extend([cur_file.parent, root])
    rel_parts = module_name.replace(".", "/") if module_name else ""
    for base in bases:
        cands = (
            [base / f"{rel_parts}.py", base / rel_parts / "__init__.py"]
            if rel_parts
            else [base / "__init__.py"]
        )
        for cand in cands:
            try:
                rc = cand.resolve()
                if rc.is_file() and (root == rc or root in rc.parents):
                    return rc
            except OSError:
                continue
    return None


def _extract_imports_in_nodes(
    root: Path, fp: Path, nodes: Iterable[ast.AST], *, descend_defs: bool = False,
) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """提取给定 AST 节点集合中的本仓 import / from-import（优先识别真实子模块文件，再回退符号导入）。"""
    imports: dict[str, str] = {}
    from_imports: dict[str, tuple[str, str]] = {}

    def _visit(node: ast.AST) -> None:
        if isinstance(node, ast.Import):
            for alias in node.names:
                tgt = _resolve_local_module(root, fp, alias.name, 0)
                if tgt is not None:
                    as_name = alias.asname or alias.name.split(".", 1)[0]
                    imports[as_name] = norm_rel(str(tgt.relative_to(root)))
            return
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            lvl = node.level or 0
            tgt = _resolve_local_module(root, fp, mod, lvl)
            for alias in node.names:
                if alias.name == "*":
                    continue
                as_name = alias.asname or alias.name
                sub_mod = f"{mod}.{alias.name}" if mod else alias.name
                sub_tgt = _resolve_local_module(root, fp, sub_mod, lvl)
                if sub_tgt is not None:
                    imports[as_name] = norm_rel(str(sub_tgt.relative_to(root)))
                elif tgt is not None:
                    from_imports[as_name] = (norm_rel(str(tgt.relative_to(root))), alias.name)
            return
        if not descend_defs and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        for child in ast.iter_child_nodes(node):
            _visit(child)

    for n in nodes:
        _visit(n)
    return imports, from_imports


def _parse_python_source(root: Path, rel_path: str, source_text: str) -> dict:
    """从源码文本解析单个本仓 Python 文件的函数定义、顶层与函数内局部导入映射、调用/常量及 AST 签名。"""
    fp = (root / rel_path).resolve()
    try:
        tree = ast.parse(source_text, filename=rel_path)
    except SyntaxError:
        return {
            "parse_error": True, "funcs": {}, "top_calls": set(), "top_consts": [],
            "top_sig": "", "imports": {}, "from_imports": {},
        }

    imports, from_imports = _extract_imports_in_nodes(root, fp, tree.body, descend_defs=False)
    funcs: dict[str, dict] = {}
    top_calls: set[tuple[str | None, str]] = set()
    top_consts: list[str] = []
    top_sig_parts: list[str] = []

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            loc_imp, loc_from = _extract_imports_in_nodes(root, fp, node.body, descend_defs=True)
            funcs[node.name] = {
                "lineno": node.lineno,
                "calls": _extract_calls_from_node(node),
                "consts": _extract_node_constants(node),
                "local_imports": loc_imp,
                "local_from_imports": loc_from,
                "ast_sig": ast.dump(node, include_attributes=False),
            }
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qname = f"{node.name}.{sub.name}"
                    loc_imp, loc_from = _extract_imports_in_nodes(root, fp, sub.body, descend_defs=True)
                    funcs[qname] = {
                        "lineno": sub.lineno,
                        "calls": _extract_calls_from_node(sub),
                        "consts": _extract_node_constants(sub),
                        "local_imports": loc_imp,
                        "local_from_imports": loc_from,
                        "ast_sig": ast.dump(sub, include_attributes=False),
                    }
        else:
            top_calls.update(_extract_calls_from_node(node))
            for c in _extract_node_constants(node):
                if c not in top_consts:
                    top_consts.append(c)
            top_sig_parts.append(ast.dump(node, include_attributes=False))

    return {
        "parse_error": False,
        "funcs": funcs,
        "top_calls": top_calls,
        "top_consts": top_consts,
        "top_sig": "\n".join(top_sig_parts),
        "imports": imports,
        "from_imports": from_imports,
    }


def _parse_python_file(root: Path, rel_path: str) -> dict | None:
    """解析本仓单个 Python 文件。"""
    fp = (root / rel_path).resolve()
    if not fp.is_file():
        return None
    return _parse_python_source(root, rel_path, fp.read_text(encoding="utf-8", errors="replace"))


def _trace_stage_code(
    root: Path,
    sinfo: StageInfo,
    cfg: Config,
    *,
    all_funcs: bool = False,
    file_cache: dict[str, dict | None] | None = None,
) -> tuple[list[dict], list[str]]:
    """自动从 stage 入口脚本沿本仓 import（含函数体内延迟导入）/调用图抽离实际参与计算的本仓函数与非平凡常量。"""
    cache = file_cache if file_cache is not None else {}
    entries = _extract_cmd_entries(root, sinfo.cmd)
    has_py_entry = any(e.endswith(".py") for e in entries)
    # 补充 deps 中显式列出的独立脚本：若 cmd 已含 .py 入口，不把纯依赖库 .py 当独立入口（靠 import 调用图精准追踪）；
    # 非 Python 脚本/源码（如 .m / .sh / .jl / .cpp / .hpp）或 cmd 未显式写 .py 时才从 deps 兜底补充。
    non_py_exts = (".m", ".sh", ".jl", ".R", ".r", ".cpp", ".hpp", ".c", ".h", ".cu")
    for dep in sinfo.deps:
        if dep in entries or not (root / dep).is_file():
            continue
        if dep.endswith(non_py_exts) or (dep.endswith(".py") and not has_py_entry):
            entries.append(dep)

    def _get_py(rel: str) -> dict | None:
        if rel not in cache:
            cache[rel] = _parse_python_file(root, rel)
        return cache[rel]

    def _ignored_path(rel: str) -> bool:
        return not all_funcs and any(_matches_ignore_path(rel, ip) for ip in cfg.trace_ignore_paths)

    def _ignored_func(fn: str) -> bool:
        short = fn.split(".")[-1]
        return not all_funcs and (fn in cfg.trace_ignore_funcs or short in cfg.trace_ignore_funcs)

    items: list[dict] = []
    seen_items: set[tuple[str, str]] = set()
    notes: list[str] = []

    def _add_item(rel: str, func: str, lineno: int, consts: list[str], kind: str = "py", ast_sig: str = "") -> None:
        if _ignored_path(rel):
            return
        if func and func != "<module>" and _ignored_func(func):
            return
        key = (rel, func)
        if key in seen_items:
            return
        seen_items.add(key)
        items.append({"file": rel, "func": func, "lineno": lineno, "consts": consts, "kind": kind, "ast_sig": ast_sig})

    # BFS 追踪 (rel_file, func_name_or_None)
    visited_nodes: set[tuple[str, str | None]] = set()
    queue: deque[tuple[str, str | None, int]] = deque()
    for ent in entries:
        if ent.endswith(".py"):
            queue.append((ent, None, 0))
        elif ent.endswith(".m"):
            fp = root / ent
            m_funcs: list[tuple[str, int]] = []
            try:
                for ln_no, ln in enumerate(fp.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    m = _MATLAB_FUNC_RE.match(ln)
                    if m:
                        m_funcs.append((m.group(1), ln_no))
            except OSError:
                pass
            if m_funcs:
                for fn, ln_no in m_funcs:
                    _add_item(ent, fn, ln_no, [], kind="non-py")
            else:
                _add_item(ent, "<script>", 1, [], kind="non-py")
            notes.append(f"{ent} 为非 Python 脚本，按文件/顶层函数级列出")
        else:
            _add_item(ent, "<script>", 1, [], kind="non-py")
            notes.append(f"{ent} 为非 Python 文件，按文件级列出")

    while queue:
        rel, fn, depth = queue.popleft()
        if (rel, fn) in visited_nodes or depth > 8:
            continue
        visited_nodes.add((rel, fn))
        parsed = _get_py(rel)
        if parsed is None:
            continue
        if parsed.get("parse_error"):
            _add_item(rel, "<parse_error>", 1, [], kind="py")
            continue

        if fn is None:
            calls = parsed["top_calls"]
            cur_imports = parsed["imports"]
            cur_from_imports = parsed["from_imports"]
            # 若入口脚本顶层无函数调用但定义了函数，兜底列出其顶层函数；若全为顶层脚本逻辑则记 <module>
            if not parsed["funcs"]:
                _add_item(rel, "<module>", 1, parsed["top_consts"], ast_sig=parsed["top_sig"])
            else:
                if parsed["top_consts"]:
                    _add_item(rel, "<module>", 1, parsed["top_consts"], ast_sig=parsed["top_sig"])
                if not calls:
                    for fname, fmeta in parsed["funcs"].items():
                        _add_item(rel, fname, fmeta["lineno"], fmeta["consts"], ast_sig=fmeta["ast_sig"])
        else:
            fmeta = parsed["funcs"].get(fn)
            if fmeta is None:
                continue
            _add_item(rel, fn, fmeta["lineno"], fmeta["consts"], ast_sig=fmeta["ast_sig"])
            calls = fmeta["calls"]
            cur_imports = {**parsed["imports"], **fmeta.get("local_imports", {})}
            cur_from_imports = {**parsed["from_imports"], **fmeta.get("local_from_imports", {})}

        for obj_name, call_name in sorted(calls, key=lambda x: (x[0] or "", x[1])):
            if obj_name is None:
                if call_name in parsed["funcs"]:
                    queue.append((rel, call_name, depth + 1))
                elif call_name in cur_from_imports:
                    tgt_file, orig = cur_from_imports[call_name]
                    tgt_p = _get_py(tgt_file)
                    if tgt_p and orig in tgt_p["funcs"]:
                        queue.append((tgt_file, orig, depth + 1))
                    elif tgt_p:
                        matched_cls = [k for k in tgt_p["funcs"] if k.startswith(f"{orig}.")]
                        for mk in matched_cls:
                            queue.append((tgt_file, mk, depth + 1))
                else:
                    matched_cls = [k for k in parsed["funcs"] if k.startswith(f"{call_name}.")]
                    for mk in matched_cls:
                        queue.append((rel, mk, depth + 1))
            else:
                if obj_name in cur_imports:
                    tgt_file = cur_imports[obj_name]
                    tgt_p = _get_py(tgt_file)
                    if tgt_p and call_name in tgt_p["funcs"]:
                        queue.append((tgt_file, call_name, depth + 1))
                    elif tgt_p:
                        matched_cls = [k for k in tgt_p["funcs"] if k.startswith(f"{call_name}.")]
                        for mk in matched_cls:
                            queue.append((tgt_file, mk, depth + 1))
                elif obj_name == "self" and fn and "." in fn:
                    cls_name = fn.split(".", 1)[0]
                    cand = f"{cls_name}.{call_name}"
                    if cand in parsed["funcs"]:
                        queue.append((rel, cand, depth + 1))

    return items, notes


def _check_ref_exists(root: Path, ref: str, file_cache: dict[str, dict | None]) -> bool:
    if "::" not in ref:
        return (root / norm_rel(ref)).exists()
    rel_raw, sym = ref.split("::", 1)
    rel = norm_rel(rel_raw)
    fp = root / rel
    if not fp.is_file():
        return False
    if rel.endswith(".py"):
        if rel not in file_cache:
            file_cache[rel] = _parse_python_file(root, rel)
        parsed = file_cache[rel]
        if not parsed or parsed.get("parse_error"):
            return True
        if sym in parsed["funcs"]:
            return True
        # 也支持模块顶层常量或类名
        try:
            tree = ast.parse(fp.read_text(encoding="utf-8", errors="replace"), filename=rel)
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and node.name == sym:
                    return True
                if isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Name) and t.id == sym:
                            return True
                if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == sym:
                    return True
        except SyntaxError:
            return True
        return False
    return True


def _format_consts(consts: list[str]) -> str:
    if len(consts) <= TRACE_CONST_DISPLAY_CAP:
        return ", ".join(consts)
    return f"{', '.join(consts[:TRACE_CONST_DISPLAY_CAP])}…（共 {len(consts)} 个）"


def _classify_func_coverage(
    rel: str, fn: str, active_ds: list[Claim],
) -> tuple[str, list[Claim], list[Claim]]:
    """返回 (cov_kind: 'exact'|'file'|'none', exact_ds, file_ds)。"""
    is_real_func = fn not in ("<module>", "<script>", "<parse_error>")
    exact_ds: list[Claim] = []
    file_ds: list[Claim] = []
    for d in active_ds:
        has_exact = False
        has_file = False
        for rf in d.refs:
            if "::" in rf:
                rf_path, rf_sym = rf.split("::", 1)
                if norm_rel(rf_path) == rel and rf_sym == fn:
                    has_exact = True
            else:
                if norm_rel(rf) == rel:
                    has_file = True
        if is_real_func:
            if has_exact:
                exact_ds.append(d)
            elif has_file:
                file_ds.append(d)
        else:
            if has_exact or has_file:
                exact_ds.append(d)
    if exact_ds:
        return "exact", exact_ds, file_ds
    if file_ds:
        return "file", exact_ds, file_ds
    return "none", exact_ds, file_ds


_FIG_SCRIPT_NAME_RE = re.compile(r"(?:^|/)(?:make_.*fig|plot_|fig_|.*figure).*\.py$", re.I)
_FIG_CONFIG_NAME_RE = re.compile(
    r"(figsize|xlim|ylim|zlim|ticks|ticklabels|bbox|rect|pad|margin|color|rgb|rgba|dash|"
    r"linestyle|ratio|gridspec|levels|bins|alpha|fontsize|dpi|loc|offset|offs|jitter|anchor|pos|"
    r"inset|axins|width|height|size|bounds|limits|range|grid|layout|subplot|palette|cmap|margins|spacing|aspect)",
    re.I,
)
_FIG_STYLE_CALLS = {
    "figure", "subplots", "subplots_adjust", "set_xlim", "set_ylim", "set_xticks", "set_yticks",
    "xlim", "ylim", "xticks", "yticks", "legend", "GridSpec", "tight_layout", "savefig",
    "inset_axes", "add_axes", "set_position", "make_axes_locatable", "axvspan", "axhspan",
}
_TRIVIAL_FIG_FLOATS = {0.0, 1.0, -1.0, 0.5, -0.5, 2.0, 0.25, 0.1, 0.2, 0.3, 0.4, 0.6, 0.7, 0.8, 0.9}
_METRIC_WRITE_EXT_RE = re.compile(r"(\.json|\.csv|\.npz|\.parquet|results/)", re.I)
_FIG_EXPORT_EXT_RE = re.compile(r"\.(?:png|pdf|svg|eps|jpg|jpeg|webp|tex)$", re.I)


def _num_const_val(node: ast.AST) -> tuple[bool, float, bool]:
    """返回 (is_num, float_val, is_float_type)。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return True, float(node.value), isinstance(node.value, float)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        ok, v, is_f = _num_const_val(node.operand)
        if ok:
            return True, (-v if isinstance(node.op, ast.USub) else v), is_f
    return False, 0.0, False


def _audit_fig_script(root: Path, rel: str) -> list[str]:
    """对绘图脚本执行确定性静态审计：拦截硬编码数据数组与向 results/ 写指标文件。"""
    fp = root / rel
    if not fp.is_file() or not rel.endswith(".py"):
        return []
    try:
        src = fp.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=rel)
    except (OSError, SyntaxError):
        return []

    findings: list[str] = []
    # 建父节点映射以便识别赋值目标名或样式函数关键字参数
    parents: dict[int, ast.AST] = {}
    for par in ast.walk(tree):
        for ch in ast.iter_child_nodes(par):
            parents[id(ch)] = par

    def _context_name(node: ast.AST) -> str:
        cur = node
        for _ in range(3):
            par = parents.get(id(cur))
            if par is None:
                break
            if isinstance(par, ast.keyword) and par.arg:
                return par.arg
            if isinstance(par, ast.Assign):
                names = [t.id for t in par.targets if isinstance(t, ast.Name)]
                if names:
                    return names[0]
            if isinstance(par, ast.AnnAssign) and isinstance(par.target, ast.Name):
                return par.target.id
            if isinstance(par, ast.Call):
                fn = par.func.attr if isinstance(par.func, ast.Attribute) else (par.func.id if isinstance(par.func, ast.Name) else "")
                if fn in _FIG_STYLE_CALLS:
                    return fn
            cur = par
        return ""

    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)) and len(node.elts) >= 3:
            parsed_elts = [_num_const_val(e) for e in node.elts]
            if all(ok for ok, _, _ in parsed_elts):
                nontrivial_floats = [v for _, v, is_f in parsed_elts if is_f and v not in _TRIVIAL_FIG_FLOATS]
                if len(nontrivial_floats) >= 2:
                    ctx = _context_name(node)
                    if ctx and (_FIG_CONFIG_NAME_RE.search(ctx) or ctx in _FIG_STYLE_CALLS):
                        continue
                    preview = ", ".join(f"{v:g}" for _, v, _ in parsed_elts[:5])
                    if len(parsed_elts) > 5:
                        preview += ", …"
                    findings.append(
                        f"硬编码数据数组 `{rel}:L{node.lineno}`"
                        + (f" ({ctx})" if ctx else "")
                        + f" = [{preview}]（共 {len(parsed_elts)} 项；绘图脚本禁止手写未溯源数据数组）"
                    )
        elif isinstance(node, ast.Call):
            fn_name = ""
            if isinstance(node.func, ast.Attribute):
                fn_name = node.func.attr
            elif isinstance(node.func, ast.Name):
                fn_name = node.func.id
            src_seg = ast.get_source_segment(src, node) or ""
            if fn_name in ("dump", "safe_dump", "to_csv", "to_json", "save", "savez", "savez_compressed"):
                if not _FIG_EXPORT_EXT_RE.search(src_seg):
                    findings.append(
                        f"绘图脚本写数据/指标 `{rel}:L{node.lineno}` 调用 `{fn_name}(...)`（绘图脚本应保持只读渲染，指标须由上游计算 stage 产出）"
                    )
            elif fn_name == "write_text" and _METRIC_WRITE_EXT_RE.search(src_seg) and not _FIG_EXPORT_EXT_RE.search(src_seg):
                findings.append(
                    f"绘图脚本写数据/指标 `{rel}:L{node.lineno}` 调用 `write_text(...)` 疑似写入指标/结果文件"
                )
            elif fn_name == "open":
                mode_str = ""
                if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                    mode_str = node.args[1].value
                for kw in node.keywords:
                    if kw.arg == "mode" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        mode_str = kw.value.value
                if any(ch in mode_str for ch in ("w", "a", "x")) and _METRIC_WRITE_EXT_RE.search(src_seg) and not _FIG_EXPORT_EXT_RE.search(src_seg):
                    findings.append(
                        f"绘图脚本写数据/指标 `{rel}:L{node.lineno}` 以 `{mode_str}` 模式打开疑似指标/结果文件"
                    )
    return findings


def _discover_fig_scripts(root: Path, stage_records: list[dict], graph: DvcGraph, cfg: Config) -> list[str]:
    """发现闭包内与 dvc.yaml 中涉及的所有绘图脚本（包含被 trace_ignore_paths 折叠的脚本）。"""
    cands: set[str] = set()
    all_stages = [rec["sinfo"] for rec in stage_records] or list(graph.named_stages.values())
    for sinfo in all_stages:
        for rel in list(_extract_cmd_entries(root, sinfo.cmd)) + list(sinfo.deps):
            nrel = norm_rel(rel)
            if not nrel.endswith(".py") or not (root / nrel).is_file():
                continue
            if _FIG_SCRIPT_NAME_RE.search(nrel) or any(_matches_ignore_path(nrel, ip) for ip in cfg.trace_ignore_paths):
                cands.add(nrel)
    return sorted(cands)


def trace(
    root: Path,
    claims: dict[str, Claim],
    tags: dict[str, list[str]],
    seed_ids: list[str],
    *,
    cfg: Config,
    graph: DvcGraph,
    br: Bridge,
    all_funcs: bool = False,
    summary_only: bool = False,
    diff_ref: str | None = None,
    check_figs: bool = False,
    fig_violations_out: list[str] | None = None,
) -> list[str]:
    """纵向审查全景抽离：从目标结论反查流程(Stage↔Data)、本仓函数与常量(AST)、参数证据、热点排序与增量 diff。"""
    closure_ids = local_dep_closure(claims, seed_ids)
    seed_ev_stages: set[str] = set()
    for cid in closure_ids:
        c = claims[cid]
        if c.active and c.kind != "Q":
            seed_ev_stages.update(c.stages())
            seed_ev_stages.update(c.declared_stages)
    stage_closure = graph.closure(seed_ev_stages)
    topo_stages = [s for s in graph.topo_order(stage_closure) if s in graph.named_stages]

    active_ds = [c for c in sorted(claims.values(), key=lambda x: x.id) if c.kind == "D" and c.active]
    closure_ds = [c for c in active_ds if c.id in closure_ids]

    # 预采集全部 stage、函数、覆盖状态与风险，以便在顶部输出概览与热点 Top-10
    file_cache: dict[str, dict | None] = {}
    stage_records: list[dict] = []
    stage_code_map: dict[str, list[dict]] = {}
    all_notes: list[str] = []
    entry_scripts_by_stage: list[tuple[str, list[str]]] = []

    for st in topo_stages:
        sinfo = graph.named_stages[st]
        entries = _extract_cmd_entries(root, sinfo.cmd)
        entry_scripts_by_stage.append((st, entries))
        matched_ds: list[Claim] = []
        for d in active_ds:
            if (
                st in d.declared_stages
                or st in d.stages()
                or any(
                    path_overlaps(rf.split("::", 1)[0], dep)
                    for rf in d.refs
                    for dep in (list(sinfo.deps) + entries)
                )
            ):
                matched_ds.append(d)
        code_items, notes = _trace_stage_code(root, sinfo, cfg, all_funcs=all_funcs, file_cache=file_cache)
        stage_code_map[st] = code_items
        all_notes.extend(notes)
        stage_records.append({
            "stage": st, "sinfo": sinfo, "entries": entries, "matched_ds": matched_ds,
        })

    agg_funcs: dict[tuple[str, str], dict] = {}
    for st in topo_stages:
        for item in stage_code_map.get(st, []):
            key = (item["file"], item["func"])
            if key not in agg_funcs:
                agg_funcs[key] = {**item, "stages": [st]}
            elif st not in agg_funcs[key]["stages"]:
                agg_funcs[key]["stages"].append(st)

    exact_cov_cnt = 0
    file_cov_cnt = 0
    uncovered_fn_cnt = 0
    for (rel, fn), info in agg_funcs.items():
        ck, ex_ds, fl_ds = _classify_func_coverage(rel, fn, active_ds)
        info["cov_kind"] = ck
        info["exact_ds"] = ex_ds
        info["file_ds"] = fl_ds
        if ck == "exact":
            exact_cov_cnt += 1
        elif ck == "file":
            file_cov_cnt += 1
        else:
            uncovered_fn_cnt += 1

    # 核查闭包内 D- 是否有已失效的 refs
    stale_refs: list[str] = []
    for d in closure_ds:
        for rf in d.refs:
            if not _check_ref_exists(root, rf, file_cache):
                stale_refs.append(f"{d.id} 的 refs 失效：`{rf}` 不存在")

    # 汇总风险与质疑
    risk_lines: list[str] = []
    for cid in sorted(closure_ids):
        c = claims[cid]
        if c.kind == "Q" and c.active and c.computed:
            if c.computed[0] == "open":
                risk_lines.append(f"- ⛔ 未决质疑 {c.id}（目标 {'、'.join(c.targets)}）：{c.statement}")
            elif c.computed[0] == "residual_risk":
                risk_lines.append(f"- ⚠ 残余风险 {c.id}（目标 {'、'.join(c.targets)}）：{c.statement}")
    for d in closure_ds:
        if d.basis == "assumed":
            sc = str(d.meta.get("scope") or "").strip()
            risk_lines.append(f"- ⚠ 暂定假设 {d.id}：{d.statement}" + (f" [边界: {sc}]" if sc else ""))
    for sr in stale_refs:
        risk_lines.append(f"- ⚠ {sr}")
    fig_scripts_audited: list[str] = []
    fig_findings: list[str] = []
    if check_figs:
        fig_scripts_audited = _discover_fig_scripts(root, stage_records, graph, cfg)
        for fs in fig_scripts_audited:
            for item in _audit_fig_script(root, fs):
                fig_findings.append(item)
                risk_lines.append(f"- ❌ 绘图脚本审计：{item}")
        if fig_violations_out is not None:
            fig_violations_out.extend(fig_findings)
    if cfg.excluded_paths:
        for st in topo_stages:
            sinfo = graph.named_stages[st]
            for pth in list(sinfo.deps) + list(sinfo.outs) + _cmd_excluded_hits(sinfo.cmd, cfg.excluded_paths):
                if _matches_excluded(pth, cfg.excluded_paths):
                    risk_lines.append(f"- ❌ 探索路径违例：stage `{st}` 引用了 `{pth}`")
                    break

    cov_stages = sum(1 for r in stage_records if r["matched_ds"])
    uncov_stages = [r["stage"] for r in stage_records if not r["matched_ds"]]

    header_targets = "、".join(seed_ids)
    mode_tag = f" [增量 diff: {diff_ref}]" if diff_ref else (" [摘要]" if summary_only else "")
    out = [f"# 纵向复审全景底稿（{header_targets}）{mode_tag}", ""]
    if cfg.project_scope or cfg.out_of_scope:
        if cfg.project_scope:
            out.append(f"- 核心范围：{cfg.project_scope}")
        if cfg.out_of_scope:
            out.append(f"- 明确不做：{'；'.join(cfg.out_of_scope)}")
        out.append("")

    # 0. 目标结论状态
    out += ["## 0. 目标结论状态", ""]
    for sid in seed_ids:
        c = claims[sid]
        why = f"：{c.computed[1]}" if c.computed and c.computed[1] else ""
        anc = "、".join(anchors(c, tags)) or "未进论文"
        out.append(f"- {sid}（{c.label}{why}）[{anc}]：{c.statement}")

    # 概览与复审热点（Top-10 常量最密集函数）
    out += ["", "## 概览与复审热点", ""]
    out.append(
        f"- 覆盖汇总：阶段 {cov_stages}/{len(topo_stages)}（未覆盖 {len(uncov_stages)}）；"
        f"函数精覆盖 {exact_cov_cnt} / 文件级通配 {file_cov_cnt} / 未覆盖 {uncovered_fn_cnt} / 共 {len(agg_funcs)} 项；"
        f"风险与质疑 {len(risk_lines)} 项"
    )
    if uncov_stages:
        out.append(f"- 未覆盖阶段（{len(uncov_stages)}）：{', '.join(uncov_stages[:15])}{'…' if len(uncov_stages) > 15 else ''}")
    hotspots = sorted(
        ((rel, fn, info) for (rel, fn), info in agg_funcs.items() if info["consts"]),
        key=lambda x: (-len(x[2]["consts"]), x[0], x[1]),
    )[:10]
    if hotspots:
        out.append("- 常量最密集函数 Top-10（按非平凡常量数降序，优先人工复核防拍脑袋）：")
        badge_map = {"exact": "✓", "file": "~", "none": "⚠"}
        for rel, fn, info in hotspots:
            sym_key = f"{rel}::{fn}" if fn not in ("<module>", "<script>", "<parse_error>") else rel
            b = badge_map[info["cov_kind"]]
            out.append(
                f"  - [{b}] `{sym_key}` (L{info['lineno']}, {len(info['consts'])} 个常量, "
                f"stage: {','.join(info['stages'])}): [{_format_consts(info['consts'])}]"
            )

    # 增量 diff 模式：仅展示相对 diff_ref 新增/改动的函数与新增非平凡常量
    if diff_ref is not None:
        changed_files = set(norm_rel(p) for p in git_files(root, "diff", "--name-only", "-z", diff_ref))
        changed_files.update(norm_rel(p) for p in git_files(root, "ls-files", "--others", "--exclude-standard", "-z"))
        old_py_cache: dict[str, dict | None] = {}
        old_raw_cache: dict[str, bytes | None] = {}

        def _get_old_bytes(rel: str) -> bytes | None:
            if rel not in old_raw_cache:
                try:
                    old_raw_cache[rel] = git_bytes(root, "show", f"{diff_ref}:{rel}")
                except RuntimeError:
                    old_raw_cache[rel] = None
            return old_raw_cache[rel]

        def _get_old_py(rel: str) -> dict | None:
            if rel not in old_py_cache:
                raw = _get_old_bytes(rel)
                old_py_cache[rel] = (
                    _parse_python_source(root, rel, raw.decode("utf-8", errors="replace"))
                    if raw is not None else None
                )
            return old_py_cache[rel]

        touched_stages: list[str] = []
        for rec in stage_records:
            sinfo = rec["sinfo"]
            stage_files = list(sinfo.deps) + list(rec["entries"]) + list(sinfo.params.keys())
            if any(any(path_overlaps(cf, sf) for sf in stage_files) for cf in changed_files):
                touched_stages.append(rec["stage"])

        diff_items: list[str] = []
        badge_map = {"exact": "✓", "file": "~", "none": "⚠"}
        for (rel, fn), info in sorted(agg_funcs.items()):
            sym_key = f"{rel}::{fn}" if fn not in ("<module>", "<script>", "<parse_error>") else rel
            b = badge_map[info["cov_kind"]]
            st_txt = f"(stage: {','.join(info['stages'])})"
            if info["kind"] == "py":
                old_p = _get_old_py(rel)
                if old_p is None:
                    c_part = f"  新增常量: [{_format_consts(info['consts'])}]" if info["consts"] else ""
                    diff_items.append(f"- [新增][{b}] `{sym_key}` (L{info['lineno']}) {st_txt}{c_part}")
                    continue
                if fn == "<module>":
                    old_sig = old_p.get("top_sig", "")
                    old_consts = old_p.get("top_consts", [])
                    existed = bool(old_sig or old_consts)
                else:
                    old_f = old_p.get("funcs", {}).get(fn)
                    existed = old_f is not None
                    old_sig = old_f["ast_sig"] if old_f else ""
                    old_consts = old_f["consts"] if old_f else []
                if not existed:
                    c_part = f"  新增常量: [{_format_consts(info['consts'])}]" if info["consts"] else ""
                    diff_items.append(f"- [新增][{b}] `{sym_key}` (L{info['lineno']}) {st_txt}{c_part}")
                elif info.get("ast_sig") != old_sig:
                    old_set = set(old_consts)
                    cur_set = set(info["consts"])
                    added_c = [x for x in info["consts"] if x not in old_set]
                    removed_c = [x for x in old_consts if x not in cur_set]
                    parts: list[str] = []
                    if added_c:
                        parts.append(f"新增常量: [{_format_consts(added_c)}]")
                    if removed_c:
                        parts.append(f"删去常量: [{_format_consts(removed_c)}]")
                    c_part = ("  " + "；".join(parts)) if parts else ""
                    diff_items.append(f"- [改动][{b}] `{sym_key}` (L{info['lineno']}) {st_txt}{c_part}")
            else:
                old_raw = _get_old_bytes(rel)
                try:
                    cur_raw = (root / rel).read_bytes()
                except OSError:
                    cur_raw = b""
                if old_raw is None:
                    diff_items.append(f"- [新增][{b}] `{sym_key}` (L{info['lineno']}) {st_txt}")
                elif old_raw != cur_raw:
                    diff_items.append(f"- [改动][{b}] `{sym_key}` (L{info['lineno']}) {st_txt}")

        out += ["", f"## 增量复审（相对 `{diff_ref}`）", ""]
        out.append(
            f"- 涉及改动阶段（{len(touched_stages)}/{len(topo_stages)}）："
            + (", ".join(touched_stages) if touched_stages else "无")
        )
        out.append(f"- 新增或改动函数（{len(diff_items)}/{len(agg_funcs)}）：")
        if diff_items:
            out.extend(diff_items)
        else:
            out.append(f"  - （相对 `{diff_ref}` 无新增或改动函数）")
        out += ["", "## 4. 风险、假设与未决质疑", ""] + (risk_lines or ["- 无"])
        return out

    if summary_only:
        if check_figs:
            out += ["", f"## 绘图脚本静态审计（--check-figs，共扫描 {len(fig_scripts_audited)} 个脚本）", ""]
            out.extend([f"- ❌ {x}" for x in fig_findings] or ["- ✓ 未检出硬编码数据数组或指标写入"])
        out += ["", "## 4. 风险、假设与未决质疑", ""] + (risk_lines or ["- 无"])
        return out

    # 1. 流程与数据流（Stage ↔ Data）
    out += ["", "## 1. 流程与数据流（Stage ↔ Data）", ""]
    if not stage_records:
        out.append("（未关联 dvc.yaml 中的命名实验 stage）")
    else:
        for rec in stage_records:
            st, sinfo, entries, matched_ds = rec["stage"], rec["sinfo"], rec["entries"], rec["matched_ds"]
            ins = ", ".join(sinfo.deps[:4]) + ("…" if len(sinfo.deps) > 4 else "")
            outs_s = ", ".join(sinfo.outs[:3]) + ("…" if len(sinfo.outs) > 3 else "")
            if matched_ds:
                d_txt = "、".join(f"{d.id}[{d.basis} ✓]" for d in matched_ds)
            else:
                d_txt = "⚠ 流程无 D- 依据（待复审）"
            out.append(f"- [{st}] `{ins or '—'}` → `{outs_s or '—'}`")
            out.append(f"  - 流程依据：{d_txt}")
            if entries:
                out.append(f"  - 入口脚本：{', '.join(entries)}")
        uniq_entries = sorted({e for _, es in entry_scripts_by_stage for e in es})
        if len(uniq_entries) > 1:
            out.append(f"- 涉及入口脚本汇总（共 {len(uniq_entries)} 个，核对是否同一代模型）：{', '.join(uniq_entries)}")

    # 2. 本仓函数与非平凡常量（AST 自动反抽）
    out += ["", "## 2. 本仓函数与非平凡常量（AST 自动反抽）", ""]
    if not agg_funcs:
        out.append("（未从 dvc.yaml 入口抽离到本仓函数）")
    else:
        for (rel, fn), info in sorted(agg_funcs.items()):
            sym_key = f"{rel}::{fn}" if fn not in ("<module>", "<script>", "<parse_error>") else rel
            const_txt = f"  常量: [{_format_consts(info['consts'])}]" if info["consts"] else ""
            st_txt = f" (stage: {','.join(info['stages'])})"
            if info["cov_kind"] == "exact":
                tag = "函数级" if fn not in ("<module>", "<script>", "<parse_error>") else "文件级"
                cov_txt = "✓ " + "、".join(f"{d.id}[{d.basis}]" for d in info["exact_ds"]) + f"（{tag}）"
            elif info["cov_kind"] == "file":
                cov_txt = "~ " + "、".join(f"{d.id}[{d.basis}]" for d in info["file_ds"]) + "（文件级通配）"
            else:
                cov_txt = "⚠ 函数无 D- 覆盖（待复审）"
            out.append(f"- `{sym_key}` (L{info['lineno']}){st_txt}{const_txt}")
            out.append(f"  - 函数依据：{cov_txt}")
        out.append(
            f"- 函数覆盖统计：函数级精覆盖 {exact_cov_cnt} / 文件级通配 {file_cov_cnt} / "
            f"未覆盖 {uncovered_fn_cnt} / 共 {len(agg_funcs)} 项"
        )
    for note in sorted(set(all_notes)):
        out.append(f"- 注：{note}")

    # 3. 参数与指标证据
    out += ["", "## 3. 参数与指标证据", ""]
    param_keys: dict[str, set[str]] = {}
    for st in topo_stages:
        for pf, keys in graph.named_stages[st].params.items():
            param_keys.setdefault(pf, set()).update(keys)
    if param_keys:
        snap = _extract_param_snapshot(root, {pf: sorted(ks) for pf, ks in param_keys.items()})
        for pf in sorted(param_keys):
            sub = snap.get(pf) or {}
            if param_keys[pf]:
                for k in sorted(param_keys[pf]):
                    val = sub.get(k, "<missing>")
                    out.append(f"- 参数 `{pf}:{k}` = `{val}`")
            else:
                out.append(f"- 参数 `{pf}` = `{sub}`")
    else:
        out.append("- 参数：（dvc.yaml 未声明 params）")

    ev_lines: list[str] = []
    for cid in sorted(closure_ids):
        c = claims[cid]
        if not c.active or not c.evidence:
            continue
        for e in c.evidence:
            st = str(e["stage"])
            b = sorted(c.badges.get(st, ()))
            b_txt = f" [{'/'.join(b)}]" if b else ""
            ev_lines.append(f"- 指标 {cid} ← {st}{b_txt}：`{e.get('metric') or '—'}` = `{e.get('value')}`")
    out.extend(ev_lines or ["- 指标：（无）"])

    # 4. 风险、假设与未决质疑
    if check_figs:
        out += ["", f"## 绘图脚本静态审计（--check-figs，共扫描 {len(fig_scripts_audited)} 个脚本）", ""]
        out.extend([f"- ❌ {x}" for x in fig_findings] or ["- ✓ 未检出硬编码数据数组或指标写入"])
    out += ["", "## 4. 风险、假设与未决质疑", ""] + (risk_lines or ["- 无"])
    return out


# ============================================================================
# 7.5 确定性数值-文档反漂移校验（verify-doc：精确词元上下文 + 诱饵校准）
# ============================================================================

_DOC_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{1,}|[\u4e00-\u9fff]{2,}")
_DOC_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "were", "have", "has",
    "not", "all", "but", "can", "into", "over", "under", "results", "metrics", "json", "yaml",
    "summary", "value", "table", "figure", "fig", "section", "paper", "model", "data",
    "rows", "cases", "scen", "eval", "mean", "max", "min", "std", "test", "val", "train",
    "我们", "以及", "通过", "进行", "采用", "基于", "其中", "结果", "指标", "数据", "论文", "模型", "对比", "方法",
}
_DOC_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.§#\-/:])([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*(\\?%|pp|ms|MW|MVA|Mvar|kV|pu|s|×|x)?(?![A-Za-z0-9_./])"
)
_DOC_REV_RE = re.compile(r"(?:git_rev|commit|快照|提交)\s*[:：=]?\s*`?([0-9a-f]{7,40})`?", re.I)
_RATE_METRIC_RE = re.compile(
    r"(rate|ratio|pct|percent|prob|auroc|auprc|auc|f1|fdr|r1u|r2|cost|c_eq|saving|miss|err|drift|acc|recall|prec|cov|survival|ub|lb)",
    re.I,
)
_PCT_METRIC_RE = re.compile(r"(pct|percent)", re.I)
_COUNT_LEAF_RE = re.compile(r"(?:^|_)(?:k|n|cnt|count|num|total|params|buses|units|frames|epochs|seeds|steps|unit)$", re.I)
_MULT_METRIC_RE = re.compile(r"(ratio|mult|speedup|factor|scale|gain|jump|surge)", re.I)
_TIME_UNIT_RE = re.compile(r"^(?:ms|s)$")
_AGG_LEAF_SEGS = {"mean", "median", "max", "min", "std", "p50", "p95", "p99", "value", "val", "agg"}
_COMMON_RETIRED_NUMS = {
    Decimal("0"), Decimal("0.0"), Decimal("0.5"), Decimal("1"), Decimal("1.0"), Decimal("1.5"),
    Decimal("2"), Decimal("2.0"), Decimal("5"), Decimal("5.0"), Decimal("10"), Decimal("10.0"),
    Decimal("50"), Decimal("50.0"), Decimal("95"), Decimal("95.0"), Decimal("100"), Decimal("100.0"),
}


def _extract_doc_text(path: Path) -> str:
    """读取 .md / .tex / .txt 或 .pptx（纯标准库解析 slide XML）为按行文本。"""
    suf = path.suffix.lower()
    if suf == ".pptx":
        lines: list[str] = []
        with zipfile.ZipFile(path, "r") as zf:
            slide_names = sorted(
                (n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                key=lambda s: int(re.search(r"(\d+)", s).group(1)),
            )
            for idx, sname in enumerate(slide_names, 1):
                xml_bytes = zf.read(sname)
                root_el = ET.fromstring(xml_bytes)
                texts = [el.text.strip() for el in root_el.iter() if el.tag.endswith("}t") and el.text and el.text.strip()]
                if texts:
                    lines.append(f"[Slide {idx}] " + " ".join(texts))
        return "\n".join(lines)
    return path.read_text(encoding="utf-8", errors="replace")


def _doc_tokens(text: str) -> set[str]:
    toks: set[str] = set()
    for raw in _DOC_TOKEN_RE.findall(text):
        low = raw.lower().strip("._-")
        if len(low) < 2 or low in _DOC_STOPWORDS:
            continue
        toks.add(low)
        if any(sep in low for sep in ("_", ".", "-")):
            for sub in re.split(r"[_.\-]+", low):
                if len(sub) >= 2 and sub not in _DOC_STOPWORDS:
                    toks.add(sub)
    return toks


def _metric_key_tokens(metric_spec: str) -> tuple[set[str], set[str]]:
    """提取指标键的普通词元与叶子段高区分度复合键（如 median_ratio / nc_fdr / frame_ms_median；排除路径中段模型/算例名）。"""
    key_part = metric_spec.split(":", 1)[1] if ":" in metric_spec else metric_spec
    segs = [seg.lower().strip("_-") for seg in re.split(r"[./\[\]]+", key_part) if seg.strip("_-")]
    all_toks: set[str] = set()
    compound_toks: set[str] = set()
    for seg in segs:
        if len(seg) < 2 or seg in _DOC_STOPWORDS:
            continue
        all_toks.add(seg)
        for sub in seg.split("_"):
            if len(sub) >= 2 and sub not in _DOC_STOPWORDS:
                all_toks.add(sub)
    # 仅取最末端的实际指标叶子名（若末尾为 mean/max/min 等聚合词，则前溯一位）作为复合键
    leaf_seg = ""
    for seg in reversed(segs):
        if seg not in _AGG_LEAF_SEGS:
            leaf_seg = seg
            break
    if leaf_seg and "_" in leaf_seg and len(leaf_seg) >= 4 and leaf_seg not in _DOC_STOPWORDS:
        compound_toks.add(leaf_seg)
    return all_toks, compound_toks


def _dec_info(num_str: str) -> tuple[Decimal | None, int]:
    clean = num_str.replace(",", "").strip()
    try:
        d = Decimal(clean)
        if not d.is_finite():
            return None, 0
        exp = d.as_tuple().exponent
        dp = -exp if isinstance(exp, int) and exp < 0 else 0
        return d, dp
    except (InvalidOperation, ValueError):
        return None, 0


def _build_claim_number_catalog(root: Path, claims: dict[str, Claim]) -> tuple[list[dict], list[dict]]:
    active_cat: list[dict] = []
    retired_cat: list[dict] = []
    for c in sorted(claims.values(), key=lambda x: x.id):
        if c.kind == "Q":
            continue
        claim_toks = _doc_tokens(f"{c.id} {c.statement} {c.meta.get('scope') or ''}")
        for e in c.evidence:
            val_raw = e.get("value")
            if val_raw is None or isinstance(val_raw, bool):
                continue
            d_val, dp = _dec_info(str(val_raw))
            if d_val is None:
                continue
            metric_s = str(e.get("metric") or "")
            st = str(e.get("stage") or "")
            m_toks, m_compound = _metric_key_tokens(metric_s)
            toks = set(claim_toks) | _doc_tokens(f"{st} {metric_s}") | m_toks
            cur_val = d_val
            if c.active and ":" in metric_s:
                mp, _ = split_metric_spec(metric_s)
                if (root / norm_rel(mp)).is_file():
                    try:
                        live = metric_value(root, metric_s)
                        ld, _ = _dec_info(str(live))
                        if ld is not None:
                            cur_val = ld
                    except Exception:
                        pass
            leaf_seg = ""
            key_segs = [seg.lower().strip("_-") for seg in re.split(r"[./\[\]]+", metric_s.split(":", 1)[1] if ":" in metric_s else metric_s) if seg.strip("_-")]
            for seg in reversed(key_segs):
                if seg not in _AGG_LEAF_SEGS:
                    leaf_seg = seg
                    break
            is_count_leaf = bool(leaf_seg and _COUNT_LEAF_RE.search(leaf_seg))
            is_rate = bool(
                not is_count_leaf and (
                    (Decimal("0") < abs(cur_val) < Decimal("1"))
                    or (dp >= 1 and abs(cur_val) <= Decimal("1.5"))
                    or (leaf_seg and _RATE_METRIC_RE.search(leaf_seg))
                )
            )
            is_mult = bool(leaf_seg and _MULT_METRIC_RE.search(leaf_seg))
            is_time = bool(re.search(r"(?:_ms|_s|time|latency|sec|dur|elapsed)\b", leaf_seg or metric_s, re.I))
            scope_stage_toks = set(claim_toks) | _doc_tokens(st)
            rec = {
                "cid": c.id, "stage": st, "metric": metric_s, "status": c.status or "active",
                "val_str": str(val_raw), "val_dec": cur_val, "snap_dec": d_val, "dp": dp,
                "tokens": toks, "claim_tokens": scope_stage_toks,
                "metric_tokens": m_toks, "compound_tokens": m_compound,
                "is_rate": is_rate, "is_mult": is_mult, "is_time": is_time,
            }
            if c.active:
                active_cat.append(rec)
            else:
                retired_cat.append(rec)
    return active_cat, retired_cat


def _unit_compatible(unit: str, ref: dict) -> bool:
    if unit == "%":
        return ref["is_rate"] or bool(_PCT_METRIC_RE.search(ref["metric"]))
    if _TIME_UNIT_RE.match(unit):
        return ref["is_time"] or not ref["is_rate"]
    if unit in ("×", "x"):
        return ref["is_mult"] or not ref["is_rate"]
    return True


def _num_matches_ref(doc_val: Decimal, doc_clean: str, dp: int, unit: str, ref: dict) -> bool:
    snap_s = ref["val_str"]
    cur_v = ref["val_dec"]
    # 防止 0.0 / 1.0 / 1.0× 粗精度半步容差误配到非零小数（如 0.0436 / 0.9919）
    if doc_val == 0:
        return abs(cur_v) <= Decimal("1e-6") or abs(ref["snap_dec"]) <= Decimal("1e-6")
    if dp <= 1 and abs(doc_val) == Decimal("1") and unit in ("", "×", "x"):
        return abs(cur_v - doc_val) <= Decimal("0.005") or abs(ref["snap_dec"] - doc_val) <= Decimal("0.005")
    # 1) 同量纲直接匹配（以文档展示精度检验精确锁定值，或以快照精度检验文档值）
    if dp == 0 and abs(doc_val) < Decimal("10"):
        if doc_val == cur_v or doc_val == ref["snap_dec"]:
            return True
    else:
        if same_as_snapshot(cur_v, doc_clean) or same_as_snapshot(ref["snap_dec"], doc_clean) or same_as_snapshot(doc_val, snap_s):
            return True
    # 2) 百分比展示 vs 比例锁定值（如文档 "3.04%" vs JSON 0.03035069）
    if unit == "%" and ref["is_rate"] and abs(cur_v) <= Decimal("1.5"):
        if dp == 0 and doc_val in (Decimal("1"), Decimal("2"), Decimal("5"), Decimal("10"), Decimal("50"), Decimal("100")):
            # 粗整数百分比仅精确匹配（如 1% 匹配 0.01，不把 0.0066 误判为 1%）
            scaled = doc_val / Decimal("100")
            if abs(cur_v - scaled) <= Decimal("0.0005") or abs(ref["snap_dec"] - scaled) <= Decimal("0.0005"):
                return True
        else:
            scaled = doc_val / Decimal("100")
            scaled_s = format(scaled, f".{dp + 2}f")
            if same_as_snapshot(cur_v, scaled_s) or same_as_snapshot(ref["snap_dec"], scaled_s) or same_as_snapshot(scaled, snap_s):
                return True
    # 3) 文档比例 vs 台账百分数字段（如文档 0.82 vs pct 字段 82.0）
    if not unit and dp >= 1 and abs(doc_val) <= Decimal("1.5") and abs(cur_v) > Decimal("1.5") and _PCT_METRIC_RE.search(ref["metric"]):
        scaled100 = doc_val * Decimal("100")
        scaled100_s = format(scaled100, f".{max(0, dp - 2)}f")
        if same_as_snapshot(cur_v, scaled100_s) or same_as_snapshot(scaled100, snap_s):
            return True
    return False


def _is_complement(doc_val: Decimal, unit: str, ref: dict) -> bool:
    """识别互补展示（如 C_eq = 0.0436 时文档写省算力 95.64%）。"""
    rv = ref["val_dec"]
    if not ref["is_rate"] or not (Decimal("0") <= rv <= Decimal("1")):
        return False
    cmp_v = doc_val / Decimal("100") if unit == "%" else doc_val
    return abs((Decimal("1") - rv) - cmp_v) <= Decimal("0.005")


def _extract_doc_numbers(text: str) -> list[dict]:
    """抽离文档中的候选实证数值及其上下文窗口（过滤代码块、日期、年份、章节号、文件名行号与条目编号）。"""
    out: list[dict] = []
    in_fence = False
    for lineno, raw_line in enumerate(text.splitlines(), 1):
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped:
            continue
        # 剥离 URL、ISO 日期、条目编号、行号引用与短哈希
        cleaned = re.sub(r"https?://\S+|file://\S+", " ", raw_line)
        cleaned = re.sub(r"\b(?:19|20)\d{2}[-/.]\d{1,2}(?:[-/.]\d{1,2})?\b", " ", cleaned)
        cleaned = re.sub(r"\bL\d+(?:-L?\d+)?\b", " ", cleaned)
        cleaned = re.sub(r"\b[0-9a-f]{7,40}\b", " ", cleaned)
        explicit_ids = set(re.findall(r"\b[DCQ]-\d{3,}\b", raw_line))
        scan_line = re.sub(r"\b[DCQ]-\d{3,}\b", " ", cleaned)
        for m in _DOC_NUM_RE.finditer(scan_line):
            num_s = m.group(1)
            unit_raw = (m.group(2) or "").strip()
            unit = "%" if unit_raw == r"\%" else unit_raw
            d_val, dp = _dec_info(num_s)
            if d_val is None:
                continue
            if dp == 0 and not unit:
                if abs(d_val) < 100 or (1990 <= d_val <= 2035):
                    continue
            lo = max(0, m.start() - 90)
            hi = min(len(scan_line), m.end() + 90)
            ctx_raw = scan_line[lo:hi]
            llo = max(0, m.start() - 36)
            lhi = min(len(scan_line), m.end() + 36)
            local_raw = scan_line[llo:lhi]
            # 从原文同范围找紧邻条目编号（排除路径引用如 claims/C-010.md）
            orig_lo = max(0, m.start() - 48)
            orig_hi = min(len(raw_line), m.end() + 48)
            local_ids = set(re.findall(r"(?<![/\\])\b([DCQ]-\d{3,})\b(?!\.md\b)", raw_line[orig_lo:orig_hi]))
            out.append({
                "lineno": lineno,
                "raw": f"{num_s}{unit}",
                "num_str": num_s.replace(",", ""),
                "unit": unit,
                "val_dec": d_val,
                "dp": dp,
                "ctx_tokens": _doc_tokens(ctx_raw),
                "local_tokens": _doc_tokens(local_raw),
                "explicit_ids": explicit_ids,
                "local_ids": local_ids,
                "snippet": " ".join(ctx_raw.split())[:110],
            })
    return out


def verify_doc(
    root: Path,
    claims: dict[str, Claim],
    doc_paths: list[str],
    *,
    cfg: Config,
    fail_on_stale_rev: bool = False,
) -> tuple[dict, int]:
    """确定性数值-文档反漂移校验：返回 (结构化报告字典, 退出码)。"""
    active_cat, retired_cat = _build_claim_number_catalog(root, claims)
    active_by_cid: dict[str, list[dict]] = {}
    for r in active_cat:
        active_by_cid.setdefault(r["cid"], []).append(r)
    report: dict = {"docs": [], "hard_conflicts": 0, "stale_rev_docs": 0}

    for raw_p in doc_paths:
        p = Path(raw_p)
        if not p.is_absolute():
            p = (root / p).resolve()
        if not p.is_file():
            report["docs"].append({"path": raw_p, "error": f"文件不存在：{raw_p}"})
            report["hard_conflicts"] += 1
            continue
        text = _extract_doc_text(p)

        # 1. 基线 git_rev 时效检查
        stale_rev_info: dict | None = None
        head_chunk = "\n".join(text.splitlines()[:45])
        rm = _DOC_REV_RE.search(head_chunk)
        if rm:
            rev = rm.group(1)
            if _git_commit_exists(root, rev) is True:
                rlog = git(root, "log", "--oneline", f"{rev}..HEAD", "--", cfg.claims_dir)
                newer = [ln.strip() for ln in rlog.stdout.splitlines() if ln.strip()] if rlog.returncode == 0 else []
                if newer:
                    stale_rev_info = {"doc_rev": rev, "newer_claims_commits": newer[:8], "total_newer": len(newer)}
                    report["stale_rev_docs"] += 1

        # 2. 数值上下文 + 诱饵校准匹配
        cands = _extract_doc_numbers(text)
        certified: list[dict] = []
        conflicts: list[dict] = []
        triage: list[dict] = []

        for cand in cands:
            v = cand["val_dec"]
            num_clean = cand["num_str"]
            dp = cand["dp"]
            unit = cand["unit"]
            ctoks = cand["ctx_tokens"]
            ltoks = cand["local_tokens"]
            eids = cand["explicit_ids"]
            lids = cand["local_ids"]

            # (a) 尝试匹配活跃台账
            best_match: tuple[int, dict] | None = None
            for ref in active_cat:
                if not _unit_compatible(unit, ref):
                    continue
                if _num_matches_ref(v, num_clean, dp, unit, ref):
                    ov = len(ctoks & ref["tokens"]) + len(ltoks & ref["metric_tokens"]) + (3 if ref["cid"] in eids else 0)
                    if best_match is None or ov > best_match[0]:
                        best_match = (ov, ref)

            if best_match is not None and best_match[0] >= 1:
                ov, ref = best_match
                # 10 组邻近诱饵秩检验（Alfaqeeh et al. 2026）
                step = Decimal(1).scaleb(-dp) if dp > 0 else Decimal(1)
                decoy_beats = 0
                if ref["cid"] not in eids:
                    for k in (-5, -4, -3, -2, -1, 1, 2, 3, 4, 5):
                        dv = v + Decimal(k) * step
                        dv_s = format(dv, f".{dp}f") if dp > 0 else str(int(dv))
                        d_best = 0
                        for r2 in active_cat:
                            if _unit_compatible(unit, r2) and _num_matches_ref(dv, dv_s, dp, unit, r2):
                                d_best = max(d_best, len(ctoks & r2["tokens"]) + len(ltoks & r2["metric_tokens"]))
                        if d_best >= ov:
                            decoy_beats += 1
                if decoy_beats <= 1:
                    certified.append({
                        "lineno": cand["lineno"], "raw": cand["raw"],
                        "claim_id": ref["cid"], "metric": ref["metric"], "locked": ref["val_str"],
                        "overlap": ov, "decoy_beats": decoy_beats,
                    })
                    continue

            # (b) 硬冲突 1：命中已撤回/已替代旧条目的非平凡数值，且未命中任何活跃条目
            if (dp >= 1 or abs(v) >= Decimal("100")) and v not in _COMMON_RETIRED_NUMS and retired_cat:
                best_ret: tuple[int, dict] | None = None
                for r in retired_cat:
                    if not _unit_compatible(unit, r):
                        continue
                    if _num_matches_ref(v, num_clean, dp, unit, r):
                        ov = len(ctoks & r["tokens"]) + (3 if r["cid"] in eids else 0)
                        if ov >= 2 and (best_ret is None or ov > best_ret[0]):
                            best_ret = (ov, r)
                if best_ret is not None:
                    conflicts.append({
                        "kind": "retired_number", "lineno": cand["lineno"], "raw": cand["raw"],
                        "claim_id": best_ret[1]["cid"], "metric": best_ret[1]["metric"],
                        "locked": best_ret[1]["val_str"], "retired_status": best_ret[1]["status"],
                        "snippet": cand["snippet"],
                    })
                    continue

            # (c) 硬冲突 2：紧邻显式引用活跃条目（±48 字符内 C-xxx），且唯一绑定该条目指标但数值冲突
            conflict_found = False
            check_ids = sorted(lids)
            for eid in check_ids:
                refs_for_id = [r for r in active_by_cid.get(eid, []) if _unit_compatible(unit, r)]
                if not refs_for_id:
                    continue
                if any(_num_matches_ref(v, num_clean, dp, unit, r) or _is_complement(v, unit, r) for r in refs_for_id):
                    continue
                target_ref: dict | None = None
                if len(refs_for_id) == 1:
                    r0 = refs_for_id[0]
                    rv = r0["val_dec"]
                    cmp_v = (v / Decimal("100")) if (unit == "%" and r0["is_rate"] and abs(rv) <= Decimal("1.5")) else v
                    if rv != 0 and cmp_v != 0 and Decimal("0.1") <= abs(cmp_v / rv) <= Decimal("10"):
                        target_ref = r0
                else:
                    scored = [(len(ltoks & r["metric_tokens"]), r) for r in refs_for_id]
                    scored.sort(key=lambda x: x[0], reverse=True)
                    if scored[0][0] >= 1 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
                        target_ref = scored[0][1]
                if target_ref is not None:
                    conflicts.append({
                        "kind": "conflict_active", "lineno": cand["lineno"], "raw": cand["raw"],
                        "claim_id": target_ref["cid"], "metric": target_ref["metric"],
                        "locked": target_ref["val_str"], "snippet": cand["snippet"],
                    })
                    conflict_found = True
                    break
            if conflict_found:
                continue

            # (d) 硬冲突 3：无显式编号，但局部窗口精确命中某活跃条目的复合指标键（如 median_ratio / nc_fdr）+ 强上下文重叠
            matched_compound: list[tuple[int, dict]] = []
            for r in active_cat:
                if not r["compound_tokens"] or not _unit_compatible(unit, r):
                    continue
                hit_c = ltoks & r["compound_tokens"]
                if hit_c and len(ctoks & r["claim_tokens"]) >= 2:
                    matched_compound.append((len(hit_c) * 10 + len(ctoks & r["tokens"]), r))
            if matched_compound:
                if not any(_num_matches_ref(v, num_clean, dp, unit, r) or _is_complement(v, unit, r) for _, r in matched_compound):
                    matched_compound.sort(key=lambda x: x[0], reverse=True)
                    r_top = matched_compound[0][1]
                    rv = r_top["val_dec"]
                    cmp_v = (v / Decimal("100")) if (unit == "%" and r_top["is_rate"] and abs(rv) <= Decimal("1.5")) else v
                    if rv != 0 and cmp_v != 0 and (cmp_v > 0) == (rv > 0) and Decimal("0.2") <= abs(cmp_v / rv) <= Decimal("5"):
                        conflicts.append({
                            "kind": "conflict_metric_key", "lineno": cand["lineno"], "raw": cand["raw"],
                            "claim_id": r_top["cid"], "metric": r_top["metric"],
                            "locked": r_top["val_str"], "snippet": cand["snippet"],
                        })
                        continue

            triage.append({"lineno": cand["lineno"], "raw": cand["raw"], "snippet": cand["snippet"]})

        report["hard_conflicts"] += len(conflicts)
        report["docs"].append({
            "path": raw_p,
            "total_numbers": len(cands),
            "certified_count": len(certified),
            "conflict_count": len(conflicts),
            "triage_count": len(triage),
            "stale_rev": stale_rev_info,
            "conflicts": conflicts,
            "certified": certified[:30],
            "triage_sample": triage[:15],
        })

    exit_code = 1 if (report["hard_conflicts"] > 0 or (fail_on_stale_rev and report["stale_rev_docs"] > 0)) else 0
    return report, exit_code


def format_verify_doc(report: dict) -> str:
    lines = ["# 数值-文档反漂移校验报告（verify-doc）", ""]
    for d in report["docs"]:
        if "error" in d:
            lines.append(f"- ❌ {d['error']}")
            continue
        lines.append(
            f"## {d['path']}（候选数 {d['total_numbers']}：✓ 已绑定一致 {d['certified_count']} / "
            f"❌ 冲突 {d['conflict_count']} / ? 待分诊抽查 {d['triage_count']}）"
        )
        if d.get("stale_rev"):
            sr = d["stale_rev"]
            lines.append(
                f"- ⚠ 文档基线滞后：文档标注 `{sr['doc_rev']}`，其后 `claims/` 新增 {sr['total_newer']} 次提交"
                f"（最近：{'; '.join(sr['newer_claims_commits'][:3])}）"
            )
        if d["conflicts"]:
            lines.append("- **硬冲突（红牌，须核实或刷新文档）**：")
            for c in d["conflicts"]:
                tag = "疑似残留已撤回/替代旧数" if c["kind"] == "retired_number" else "与最新台账冲突"
                lines.append(
                    f"  - ❌ L{c['lineno']} `{c['raw']}` [{tag}] → {c['claim_id']} `{c['metric']}` 锁定值 `{c['locked']}` | {c['snippet']}"
                )
        else:
            lines.append("- ✓ 未检出与台账矛盾或已撤回旧数残留")
        if d["certified"]:
            lines.append(f"- **已绑定一致样例（展示前 {len(d['certified'])}/{d['certified_count']} 条）**：")
            for c in d["certified"][:10]:
                lines.append(
                    f"  - ✓ L{c['lineno']} `{c['raw']}` ↔ {c['claim_id']} `{c['metric']}` = `{c['locked']}` (overlap={c['overlap']}, decoy={c['decoy_beats']}/10)"
                )
        if d["triage_sample"]:
            lines.append(
                f"- **未自动匹配分诊队列（展示前 {len(d['triage_sample'])}/{d['triage_count']} 条；注：未匹配仅作抽查提示，非直接判造假）**："
            )
            for t in d["triage_sample"][:8]:
                lines.append(f"  - ? L{t['lineno']} `{t['raw']}` | {t['snippet']}")
        lines.append("")
    return "\n".join(lines).rstrip()


# ============================================================================
# 8. 远端运行记录、Stage 级 accept、accept-lock、attest-compat
# ============================================================================

def _git_show_yaml(root: Path, rev: str, rel: str) -> dict | None:
    r = git(root, "show", f"{rev}:{rel}")
    if r.returncode != 0:
        return None
    try:
        data = _yaml_load_dvc(r.stdout)
        return data if isinstance(data, dict) else None
    except yaml.YAMLError:
        return None


def _stage_stanza(raw_dvc: dict | None, stage: str) -> object:
    if not isinstance(raw_dvc, dict):
        return None
    stages = raw_dvc.get("stages")
    if not isinstance(stages, dict):
        return None
    base = stage.split("@", 1)[0]
    stanza = stages.get(stage) if stage in stages else stages.get(base)
    return {"stanza": stanza, "vars": raw_dvc.get("vars")}


def _stage_scope_info(root: Path, graph: DvcGraph, stage: str) -> dict:
    """收集某个 stage 及其上游闭包的源依赖、声明参数与 dvc.yaml 定义快照。"""
    closure = graph.closure([stage])
    all_outs = {o for s in closure for o in graph.stages[s].outs}
    src_deps: set[str] = set()
    params_map: dict[str, list[str]] = {}
    for s in closure:
        sinfo = graph.stages[s]
        for d in sinfo.deps:
            if not any(path_overlaps(d, o) for o in all_outs):
                src_deps.add(d)
        for pf, keys in sinfo.params.items():
            params_map.setdefault(pf, [])
            for k in keys:
                if k not in params_map[pf]:
                    params_map[pf].append(k)
    deps_hashes = {d: path_digest(root, d) for d in sorted(src_deps)}
    params_snap = _extract_param_snapshot(root, params_map)
    raw_dvc = _load_yaml_file(root / "dvc.yaml")
    stanzas = {s: _stage_stanza(raw_dvc, s) for s in sorted(closure) if not graph.stages[s].is_data_source}
    return {
        "stages": sorted(closure),
        "src_deps": sorted(src_deps),
        "params_map": {k: sorted(v) for k, v in sorted(params_map.items())},
        "deps_hashes": deps_hashes,
        "params_values": params_snap,
        "stanzas": stanzas,
    }


def _stage_dirty_items(root: Path, scope: dict, rev: str = "HEAD") -> list[str]:
    """仅检查本 stage 闭包涉及的源文件、声明参数与 dvc.yaml stanza 相对 rev 的脏改动。"""
    dirty: list[str] = []
    if scope["src_deps"]:
        existing = [p for p in scope["src_deps"] if (root / p).exists() or git(root, "ls-files", "--", p).stdout.strip()]
        if existing:
            r = git(root, "status", "--porcelain", "--", *existing)
            if r.stdout.strip():
                dirty.extend(r.stdout.strip().splitlines())
    head_dvc = _git_show_yaml(root, rev, "dvc.yaml")
    cur_dvc = _load_yaml_file(root / "dvc.yaml")
    for s in scope["stages"]:
        if s in scope["stanzas"] and _stage_stanza(head_dvc, s) != _stage_stanza(cur_dvc, s):
            dirty.append(f"dvc.yaml:{s}")
    for pf, keys in scope["params_map"].items():
        head_p = _git_show_yaml(root, rev, pf) or {}
        cur_p = _read_param_file(root / pf)
        if not keys:
            if head_p != cur_p:
                dirty.append(pf)
        else:
            for k in keys:
                try:
                    hv = resolve_metric_key(head_p, k, pf)
                except LookupError:
                    hv = "__MISSING__"
                try:
                    cv = resolve_metric_key(cur_p, k, pf)
                except LookupError:
                    cv = "__MISSING__"
                if hv != cv:
                    dirty.append(f"{pf}:{k}")
    return dirty


def _stage_diff_between_commits(root: Path, scope: dict, old_rev: str, new_rev: str = "HEAD") -> list[str]:
    changed: list[str] = []
    if scope["src_deps"]:
        r = git(root, "diff", "--name-only", old_rev, new_rev, "--", *scope["src_deps"])
        changed.extend(r.stdout.split())
    old_dvc = _git_show_yaml(root, old_rev, "dvc.yaml")
    new_dvc = _git_show_yaml(root, new_rev, "dvc.yaml")
    for s in scope["stages"]:
        if s in scope["stanzas"] and _stage_stanza(old_dvc, s) != _stage_stanza(new_dvc, s):
            if "dvc.yaml" not in changed:
                changed.append("dvc.yaml")
    for pf, keys in scope["params_map"].items():
        old_p = _git_show_yaml(root, old_rev, pf) or {}
        new_p = _git_show_yaml(root, new_rev, pf) or {}
        if not keys:
            if old_p != new_p and pf not in changed:
                changed.append(pf)
        else:
            for k in keys:
                try:
                    ov = resolve_metric_key(old_p, k, pf)
                except LookupError:
                    ov = "__MISSING__"
                try:
                    nv = resolve_metric_key(new_p, k, pf)
                except LookupError:
                    nv = "__MISSING__"
                if ov != nv and pf not in changed:
                    changed.append(pf)
    return sorted(set(changed))


def runinfo(root: Path, stage: str, out: str | None = None, cfg: Config | None = None) -> int:
    cfg = cfg or load_config(root)
    head = git(root, "rev-parse", "HEAD")
    if head.returncode != 0:
        print("当前目录不是 git 仓库，或还没有任何提交", file=sys.stderr)
        return 1
    repo_dirty_txt = git(root, "status", "--porcelain", "--", *sources(root, cfg)).stdout.strip()
    now_ts = time.time()
    info: dict = {
        "schema": RUNINFO_SCHEMA,
        "stage": stage,
        "commit": head.stdout.strip(),
        "created_at": now_ts,
        "started_at": datetime.fromtimestamp(now_ts, timezone.utc).isoformat(timespec="seconds"),
        "host": socket.gethostname(),
        "dirty": bool(repo_dirty_txt),
    }

    graph = DvcGraph(root)
    stage_dirty_items: list[str] = []
    if stage in graph.named_stages:
        scope = _stage_scope_info(root, graph, stage)
        stage_dirty_items = _stage_dirty_items(root, scope, "HEAD")
        info["stage_dirty"] = bool(stage_dirty_items)
        info["stage_scope"] = scope
    else:
        info["stage_dirty"] = bool(repo_dirty_txt)

    rel_out = out or f"{cfg.runinfo_dir.rstrip('/')}/{stage_slug(stage)}.json"
    target = Path(rel_out) if Path(rel_out).is_absolute() else (root / rel_out)
    atomic_write(target, json.dumps(info, ensure_ascii=False, indent=2) + "\n")
    if info["stage_dirty"]:
        detail = "\n".join(stage_dirty_items) if stage_dirty_items else repo_dirty_txt
        print(f"警告：本实验依赖的源文件有未提交改动，这次结果之后无法用 accept 登记：\n{detail}", file=sys.stderr)
    elif repo_dirty_txt:
        print("提示：仓库其他无关文件有未提交改动，但本实验依赖干净（仅 --strict-repo 会拒绝）", file=sys.stderr)
    print(f"已写入 {rel_out}（commit {info['commit'][:10]}）")
    return 0


def _locate_runinfo(root: Path, stage: str, run_file: str | None, graph: DvcGraph, cfg: Config) -> Path:
    if run_file:
        p = Path(run_file)
        return p if p.is_absolute() else (root / p)
    slug = stage_slug(stage)
    candidates: list[Path] = [root / cfg.runinfo_dir / f"{slug}.json"]
    sinfo = graph.named_stages.get(stage)
    if sinfo and sinfo.outs:
        first_out_parent = (root / sinfo.outs[0]).parent
        candidates.append(first_out_parent / "run.json")
    candidates.append(root / "results" / slug / "run.json")
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def _warn_stale_outputs(root: Path, stage: str, info: dict, graph: DvcGraph) -> None:
    created = info.get("created_at")
    if not isinstance(created, (int, float)):
        return
    sinfo = graph.named_stages.get(stage)
    if sinfo is None:
        return
    old_files: list[str] = []
    for o in sinfo.outs:
        p = root / o
        if p.is_file():
            if p.stat().st_mtime < float(created) - 0.01:
                old_files.append(o)
        elif p.is_dir():
            for fp in sorted(p.rglob("*")):
                if fp.is_file() and fp.stat().st_mtime < float(created) - 0.01:
                    old_files.append(fp.relative_to(root).as_posix())
                    if len(old_files) >= 5:
                        break
    if old_files:
        print(
            f"警告：{stage} 的输出中存在早于运行记录时间的旧文件（可能为残留产物）：{'、'.join(old_files[:5])}",
            file=sys.stderr,
        )


def _validate_stage_accept(
    root: Path,
    stage: str,
    run_file: str | None,
    *,
    batch_shared_run: bool,
    strict_repo: bool,
    graph: DvcGraph,
    cfg: Config,
) -> tuple[list[str], dict]:
    problems: list[str] = []
    run_path = _locate_runinfo(root, stage, run_file, graph, cfg)
    try:
        disp_rel = str(run_path.relative_to(root))
    except ValueError:
        disp_rel = str(run_path)
    try:
        info = json.loads(run_path.read_text(encoding="utf-8"))
        if not isinstance(info, dict):
            raise ValueError("运行记录不是 JSON 对象")
    except (OSError, ValueError, json.JSONDecodeError) as ex:
        return [f"{stage}: 读不到运行记录 {disp_rel}：{ex}（远端作业开始时应执行 runinfo）"], {}

    if not batch_shared_run and info.get("stage") not in (None, stage):
        problems.append(f"运行记录属于 {info.get('stage')}，不是 {stage}")

    commit = str(info.get("commit") or "")
    use_stage_scope = (not strict_repo) and (stage in graph.named_stages)

    if use_stage_scope:
        was_dirty = info["stage_dirty"] if "stage_dirty" in info else info.get("dirty")
        if was_dirty:
            problems.append("运行时源文件有未提交改动，无法确定结果由哪个版本产生")
    else:
        if info.get("dirty"):
            problems.append("运行时源文件有未提交改动，无法确定结果由哪个版本产生")

    commit_ok = bool(commit) and git(root, "cat-file", "-e", f"{commit}^{{commit}}").returncode == 0
    if not commit_ok:
        problems.append(f"本地找不到运行时的提交 {commit[:10] or '（空）'}，先 git fetch")

    if use_stage_scope:
        scope = _stage_scope_info(root, graph, stage)
        if commit_ok:
            changed = _stage_diff_between_commits(root, scope, commit, "HEAD")
            if changed:
                problems.append("运行之后这些源文件又改过：" + "、".join(changed))
        local_dirty = _stage_dirty_items(root, scope, "HEAD")
        if local_dirty:
            problems.append("本地有未提交的源文件改动：" + "；".join(local_dirty))
        # 若 runinfo 记录了同 stage 的依赖哈希快照，额外校验（捕获未纳入 git 的数据依赖变动）
        saved_scope = info.get("stage_scope")
        if isinstance(saved_scope, dict) and not local_dirty and commit_ok and info.get("stage") == stage:
            old_hashes = saved_scope.get("deps_hashes")
            if isinstance(old_hashes, dict):
                drift = [
                    p for p, h in sorted(old_hashes.items())
                    if scope["deps_hashes"].get(p) != h
                ]
                if drift:
                    problems.append("运行后实验依赖内容与运行记录快照不一致：" + "、".join(drift))
    else:
        if commit_ok:
            changed = git(root, "diff", "--name-only", commit, "HEAD", "--", *sources(root, cfg)).stdout.split()
            if changed:
                problems.append("运行之后这些源文件又改过：" + "、".join(changed))
        local = git(root, "status", "--porcelain", "--", *sources(root, cfg)).stdout.strip()
        if local:
            problems.append("本地有未提交的源文件改动：" + "；".join(local.splitlines()))

    return problems, info


def accept(
    root: Path,
    stages: list[str] | str,
    run_file: str | None = None,
    force: bool = False,
    strict_repo: bool = False,
    cfg: Config | None = None,
) -> int:
    cfg = cfg or load_config(root)
    stage_list = [stages] if isinstance(stages, str) else list(stages)
    graph = DvcGraph(root)
    batch_shared = len(stage_list) > 1 and run_file is not None
    all_problems: list[str] = []
    infos: dict[str, dict] = {}

    for st in stage_list:
        probs, info = _validate_stage_accept(
            root, st, run_file, batch_shared_run=batch_shared, strict_repo=strict_repo, graph=graph, cfg=cfg
        )
        infos[st] = info
        if len(stage_list) > 1:
            all_problems.extend(f"[{st}] {p}" if not p.startswith(f"{st}:") else p for p in probs)
        else:
            all_problems.extend(probs)

    if all_problems and not force:
        print("拒绝登记：\n- " + "\n- ".join(all_problems))
        print("确认这些差异不影响结果时可加 --force，并在提交信息里写明原因。")
        return 1
    if all_problems:
        print("已用 --force 跳过以下问题：\n- " + "\n- ".join(all_problems))

    for st in stage_list:
        if infos.get(st):
            _warn_stale_outputs(root, st, infos[st], graph)

    r = run(dvc_cmd() + ["commit", "-f", *stage_list], root)
    print((r.stdout + r.stderr).strip() or f"已登记 {'、'.join(stage_list)}")
    return r.returncode


def accept_lock(
    root: Path,
    remote_lock_path: str,
    stages: list[str],
    run_file: str | None = None,
    force: bool = False,
    strict_repo: bool = False,
    cfg: Config | None = None,
) -> int:
    """校验目标 stage 后，将远端 dvc.lock 中指定 stage 条目原子合并进本地 dvc.lock。"""
    cfg = cfg or load_config(root)
    rp = Path(remote_lock_path)
    if not rp.is_absolute():
        rp = (root / rp).resolve() if (root / rp).exists() else rp.resolve()
    if not rp.is_file():
        print(f"找不到远端锁文件：{remote_lock_path}", file=sys.stderr)
        return 1
    try:
        remote_data = yaml.safe_load(rp.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as ex:
        print(f"远端锁文件解析失败：{ex}", file=sys.stderr)
        return 1
    remote_stages = remote_data.get("stages") if isinstance(remote_data, dict) else None
    if not isinstance(remote_stages, dict) or not remote_stages:
        print("远端锁文件中没有有效的 stages 条目", file=sys.stderr)
        return 1

    graph = DvcGraph(root)
    if not graph.has_dvc_yaml:
        print("本地仓库没有 dvc.yaml", file=sys.stderr)
        return 1

    target_stages = list(stages) if stages else sorted(remote_stages.keys())
    errors: list[str] = []
    for st in target_stages:
        if st not in graph.named_stages:
            errors.append(f"阶段 {st} 不在本地 dvc.yaml 中")
        if st not in remote_stages:
            errors.append(f"阶段 {st} 不在远端锁文件 {remote_lock_path} 中")
    if errors:
        print("拒绝合并锁文件：\n- " + "\n- ".join(errors), file=sys.stderr)
        return 1

    batch_shared = len(target_stages) > 1 and run_file is not None
    all_problems: list[str] = []
    for st in target_stages:
        probs, _ = _validate_stage_accept(
            root, st, run_file, batch_shared_run=batch_shared, strict_repo=strict_repo, graph=graph, cfg=cfg
        )
        r_entry = remote_stages[st]
        local_info = graph.named_stages[st]
        if isinstance(r_entry, dict):
            if str(r_entry.get("cmd") or "") != str(local_info.cmd or ""):
                probs.append(f"远端锁文件中 {st} 的 cmd 与本地 dvc.yaml 不一致")
            for ld in r_entry.get("deps") or []:
                if not isinstance(ld, dict) or not ld.get("path") or not ld.get("md5"):
                    continue
                dp = norm_rel(str(ld["path"]))
                fp = root / dp
                if fp.is_file() and file_md5(fp, str(ld.get("hash") or "md5")) != str(ld["md5"]):
                    probs.append(f"远端锁文件中 {st} 的依赖 {dp} 校验和与本地工作区不一致")
            for pf, pvals in (r_entry.get("params") or {}).items():
                if not isinstance(pvals, dict):
                    continue
                local_p = _read_param_file(root / pf)
                for pk, pv in sorted(pvals.items()):
                    try:
                        cur_pv = resolve_metric_key(local_p, pk, pf)
                    except LookupError:
                        probs.append(f"远端锁文件中 {st} 的参数 {pf}:{pk} 在本地缺失")
                        continue
                    if cur_pv != pv:
                        probs.append(f"远端锁文件中 {st} 的参数 {pf}:{pk} 与本地不一致")
        all_problems.extend(f"[{st}] {p}" if len(target_stages) > 1 else p for p in probs)

    if all_problems and not force:
        print("拒绝合并锁文件：\n- " + "\n- ".join(all_problems))
        print("确认这些差异不影响结果时可加 --force。")
        return 1
    if all_problems:
        print("已用 --force 跳过以下问题：\n- " + "\n- ".join(all_problems))

    local_lock_path = root / "dvc.lock"
    local_data: dict = {"schema": remote_data.get("schema", "2.0"), "stages": {}}
    if local_lock_path.exists():
        try:
            loaded = yaml.safe_load(local_lock_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                local_data["schema"] = loaded.get("schema", local_data["schema"])
                if isinstance(loaded.get("stages"), dict):
                    local_data["stages"] = dict(loaded["stages"])
        except (OSError, yaml.YAMLError) as ex:
            print(f"本地 dvc.lock 解析失败：{ex}", file=sys.stderr)
            return 1

    for st in target_stages:
        local_data["stages"][st] = remote_stages[st]

    dumped = yaml.safe_dump(local_data, sort_keys=False, allow_unicode=True)
    atomic_write(local_lock_path, dumped)
    print(f"已原子合并 {len(target_stages)} 个 stage 到 dvc.lock：{'、'.join(target_stages)}")
    return 0


def attest_compat(root: Path, stage: str, test_cmd: str, reason: str, cfg: Config | None = None) -> int:
    """运行回归测试通过后，对 stage 的当前 deps 哈希记录可审计的兼容豁免。"""
    cfg = cfg or load_config(root)
    if not reason.strip():
        print("必须提供 --reason 说明等价重构原因", file=sys.stderr)
        return 1
    graph = DvcGraph(root)
    if stage not in graph.named_stages:
        print(f"实验 {stage} 不在 dvc.yaml 中", file=sys.stderr)
        return 1

    print(f"正在运行验证命令：{test_cmd}")
    r = subprocess.run(test_cmd, shell=True, cwd=root, capture_output=True, text=True)
    if r.stdout.strip():
        print(r.stdout.strip())
    if r.stderr.strip():
        print(r.stderr.strip(), file=sys.stderr)
    if r.returncode != 0:
        print(f"验证命令失败（退出码 {r.returncode}），拒绝写入兼容豁免", file=sys.stderr)
        return 1

    sinfo = graph.named_stages[stage]
    deps_hashes = compute_stage_deps_hashes(root, sinfo)
    if not deps_hashes:
        print(f"实验 {stage} 没有声明任何 deps/params，无需豁免", file=sys.stderr)
        return 1

    head_r = git(root, "rev-parse", "HEAD")
    commit = head_r.stdout.strip() if head_r.returncode == 0 else ""
    att = load_attestations(root, cfg)
    att[stage] = {
        "commit": commit,
        "deps_hashes": deps_hashes,
        "test_cmd": test_cmd,
        "reason": reason.strip(),
        "attested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    att_path = root / cfg.attestations_file
    atomic_write(att_path, yaml.safe_dump(att, sort_keys=True, allow_unicode=True))
    print(f"已为 {stage} 写入回归等价豁免到 {cfg.attestations_file}（锁定 {len(deps_hashes)} 项依赖哈希）")
    return 0


# ============================================================================
# 9. 生命周期与写入原语：new、supersede、sync-values、archive-reset
# ============================================================================

def _load_state(root: Path, cfg: Config) -> dict:
    p = root / cfg.state_file
    if not p.exists():
        return {}
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, yaml.YAMLError):
        return {}


def _high_water(root: Path, claims: dict[str, Claim], cfg: Config) -> dict[str, int]:
    st = _load_state(root, cfg)
    hw_raw = st.get("high_water") if isinstance(st.get("high_water"), dict) else {}
    hw = {k: int(hw_raw.get(k, 0) or 0) for k in ("D", "C", "Q")}
    for cid in claims:
        k, num = cid.split("-", 1)
        if k in hw:
            hw[k] = max(hw[k], int(num))
    return hw


def _yaml_quote(val: str) -> str:
    escaped = str(val).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _parse_ev_args(evidence: list[str] | None) -> tuple[list[dict], str]:
    ev_items: list[dict] = []
    for raw_ev in evidence or []:
        if ":" not in raw_ev:
            ev_items.append({"stage": raw_ev.strip()})
            continue
        parts = raw_ev.split(":", 3)
        if len(parts) < 3:
            return [], f"--evidence 格式应为 STAGE 或 STAGE:METRIC_PATH:KEY:VALUE，收到：{raw_ev}"
        item: dict = {"stage": parts[0].strip(), "metric": f"{parts[1].strip()}:{parts[2].strip()}"}
        if len(parts) == 4:
            item["value"] = parts[3]
        ev_items.append(item)
    return ev_items, ""


def cmd_new(
    root: Path,
    kind: str,
    statement: str,
    scope: str = "",
    cid_opt: str | None = None,
    depends_on: list[str] | None = None,
    evidence: list[str] | None = None,
    *,
    basis: str | None = None,
    sources: list[str] | None = None,
    stages: list[str] | None = None,
    refs: list[str] | None = None,
    targets: list[str] | None = None,
    q_status: str | None = None,
    resolved_by: list[str] | None = None,
    cfg: Config | None = None,
) -> int:
    cfg = cfg or load_config(root)
    k = kind.upper()
    if k not in ("D", "C", "Q"):
        print(f"类别必须是 D / C / Q，收到：{kind}", file=sys.stderr)
        return 1
    if not statement.strip():
        print("必须提供非空 --statement", file=sys.stderr)
        return 1

    if k == "D":
        if basis not in BASES:
            print("新建 D- 必须指定 --basis external|empirical|assumed", file=sys.stderr)
            return 1
    if k == "Q":
        if not targets:
            print("新建 Q- 必须至少指定一个 --target <D-/C- 编号>", file=sys.stderr)
            return 1
        qst = (q_status or "open").strip()
        if qst not in ("open", "resolved", "residual_risk"):
            print(f"Q- 的 --status 只能是 open / resolved / residual_risk，收到：{qst}", file=sys.stderr)
            return 1

    errs: list[str] = []
    folder = root / cfg.claims_dir
    folder.mkdir(parents=True, exist_ok=True)
    claims = load_claims(root, errs, cfg)
    hw = _high_water(root, claims, cfg)
    state_hw_raw = (_load_state(root, cfg).get("high_water") or {})
    archived_hw = int(state_hw_raw.get(k, 0) or 0)

    if cid_opt:
        cid = cid_opt.strip()
        if not ID_RE.match(cid) or not cid.startswith(f"{k}-"):
            print(f"编号 {cid} 与类别 {k} 不匹配或格式非法", file=sys.stderr)
            return 1
        num = int(cid.split("-", 1)[1])
        if (folder / f"{cid}.md").exists() or cid in claims:
            print(f"编号 {cid} 已存在", file=sys.stderr)
            return 1
        if num <= archived_hw:
            print(f"编号 {cid} 小于等于历史水位 {k}-{archived_hw:03d}（编号永不复用）", file=sys.stderr)
            return 1
    else:
        cid = f"{k}-{hw[k] + 1:03d}"

    dep_items: list[dict] = []
    for raw_dep in depends_on or []:
        m_ext = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.\-]*:[DCQ]-\d{3,})(?:@([0-9a-fA-F]{7,40}))?:(.*)$", raw_dep)
        if m_ext:
            d_id, d_commit, d_why = m_ext.group(1), m_ext.group(2), m_ext.group(3).strip()
            if not d_why:
                print(f"--depends-on 缺少理由：{raw_dep}", file=sys.stderr)
                return 1
            entry = {"id": d_id, "why": d_why}
            if d_commit:
                entry["commit"] = d_commit
            dep_items.append(entry)
        else:
            if ":" not in raw_dep:
                print(f"--depends-on 格式应为 ID:理由，收到：{raw_dep}", file=sys.stderr)
                return 1
            d_id, d_why = raw_dep.split(":", 1)
            if not d_id.strip() or not d_why.strip():
                print(f"--depends-on 缺少编号或理由：{raw_dep}", file=sys.stderr)
                return 1
            dep_items.append({"id": d_id.strip(), "why": d_why.strip()})

    ev_items, ev_err = _parse_ev_args(evidence)
    if ev_err:
        print(ev_err, file=sys.stderr)
        return 1

    lines = [
        "---",
        f"id: {cid}",
    ]
    if k == "D":
        lines.append(f"basis: {basis}")
    elif k == "Q":
        lines.append(f"status: {(q_status or 'open').strip()}")
    lines.append(f"statement: {_yaml_quote(statement.strip())}")
    if scope.strip():
        lines.append(f"scope: {_yaml_quote(scope.strip())}")
    if k == "D":
        if sources:
            if len(sources) == 1:
                lines.append(f"source: {_yaml_quote(sources[0].strip())}")
            else:
                lines.append("source:")
                for s in sources:
                    lines.append(f"  - {_yaml_quote(s.strip())}")
        if stages:
            lines.append("stages:")
            for st in stages:
                lines.append(f"  - {st.strip()}")
        if refs:
            lines.append("refs:")
            for rf in refs:
                lines.append(f"  - {_yaml_quote(rf.strip())}")
    if k == "Q":
        lines.append("targets:")
        for t in targets or []:
            lines.append(f"  - {t.strip()}")
        if resolved_by:
            lines.append("resolved_by:")
            for rb in resolved_by:
                lines.append(f"  - {_yaml_quote(rb.strip())}")
    if k != "Q":
        if dep_items:
            lines.append("depends_on:")
            for d in dep_items:
                lines.append(f"  - id: {d['id']}")
                if "commit" in d:
                    lines.append(f"    commit: {_yaml_quote(d['commit'])}")
                lines.append(f"    why: {_yaml_quote(d['why'])}")
        else:
            lines.append("depends_on: []")
    if ev_items:
        lines.append("evidence:")
        for e in ev_items:
            lines.append(f"  - stage: {e['stage']}")
            if "metric" in e:
                lines.append(f"    metric: {_yaml_quote(e['metric'])}")
            if "value" in e:
                lines.append(f"    value: {_yaml_quote(str(e['value']))}")
    elif k != "Q":
        lines.append("evidence: []")
    lines += [
        f"created: {_yaml_quote(datetime.now().strftime('%Y-%m-%d'))}",
        "---",
        "",
    ]

    target = folder / f"{cid}.md"
    atomic_write(target, "\n".join(lines))
    print(f"已创建 {target.relative_to(root)}（{cid}）")
    return 0


def cmd_resolve(
    root: Path,
    qid: str,
    new_status: str,
    resolved_by: list[str] | None = None,
    evidence: list[str] | None = None,
    cfg: Config | None = None,
) -> int:
    """将 Q-nnn 质疑更新为 resolved / residual_risk / open，保证闭合依据合规。"""
    cfg = cfg or load_config(root)
    if new_status not in ("open", "resolved", "residual_risk"):
        print(f"目标状态只能是 open / resolved / residual_risk，收到：{new_status}", file=sys.stderr)
        return 1
    errs: list[str] = []
    claims = load_claims(root, errs, cfg)
    if qid not in claims or claims[qid].kind != "Q":
        print(f"找不到质疑条目 {qid}", file=sys.stderr)
        return 1
    ev_items, ev_err = _parse_ev_args(evidence)
    if ev_err:
        print(ev_err, file=sys.stderr)
        return 1
    q = claims[qid]
    merged_rb = list(dict.fromkeys((q.resolved_by or []) + [x.strip() for x in (resolved_by or []) if x.strip()]))
    merged_ev = list(q.meta.get("evidence") or []) + ev_items
    if new_status == "resolved":
        if not merged_rb and not merged_ev:
            print(f"{qid}: 标为 resolved 必须提供 --resolved-by 或 --evidence（二者满足其一即可）", file=sys.stderr)
            return 1
        q_affected = local_down(claims, qid)
        for rid in merged_rb:
            if rid == qid or rid in q_affected:
                print(
                    f"{qid}: --resolved-by 不能指向被质疑目标或其下游 {rid}（会造成自指死锁；"
                    "原地修复请直接传 --evidence 或真实修复提交哈希）",
                    file=sys.stderr,
                )
                return 1
            if rid not in claims and HEX_COMMIT_RE.fullmatch(rid) and _git_commit_exists(root, rid) is False:
                print(f"{qid}: 提交哈希「{rid}」在当前 git 仓库中不存在", file=sys.stderr)
                return 1

    text = q.path.read_text(encoding="utf-8")
    parts = split_frontmatter(text)
    if parts is None:
        print(f"{q.path} 缺少合法 YAML 头", file=sys.stderr)
        return 1
    head, body = parts
    meta = yaml.safe_load(head) or {}
    meta["status"] = new_status
    if merged_rb:
        meta["resolved_by"] = merged_rb
    if merged_ev:
        meta["evidence"] = merged_ev
    meta["updated"] = datetime.now().strftime("%Y-%m-%d")
    dumped = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).rstrip("\n")
    atomic_write(q.path, f"---\n{dumped}\n---\n{body}")
    print(f"已将 {qid} 更新为 {new_status}（{STATUS_CN[new_status]}）")
    return 0


def _update_frontmatter_field(path: Path, key: str, value_yaml: str) -> None:
    text = path.read_text(encoding="utf-8")
    parts = split_frontmatter(text)
    if parts is None:
        raise ValueError(f"{path} 缺少合法 YAML 头")
    head, body = parts
    head_lines = head.splitlines()
    key_re = re.compile(rf"^{re.escape(key)}\s*:")
    replaced = False
    new_lines: list[str] = []
    for ln in head_lines:
        if key_re.match(ln):
            new_lines.append(f"{key}: {value_yaml}")
            replaced = True
        else:
            new_lines.append(ln)
    if not replaced:
        insert_idx = 1 if new_lines and new_lines[0].startswith("id:") else len(new_lines)
        new_lines.insert(insert_idx, f"{key}: {value_yaml}")
    new_head = "\n".join(new_lines)
    parsed = yaml.safe_load(new_head)
    if not isinstance(parsed, dict) or key not in parsed:
        raise ValueError(f"更新 {path} 的 {key} 字段后 YAML 校验失败")
    atomic_write(path, f"---\n{new_head}\n---\n{body}")


def cmd_supersede(root: Path, old_id: str, new_id: str, cfg: Config | None = None) -> int:
    cfg = cfg or load_config(root)
    if old_id == new_id:
        print("旧编号与新编号不能相同", file=sys.stderr)
        return 1
    errs: list[str] = []
    claims = load_claims(root, errs, cfg)
    if old_id not in claims:
        print(f"找不到旧结论 {old_id}", file=sys.stderr)
        return 1
    if new_id not in claims:
        print(f"找不到新结论 {new_id}", file=sys.stderr)
        return 1

    _update_frontmatter_field(claims[old_id].path, "status", "superseded")
    _update_frontmatter_field(claims[new_id].path, "supersedes", old_id)
    print(f"已将 {old_id} 标记为 superseded，并在 {new_id} 写入 supersedes: {old_id}")

    down_deps = sorted(c.id for c in claims.values() if any(str(d["id"]) == old_id for d in c.deps))
    tags = paper_tags(root, cfg)
    tex_refs = tags.get(old_id, [])
    if down_deps:
        print(f"需要迁移的下游 depends_on：{'、'.join(down_deps)}")
    else:
        print("需要迁移的下游 depends_on：无")
    if tex_refs:
        print(f"需要迁移的论文标注：{'、'.join(tex_refs)}")
    else:
        print("需要迁移的论文标注：无")
    return 0


def _format_sync_value(cur) -> str:
    if isinstance(cur, bool):
        return "true" if cur else "false"
    if isinstance(cur, int):
        return str(cur)
    if isinstance(cur, float):
        return format(cur, ".12g")
    return str(cur)


def _rewrite_evidence_values(claim: Claim, updates: dict[int, str]) -> None:
    text = claim.path.read_text(encoding="utf-8")
    parts = split_frontmatter(text)
    if parts is None:
        raise ValueError(f"{claim.path} 缺少合法 YAML 头")
    head, body = parts
    head_lines = head.splitlines()

    # 定位 evidence: 列表各项的行区间
    ev_start = None
    for i, ln in enumerate(head_lines):
        if re.match(r"^evidence\s*:", ln):
            ev_start = i
            break
    applied_inplace = False
    if ev_start is not None:
        ev_end = len(head_lines)
        for j in range(ev_start + 1, len(head_lines)):
            if head_lines[j] and not head_lines[j].startswith((" ", "\t", "#")):
                ev_end = j
                break
        # 切分每个 `- ` 条目
        item_starts: list[int] = []
        for j in range(ev_start + 1, ev_end):
            if re.match(r"^\s*-\s+", head_lines[j]):
                item_starts.append(j)
        if len(item_starts) == len(claim.meta.get("evidence") or []):
            # 从后往前修改避免行号偏移
            for idx in sorted(updates.keys(), reverse=True):
                s_idx = item_starts[idx]
                e_idx = item_starts[idx + 1] if idx + 1 < len(item_starts) else ev_end
                qval = _yaml_quote(updates[idx])
                val_line_idx = None
                metric_line_idx = None
                indent = "    "
                for k in range(s_idx, e_idx):
                    m_ind = re.match(r"^(\s+)(?:-\s+)?(metric|stage)\s*:", head_lines[k])
                    if m_ind:
                        indent = m_ind.group(1) + ("  " if "-" in head_lines[k][:m_ind.start(2)] else "")
                        if m_ind.group(2) == "metric":
                            metric_line_idx = k
                    if re.match(r"^\s*value\s*:", head_lines[k]):
                        val_line_idx = k
                        m_vi = re.match(r"^(\s*)value\s*:", head_lines[k])
                        if m_vi:
                            indent = m_vi.group(1)
                        break
                if val_line_idx is not None:
                    head_lines[val_line_idx] = f"{indent}value: {qval}"
                else:
                    ins = (metric_line_idx + 1) if metric_line_idx is not None else e_idx
                    head_lines.insert(ins, f"{indent}value: {qval}")
            candidate_head = "\n".join(head_lines)
            parsed = yaml.safe_load(candidate_head)
            if isinstance(parsed, dict) and isinstance(parsed.get("evidence"), list):
                if all(str(parsed["evidence"][i].get("value")) == v for i, v in updates.items()):
                    atomic_write(claim.path, f"---\n{candidate_head}\n---\n{body}")
                    applied_inplace = True

    if not applied_inplace:
        meta = yaml.safe_load(head)
        for i, v in updates.items():
            meta["evidence"][i]["value"] = str(v)
        dumped = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).rstrip("\n")
        atomic_write(claim.path, f"---\n{dumped}\n---\n{body}")


def cmd_sync_values(root: Path, ids: list[str], apply: bool = False, cfg: Config | None = None) -> int:
    cfg = cfg or load_config(root)
    errs: list[str] = []
    claims = load_claims(root, errs, cfg)
    if errs:
        print("注意：以下文件读取失败：\n" + "\n".join(errs), file=sys.stderr)
    if ids:
        missing = [cid for cid in ids if cid not in claims]
        if missing:
            print(f"找不到结论：{'、'.join(missing)}", file=sys.stderr)
            return 1
        target_claims = [claims[cid] for cid in ids]
    else:
        target_claims = [c for c in sorted(claims.values(), key=lambda x: x.id) if c.active]

    total_changes = 0
    for c in target_claims:
        raw_ev = c.meta.get("evidence") or []
        if not isinstance(raw_ev, list):
            continue
        updates: dict[int, str] = {}
        for idx, e in enumerate(raw_ev):
            if not isinstance(e, dict) or not e.get("metric") or ":" not in str(e.get("metric")):
                continue
            metric = str(e["metric"])
            try:
                cur = metric_value(root, metric)
            except (LookupError, OSError, ValueError, yaml.YAMLError) as ex:
                print(f"跳过 {c.id}（{ex}）", file=sys.stderr)
                continue
            old_val = e.get("value")
            if old_val is not None and same_as_snapshot(cur, old_val):
                continue
            new_val = _format_sync_value(cur)
            print(f"{c.id}  {metric}: {old_val!r} -> {new_val!r}")
            updates[idx] = new_val
            total_changes += 1
        if apply and updates:
            _rewrite_evidence_values(c, updates)

    if total_changes == 0:
        print("所有结论的指标快照均与当前指标文件一致，无需更新。")
    elif apply:
        print(f"已更新 {total_changes} 处指标快照。")
    else:
        print(f"共发现 {total_changes} 处差异（预演模式，未修改文件；加 --apply 写回）。")
    return 0


def cmd_archive_reset(root: Path, dest: str, cfg: Config | None = None) -> int:
    cfg = cfg or load_config(root)
    dest_path = Path(dest) if Path(dest).is_absolute() else (root / dest)
    dest_path = dest_path.resolve()
    claims_folder = (root / cfg.claims_dir).resolve()
    if dest_path == claims_folder or claims_folder in dest_path.parents:
        print(f"归档目录不能位于 {cfg.claims_dir}/ 内部：{dest}", file=sys.stderr)
        return 1
    dest_claims = dest_path / cfg.claims_dir
    if dest_claims.exists() and any(dest_claims.iterdir()):
        print(f"归档目录已存在且非空：{dest_claims}", file=sys.stderr)
        return 1

    errs: list[str] = []
    claims = load_claims(root, errs, cfg)
    hw = _high_water(root, claims, cfg)

    dest_claims.mkdir(parents=True, exist_ok=True)
    moved_claims = 0
    for p in sorted(claims_folder.glob("*.md")):
        if p.name.startswith("_"):
            continue
        if ID_RE.match(p.stem):
            k, num = p.stem.split("-", 1)
            hw[k] = max(hw.get(k, 0), int(num))
            shutil.move(str(p), str(dest_claims / p.name))
            moved_claims += 1

    for idx_name in (INDEX_FILE, INDEX_ALL_FILE):
        src_idx = root / idx_name
        if src_idx.exists():
            shutil.move(str(src_idx), str(dest_path / idx_name))

    state = _load_state(root, cfg)
    state["high_water"] = hw
    try:
        disp_dest = str(dest_path.relative_to(root.resolve()))
    except ValueError:
        disp_dest = str(dest_path)
    state["last_archived_to"] = disp_dest
    state["last_archived_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    atomic_write(root / cfg.state_file, yaml.safe_dump(state, sort_keys=False, allow_unicode=True))

    # 重新生成干净空索引
    empty_claims: dict[str, Claim] = {}
    graph = DvcGraph(root)
    atomic_write(root / INDEX_FILE, index_head(root, empty_claims, [], [], [], graph=graph, cfg=cfg))
    atomic_write(root / INDEX_ALL_FILE, index(empty_claims, {}))
    print(f"已归档 {moved_claims} 条结论到 {disp_dest}；更新水位 D={hw['D']}、C={hw['C']}、Q={hw['Q']}，并重建空索引")
    return 0


# ============================================================================
# 10. 外部改稿 export / import（二进制安全、显式合并失败检测、自动宏监控）
# ============================================================================

def is_text_bytes(path_str: str, data: bytes) -> bool:
    if Path(path_str).suffix.lower() in BINARY_EXTENSIONS:
        return False
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def export(root: Path, out: str, tag: str | None, cfg: Config | None = None) -> int:
    cfg = cfg or load_config(root)
    paper_dir = cfg.paper_dir
    head = git(root, "rev-parse", "HEAD")
    if head.returncode != 0:
        print("当前目录不是 git 仓库，或还没有任何提交", file=sys.stderr)
        return 1
    dirty = git(root, "status", "--porcelain", "--untracked-files=no", "--", paper_dir).stdout.strip()
    if dirty:
        print(f"拒绝导出：{paper_dir}/ 有未提交改动，先提交，导出包才对得上基线：\n{dirty}", file=sys.stderr)
        return 1
    sha = head.stdout.strip()
    tag = tag or "export-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    old = git(root, "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}")
    if old.returncode == 0 and old.stdout.strip() != sha:
        print(f"拒绝导出：tag {tag} 已指向另一个提交 {old.stdout.strip()[:10]}", file=sys.stderr)
        return 1
    files = git_files(root, "ls-files", "-z", "--", paper_dir)
    if not files:
        print(f"{paper_dir}/ 下没有已提交的文件", file=sys.stderr)
        return 1
    target = Path(out).expanduser().resolve()
    if target.exists() and (target.is_file() or any(target.iterdir())):
        print(f"拒绝导出：{target} 已存在", file=sys.stderr)
        return 1
    prefix_len = len(paper_dir.rstrip("/")) + 1
    payload = {f[prefix_len:]: git_bytes(root, "show", f"{sha}:{f}") for f in files}
    payload[BASE_FILE] = (
        "# 由 claims.py export 生成。改完后整包交回，用 `uv run -p 3.13 tools/claims.py import <包>` 并回仓库；不要删这个文件。\n"
        f"commit {sha}\ntag {tag}\npaper_dir {paper_dir}\n"
        f"exported_at {datetime.now(timezone.utc).isoformat(timespec='seconds')}\n"
    ).encode()
    if target.suffix == ".zip":
        target.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
            for rel, data in sorted(payload.items()):
                z.writestr(f"{target.stem}/{rel}", data)
    else:
        for rel, data in payload.items():
            (target / rel).parent.mkdir(parents=True, exist_ok=True)
            (target / rel).write_bytes(data)
    if old.returncode != 0:
        git(root, "tag", tag, sha)
    print(f"已导出 {len(files)} 个文件到 {target}（基线 {sha[:10]}，tag {tag}）")
    return 0


def read_package(src: Path, tmp: Path) -> Path:
    if src.is_file() and src.suffix == ".zip":
        with zipfile.ZipFile(src) as z:
            for n in z.namelist():
                if n.startswith("/") or ".." in Path(n).parts:
                    raise ValueError(f"包里有不安全的路径：{n}")
            z.extractall(tmp)
        src = tmp
    if not src.is_dir():
        raise ValueError(f"{src} 既不是目录也不是 zip")
    bases = [p for p in src.rglob(BASE_FILE) if "__MACOSX" not in p.parts]
    if len(bases) > 1:
        raise ValueError(f"包里有 {len(bases)} 个 {BASE_FILE}")
    if bases:
        return bases[0].parent
    kids = [p for p in src.iterdir() if p.name not in (".DS_Store", "__MACOSX")]
    return kids[0] if len(kids) == 1 and kids[0].is_dir() else src


def is_build_junk(rel: str, present: set[str]) -> bool:
    p = Path(rel)
    if p.name in (".DS_Store", BASE_FILE) or "__MACOSX" in p.parts or p.name.endswith(BUILD_SUFFIXES):
        return True
    return p.suffix == ".pdf" and str(p.with_suffix(".tex")) in present


def extract_generated_macros(root: Path, gen_files: Iterable[str], ref: str | None = None) -> set[str]:
    """从 generated_files 自动提取 \\newcommand / \\renewcommand / \\def / \\DeclareRobustCommand 定义的宏名。"""
    macros: set[str] = set()
    patterns = (
        re.compile(r"\\(?:re)?newcommand\*?\s*\{\\([A-Za-z@]+)\}"),
        re.compile(r"\\(?:re)?newcommand\*?\s*\\([A-Za-z@]+)"),
        re.compile(r"\\(?:g|e|x)?def\s*\\([A-Za-z@]+)"),
        re.compile(r"\\DeclareRobustCommand\*?\s*\{\\([A-Za-z@]+)\}"),
    )
    for gf in gen_files:
        texts: list[str] = []
        fp = root / gf
        if fp.is_file():
            texts.append(fp.read_text(encoding="utf-8", errors="replace"))
        if ref:
            r = git(root, "show", f"{ref}:{gf}")
            if r.returncode == 0:
                texts.append(r.stdout)
        for text in texts:
            for pat in patterns:
                macros.update(pat.findall(text))
    return macros


def hunk_marks(text: str, extra_macros: set[str] | None = None) -> dict[str, Counter]:
    """一段 LaTeX 里要核对的记号：取数宏（含生成文件宏）、结论注释、引用、交叉引用、标签、数字、强弱词。"""
    body, notes = [], []
    for line in text.splitlines():
        m = COMMENT_RE.search(line)
        if m:
            body.append(line[:m.start(1) - 1])
            notes.append(m.group(1))
        else:
            body.append(line)
            notes.append("")
    b = "\n".join(body)
    macro_counter = Counter(re.findall(r"\\claimval\{([^}]*)\}", b))
    extra_pat = None
    if extra_macros:
        alts = "|".join(re.escape(name) for name in sorted(extra_macros, key=lambda s: (-len(s), s)))
        extra_pat = re.compile(rf"\\({alts})(?![A-Za-z@])")
        for mname in extra_pat.findall(b):
            macro_counter[f"\\{mname}"] += 1

    marks = {
        "取数宏": macro_counter,
        "结论注释": Counter(TAG_RE.findall(" ".join(notes))),
        "引用": Counter(
            k.strip()
            for g in re.findall(r"\\cite\w*\*?(?:\[[^\]]*\])*\{([^}]*)\}", b)
            for k in g.split(",")
            if k.strip()
        ),
        "交叉引用": Counter(re.findall(r"\\(?:eq|auto|c|C|page|name)?ref\{([^}]*)\}", b)),
        "标签": Counter(re.findall(r"\\label\{([^}]*)\}", b)),
    }
    plain = re.sub(
        r"\\claimval\{[^}]*\}|\\\\\[[^\]]*\]|\\(?:label|[a-zA-Z]*ref|cite\w*\*?|input|include|"
        r"includegraphics|bibitem|usepackage|documentclass|[hv]space\*?|setlength|addtolength|"
        r"resizebox|scalebox|rule|begin|end|multicolumn|multirow|renewcommand|cmidrule|cline)"
        r"(?:\[[^\]]*\])*(?:\{[^}]*\})*",
        " ",
        b,
    )
    if extra_pat is not None:
        plain = extra_pat.sub(" ", plain)
    marks["数字"] = Counter(re.sub(r"[\s\\]", "", x) for x in NUMBER_RE.findall(plain))
    marks["强弱词"] = Counter(w.lower() for w in STRENGTH_EN.findall(plain)) + Counter(
        {z: plain.count(z) for z in STRENGTH_ZH}
    )
    return marks


def snippet(lines: list[str]) -> str:
    text = " ".join(" ".join(lines).split())
    return (text[:300] + "…" if len(text) > 300 else text) or "（无）"


def review_import(
    root: Path, base: str, head: str, paper: str, cfg: Config | None = None
) -> tuple[list[str], int, Counter]:
    cfg = cfg or load_config(root)
    gen_files = sorted(set(cfg.generated_files) | {norm_rel(x) for x in GENERATED_FILES})
    extra_macros = extract_generated_macros(root, gen_files, ref=base)

    sec: dict[str, list] = {k: [] for k in ("文件", "记号", "数字", "强弱词")}
    other: Counter = Counter()
    toks = git_files(root, "diff", "-z", "--name-status", "--no-renames", base, head, "--", paper)
    for st, f in zip(toks[0::2], toks[1::2]):
        kind = {"A": "新增", "D": "删除"}.get(st, "修改")
        if st != "M" or not f.endswith(".tex"):
            sec["文件"].append(f"- {kind} `{f}`")
        if norm_rel(f) in gen_files:
            sec["文件"].append(f"- `{f}` 由工具生成，这次的外部改动会在下次生成时被覆盖")
        if not f.endswith(".tex"):
            continue
        old = [] if st == "A" else git_bytes(root, "show", f"{base}:{f}").decode(errors="replace").splitlines()
        new = [] if st == "D" else git_bytes(root, "show", f"{head}:{f}").decode(errors="replace").splitlines()
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
            if op == "equal":
                continue
            a = hunk_marks("\n".join(old[i1:i2]), extra_macros=extra_macros)
            b = hunk_marks("\n".join(new[j1:j2]), extra_macros=extra_macros)
            diffs = {k: (a[k] - b[k], b[k] - a[k]) for k in a}
            changed = [k for k, (rm, ad) in diffs.items() if rm or ad]
            if not changed:
                other[f] += 1
                continue
            loc = f"{f}:{j1 + 1}" + (f"–{j2}" if j2 - j1 > 1 else "") if j2 > j1 else f"{f}:{j1} 之后（删除）"
            parts = []
            for k in changed:
                rm, ad = diffs[k]
                parts += [f"删{k} {'、'.join(sorted(rm.elements()))}"] if rm else []
                parts += [f"加{k} {'、'.join(sorted(ad.elements()))}"] if ad else []
            if diffs["取数宏"][0] and diffs["数字"][1]:
                parts.append("可能把取数宏换成了写死的数")
            tagged = any(a[k] or b[k] for k in ("取数宏", "结论注释"))
            where = "记号" if set(changed) - {"数字", "强弱词"} else "数字" if "数字" in changed else "强弱词"
            head_line = f"- `{loc}`" + ("（带结论标注）" if tagged and where == "强弱词" else "") + "：" + "；".join(parts)
            entry = [head_line, f"  - 原：{snippet(old[i1:i2])}", f"  - 新：{snippet(new[j1:j2])}"]
            sec[where].append((0 if tagged else 1, entry) if where == "强弱词" else entry)
    sec["强弱词"] = [e for _, e in sorted(sec["强弱词"], key=lambda x: x[0])]
    need = len(sec["记号"]) + len(sec["数字"]) + len(sec["强弱词"])
    lines: list[str] = []
    for title, key in (
        ("1. 文件", "文件"),
        ("2. 取数宏、结论注释、引用、交叉引用、标签的增删", "记号"),
        ("3. 数字的增删", "数字"),
        ("4. 强弱词的改动（带结论标注的在前）", "强弱词"),
    ):
        lines += ["", f"## {title}", ""]
        items = sec[key]
        lines += (sum(items, []) if items and isinstance(items[0], list) else items) or ["- 无"]
    lines += ["", "## 5. 其余改动（只计数）", ""]
    lines += [f"- `{f}`：{n} 处" for f, n in sorted(other.items())] or ["- 无"]
    return lines, need, other


def stage_package(root: Path, pkg: Path, sha: str, paper: str, partial: bool, wt: Path, branch: str) -> list[str]:
    r = git(root, "worktree", "add", "-q", "-b", branch, str(wt), sha)
    if r.returncode != 0:
        raise RuntimeError(f"git worktree add 失败：{(r.stderr or r.stdout).strip()}")
    prefix_len = len(paper.rstrip("/")) + 1
    tracked = {f[prefix_len:] for f in git_files(wt, "ls-files", "-z", "--", paper)}
    present = {p.relative_to(pkg).as_posix() for p in pkg.rglob("*") if p.is_file()}
    incoming = {f for f in present if not is_build_junk(f, present)}
    for f in sorted(incoming):
        data, dst = (pkg / f).read_bytes(), wt / paper / f
        if f in tracked and dst.exists():
            orig = dst.read_bytes()
            if is_text_bytes(f, data) and is_text_bytes(f, orig) and b"\r\n" in data and b"\r\n" not in orig:
                data = data.replace(b"\r\n", b"\n")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
    missing = sorted(tracked - incoming)
    if not partial:
        for f in missing:
            target = wt / paper / f
            if target.exists():
                target.unlink()
    git(wt, "add", "-A", "--", paper)
    return missing if partial else []


def finish_import(
    root: Path,
    name: str,
    sha: str,
    tag: str | None,
    branch: str,
    paper: str,
    kept: list[str],
    msg: str,
    cfg: Config | None = None,
) -> int:
    body, need, other = review_import(root, sha, branch, paper, cfg=cfg)
    mr = git(root, "merge", "--no-ff", "--no-commit", "-m", msg, branch)
    conflicts = git_files(root, "diff", "-z", "--name-only", "--diff-filter=U")
    merging = git(root, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0
    if mr.returncode != 0 and not merging and not conflicts:
        err = (mr.stderr or mr.stdout).strip()
        print(f"合并导入分支 {branch} 失败（工作区未合并）：\n{err}", file=sys.stderr)
        return mr.returncode or 1

    lines = [
        "# 外部改稿导入审查", "",
        f"- 来源：{name}",
        f"- 基线：{sha[:10]}" + (f"（tag {tag}）" if tag else "") + f"；导入分支：{branch}",
        f"- 需核对 {need} 处（第 2–4 节）；其余 {sum(other.values())} 处只计数（第 5 节）",
        "- 合并：" + (
            "有冲突，先解决：" + "、".join(f"`{f}`" for f in conflicts)
            if conflicts else "无冲突，已暂存、未提交"
        ),
    ]
    if kept:
        lines.append(
            f"- 包里没有基线文件、可能不全：基线有而包里缺的 {len(kept)} 个文件没有删除："
            + "、".join(f"`{f}`" for f in kept[:30]) + ("…" if len(kept) > 30 else "")
        )
    lines += [
        "",
        "核对：第 2、3 节逐条对照台账与结果文件；第 4 节看结论强弱是否变了，要改回还是接受由人定。"
        "看完后跑 check、编译，再 git commit（合并说明已备好）。",
    ]
    report = root / IMPORT_DIR / f"{branch.split('/', 1)[1]}.md"
    atomic_write(report, "\n".join(lines + body) + "\n")
    print(f"已导入到分支 {branch} 并合并进当前分支（未提交）；需核对 {need} 处，审查清单 {report.relative_to(root)}")
    if conflicts:
        print("有冲突：" + "、".join(conflicts))
    return 1 if conflicts else 0


def import_paper(root: Path, src: str, base_opt: str | None, note: str | None, cfg: Config | None = None) -> int:
    cfg = cfg or load_config(root)
    if (
        git(root, "status", "--porcelain", "--untracked-files=no").stdout.strip()
        or git(root, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0
    ):
        print("拒绝导入：仓库有未提交改动或未完成的合并，先提交，合并才不会混进别的改动", file=sys.stderr)
        return 1
    src_path = Path(src).expanduser().resolve()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        try:
            pkg = read_package(src_path, tmp / "pkg")
        except (ValueError, OSError, zipfile.BadZipFile) as ex:
            print(f"读不了包：{ex}", file=sys.stderr)
            return 1
        meta = {}
        if (pkg / BASE_FILE).exists():
            for line in (pkg / BASE_FILE).read_text(encoding="utf-8").splitlines():
                if line.strip() and not line.startswith("#") and " " in line:
                    k, v = line.split(" ", 1)
                    meta[k] = v.strip()
        base = base_opt or meta.get("commit")
        if not base:
            print(
                f"包里没有 {BASE_FILE}（不是用 export 导出的）：用 --base <提交或 tag> 指明它是从哪个版本改的",
                file=sys.stderr,
            )
            return 1
        r = git(root, "rev-parse", "-q", "--verify", f"{base}^{{commit}}")
        if r.returncode != 0:
            print(f"本地找不到基线 {base}，先 git fetch", file=sys.stderr)
            return 1
        sha, paper, partial = r.stdout.strip(), meta.get("paper_dir", cfg.paper_dir), not meta
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        branch, wt = f"import/{stamp}", tmp / "wt"
        msg = f"外部改稿导入：{src_path.name}（基线 {sha[:10]}，导入分支 {branch}）" + (f"\n\n{note}" if note else "")
        try:
            kept = stage_package(root, pkg, sha, paper, partial, wt, branch)
            empty = git(wt, "diff", "--cached", "--quiet").returncode == 0
            if not empty:
                cr = git(wt, "commit", "-q", "-m", msg)
                if cr.returncode != 0:
                    raise RuntimeError(f"git commit 失败：{(cr.stderr or cr.stdout).strip()}")
        except RuntimeError as ex:
            print(str(ex), file=sys.stderr)
            empty = None
        finally:
            git(root, "worktree", "remove", "--force", str(wt))
            git(root, "worktree", "prune")
        if empty is None or empty:
            git(root, "branch", "-D", branch)
            if empty:
                print("包与基线相同，没有改动")
            return 1 if empty is None else 0
    return finish_import(root, src_path.name, sha, meta.get("tag"), branch, paper, kept, msg, cfg=cfg)


# ============================================================================
# 11. 托管块 pre-commit hook 安装
# ============================================================================

def _hook_block(fast: bool = False) -> str:
    idx_args = "index --fast" if fast else "index"
    return "\n".join([
        HOOK_START,
        "# 由 claims.py hook 托管：提交前跑 check 并更新索引；修改此块外的内容会被保留。",
        '_claims_run() { if [ -n "$CLAIMS_PYTHON" ]; then "$CLAIMS_PYTHON" tools/claims.py "$@"; '
        'else uv run --quiet -p 3.13 tools/claims.py "$@"; fi; }',
        "_claims_run check || exit 1",
        f"_claims_run {idx_args} > /dev/null || exit 1",
        f'if ! git diff --quiet -- {INDEX_FILE} {INDEX_ALL_FILE} || '
        f'[ -n "$(git ls-files --others --exclude-standard -- {INDEX_FILE} {INDEX_ALL_FILE})" ]; then',
        f'  echo "索引已重新生成（{INDEX_FILE}、{INDEX_ALL_FILE}），git add 后再提交" >&2',
        "  exit 1",
        "fi",
        HOOK_END,
    ])


def hook_install(root: Path, force: bool = False, fast: bool = False) -> int:
    r = git(root, "rev-parse", "--git-path", "hooks")
    if r.returncode != 0 or not r.stdout.strip():
        print("当前目录不是 git 仓库，无法安装 pre-commit hook", file=sys.stderr)
        return 1
    raw_hooks = Path(r.stdout.strip())
    hooks_dir = raw_hooks if raw_hooks.is_absolute() else (root / raw_hooks).resolve()
    path = hooks_dir / "pre-commit"
    try:
        disp = str(path.relative_to(root.resolve()))
    except ValueError:
        rel = os.path.relpath(path, root.resolve())
        disp = str(path) if rel.startswith("..") else rel

    block = _hook_block(fast=fast)
    if path.exists():
        existing = path.read_text(encoding="utf-8", errors="replace")
        if HOOK_START in existing and HOOK_END in existing:
            s_idx = existing.index(HOOK_START)
            e_idx = existing.index(HOOK_END, s_idx) + len(HOOK_END)
            updated = existing[:s_idx] + block + existing[e_idx:]
            if not updated.endswith("\n"):
                updated += "\n"
            path.write_text(updated, encoding="utf-8")
            path.chmod(0o755)
            print(f"已更新 {disp} 的托管块（保留自定义逻辑）")
            return 0
        if not force:
            print(f"{disp} 已有别的 pre-commit hook；确认追加托管块时加 --force", file=sys.stderr)
            return 1
        base_txt = existing if existing.strip() else "#!/bin/sh\n"
        if not base_txt.endswith("\n"):
            base_txt += "\n"
        path.write_text(base_txt + "\n" + block + "\n", encoding="utf-8")
        path.chmod(0o755)
        print(f"已向 {disp} 追加托管块（保留原有 hook 内容）")
        return 0

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + block + "\n", encoding="utf-8")
    path.chmod(0o755)
    mode = "check 与 index --fast" if fast else "check 与 index"
    print(f"已安装 {disp}：提交前跑 {mode}")
    return 0


# ============================================================================
# 12. 作业队列查询 (jobs) 与等待 (wait)
# ============================================================================

def _is_valid_runinfo(info: object) -> bool:
    if not isinstance(info, dict):
        return False
    if info.get("schema") == RUNINFO_SCHEMA:
        return True
    return all(k in info for k in ("stage", "commit", "dirty"))


def _runinfo_timestamp(info: dict, path: Path) -> float:
    c_at = info.get("created_at")
    if isinstance(c_at, (int, float)):
        return float(c_at)
    s_at = info.get("started_at")
    if isinstance(s_at, str) and s_at.strip():
        try:
            return datetime.fromisoformat(s_at).timestamp()
        except ValueError:
            pass
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def remote_status(cfg: Config | None = None) -> tuple[list[dict], str]:
    cmd = cfg.jobs.effective_cmd() if cfg is not None else os.environ.get("CLAIMS_JOBS_CMD", JOBS_STATUS_CMD)
    if not cmd:
        return [], ""
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return [], "读取远端状态超时（60 s）"
    if r.returncode != 0:
        return [], f"读取远端状态失败：{(r.stderr or r.stdout).strip()[:200]}"
    out = []
    for line in r.stdout.splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(d, dict) and (d.get("task_id") or d.get("name")):
            out.append(d)
    return out, ""


def _stage_already_registered(root: Path, stage: str, info: dict, ts: float, graph: DvcGraph) -> bool:
    """判断某个 runinfo 对应的 DVC stage 是否已通过 accept 登记进当前 dvc.lock 且无依赖漂移。"""
    if stage not in graph.lock_stages or stage not in graph.named_stages:
        return False
    lock_path = root / "dvc.lock"
    if not lock_path.exists():
        return False
    try:
        lock_mtime = lock_path.stat().st_mtime
    except OSError:
        return False
    if ts and lock_mtime < ts - 0.05:
        return False
    # 校验 stage 依赖与 runinfo 记录一致（未漂移）
    saved_scope = info.get("stage_scope")
    if isinstance(saved_scope, dict) and isinstance(saved_scope.get("deps_hashes"), dict):
        cur_scope = _stage_scope_info(root, graph, stage)
        if cur_scope["deps_hashes"] != saved_scope["deps_hashes"]:
            return False
    commit = str(info.get("commit") or "")
    if commit and git(root, "cat-file", "-e", f"{commit}^{{commit}}").returncode == 0:
        cur_scope = _stage_scope_info(root, graph, stage)
        if _stage_diff_between_commits(root, cur_scope, commit, "HEAD") or _stage_dirty_items(root, cur_scope, "HEAD"):
            return False
    return True


def collect_jobs(root: Path, cfg: Config | None = None) -> tuple[dict[str, dict], str]:
    """扫描 runinfo_dir/*.json 与 work/**/run.json、results/**/run.json，严格校验 schema，取最新记录，最长前缀匹配远端状态。"""
    cfg = cfg or load_config(root)
    candidates: list[Path] = []
    ri_dir = root / cfg.runinfo_dir
    if ri_dir.is_dir():
        candidates.extend(sorted(ri_dir.glob("*.json")))
    candidates.extend(sorted(root.glob("work/**/run.json")))
    candidates.extend(sorted(root.glob("results/**/run.json")))

    local_best: dict[str, tuple[float, dict, dict]] = {}
    for p in candidates:
        try:
            info = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not _is_valid_runinfo(info):
            continue
        name = str(info.get("stage") or p.stem)
        ts = _runinfo_timestamp(info, p)
        if name in local_best and ts < local_best[name][0]:
            continue
        st: dict = {}
        st_path = p.with_name("status.json") if p.name == "run.json" else p.with_suffix(".status.json")
        if st_path.exists():
            try:
                loaded_st = json.loads(st_path.read_text(encoding="utf-8"))
                st = loaded_st if isinstance(loaded_st, dict) else {}
            except (OSError, json.JSONDecodeError):
                st = {"state": "状态文件无法解析"}
        local_best[name] = (ts, info, st)

    jobs: dict[str, dict] = {}
    for name, (ts, info, st) in local_best.items():
        jobs[name] = {
            "state": "有运行记录、无状态文件",
            "started_at": info.get("started_at") or info.get("created_at"),
            **st,
            "source": "本地",
        }

    remote, err = remote_status(cfg)
    prefix = cfg.jobs.effective_prefix()
    local_names = sorted(jobs.keys(), key=lambda n: (-len(n), n))  # 最长前缀优先匹配
    for d in remote:
        key = str(d.get("task_id") or d.get("name"))
        if prefix and not key.startswith(prefix):
            continue
        matched = next((n for n in local_names if key == n or key.startswith(n + "-")), None)
        target_key = matched or key
        jobs[target_key] = {**jobs.get(target_key, {}), **d, "source": "远端"}

    # 若对应的 DVC stage 已在 runinfo 之后登记进 dvc.lock 且无漂移，显示「已登记」
    if local_best and (root / "dvc.lock").exists():
        graph = DvcGraph(root)
        done_or_idle = set(cfg.jobs.done_states) | {"有运行记录、无状态文件"}
        for name, (ts, info, _) in local_best.items():
            cur_state = str(jobs[name].get("state") or "")
            if cur_state in done_or_idle and _stage_already_registered(root, name, info, ts, graph):
                jobs[name]["state"] = "已登记"

    return jobs, err


def fmt_time(v) -> str:
    if v in (None, ""):
        return "—"
    try:
        t = datetime.fromtimestamp(v) if isinstance(v, (int, float)) else datetime.fromisoformat(str(v)).astimezone()
        return t.strftime("%m-%d %H:%M")
    except (ValueError, OSError, OverflowError):
        return str(v)


def jobs_lines(jobs: dict[str, dict], err: str) -> list[str]:
    out = [f"注意：{err}"] if err else []
    if not jobs:
        return out + ["没有找到作业"]
    out += ["| 作业 | 状态 | 开始 | 最后更新 | 说明 | 来源 |", "|---|---|---|---|---|---|"]
    for name, j in sorted(jobs.items()):
        upd = (
            fmt_time(j["updated_at"])
            if j.get("updated_at")
            else f"租约至 {fmt_time(j['leased_until'])}"
            if j.get("leased_until")
            else "—"
        )
        prog = j.get("progress")
        if isinstance(prog, dict):
            prog = f"{prog.get('done', '?')}/{prog.get('total', '?')}"
        note = "；".join(
            x
            for x in (
                f"进度 {prog}" if prog else "",
                f"退出码 {j['exit_code']}" if j.get("exit_code") not in (None, "") else "",
                str(j.get("err_summary") or ""),
            )
            if x
        )
        out.append("| " + " | ".join([
            name, str(j.get("state") or "—"), fmt_time(j.get("started_at")), upd,
            cell(note) or "—", j["source"],
        ]) + " |")
    return out


def job_state(jobs: dict[str, dict], err: str, name: str) -> str:
    if name in jobs:
        return str(jobs[name].get("state") or "未知")
    for k in sorted(jobs.keys(), key=lambda x: (-len(x), x)):
        if k.startswith(name + "-"):
            return str(jobs[k].get("state") or "未知")
    return "读取失败" if err else "未找到"


def wait(
    root: Path,
    names: list[str],
    every: float = 30,
    timeout: float = 0,
    missing_limit: int = 3,
    cfg: Config | None = None,
) -> int:
    """等作业全部结束：状态变化时打一行；全部成功退出码 0，失败或连续未找到达上限退出码 1，超时 2。"""
    cfg = cfg or load_config(root)
    done_set = set(cfg.jobs.done_states) | {"已登记"}
    term_set = set(cfg.jobs.terminal_states) | done_set
    start, last, last_err = time.monotonic(), {}, ""
    missing_streak: dict[str, int] = {n: 0 for n in names}

    while True:
        jobs, err = collect_jobs(root, cfg)
        if err != last_err:
            print(f"{datetime.now():%m-%d %H:%M:%S} " + (err or "远端状态恢复读取"), flush=True)
            last_err = err
        cur = {n: job_state(jobs, err, n) for n in names}
        for n, s in cur.items():
            if last.get(n) != s:
                print(f"{datetime.now():%m-%d %H:%M:%S} {n}: {s}", flush=True)
            if s == "未找到":
                missing_streak[n] += 1
            elif s != "读取失败":
                missing_streak[n] = 0
        last = cur
        if all(s in term_set for s in cur.values()):
            return 0 if all(s in done_set for s in cur.values()) else 1
        if missing_limit > 0:
            stuck_missing = [n for n in names if missing_streak[n] >= missing_limit]
            if stuck_missing:
                print(
                    f"作业连续 {missing_limit} 次轮询未找到，退出等待：{'、'.join(stuck_missing)}",
                    file=sys.stderr,
                    flush=True,
                )
                return 1
        if timeout and time.monotonic() - start > timeout:
            print(f"超时：等了 {timeout:.0f} s 仍未全部结束", flush=True)
            return 2
        time.sleep(every)


# ============================================================================
# 13. CLI 入口与参数解析
# ============================================================================

def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-C", "--root", dest="root", default=None, help="仓库根目录；默认自动查找")

    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument("-C", "--root", dest="root", default=argparse.SUPPRESS, help="仓库根目录；默认自动查找")

    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("check", parents=[sub_common], help="检查格式、引用、指标键、依赖环、质疑闭合与论文禁 work/ 门禁")
    p.add_argument("--strict", action="store_true", help="严格模式：存在警告、过期、未决质疑、受质疑或待验证时返回退出码 1")

    p = sub.add_parser("trace", parents=[sub_common], help="纵向复审全景抽离：从 dvc.yaml + Python AST 自动反抽数据流、函数、常量、热点与增量 diff")
    p.add_argument("ids", nargs="*", help="目标结论/决策编号；省略时默认覆盖全部活跃 C-（或加 --paper 仅查进论文结论）")
    p.add_argument("--paper", action="store_true", help="仅抽离论文中引用的活跃结论（%%C- 或 paper: 字段）")
    p.add_argument("--summary", action="store_true", help="仅输出目标状态、覆盖汇总、常量最密集 Top-10 热点与风险质疑")
    p.add_argument("--diff", metavar="REF", default=None, help="增量复审：仅列出相对 git 提交/标签 REF 新增或改动的函数与新增常量")
    p.add_argument("--no-stale", action="store_true", help="不查过期，快")
    p.add_argument("--fast", action="store_true", help="快速过期检查")
    p.add_argument("--all-funcs", action="store_true", help="不折叠 trace_ignore_funcs/paths 中的杂役函数")
    p.add_argument("--check-figs", action="store_true", help="静态审计绘图脚本：拦截硬编码数据数组与向 results/ 写指标（发现违例退出码 1）")

    p = sub.add_parser("verify-doc", parents=[sub_common], help="确定性数值-文档反漂移校验（支持 .md/.tex/.txt/.pptx，上下文匹配+诱饵校准）")
    p.add_argument("docs", nargs="+", help="待核验的文档路径列表")
    p.add_argument("--fail-on-stale-rev", action="store_true", help="文档标注的 git_rev 落后于最新 claims/ 提交时返回退出码 1")
    p.add_argument("--json", dest="as_json", action="store_true", help="以 JSON 格式输出结果")

    p = sub.add_parser("impact", parents=[sub_common], help="列出依赖某个条目（或被某质疑影响）的全部下游")
    p.add_argument("id")
    p.add_argument("--verbose", action="store_true", help="展开全部下游与共用实验结论")
    p.add_argument("--max-depth", type=int, default=None, help="限制反向遍历最大深度")

    p = sub.add_parser("stale", parents=[sub_common], help="列出证据过期、数值已变或上游结论已改的条目")
    p.add_argument("--fast", action="store_true", help="快速模式：跳过大文件全量 DVC 哈希且不加锁")
    p.add_argument("--verbose", action="store_true", help="展开全部变更细节，不截断")

    p = sub.add_parser("index", parents=[sub_common], help=f"重新生成 {INDEX_FILE}（短页）与 {INDEX_ALL_FILE}（全表）")
    p.add_argument("--no-stale", action="store_true", help="不查过期，快")
    p.add_argument("--fast", action="store_true", help="快速过期检查（适合 pre-commit）")

    p = sub.add_parser("show", parents=[sub_common], help="单条目的状态、依据、质疑、依赖、证据、下游与论文位置")
    p.add_argument("id")
    p.add_argument("--no-stale", action="store_true", help="不查过期，快")
    p.add_argument("--fast", action="store_true", help="快速过期检查")

    p = sub.add_parser("ls", parents=[sub_common], help="按状态、类别、实验、文字筛选条目，每条一行")
    p.add_argument("--status", help="已支撑 / 有条件支撑 / 受质疑 / 待验证 / 决策 / 暂定假设 / 未决质疑 / 已解决 / 残余风险 / 已撤回 / 已被替代（或英文）")
    p.add_argument("--kind", choices=["D", "C", "Q", "d", "c", "q"])
    p.add_argument("--stage", help="证据或 stages 挂在这个实验上的")
    p.add_argument("--text", help="陈述里含这段文字的")
    p.add_argument("--no-stale", action="store_true", help="不查过期，快")
    p.add_argument("--fast", action="store_true", help="快速过期检查")

    p = sub.add_parser("recent", parents=[sub_common], help="只读列出最近提交改过的有效条目")
    p.add_argument("-n", type=int, default=RECENT_COMMITS, help=f"查看最近多少个提交，默认 {RECENT_COMMITS}")

    p = sub.add_parser("new", parents=[sub_common], help="按水位自动分配编号并创建合法 D-/C-/Q- 条目")
    p.add_argument("--kind", required=True, choices=["D", "C", "Q", "d", "c", "q"])
    p.add_argument("--statement", required=True)
    p.add_argument("--scope", default="")
    p.add_argument("--id", dest="cid", default=None, help="手动指定编号（仍受历史水位保护）")
    p.add_argument("--basis", choices=list(BASES), default=None, help="D- 必填依据：external / empirical / assumed")
    p.add_argument("--source", action="append", default=[], help="D- 外部来源（文献 DOI / 教材 / 标准，可重复）")
    p.add_argument("--stage", action="append", default=[], help="D- 覆盖的 dvc.yaml stage 名称（供 trace 对账，可重复）")
    p.add_argument("--ref", action="append", default=[], help="D- 覆盖的代码锚点（文件 或 文件::函数，供 trace 对账，可重复）")
    p.add_argument("--target", action="append", default=[], help="Q- 必填受质疑目标编号（可重复）")
    p.add_argument("--status", dest="q_status", choices=["open", "resolved", "residual_risk"], default=None, help="Q- 初始状态，默认 open")
    p.add_argument("--resolved-by", action="append", default=[], help="Q- 解决依据（新条目编号或提交哈希，可重复）")
    p.add_argument("--depends-on", action="append", default=[], help="依赖项，格式 ID:理由（可重复）")
    p.add_argument("--evidence", action="append", default=[], help="证据项，格式 STAGE 或 STAGE:METRIC:KEY:VALUE（可重复）")

    p = sub.add_parser("resolve", parents=[sub_common], help="更新 Q- 质疑状态（resolved / residual_risk / open）")
    p.add_argument("id", help="质疑编号，如 Q-001")
    p.add_argument("--status", required=True, choices=["open", "resolved", "residual_risk"])
    p.add_argument("--resolved-by", action="append", default=[], help="解决依据（新条目编号或提交哈希，可重复）")
    p.add_argument("--evidence", action="append", default=[], help="反驳或修复验证证据，格式 STAGE 或 STAGE:METRIC:KEY:VALUE")

    p = sub.add_parser("supersede", parents=[sub_common], help="将旧结论标为 superseded 并在新结论写入 supersedes")
    p.add_argument("old_id")
    p.add_argument("new_id")

    p = sub.add_parser("sync-values", parents=[sub_common], help="对照当前指标文件同步结论快照值（默认只预演）")
    p.add_argument("ids", nargs="*")
    p.add_argument("--apply", action="store_true", help="写回结论文件（自动加引号）")

    p = sub.add_parser("archive-reset", parents=[sub_common], help="归档全部结论并记录历史水位，重建空索引")
    p.add_argument("dest", help="归档目标目录")

    p = sub.add_parser("runinfo", parents=[sub_common], help="远端作业开始时写运行记录")
    p.add_argument("stage")
    p.add_argument("--out", default=None, help="输出路径，默认 <runinfo_dir>/<slug>.json")

    p = sub.add_parser("accept", parents=[sub_common], help="核对运行记录后登记远端结果（支持多 stage 批登记）")
    p.add_argument("stages", nargs="+")
    p.add_argument("--run", default=None, help="运行记录路径，默认自动查找")
    p.add_argument("--force", action="store_true")
    p.add_argument("--strict-repo", action="store_true", help="要求整个 source_paths 均干净")

    p = sub.add_parser("accept-lock", parents=[sub_common], help="校验后原子合并远端 dvc.lock 的指定 stage 条目")
    p.add_argument("remote_lock", help="远端 dvc.lock 文件路径")
    p.add_argument("stages", nargs="*", help="要合并的 stage 名称，省略则合并远端锁中的全部 stage")
    p.add_argument("--run", default=None, help="运行记录路径")
    p.add_argument("--force", action="store_true")
    p.add_argument("--strict-repo", action="store_true")

    p = sub.add_parser("attest-compat", parents=[sub_common], help="回归测试通过后对 stage 的 deps 写入可审计等价豁免")
    p.add_argument("stage")
    p.add_argument("--test-cmd", required=True, help="回归验证命令（退出码 0 才允许写入）")
    p.add_argument("--reason", required=True, help="重构等价原因")

    p = sub.add_parser("hook", parents=[sub_common], help="安装/更新托管块 git pre-commit hook")
    p.add_argument("--force", action="store_true", help="向已有非托管 hook 追加托管块（不覆盖原内容）")
    p.add_argument("--fast", action="store_true", help="hook 中使用 index --fast")

    sub.add_parser("jobs", parents=[sub_common], help="列出作业状态（本地运行记录 + 远端状态）")

    p = sub.add_parser("wait", parents=[sub_common], help="等作业结束，只在状态变化时打一行；请用后台方式运行")
    p.add_argument("names", nargs="+")
    p.add_argument("--every", type=float, default=30, help="隔多少秒读一次，默认 30")
    p.add_argument("--timeout", type=float, default=0, help="最多等多少秒，0 表示不限")
    p.add_argument("--missing-limit", type=int, default=3, help="连续未找到多少次后退出（代码 1），0 表示不限")

    p = sub.add_parser("export", parents=[sub_common], help=f"把 {PAPER_DIR}/ 打包交给外部修改，记下基线提交并打 tag")
    p.add_argument("out", help="输出路径：以 .zip 结尾打成 zip，否则写成目录")
    p.add_argument("--tag", help="基线 tag，默认 export-<时间>")

    p = sub.add_parser("import", parents=[sub_common], help="把外部改过的包按基线三方合并回来，并写改动审查清单")
    p.add_argument("src", help="改过的包：export 导出的 zip 或目录")
    p.add_argument("--base", help=f"包里没有 {BASE_FILE} 时，指明它是从哪个提交或 tag 改的")
    p.add_argument("--note", help="写进合并说明")

    return ap


def _run_main(argv: list[str] | None = None) -> int:
    ap = _build_parser()
    a = ap.parse_args(argv)
    root = Path(a.root).resolve() if a.root else find_root()
    cfg_warnings: list[str] = []
    cfg = load_config(root, cfg_warnings)

    if a.cmd == "hook":
        return hook_install(root, a.force, a.fast)
    if a.cmd == "jobs":
        print("\n".join(jobs_lines(*collect_jobs(root, cfg))))
        return 0
    if a.cmd == "wait":
        return wait(root, a.names, a.every, a.timeout, a.missing_limit, cfg=cfg)
    if a.cmd == "export":
        return export(root, a.out, a.tag, cfg=cfg)
    if a.cmd == "import":
        return import_paper(root, a.src, a.base, a.note, cfg=cfg)
    if a.cmd == "runinfo":
        return runinfo(root, a.stage, a.out, cfg=cfg)
    if a.cmd == "accept":
        return accept(root, a.stages, a.run, a.force, a.strict_repo, cfg=cfg)
    if a.cmd == "accept-lock":
        return accept_lock(root, a.remote_lock, a.stages, a.run, a.force, a.strict_repo, cfg=cfg)
    if a.cmd == "attest-compat":
        return attest_compat(root, a.stage, a.test_cmd, a.reason, cfg=cfg)
    if a.cmd == "new":
        return cmd_new(
            root, a.kind, a.statement, a.scope, a.cid, a.depends_on, a.evidence,
            basis=a.basis, sources=a.source, stages=a.stage, refs=a.ref,
            targets=a.target, q_status=a.q_status, resolved_by=a.resolved_by, cfg=cfg,
        )
    if a.cmd == "resolve":
        return cmd_resolve(root, a.id, a.status, a.resolved_by, a.evidence, cfg=cfg)
    if a.cmd == "supersede":
        return cmd_supersede(root, a.old_id, a.new_id, cfg=cfg)
    if a.cmd == "sync-values":
        return cmd_sync_values(root, a.ids, a.apply, cfg=cfg)
    if a.cmd == "archive-reset":
        return cmd_archive_reset(root, a.dest, cfg=cfg)

    errors: list[str] = []
    warnings: list[str] = list(cfg_warnings)
    claims = load_claims(root, errors, cfg)

    if a.cmd == "recent":
        rec = recent_claims(root, claims, limit=a.n, cfg=cfg)
        if not rec:
            print("最近没有改动的有效结论。")
            return 0
        for cid in rec:
            c = claims[cid]
            print(f"{cid}  {c.statement[:80]}")
        return 0

    tags = paper_tags(root, cfg)
    fast_flag = bool(getattr(a, "fast", False))
    verbose_flag = bool(getattr(a, "verbose", False))
    with_stale_flag = a.cmd in ("show", "ls", "index", "trace") and not getattr(a, "no_stale", False)
    br = Bridge(root, claims, with_stale=with_stale_flag, cfg=cfg, fast=fast_flag, verbose=verbose_flag)

    if a.cmd in ("impact", "stale", "trace") and errors:
        print("注意：以下文件读取失败，结果可能不全：\n" + "\n".join(errors), file=sys.stderr)
    if a.cmd in ("show", "impact") and a.id not in claims:
        print(f"找不到 {a.id}", file=sys.stderr)
        return 1

    if a.cmd == "verify-doc":
        rep, rc = verify_doc(root, claims, a.docs, cfg=cfg, fail_on_stale_rev=a.fail_on_stale_rev)
        if a.as_json:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        else:
            print(format_verify_doc(rep))
        return rc

    if a.cmd == "trace":
        if a.ids:
            missing = [x for x in a.ids if x not in claims]
            if missing:
                print(f"找不到：{'、'.join(missing)}", file=sys.stderr)
                return 1
            seed_ids = list(a.ids)
        elif a.paper:
            seed_ids = sorted(
                c.id for c in claims.values() if c.active and c.kind != "Q" and anchors(c, tags)
            )
            if not seed_ids:
                print("没有找到论文中引用的活跃结论。")
                return 0
        else:
            seed_ids = sorted(c.id for c in claims.values() if c.active and c.kind == "C")
            if not seed_ids:
                print("没有活跃的 C- 结论可供纵向抽离。")
                return 0
        if a.diff:
            exists = _git_commit_exists(root, a.diff)
            if exists is None:
                print("--diff 需要在 git 仓库内使用", file=sys.stderr)
                return 1
            if not exists:
                print(f"--diff 指定的 git 提交/标签不存在：{a.diff}", file=sys.stderr)
                return 1
        closure = local_dep_closure(claims, seed_ids)
        st_obj = br.status(closure)
        for cid in sorted(closure):
            st_obj.get(cid)
        graph = DvcGraph(root)
        fig_viols: list[str] = []
        rows = trace(
            root, claims, tags, seed_ids, cfg=cfg, graph=graph, br=br,
            all_funcs=a.all_funcs, summary_only=a.summary, diff_ref=a.diff,
            check_figs=a.check_figs, fig_violations_out=fig_viols,
        )
        print("\n".join(rows))
        return 1 if (a.check_figs and fig_viols) else 0

    if a.cmd == "impact":
        compute_status(claims, None, br.ext, br.ext_detail)
        out = impact(claims, tags, a.id, verbose=verbose_flag, max_depth=a.max_depth)
        far = br.impact_down(local_down(claims, a.id))
        if far:
            out += ["", "# 其他仓库的下游（沿 claims/_links.yaml 的 downstreams）", ""] + far
        print("\n".join(out))
        return 0

    if a.cmd == "stale":
        found = stale(root, claims, cfg=cfg, fast=fast_flag, verbose=verbose_flag) + br.ext_stale()
        print("\n".join(found) if found else "所有证据都是最新的，数值与论文快照一致，上游结论未变。")
        return 1 if found else 0

    if a.cmd == "show":
        closure = local_dep_closure(claims, {a.id})
        st_obj = br.status(closure)
        for cid in sorted(closure):
            st_obj.get(cid)
        rows = show(claims, tags, a.id, br)
        print("\n".join(rows))
        return 0

    if a.cmd == "ls":
        st_obj = br.status()
        for cid in sorted(claims):
            st_obj.get(cid)
        rows = ls(claims, a.status, a.kind, a.stage, a.text)
        print("\n".join(rows) if rows else "没有符合条件的结论")
        return 0

    # check / index
    graph = DvcGraph(root)
    check(root, claims, tags, dvc_stages(root, errors, graph), errors, warnings, cfg=cfg, graph=graph)
    br.check(errors, warnings)

    if a.cmd == "check":
        def _cat_msg(msg: str) -> str:
            if "研究契约" in msg:
                return "研究契约"
            if any(k in msg for k in ("上游", "下游", "_links.yaml", "commit")):
                return "跨仓桥接"
            if any(k in msg for k in ("论文", "探索路径", "excluded_paths")):
                return "论文门禁"
            if any(k in msg for k in ("质疑", "targets", "resolved_by", "Q-")):
                return "质疑/反证"
            if any(k in msg for k in ("basis", "source")):
                return "决策依据"
            if any(k in msg for k in (".dvcignore", "聚合", "超过阈值", "未声明在实验")):
                return "DVC卫生"
            if any(k in msg for k in ("实验", "指标", "metric", "dvc.yaml", "value")):
                return "实验/指标"
            if any(k in msg for k in ("依赖", "成环", "supersedes", "superseded")):
                return "依赖/关系"
            return "格式/字段"

        for x in errors:
            print(f"错误：{x}")
        for x in warnings:
            print(f"警告：{x}")
        if errors:
            ec = Counter(_cat_msg(x) for x in errors)
            print("错误分类：" + "、".join(f"{k} {v}" for k, v in sorted(ec.items())))
        if warnings:
            wc = Counter(_cat_msg(x) for x in warnings)
            print("警告分类：" + "、".join(f"{k} {v}" for k, v in sorted(wc.items())))
        nd = sum(1 for c in claims.values() if c.kind == "D" and c.active)
        nc = sum(1 for c in claims.values() if c.kind == "C" and c.active)
        nq = sum(1 for c in claims.values() if c.kind == "Q" and c.active)
        extra_cov = ""
        if graph.has_dvc_yaml or graph.lock_stages:
            cov, total_locked = dvc_coverage(claims, graph)
            extra_cov = f"；DVC 覆盖: 已引用 {cov} / 已锁定 {total_locked} 个 stage"
        strict_fail = False
        if a.strict:
            br_strict = Bridge(root, claims, with_stale=True, cfg=cfg)
            st_found = (br_strict.ensure_stale_for() or []) + br_strict.ext_stale()
            st_obj = br_strict.status()
            for cid in sorted(claims):
                st_obj.get(cid)
            pending_c = [
                c.id for c in sorted(claims.values(), key=lambda x: x.id)
                if c.kind != "Q" and c.computed and c.computed[0] == "proposed"
            ]
            challenged_c = [
                c.id for c in sorted(claims.values(), key=lambda x: x.id)
                if c.kind != "Q" and c.computed and c.computed[0] == "challenged"
            ]
            open_qs = [
                c.id for c in sorted(claims.values(), key=lambda x: x.id)
                if c.kind == "Q" and c.active and c.computed and c.computed[0] == "open"
            ]
            for sf in st_found:
                print(f"过期：{sf}")
            if open_qs:
                print(f"未决质疑：{'、'.join(open_qs)}")
            if challenged_c:
                print(f"受质疑：{'、'.join(challenged_c)}")
            if pending_c:
                print(f"待验证：{'、'.join(pending_c)}")
            strict_fail = bool(warnings or st_found or pending_c or challenged_c or open_qs)
        print(f"共 {len(claims)} 条（决策 {nd}、结论 {nc}、质疑 {nq}）；错误 {len(errors)} 个，警告 {len(warnings)} 个{extra_cov}")
        return 1 if (errors or strict_fail) else 0

    # index
    found = br.ensure_stale_for()
    st_obj = br.status()
    for cid in sorted(claims):
        st_obj.get(cid)
    if found is not None:
        found = list(found) + br.ext_stale()
    atomic_write(root / INDEX_FILE, index_head(root, claims, errors, warnings, found, graph=graph, fast=fast_flag, cfg=cfg))
    atomic_write(root / INDEX_ALL_FILE, index(claims, paper_sections(root, cfg)))
    pending = sum(1 for c in claims.values() if c.kind != "Q" and c.computed and c.computed[0] == "proposed")
    challenged = sum(1 for c in claims.values() if c.kind != "Q" and c.computed and c.computed[0] == "challenged")
    open_q_cnt = sum(1 for c in claims.values() if c.kind == "Q" and c.active and c.computed and c.computed[0] == "open")
    print(
        f"已更新 {INDEX_FILE}、{INDEX_ALL_FILE}：{len(claims)} 条，"
        f"待处理 {len(errors) + len(warnings) + len(found or []) + open_q_cnt} 项，"
        f"受质疑 {challenged} 条，待验证 {pending} 条"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return _run_main(argv)
    except DvcLockError as ex:
        print(
            f"DVC 锁冲突（已重试 {len(DVC_LOCK_BACKOFFS)} 次仍无法获取锁）：{ex}\n"
            "请等待正在运行的 DVC 进程结束后重试，或加 --fast / --no-stale。",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
