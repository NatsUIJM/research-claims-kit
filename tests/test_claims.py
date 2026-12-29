"""端到端测试：在临时目录建一个 git + DVC 小仓库，逐个检查 claims.py 的命令。

运行（在工具包根目录）：
  PYTHONDONTWRITEBYTECODE=1 uv run -p 3.13 --with pytest --with pyyaml --with "dvc==3.67.1" pytest -q -p no:cacheprovider tests/
"""
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

os.environ["DVC_NO_ANALYTICS"] = "1"
KIT = Path(__file__).resolve().parents[1]
SCRIPT = KIT / "template" / "tools" / "claims.py"
sys.dont_write_bytecode = True  # 不在 template/ 里留下 __pycache__
_spec = importlib.util.spec_from_file_location("claims", SCRIPT)
claims_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(claims_mod)
DVC = [sys.executable, "-m", "dvc"]

PREP = ('import json, os\nos.makedirs("results/prep", exist_ok=True)\n'
        'json.dump({"scale": 1.0}, open("results/prep/out.json", "w"))\n')
EXP = ('import json, os\ns = json.load(open("results/prep/out.json"))["scale"]\n'
       'os.makedirs("results/exp14", exist_ok=True)\n'
       'json.dump({"summary": {"median_ratio": round(0.82 * s, 4)}}, open("results/exp14/metrics.json", "w"))\n')
PAPER = "方法 A 更快。 %C-012\n见表 3。 % C-015 C-020\n转义的 50\\% 不是注释 C-999\n"


def sh(cmd, cwd):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, f"{cmd} 失败：{r.stdout}{r.stderr}"
    return r


def claims(repo, *args):
    return subprocess.run([sys.executable, str(repo / "tools" / "claims.py"), *args],
                          cwd=repo, capture_output=True, text=True)


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def claim(repo, cid, status="supported", deps=(), stage=None, value=None, extra=""):
    dep_yaml = "".join(f"\n  - id: {d}\n    why: 测试依赖" for d in deps) or " []"
    ev = (f"\n  - stage: {stage}\n    metric: results/{stage}/metrics.json:summary.median_ratio"
          f"\n    value: \"{value}\"") if stage else " []"
    write(repo / "claims" / f"{cid}.md",
          f"---\nid: {cid}\nstatus: {status}\nstatement: {cid} 的陈述\nscope: case39\n"
          f"depends_on:{dep_yaml}\nevidence:{ev}\n{extra}---\n理由。\n")


def decision(repo, cid, basis="external", source="DOI:10.0000/test", deps=(), stage=None, value=None, scope="case39", extra=""):
    dep_yaml = "".join(f"\n  - id: {d}\n    why: 测试依赖" for d in deps) or " []"
    ev = (f"\n  - stage: {stage}\n    metric: results/{stage}/metrics.json:summary.median_ratio"
          f"\n    value: \"{value}\"") if stage else " []"
    src_line = f'source: "{source}"\n' if source else ""
    scope_line = f"scope: {scope}\n" if scope else ""
    write(repo / "claims" / f"{cid}.md",
          f"---\nid: {cid}\nbasis: {basis}\nstatement: {cid} 的陈述\n{scope_line}{src_line}"
          f"depends_on:{dep_yaml}\nevidence:{ev}\n{extra}---\n理由。\n")


def question(repo, cid, targets, status="open", resolved_by=(), stage=None, value=None, extra=""):
    t_yaml = "".join(f"\n  - {t}" for t in targets)
    rb_yaml = ("\nresolved_by:" + "".join(f'\n  - "{r}"' for r in resolved_by)) if resolved_by else ""
    ev = (f"\n  - stage: {stage}\n    metric: results/{stage}/metrics.json:summary.median_ratio"
          f"\n    value: \"{value}\"") if stage else " []"
    write(repo / "claims" / f"{cid}.md",
          f"---\nid: {cid}\nstatus: {status}\nstatement: {cid} 的质疑\ntargets:{t_yaml}{rb_yaml}\n"
          f"evidence:{ev}\n{extra}---\n核查原因。\n")


def set_status(repo, cid, status):
    p = repo / "claims" / f"{cid}.md"
    p.write_text(p.read_text(encoding="utf-8").replace("status: supported", f"status: {status}"), encoding="utf-8")


def edit(path: Path, old: str, new: str):
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def digest(folder: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            h.update(p.name.encode() + p.read_bytes())
    return h.hexdigest()


@pytest.fixture(scope="session")
def _base_repo(tmp_path_factory):
    """会话级基准仓库模板（只跑一次 dvc init / stage add / repro，测试时快速拷贝隔离）。"""
    r = tmp_path_factory.mktemp("base") / "paper-repo"
    (r / "tools").mkdir(parents=True)
    shutil.copy(SCRIPT, r / "tools" / "claims.py")
    sh(["git", "init", "-q"], r)
    sh(["git", "config", "user.email", "t@t"], r)
    sh(["git", "config", "user.name", "t"], r)
    sh(["git", "config", "core.fsmonitor", "false"], r)
    sh(DVC + ["init", "-q"], r)
    write(r / "code/prep.py", PREP)
    write(r / "code/exp.py", EXP)
    sh(DVC + ["stage", "add", "-q", "-n", "prep", "-d", "code/prep.py",
              "-o", "results/prep/out.json", "python3 code/prep.py"], r)
    sh(DVC + ["stage", "add", "-q", "-n", "exp14", "-d", "code/exp.py", "-d", "results/prep/out.json",
              "-M", "results/exp14/metrics.json", "python3 code/exp.py"], r)
    sh(DVC + ["repro", "-q"], r)
    decision(r, "D-001", basis="external", source="DOI:10.0000/test")
    claim(r, "C-009", deps=["D-001"], stage="exp14", value="0.82")
    claim(r, "C-012", deps=["C-009"])
    claim(r, "C-015", deps=["C-012"])
    claim(r, "C-020", stage="exp14", value="0.82")
    write(r / "paper/main.tex", PAPER)
    sh(["git", "add", "-A"], r)
    sh(["git", "commit", "-qm", "init"], r)
    return r


@pytest.fixture
def repo(tmp_path, _base_repo):
    r = tmp_path / "paper-repo"
    shutil.copytree(_base_repo, r, ignore=shutil.ignore_patterns("tmp", "fsmonitor--daemon.ipc"))
    return r


def test_check_clean(repo):
    r = claims(repo, "check")
    assert r.returncode == 0, r.stdout
    assert "错误 0 个，警告 0 个" in r.stdout, r.stdout


def test_check_reports_errors(repo):
    claim(repo, "C-030", deps=["C-404"])
    claim(repo, "C-031", deps=["C-032"])
    claim(repo, "C-032", deps=["C-031"])
    claim(repo, "C-033", status="done")
    claim(repo, "C-034", stage="exp99", value="1")
    claim(repo, "C-035", status="superseded")
    write(repo / "claims/C-036.md", "---\nid: C-036\nstatus: proposed\nstatement: x\n"
          "depends_on:\n  - id: C-009\nevidence: []\n---\n")
    write(repo / "paper/extra.tex", "引用不存在的结论 %C-777\n")
    r = claims(repo, "check")
    assert r.returncode == 1
    for s in ["C-030: 依赖的 C-404 不存在", "依赖成环：C-031 → C-032 → C-031", "C-033: status「done」",
              "C-034: 实验 exp99 不在 dvc.yaml 中", "C-035: 标为 superseded", "C-036 → C-009: 依赖缺少 why",
              "paper/extra.tex:1 标注的 C-777 不存在"]:
        assert s in r.stdout, (s, r.stdout)
    assert "C-999" not in r.stdout  # \% 后面不是注释


def test_retracted_upstream_and_paper_warnings(repo):
    set_status(repo, "C-012", "retracted")
    out = claims(repo, "check").stdout
    assert "C-015 依赖的 C-012 已撤回，这条依赖需要复核" in out, out
    assert "论文 paper/main.tex:1 仍在引用已撤回的 C-012" in out, out


def test_impact_lists_downstream_and_changes_nothing(repo):
    before = digest(repo / "claims")
    r = claims(repo, "impact", "C-009")
    assert r.returncode == 0, r.stderr
    down, shared = r.stdout.split("## 引用了同一实验的结论")
    assert "C-012 → C-009" in down and "C-015 → C-012 → C-009" in down
    assert "论文位置：paper/main.tex:1" in down and "论文位置：paper/main.tex:2" in down
    assert "D-001" not in r.stdout  # 上游不出现
    assert "C-020" in shared and "C-020" not in down
    assert digest(repo / "claims") == before


def test_supersedes_does_not_propagate(repo):
    claim(repo, "C-021", deps=["D-001"], stage="exp14", value="0.82", extra="supersedes: C-009\n")
    set_status(repo, "C-009", "superseded")
    out = claims(repo, "impact", "C-009").stdout
    assert "C-021" not in out.split("## 引用了同一实验的结论")[0]  # 新版本不算下游
    chk = claims(repo, "check").stdout
    assert "C-012 依赖的 C-009 已被替代（新版本 C-021），这条依赖需要复核" in chk, chk


def test_stale_finds_upstream_change_then_value_change(repo):
    r = claims(repo, "stale")
    assert r.returncode == 0, r.stdout + r.stderr
    edit(repo / "code/prep.py", '"scale": 1.0', '"scale": 1.1')
    r = claims(repo, "stale")
    assert r.returncode == 1
    assert "C-009 的证据 exp14 已过期：prep（code/prep.py modified）" in r.stdout, r.stdout
    sh(DVC + ["repro", "-q"], repo)
    r = claims(repo, "stale")
    assert "已过期" not in r.stdout, r.stdout
    assert "C-009 的数值已变：results/exp14/metrics.json:summary.median_ratio 论文写 0.82，当前 0.902" in r.stdout


@pytest.mark.parametrize("current,snapshot,same", [
    (0.8249, "0.82", True), (0.826, "0.82", False), (0.8204, "0.820", True), (0.8206, "0.820", False),
    (0.0012, "1.2e-3", True), (30, "30", True), (31, "30", False), ("ok", "ok", True), (0.82, 0.82, True),
])
def test_same_as_snapshot(current, snapshot, same):
    assert claims_mod.same_as_snapshot(current, snapshot) is same


def test_describe_changes_flattens_params():
    changed = {"exp14": [{"changed deps": {"params.yaml": {"env.solver": "modified"}}}, "changed command"]}
    assert claims_mod.describe_changes(changed) == "exp14（params.yaml:env.solver modified；changed command）"


def remote_run(repo):
    """模拟远端作业：先写运行记录，再产出结果。"""
    for stage in ("prep", "exp14"):
        r = claims(repo, "runinfo", stage, "--out", f"results/{stage}/run.json")
        assert r.returncode == 0, r.stderr
    sh(["python3", "code/prep.py"], repo)
    sh(["python3", "code/exp.py"], repo)


def test_accept_registers_clean_remote_run(repo):
    edit(repo / "code/prep.py", '"scale": 1.0', '"scale": 1.1')
    sh(["git", "commit", "-qam", "[C-009] 改缩放"], repo)
    remote_run(repo)
    for stage in ("prep", "exp14"):
        r = claims(repo, "accept", stage)
        assert r.returncode == 0, r.stdout
    assert json.loads(sh(DVC + ["status", "--json"], repo).stdout or "{}") == {}


def test_accept_refuses_when_code_changed_after_run(repo):
    remote_run(repo)
    edit(repo / "code/exp.py", "import json, os", "import json, os  # 运行之后又改了")
    sh(["git", "commit", "-qam", "改代码"], repo)
    r = claims(repo, "accept", "exp14")
    assert r.returncode == 1 and "运行之后这些源文件又改过：code/exp.py" in r.stdout, r.stdout
    assert claims(repo, "accept", "exp14", "--force").returncode == 0


def test_accept_refuses_dirty_or_mismatched_records(repo):
    edit(repo / "code/exp.py", "import json, os", "import json, os  # 未提交")
    remote_run(repo)  # 运行记录会标记 dirty
    r = claims(repo, "accept", "exp14")
    assert r.returncode == 1
    assert "运行时源文件有未提交改动" in r.stdout and "本地有未提交的源文件改动" in r.stdout, r.stdout
    r = claims(repo, "accept", "exp14", "--run", "results/prep/run.json")
    assert "运行记录属于 prep，不是 exp14" in r.stdout
    r = claims(repo, "accept", "exp14", "--run", "results/none/run.json")
    assert r.returncode == 1 and "读不到运行记录" in r.stdout


def read_index(repo):
    return [(repo / f).read_text(encoding="utf-8") for f in ("RESEARCH.md", "RESEARCH_ALL.md")]


def test_index_is_derived_and_deterministic(repo):
    assert claims(repo, "index").returncode == 0
    head, full = read_index(repo)
    assert "决策 1 条（外部 1、实证 0、暂定假设 0）" in head and "已支撑 4、有条件支撑 0、受质疑 0、待验证 0" in head, head
    assert "| C-012 | 已支撑 | C-012 的陈述 | C-009 | — | paper/main.tex#文件头 |" in full, full
    assert "| D-001 | 外部背书 | 决策 | D-001 的陈述 | DOI:10.0000/test | — |" in full and "| C-" not in head
    edit(repo / "code/prep.py", '"scale": 1.0', '"scale": 1.1')  # 证据过期：状态跟着变，不用人改
    assert claims(repo, "index").returncode == 0
    head, full = read_index(repo)
    assert "- 过期：C-009 的证据 exp14 已过期" in head
    assert "- 待验证：C-009（证据过期或数值已变（见 stale））" in head
    assert "- 待验证：C-012（依赖的 C-009 未支撑）" in head and "- 待验证：C-015（依赖的 C-012 未支撑）" in head
    set_status(repo, "C-015", "retracted")
    claims(repo, "index", "--no-stale")
    first = read_index(repo)
    claims(repo, "index", "--no-stale")
    assert read_index(repo) == first
    assert "| C-015 |" not in first[1] and "## 已撤回或已替代\n\nC-015\n" in first[1]
    assert "仍在引用已撤回的 C-015" in first[0] and "没有检查证据是否过期" in first[0]


def test_status_is_computed_not_written(repo):
    claim(repo, "C-040")  # 写了旧的 status: supported，但没有证据也没有依赖
    write(repo / "claims/C-041.md", "---\nid: C-041\nstatement: 不写 status\ndepends_on:\n  - id: C-009\n"
          "    why: 测试\nevidence: []\n---\n")
    claim(repo, "C-042", status="proposed", deps=["C-040"])
    assert claims(repo, "check").returncode == 0
    r = claims(repo, "ls", "--status", "待验证", "--no-stale")
    assert r.stdout.split("\n")[0].startswith("C-040  待验证") and "C-042  待验证" in r.stdout, r.stdout
    assert "C-041  已支撑" in claims(repo, "ls", "--kind", "C", "--no-stale").stdout
    out = claims(repo, "show", "C-042", "--no-stale").stdout
    assert "# C-042（待验证：依赖的 C-040 未支撑）" in out and "- C-040（待验证）：测试依赖" in out, out
    for i in range(60, 71):  # 待验证太多时短页只列 10 条
        claim(repo, f"C-0{i}")
    claims(repo, "index", "--no-stale")
    head = read_index(repo)[0]
    assert head.count("- 待验证：C-") == 10 and "- 待验证：另有 3 条，用 `claims.py ls --status 待验证`" in head, head
    out = claims(repo, "show", "C-009").stdout
    assert "直接下游：C-012" in out and "论文位置：—" not in out and "exp14：results/exp14" in out, out


def test_index_locations_survive_reflow(repo):
    write(repo / "paper/sec.tex", "\\section{Method}\\label{sec:m}\n结论一。 %C-009\n\\subsection{Data}\n结论二。 %C-020\n")
    claims(repo, "index", "--no-stale")
    first = read_index(repo)[1]
    assert "paper/sec.tex#sec:m" in first and "paper/sec.tex#Data" in first, first
    edit(repo / "paper/sec.tex", "结论一。", "\n\n结论一，改了措辞。\n")
    edit(repo / "paper/main.tex", "方法 A 更快。", "\n方法 A 更快。")
    claims(repo, "index", "--no-stale")
    assert read_index(repo)[1] == first  # 行号变了，全表不变
    assert "paper/sec.tex:5" in claims(repo, "show", "C-009", "--no-stale").stdout  # 行号现查


def unzip(zpath: Path, dest: Path) -> Path:
    import zipfile
    with zipfile.ZipFile(zpath) as z:
        z.extractall(dest)
    return dest / zpath.stem


def rezip(folder: Path, zpath: Path):
    import zipfile
    with zipfile.ZipFile(zpath, "w") as z:
        for p in sorted(folder.rglob("*")):
            if p.is_file():
                z.write(p, f"{folder.name}/{p.relative_to(folder)}")


def test_export_records_base_and_tag(repo, tmp_path):
    out = tmp_path / "out" / "pkg.zip"
    r = claims(repo, "export", str(out), "--tag", "submit-v1")
    assert r.returncode == 0, r.stderr
    pkg = unzip(out, tmp_path / "x")
    head = sh(["git", "rev-parse", "HEAD"], repo).stdout.strip()
    assert (pkg / "main.tex").read_text(encoding="utf-8") == PAPER
    assert f"commit {head}" in (pkg / "CLAIMS_BASE.txt").read_text(encoding="utf-8")
    assert sh(["git", "rev-parse", "submit-v1^{commit}"], repo).stdout.strip() == head
    edit(repo / "paper/main.tex", "方法 A", "方法 B")
    r = claims(repo, "export", str(tmp_path / "pkg2.zip"))
    assert r.returncode == 1 and "有未提交改动" in r.stderr
    sh(["git", "commit", "-qam", "改稿"], repo)
    r = claims(repo, "export", str(tmp_path / "pkg3.zip"), "--tag", "submit-v1")
    assert r.returncode == 1 and "已指向另一个提交" in r.stderr


def test_import_merges_and_lists_what_to_check(repo, tmp_path):
    write(repo / "paper/intro.tex", "背景。\n\n结尾。\n")
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-qm", "加 intro"], repo)
    assert claims(repo, "export", str(tmp_path / "pkg.zip")).returncode == 0
    edit(repo / "paper/intro.tex", "结尾。", "结尾，仓库里同时改。")  # 导出之后仓库这边也改了
    sh(["git", "commit", "-qam", "仓库改 intro"], repo)
    pkg = unzip(tmp_path / "pkg.zip", tmp_path / "x")
    text = (pkg / "main.tex").read_text(encoding="utf-8")
    text = text.replace("方法 A 更快。", "方法 A 显著更快。").replace("见表 3。", "见表 4。")
    (pkg / "main.tex").write_bytes(text.replace("\n", "\r\n").encode())  # 外部编辑器存成 CRLF
    edit(pkg / "intro.tex", "背景。", "背景，润色过。")
    write(pkg / "main.aux", "x")
    write(pkg / "main.pdf", "x")
    write(pkg / "README.txt", "外部加的说明\n")
    rezip(pkg, tmp_path / "back.zip")
    r = claims(repo, "import", str(tmp_path / "back.zip"), "--note", "润色")
    assert r.returncode == 0, r.stdout + r.stderr
    main = (repo / "paper/main.tex").read_bytes().decode()
    assert "\r" not in main and "显著更快" in main and "见表 4" in main
    intro = (repo / "paper/intro.tex").read_text(encoding="utf-8")
    assert "背景，润色过。" in intro and "结尾，仓库里同时改。" in intro  # 两边的改动都在
    assert not (repo / "paper/main.aux").exists() and not (repo / "paper/main.pdf").exists()
    report = next((repo / "imports").glob("*.md")).read_text(encoding="utf-8")
    assert "新增 `paper/README.txt`" in report
    assert "`paper/main.tex:1–2`：删数字 3；加数字 4；加强弱词 显著" in report, report
    assert "`paper/intro.tex`：1 处" in report and "无冲突" in report
    sh(["git", "commit", "-q", "--no-edit"], repo)
    assert "外部改稿导入" in sh(["git", "log", "-1", "--format=%B"], repo).stdout


def test_import_reports_conflict_and_replaced_macro(repo, tmp_path):
    write(repo / "paper/num.tex", "比值为 \\claimval{C-009}。\n")
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-qm", "加取数"], repo)
    assert claims(repo, "export", str(tmp_path / "pkg")).returncode == 0  # 导出成目录
    edit(repo / "paper/main.tex", "方法 A 更快。", "方法 A 快一些。")
    sh(["git", "commit", "-qam", "仓库改同一行"], repo)
    edit(tmp_path / "pkg/main.tex", "方法 A 更快。", "方法 A 总是更快。")
    edit(tmp_path / "pkg/num.tex", "\\claimval{C-009}", "0.82")
    r = claims(repo, "import", str(tmp_path / "pkg"))
    assert r.returncode == 1 and "有冲突：paper/main.tex" in r.stdout, r.stdout
    report = next((repo / "imports").glob("*.md")).read_text(encoding="utf-8")
    assert "删取数宏 C-009；加数字 0.82；可能把取数宏换成了写死的数" in report, report
    assert "`paper/main.tex:1`（带结论标注）：加强弱词 总是" in report, report
    assert "有冲突，先解决：`paper/main.tex`" in report


def test_import_needs_base_without_base_file_and_keeps_missing(repo, tmp_path):
    write(repo / "paper/extra.tex", "附录。\n")
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-qm", "加附录"], repo)
    pkg = tmp_path / "hand"  # 别人手工拷走、缺了 extra.tex 的稿子
    write(pkg / "main.tex", PAPER.replace("方法 A", "方法 C"))
    r = claims(repo, "import", str(pkg))
    assert r.returncode == 1 and "--base" in r.stderr
    r = claims(repo, "import", str(pkg), "--base", "HEAD")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (repo / "paper/extra.tex").exists()
    report = next((repo / "imports").glob("*.md")).read_text(encoding="utf-8")
    assert "没有删除：`extra.tex`" in report, report


def test_import_unchanged_package_leaves_no_branch(repo, tmp_path):
    assert claims(repo, "export", str(tmp_path / "pkg.zip")).returncode == 0
    r = claims(repo, "import", str(tmp_path / "pkg.zip"))
    assert r.returncode == 0 and "没有改动" in r.stdout, r.stdout + r.stderr
    assert sh(["git", "branch", "--list", "import/*"], repo).stdout.strip() == ""
    assert sh(["git", "status", "--porcelain"], repo).stdout.strip() == ""


def run_env(repo, cmd, **env):
    return subprocess.run(cmd, cwd=repo, capture_output=True, text=True, env={**os.environ, **env})


def test_hook_blocks_errors_and_stale_index(repo):
    assert claims(repo, "hook").returncode == 0
    commit = ["git", "commit", "-qam", "改"]
    claim(repo, "C-050", deps=["C-404"])
    sh(["git", "add", "-A"], repo)
    r = run_env(repo, commit, CLAIMS_PYTHON=sys.executable)
    assert r.returncode != 0 and "C-050: 依赖的 C-404 不存在" in r.stdout + r.stderr
    claim(repo, "C-050", deps=["C-009"])
    sh(["git", "add", "-A"], repo)
    r = run_env(repo, commit, CLAIMS_PYTHON=sys.executable)
    assert r.returncode != 0 and "git add 后再提交" in r.stderr, r.stdout + r.stderr
    sh(["git", "add", "-A"], repo)
    r = run_env(repo, commit, CLAIMS_PYTHON=sys.executable)
    assert r.returncode == 0, r.stdout + r.stderr
    write(repo / ".git/hooks/pre-commit", "#!/bin/sh\nexit 0\n")
    assert claims(repo, "hook").returncode == 1  # 别人的 hook 不覆盖


def test_jobs_and_wait_read_local_and_remote_status(repo, tmp_path):
    assert claims(repo, "runinfo", "exp14", "--out", "results/exp14/run.json").returncode == 0
    write(repo / "work/probe/run.json", json.dumps({
        "schema": "claims-kit-runinfo/v1", "stage": "probe", "commit": "abc", "dirty": False,
    }))
    write(repo / "work/probe/status.json", json.dumps({"state": "done", "progress": {"done": 3, "total": 3}}))
    feed = tmp_path / "feed.jsonl"
    write(feed, json.dumps({"task_id": "exp14-1c95bdf", "state": "working", "leased_until": 1795593106}) + "\n"
          + json.dumps({"task_id": "other-x", "state": "failed"}) + "\nnot json\n")
    env = {"CLAIMS_JOBS_CMD": f"cat '{feed}'", "CLAIMS_JOBS_PREFIX": "exp"}
    r = run_env(repo, [sys.executable, "tools/claims.py", "jobs"], **env)
    assert "| exp14 | working |" in r.stdout and "租约至" in r.stdout and "| 远端 |" in r.stdout, r.stdout
    assert "| probe | done |" in r.stdout and "进度 3/3" in r.stdout and "other-x" not in r.stdout
    w = [sys.executable, "tools/claims.py", "wait", "--every", "0.1", "--timeout", "0.5"]
    r = run_env(repo, w + ["exp14", "probe"], **env)
    assert r.returncode == 2 and "exp14: working" in r.stdout and "超时" in r.stdout, r.stdout
    write(feed, json.dumps({"task_id": "exp14-1c95bdf", "state": "done"}) + "\n")
    assert run_env(repo, w + ["exp14", "probe"], **env).returncode == 0
    write(feed, json.dumps({"task_id": "exp14-1c95bdf", "state": "failed", "exit_code": 1}) + "\n")
    assert run_env(repo, w + ["exp14"], **env).returncode == 1
    r = run_env(repo, w + ["exp14"], CLAIMS_JOBS_CMD="exit 3")
    assert r.returncode == 2 and "读取远端状态失败" in r.stdout, r.stdout  # 读失败要说出来，不能静默


# ---- 跨仓库桥接：上游仓库 up 被下游仓库 down 引用 ----

def mini_repo(path: Path, links: str | None = None) -> Path:
    (path / "tools").mkdir(parents=True)
    shutil.copy(SCRIPT, path / "tools" / "claims.py")
    sh(["git", "init", "-q"], path)
    sh(["git", "config", "user.email", "t@t"], path)
    sh(["git", "config", "user.name", "t"], path)
    if links:
        write(path / "claims/_links.yaml", links)
    return path


def commit_all(r: Path, msg: str = "c") -> str:
    sh(["git", "add", "-A"], r)
    sh(["git", "commit", "-qm", msg], r)
    return sh(["git", "rev-parse", "HEAD"], r).stdout.strip()


def ext_claim(repo: Path, cid: str, ref: str, pin: str):
    write(repo / "claims" / f"{cid}.md",
          f"---\nid: {cid}\nstatement: {cid} 引用 {ref}\nscope: 项目层\n"
          f"depends_on:\n  - id: {ref}\n    commit: \"{pin}\"\n    why: 桥接上游结论\nevidence: []\n---\n理由。\n")


@pytest.fixture
def pair(tmp_path):
    up = mini_repo(tmp_path / "up", "downstreams:\n  proj: ../down\n")
    decision(up, "D-001", basis="external", source="DOI:10.0000/up")
    claim(up, "C-001", deps=["D-001"])
    claim(up, "C-002", deps=["C-001"])
    claim(up, "C-003")  # 没有证据也没有依赖：上游待验证
    pin = commit_all(up)
    down = mini_repo(tmp_path / "down", "upstreams:\n  p31a: ../up\n")
    ext_claim(down, "C-010", "p31a:C-001", pin)
    claim(down, "C-011", deps=["C-010"])
    ext_claim(down, "C-012", "p31a:C-002", pin)
    ext_claim(down, "C-013", "p31a:C-003", pin)
    commit_all(down)
    return up, down, pin


def test_bridge_pinned_upstream_supports(pair):
    up, down, pin = pair
    r = claims(down, "check")
    assert r.returncode == 0 and "错误 0 个，警告 0 个" in r.stdout, r.stdout
    out = claims(down, "show", "C-010").stdout
    assert "# C-010（已支撑）" in out and f"p31a:C-001（上游已支撑，锁定 {pin[:8]}）" in out, out
    assert "# C-011（已支撑）" in claims(down, "show", "C-011").stdout
    assert "# C-013（待验证：p31a:C-003 在上游未支撑（没有证据也没有依赖））" in claims(down, "show", "C-013").stdout
    assert claims(down, "stale").returncode == 0
    assert claims(down, "index").returncode == 0
    assert f"p31a:C-001@{pin[:8]}" in (down / "RESEARCH_ALL.md").read_text(encoding="utf-8")


def test_bridge_upstream_change_after_pin(pair):
    up, down, pin = pair
    edit(up / "claims/C-001.md", "statement: C-001 的陈述", "statement: C-001 的陈述（范围收窄）")
    r = claims(down, "stale")  # 上游未提交的改动也算
    assert r.returncode == 1 and "C-010 依赖的 p31a:C-001 在锁定提交" in r.stdout and "未提交" in r.stdout, r.stdout
    assert "C-012" not in r.stdout  # C-002 本身没改；它在上游是否仍成立由状态计算传导
    out = claims(down, "show", "C-010", "--no-stale").stdout
    assert f"# C-010（待验证：p31a:C-001 在锁定提交 {pin[:8]} 之后改过）" in out, out
    assert "# C-011（待验证：依赖的 C-010 未支撑）" in claims(down, "show", "C-011", "--no-stale").stdout
    new = commit_all(up, "收窄 C-001")
    r = claims(down, "stale")
    assert r.returncode == 1 and f"上游当前提交 {new[:8]}" in r.stdout, r.stdout
    edit(down / "claims/C-010.md", f'commit: "{pin}"', f'commit: "{new}"')  # 人核对后重新锁定
    assert claims(down, "stale").returncode == 0
    assert "# C-010（已支撑）" in claims(down, "show", "C-010").stdout


def test_bridge_upstream_retracted(pair):
    up, down, pin = pair
    set_status(up, "C-001", "retracted")
    new = commit_all(up, "撤回 C-001")
    r = claims(down, "check")
    assert r.returncode == 0 and "C-010 依赖的 p31a:C-001 在上游已撤回，这条依赖需要复核" in r.stdout, r.stdout
    edit(down / "claims/C-010.md", f'commit: "{pin}"', f'commit: "{new}"')  # 锁到撤回之后也不成立
    assert "# C-010（待验证：p31a:C-001 在上游已撤回）" in claims(down, "show", "C-010").stdout
    # 上游 C-002 依赖已撤回的 C-001，于是在上游未支撑，传到下游 C-012
    out = claims(down, "show", "C-012").stdout
    assert "# C-012（待验证：p31a:C-002 在上游未支撑（依赖的 C-001 未支撑））" in out, out


def test_bridge_impact_crosses_repos_and_changes_nothing(pair):
    up, down, pin = pair
    before = digest(up / "claims") + digest(down / "claims")
    r = claims(up, "impact", "C-001")
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout
    assert "# 其他仓库的下游" in out and "## 下游仓库 proj" in out, out
    assert "- C-010：" in out and "路径：C-010 → p31a:C-001" in out, out
    assert "- C-011：" in out and "路径：C-011 → C-010 → p31a:C-001" in out, out
    assert "- C-012：" in out and "路径：C-012 → p31a:C-002" in out, out  # 经上游本地下游 C-002 传到下游仓库
    assert "C-013" not in out
    assert digest(up / "claims") + digest(down / "claims") == before


def test_bridge_check_reports_bad_links(pair, tmp_path):
    up, down, pin = pair
    ext_claim(down, "C-020", "nope:C-001", pin)
    write(down / "claims/C-021.md", "---\nid: C-021\nstatement: 无 commit\ndepends_on:\n  - id: p31a:C-001\n"
                                    "    why: 漏写 commit\nevidence: []\n---\n")
    ext_claim(down, "C-022", "p31a:C-001", "0" * 40)
    ext_claim(down, "C-023", "p31a:C-099", pin)
    write(down / "claims/C-025.md", "---\nid: C-025\nstatement: 提交号没加引号\ndepends_on:\n  - id: p31a:C-001\n"
                                    "    commit: 1234567\n    why: 纯数字\nevidence: []\n---\n")
    write(down / "claims/C-024.md", "---\nid: C-024\nstatement: 格式错\ndepends_on:\n  - id: p31a-C-001x:y\n"
                                    "    why: 格式错\nevidence: []\n---\n")
    edit(up / "claims/_links.yaml", "../down", "../nowhere")
    r = claims(down, "check")
    assert r.returncode == 1, r.stdout
    for msg in ("C-020: 上游别名 nope 没有在 claims/_links.yaml 的 upstreams 里登记",
                "C-021: p31a:C-001 没写 commit", f"C-022: 上游 up 里没有提交 {'0' * 40}",
                f"C-023: 上游提交 {pin[:8]} 里没有可读的 C-099", "C-024: 依赖「p31a-C-001x:y」格式不对",
                "C-025: p31a:C-001 的 commit 要加引号"):
        assert msg in r.stdout, (msg, r.stdout)
    r = claims(up, "check")
    assert "登记的下游 proj" in r.stdout and "不存在" in r.stdout, r.stdout


def test_bridge_mutual_repos_without_claim_cycle(pair):
    up, down, pin = pair
    pin_down = sh(["git", "rev-parse", "HEAD"], down).stdout.strip()
    write(up / "claims/_links.yaml", "upstreams:\n  proj: ../down\ndownstreams:\n  proj: ../down\n")
    ext_claim(up, "C-004", "proj:C-010", pin_down)  # 上游也引用下游的另一条结论：仓库互相引用，结论不成环
    commit_all(up)
    assert "# C-004（已支撑）" in claims(up, "show", "C-004").stdout
    assert "# C-010（已支撑）" in claims(down, "show", "C-010").stdout
    assert claims(up, "check").returncode == 0 and claims(down, "check").returncode == 0
    r = claims(up, "impact", "C-001")  # 两个仓库互相登记，impact 照常结束
    assert r.returncode == 0 and "- C-010：" in r.stdout, r.stdout


# ============================================================================
# P0 & P1 回归测试（P0-1 .. P0-7, P1-1 .. P1-6）
# ============================================================================


def test_p0_1_describe_changes_hashseed_deterministic_and_compact_vs_verbose():
    """P0-1: describe_changes() 跨 PYTHONHASHSEED 完全一致，且紧凑截断与 --verbose 展开符合约定。"""
    sample = {
        "z_stage": [
            {"changed deps": {f"code/f{i}.py": "modified" for i in range(6)}},
            {"changed outs": {"results/z/b.json": "modified", "results/z/a.json": "deleted"}},
            "changed command",
        ],
        "a_stage": [{"changed deps": {"params.yaml": {"k2": "modified", "k1": "new", "k3": "deleted", "k4": "modified"}}}],
        "b_stage": ["always changed"],
        "c_stage": [{"changed outs": {"results/c/out.bin": "not in cache"}}],
        "d_stage": [{"changed deps": {"code/d.py": "modified"}}],
    }
    code = (
        f"import importlib.util, json; "
        f"spec = importlib.util.spec_from_file_location('claims', {str(SCRIPT)!r}); "
        f"m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); "
        f"data = json.loads({json.dumps(sample)!r}); "
        f"print(m.describe_changes(data, verbose=False)); "
        f"print('---'); "
        f"print(m.describe_changes(data, verbose=True))"
    )
    r1 = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                        env={**os.environ, "PYTHONHASHSEED": "1"})
    r2 = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                        env={**os.environ, "PYTHONHASHSEED": "99999"})
    assert r1.returncode == 0 and r2.returncode == 0, r1.stderr + r2.stderr
    assert r1.stdout == r2.stdout
    compact, verbose = r1.stdout.strip().split("\n---\n")
    assert len(compact) <= claims_mod.STALE_LINE_CAP
    assert "…共 4 项" in compact and "…共 5 个 stage" in compact, compact
    assert "z_stage" in verbose and "d_stage" in verbose and "code/f5.py modified" in verbose
    assert len(verbose) > claims_mod.STALE_LINE_CAP
    # 超长路径触发 200 字符硬上限截断（以省略号结尾），verbose 则完整保留
    long_changed = {
        "long_stage": [{"changed deps": {f"very/deeply/nested/module_dir_{i}/component_implementation_file_{i}.py": "modified" for i in range(3)}}],
        "long_stage_2": [{"changed outs": {f"results/very/deeply/nested/output_bundle_{i}/artifact_metrics.json": "modified" for i in range(2)}}],
    }
    capped = claims_mod.describe_changes(long_changed, verbose=False)
    full = claims_mod.describe_changes(long_changed, verbose=True)
    assert len(capped) == claims_mod.STALE_LINE_CAP and capped.endswith("…")
    assert len(full) > claims_mod.STALE_LINE_CAP and "artifact_metrics.json modified" in full


def test_p0_1_stale_dedup_and_high_fanout_folding(repo):
    """P0-1: (claim_id, stage) 过期去重，且高扇出 (>=4 条共享同一过期 stage) 在 RESEARCH.md 折叠。"""
    # C-030 两条证据指向同一 stage exp14，过期报告应去重为 1 条
    write(repo / "claims/C-030.md",
          "---\nid: C-030\nstatement: 双指标共用同一 stage\ndepends_on: []\nevidence:\n"
          "  - stage: exp14\n    metric: results/exp14/metrics.json:summary.median_ratio\n    value: \"0.82\"\n"
          "  - stage: exp14\n    metric: results/exp14/metrics.json:summary.median_ratio\n    value: \"0.82\"\n---\n")
    claim(repo, "C-031", stage="exp14", value="0.82")
    claim(repo, "C-032", stage="exp14", value="0.82")
    # 此时共有 C-009, C-020, C-030, C-031, C-032 共 5 条挂在 exp14
    edit(repo / "code/prep.py", '"scale": 1.0', '"scale": 1.2')
    r = claims(repo, "stale")
    assert r.returncode == 1
    assert r.stdout.count("C-030 的证据 exp14 已过期") == 1, r.stdout
    assert claims(repo, "index").returncode == 0
    head = (repo / "RESEARCH.md").read_text(encoding="utf-8")
    assert "实验 exp14 已过期（影响 5 条：" in head, head
    assert head.count("的证据 exp14 已过期") == 0, head


def test_p0_2_batch_inprocess_and_subgraph_filtering(repo, monkeypatch):
    """P0-2: 进程内批处理只查一次 DVC，show / Bridge 按需子图过滤不触碰无关 stage。"""
    # 增加独立实验 other_exp 与无关结论 C-090
    write(repo / "code/other.py",
          'import json, os\nos.makedirs("results/other", exist_ok=True)\n'
          'json.dump({"v": 1}, open("results/other/m.json", "w"))\n')
    sh(DVC + ["stage", "add", "-q", "-n", "other_exp", "-d", "code/other.py",
              "-M", "results/other/m.json", "python3 code/other.py"], repo)
    sh(DVC + ["repro", "-q", "-s", "other_exp"], repo)
    write(repo / "claims/C-090.md",
          "---\nid: C-090\nstatement: 独立实验\ndepends_on: []\nevidence:\n"
          "  - stage: other_exp\n    metric: results/other/m.json:v\n    value: \"1\"\n---\n")
    edit(repo / "code/other.py", '{"v": 1}', '{"v": 2}')  # 仅让无关 stage 过期

    # 1) 进程内批处理计数验证：对全仓跑 stale 仅调用一次 _query_dvc_inprocess
    calls: list[list[str]] = []
    orig_query = claims_mod.DvcStatusCache._query_dvc_inprocess

    def spy_query(self, targets):
        calls.append(list(targets))
        return orig_query(self, targets)

    monkeypatch.setattr(claims_mod.DvcStatusCache, "_query_dvc_inprocess", spy_query)
    errs: list[str] = []
    cl = claims_mod.load_claims(repo, errs)
    found = claims_mod.stale(repo, cl)
    assert len(calls) == 1 and set(calls[0]) == {"prep", "exp14", "other_exp"}, calls
    assert any("C-090 的证据 other_exp 已过期" in x for x in found) and not any("C-009" in x for x in found)

    # 2) Bridge / show 子图过滤：只查 C-009 闭包，不查询 other_exp
    calls.clear()
    br = claims_mod.Bridge(repo, with_stale=True)
    br.status({"C-009"}).get("C-009")
    assert len(calls) == 1 and set(calls[0]) == {"prep", "exp14"}, calls
    assert "other_exp" not in br.dvc_cache._queried
    out = claims(repo, "show", "C-009").stdout
    assert "# C-009（已支撑）" in out, out


def test_p0_2_live_dvc_lock_contention_and_fast_mode(repo):
    """P0-2: 实测持 DVC 锁时正常 index 退出码 2 且绝不污染 RESEARCH.md；--fast 无锁通过且能查代码/参数改动。"""
    from dvc.lock import make_lock

    assert claims(repo, "index").returncode == 0
    sentinel = "# SENTINEL RESEARCH\n"
    (repo / "RESEARCH.md").write_text(sentinel, encoding="utf-8")

    lock_file = repo / ".dvc" / "tmp" / "lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lk = make_lock(lock_file, tmp_dir=lock_file.parent, friendly=True, hardlink_lock=False)
    with lk:
        # 持锁下 --fast 模式无锁通过
        r_fast_stale = claims(repo, "stale", "--fast")
        assert r_fast_stale.returncode == 0, r_fast_stale.stdout + r_fast_stale.stderr
        r_fast_idx = claims(repo, "index", "--fast")
        assert r_fast_idx.returncode == 0 and "--fast" in (repo / "RESEARCH.md").read_text(encoding="utf-8")

        # 恢复哨兵，测试无 --fast 的真实锁冲突：必须退出码 2 且不覆盖 RESEARCH.md
        (repo / "RESEARCH.md").write_text(sentinel, encoding="utf-8")
        r_lock = claims(repo, "index")
        assert r_lock.returncode == 2, (r_lock.returncode, r_lock.stdout, r_lock.stderr)
        assert "DVC 锁冲突" in r_lock.stderr
        assert (repo / "RESEARCH.md").read_text(encoding="utf-8") == sentinel

    # --fast 能捕获同字节数代码改动（<= 1 MB MD5 校验）
    edit(repo / "code/prep.py", '"scale": 1.0', '"scale": 1.9')
    r_fast_detect = claims(repo, "stale", "--fast")
    assert r_fast_detect.returncode == 1 and "code/prep.py modified" in r_fast_detect.stdout, r_fast_detect.stdout


def test_p0_3_stage_scoped_accept_autolocate_batch_and_stale_mtime(repo):
    """P0-3: stage 级 accept 不被无关模块改动阻塞、--strict-repo 严审、自动定位 runinfo、批登记与旧 mtime 告警。"""
    # 增加带 params.yaml 的无关模块
    write(repo / "params.yaml", "exp14:\n  alpha: 1\nother:\n  beta: 2\n")
    write(repo / "code/unrelated.py", "X = 1\n")
    sh(DVC + ["stage", "add", "-q", "-f", "-n", "exp14", "-d", "code/exp.py", "-d", "results/prep/out.json",
              "-p", "exp14.alpha", "-M", "results/exp14/metrics.json", "python3 code/exp.py"], repo)
    sh(DVC + ["repro", "-q"], repo)
    commit_all(repo, "add params and unrelated")

    # 1) 改无关模块 code/unrelated.py（脏）+ params.yaml 的无关键 other.beta（脏）
    edit(repo / "code/unrelated.py", "X = 1", "X = 999")
    edit(repo / "params.yaml", "beta: 2", "beta: 99")
    r = claims(repo, "runinfo", "exp14")  # 默认写 .claims/runs/exp14.json
    assert r.returncode == 0, r.stderr
    ri = json.loads((repo / ".claims/runs/exp14.json").read_text(encoding="utf-8"))
    assert ri["schema"] == "claims-kit-runinfo/v1" and ri["dirty"] is True and ri["stage_dirty"] is False
    sh(["python3", "code/exp.py"], repo)
    # stage 级 accept 通过（自动定位 .claims/runs/exp14.json），--strict-repo 拒绝
    r_strict = claims(repo, "accept", "exp14", "--strict-repo")
    assert r_strict.returncode == 1 and "拒绝登记" in r_strict.stdout, r_strict.stdout
    r_ok = claims(repo, "accept", "exp14")
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr

    # 2) 修改自身声明参数 exp14.alpha -> stage 级 accept 拒绝
    edit(repo / "params.yaml", "alpha: 1", "alpha: 2")
    r_param = claims(repo, "accept", "exp14")
    assert r_param.returncode == 1 and "params.yaml:exp14.alpha" in r_param.stdout, r_param.stdout
    edit(repo / "params.yaml", "alpha: 2", "alpha: 1")

    # 3) 删除 .claims/runs/exp14.json 后，自动回退到 outs 父目录 results/exp14/run.json 并告警陈旧 mtime
    (repo / ".claims/runs/exp14.json").unlink()
    assert claims(repo, "runinfo", "exp14", "--out", "results/exp14/run.json").returncode == 0
    old_ts = json.loads((repo / "results/exp14/run.json").read_text(encoding="utf-8"))["created_at"] - 60
    os.utime(repo / "results/exp14/metrics.json", (old_ts, old_ts))
    r_old = claims(repo, "accept", "exp14")
    assert r_old.returncode == 0 and "早于运行记录时间的旧文件" in r_old.stderr, r_old.stdout + r_old.stderr

    # 4) 批登记 accept prep exp14 --run <shared_runinfo>
    edit(repo / "code/unrelated.py", "X = 999", "X = 1")
    edit(repo / "params.yaml", "beta: 99", "beta: 2")
    assert claims(repo, "runinfo", "batch_job", "--out", ".claims/runs/batch.json").returncode == 0
    sh(["python3", "code/prep.py"], repo)
    sh(["python3", "code/exp.py"], repo)
    r_batch = claims(repo, "accept", "prep", "exp14", "--run", ".claims/runs/batch.json")
    assert r_batch.returncode == 0, r_batch.stdout + r_batch.stderr


def test_p0_4_remote_only_ok_and_accept_lock(repo, tmp_path):
    """P0-4: remote_only_ok 大产物仅在远端时不判过期并标「远端缓存」；accept-lock 校验并原子合入 dvc.lock。"""
    # 让 exp14 额外产出 big.bin，指标 metrics.json 保留在本地
    write(repo / "code/exp.py",
          'import json, os\ns = json.load(open("results/prep/out.json"))["scale"]\n'
          'os.makedirs("results/exp14", exist_ok=True)\n'
          'open("results/exp14/big.bin", "wb").write(b"LARGE" * 100)\n'
          'json.dump({"summary": {"median_ratio": round(0.82 * s, 4)}}, open("results/exp14/metrics.json", "w"))\n')
    sh(DVC + ["stage", "add", "-q", "-f", "-n", "exp14", "-d", "code/exp.py", "-d", "results/prep/out.json",
              "-o", "results/exp14/big.bin", "-M", "results/exp14/metrics.json", "python3 code/exp.py"], repo)
    sh(DVC + ["repro", "-q"], repo)
    commit_all(repo, "add big.bin out")

    # 删除本地 big.bin 并清空 .dvc/cache（模拟大产物留在远端缓存）
    (repo / "results/exp14/big.bin").unlink()
    shutil.rmtree(repo / ".dvc/cache", ignore_errors=True)
    # 默认 remote_only_ok=true：不判过期，透出「远端缓存」徽章
    r_st = claims(repo, "stale")
    assert r_st.returncode == 0, r_st.stdout + r_st.stderr
    assert "[远端缓存]" in claims(repo, "show", "C-009").stdout
    assert claims(repo, "index").returncode == 0
    assert "exp14（远端缓存）" in (repo / "RESEARCH_ALL.md").read_text(encoding="utf-8")

    # 本地篡改指标文件 -> 必须判过期；本地删除指标文件 -> remote_only_ok 也必须拒绝
    orig_m = (repo / "results/exp14/metrics.json").read_text(encoding="utf-8")
    (repo / "results/exp14/metrics.json").write_text('{"summary": {"median_ratio": 0.820001}}', encoding="utf-8")
    r_tamper = claims(repo, "stale")
    assert r_tamper.returncode == 1 and "results/exp14/metrics.json" in r_tamper.stdout, r_tamper.stdout
    (repo / "results/exp14/metrics.json").unlink()
    r_missing_m = claims(repo, "stale")
    assert r_missing_m.returncode == 1 and "远端缓存模式下指标文件 results/exp14/metrics.json 本地不存在" in r_missing_m.stdout, r_missing_m.stdout
    (repo / "results/exp14/metrics.json").write_text(orig_m, encoding="utf-8")

    # 关闭 remote_only_ok: false -> 严格判过期
    write(repo / "claims/_config.yaml", "remote_only_ok: false\n")
    assert claims(repo, "stale").returncode == 1
    write(repo / "claims/_config.yaml", "remote_only_ok: true\n")

    # accept-lock：构造远端锁文件（仅更新 exp14），先测拒绝 cmd/dep 不匹配，再测原子选择性合并
    import yaml
    lock_data = yaml.safe_load((repo / "dvc.lock").read_text(encoding="utf-8"))
    assert claims(repo, "runinfo", "exp14").returncode == 0

    bad_lock = tmp_path / "bad.lock"
    bad_data = json.loads(json.dumps(lock_data))
    bad_data["stages"]["exp14"]["cmd"] = "python3 tampered.py"
    bad_lock.write_text(yaml.safe_dump(bad_data, sort_keys=False), encoding="utf-8")
    r_bad = claims(repo, "accept-lock", str(bad_lock), "exp14")
    assert r_bad.returncode == 1 and "cmd 与本地 dvc.yaml 不一致" in r_bad.stdout, r_bad.stdout

    # 合法远端锁：在本地移除 exp14 锁项并保留 prep，验证 accept-lock 只合并 exp14 且保留 prep
    remote_lock = tmp_path / "remote.lock"
    remote_only_exp = {"schema": lock_data["schema"], "stages": {"exp14": lock_data["stages"]["exp14"]}}
    remote_lock.write_text(yaml.safe_dump(remote_only_exp, sort_keys=False), encoding="utf-8")
    partial_local = {"schema": lock_data["schema"], "stages": {"prep": lock_data["stages"]["prep"]}}
    (repo / "dvc.lock").write_text(yaml.safe_dump(partial_local, sort_keys=False), encoding="utf-8")
    r_merge = claims(repo, "accept-lock", str(remote_lock), "exp14")
    assert r_merge.returncode == 0, r_merge.stdout + r_merge.stderr
    merged = yaml.safe_load((repo / "dvc.lock").read_text(encoding="utf-8"))
    assert "prep" in merged["stages"] and "exp14" in merged["stages"]
    assert claims(repo, "stale").returncode == 0


def test_p0_4_attest_compat_pass_fail_and_invalidation(repo):
    """P0-4: attest-compat 回归失败拒写、通过后标「回归等价豁免」、后续再改 dep 立即失效。"""
    edit(repo / "code/exp.py", "import json, os", "import json, os  # refactor comment")
    assert claims(repo, "stale").returncode == 1

    # 回归测试失败 -> 拒绝写入豁免
    r_fail = claims(repo, "attest-compat", "exp14", "--test-cmd", f"{sys.executable} -c 'import sys; sys.exit(1)'",
                    "--reason", "fail test")
    assert r_fail.returncode == 1 and not (repo / "claims/_attestations.yaml").exists()

    # 回归测试通过 -> 写入豁免，stale 放行，show/index 显示「回归等价豁免」
    r_ok = claims(repo, "attest-compat", "exp14", "--test-cmd", f"{sys.executable} -c 'print(1)'",
                  "--reason", "纯注释等价重构")
    assert r_ok.returncode == 0 and (repo / "claims/_attestations.yaml").exists()
    assert claims(repo, "stale").returncode == 0
    assert "[回归等价豁免]" in claims(repo, "show", "C-009").stdout
    assert claims(repo, "index").returncode == 0
    assert "exp14（回归等价豁免）" in (repo / "RESEARCH_ALL.md").read_text(encoding="utf-8")

    # 再次修改 dep -> 豁免立即失效
    edit(repo / "code/exp.py", "# refactor comment", "# another edit")
    r_inv = claims(repo, "stale")
    assert r_inv.returncode == 1 and "code/exp.py modified" in r_inv.stdout, r_inv.stdout


def test_p0_5_no_recent_lag_recent_filter_and_managed_hook_worktree(repo, tmp_path):
    """P0-5: RESEARCH.md 不含最近改动（二次提交 0 滞后）、recent 过滤已归档/删除、托管块 hook 保留自定义代码、支持 worktree 与非 git 保护。"""
    assert claims(repo, "index").returncode == 0
    head = (repo / "RESEARCH.md").read_text(encoding="utf-8")
    assert "## 最近改动" not in head

    # 安装 hook 并提交索引 -> 后续无关提交必须一次通过（无滞后循环）
    assert claims(repo, "hook").returncode == 0
    sh(["git", "add", "-A"], repo)
    assert run_env(repo, ["git", "commit", "-qm", "add index"], CLAIMS_PYTHON=sys.executable).returncode == 0
    write(repo / "NOTES.md", "unrelated note\n")
    sh(["git", "add", "NOTES.md"], repo)
    r2 = run_env(repo, ["git", "commit", "-qm", "unrelated"], CLAIMS_PYTHON=sys.executable)
    assert r2.returncode == 0, r2.stdout + r2.stderr

    # recent 过滤已删除和已撤回条目（先新增再删除 C-099，同时撤回 C-015）
    claim(repo, "C-099", deps=["D-001"])
    assert claims(repo, "index").returncode == 0
    sh(["git", "add", "-A"], repo)
    assert run_env(repo, ["git", "commit", "-qm", "add C-099"], CLAIMS_PYTHON=sys.executable).returncode == 0
    set_status(repo, "C-015", "retracted")
    (repo / "claims/C-099.md").unlink()
    assert claims(repo, "index").returncode == 0
    sh(["git", "add", "-A"], repo)
    assert run_env(repo, ["git", "commit", "-qm", "retract C-015 and delete C-099"], CLAIMS_PYTHON=sys.executable).returncode == 0
    rec_out = claims(repo, "recent").stdout
    assert "C-009" in rec_out and "C-015" not in rec_out and "C-099" not in rec_out, rec_out

    # 托管标记块：自定义 hook + --force 安全追加 + 二次 hook --fast 幂等更新并保留自定义代码
    hook_path = repo / ".git/hooks/pre-commit"
    hook_path.write_text("#!/bin/sh\necho CUSTOM_OK > .custom_ran\n", encoding="utf-8")
    assert claims(repo, "hook").returncode == 1
    assert claims(repo, "hook", "--force").returncode == 0
    txt1 = hook_path.read_text(encoding="utf-8")
    assert "CUSTOM_OK" in txt1 and claims_mod.HOOK_START in txt1 and "index > /dev/null" in txt1
    assert claims(repo, "hook", "--fast").returncode == 0
    txt2 = hook_path.read_text(encoding="utf-8")
    assert "CUSTOM_OK" in txt2 and txt2.count(claims_mod.HOOK_START) == 1 and "index --fast > /dev/null" in txt2

    # git worktree 中运行 hook 不报 ValueError
    wt = tmp_path / "wt-branch"
    sh(["git", "worktree", "add", "-q", "-b", "feat-wt", str(wt)], repo)
    r_wt = claims(wt, "hook")
    assert r_wt.returncode == 0, r_wt.stdout + r_wt.stderr
    sh(["git", "worktree", "remove", "--force", str(wt)], repo)

    # 非 git 目录运行 hook 干净退出 1
    non_git = tmp_path / "plain_dir"
    (non_git / "tools").mkdir(parents=True)
    shutil.copy(SCRIPT, non_git / "tools/claims.py")
    r_ng = claims(non_git, "hook")
    assert r_ng.returncode == 1 and "不是 git 仓库" in r_ng.stderr


def test_p0_6_import_binary_safe_merge_fail_numbers_and_generated_macros(repo, tmp_path):
    """P0-6: import 保护含 CRLF 的二进制 PNG/PDF、捕获 git merge 硬失败、识别符号翻转/科学计数法、监控 generated_files 宏。"""
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"ABC\r\nDEF\x00\xff\r\n"
    pdf_bytes = b"%PDF-1.4\r\n1 0 obj\r\n<<>>\r\nendobj\r\n%%EOF\r\n"
    write(repo / "claims/_config.yaml", "generated_files:\n  - paper/generated/macros.tex\n")
    write(repo / "paper/generated/macros.tex", "\\newcommand{\\MainAcc}{94.2\\%}\n")
    (repo / "paper/fig.png").write_bytes(png_bytes)
    (repo / "paper/chart.pdf").write_bytes(pdf_bytes)
    write(repo / "paper/main.tex", "增益 0.82，误差 1.2e-3，精度 \\MainAcc。 %C-009\n")
    commit_all(repo, "add binary and generated macros")

    pkg = tmp_path / "pkg"
    assert claims(repo, "export", str(pkg)).returncode == 0
    # 1) 模拟硬合并失败：本地放一个未跟踪文件 paper/collide.tex，导入包也新增同名文件
    write(repo / "paper/collide.tex", "local untracked\n")
    write(pkg / "collide.tex", "incoming tracked\n")
    r_fail = claims(repo, "import", str(pkg))
    assert r_fail.returncode != 0 and "合并导入分支" in r_fail.stderr, r_fail.stdout + r_fail.stderr
    (repo / "paper/collide.tex").unlink()
    (pkg / "collide.tex").unlink()
    # 清理上一次残留的 import/* 分支
    for br in sh(["git", "branch", "--list", "import/*"], repo).stdout.split():
        if br.startswith("import/"):
            sh(["git", "branch", "-D", br], repo)

    # 2) 修改 PNG/PDF（仍保留 \r\n），并触发符号翻转 0.82 -> -0.82、科学计数法 1.2e-3 -> 1.2e+3、宏被硬编码替换
    new_png = png_bytes + b"MOD\r\n"
    new_pdf = pdf_bytes + b"%mod\r\n"
    (pkg / "fig.png").write_bytes(new_png)
    (pkg / "chart.pdf").write_bytes(new_pdf)
    write(pkg / "main.tex", "增益 -0.82，误差 1.2e+3，精度 94.2\\%。 %C-009\n")
    r_imp = claims(repo, "import", str(pkg))
    assert r_imp.returncode == 0, r_imp.stdout + r_imp.stderr
    assert (repo / "paper/fig.png").read_bytes() == new_png
    assert (repo / "paper/chart.pdf").read_bytes() == new_pdf
    report = next((repo / "imports").glob("*.md")).read_text(encoding="utf-8")
    assert "删数字 0.82" in report and "加数字 -0.82" in report, report
    assert "1.2e-3" in report and "1.2e+3" in report, report
    assert "删取数宏 \\MainAcc" in report and "可能把取数宏换成了写死的数" in report, report


def test_p0_7_wait_states_missing_limit_and_bridge_mutable_ref(pair, tmp_path):
    """P0-7: jobs/wait 支持 completed/quarantined 及 --missing-limit 退出 1；Bridge 拒绝 HEAD/main 等可变引用。"""
    up, down, pin = pair
    feed = tmp_path / "feed.jsonl"
    env = {"CLAIMS_JOBS_CMD": f"cat '{feed}'"}
    w = [sys.executable, "tools/claims.py", "wait", "--every", "0.05", "--timeout", "5"]

    write(feed, json.dumps({"task_id": "job_ok-1", "state": "completed"}) + "\n")
    assert run_env(up, w + ["job_ok"], **env).returncode == 0

    write(feed, json.dumps({"task_id": "job_q-1", "state": "quarantined"}) + "\n")
    assert run_env(up, w + ["job_q"], **env).returncode == 1

    write(feed, "")
    r_miss = run_env(up, w + ["--missing-limit", "2", "ghost_job"], **env)
    assert r_miss.returncode == 1 and "连续 2 次轮询未找到" in r_miss.stderr, r_miss.stdout + r_miss.stderr

    # Bridge 拒绝可变 ref（HEAD / main）
    ext_claim(down, "C-030", "p31a:C-001", "HEAD")
    ext_claim(down, "C-031", "p31a:C-001", "main")
    r_chk = claims(down, "check")
    assert r_chk.returncode == 1
    assert "C-030: p31a:C-001 的 commit「HEAD」必须是 7–40 位十六进制提交哈希" in r_chk.stdout, r_chk.stdout
    assert "C-031: p31a:C-001 的 commit「main」必须是 7–40 位十六进制提交哈希" in r_chk.stdout, r_chk.stdout


def test_p1_1_config_yaml_and_collect_jobs_hygiene(repo, tmp_path):
    """P1-1: _config.yaml 驱动全部配置；collect_jobs 忽略业务 run.json、最新去重、最长前缀匹配、已登记标注。"""
    feed = tmp_path / "q.jsonl"
    write(feed, "\n".join([
        json.dumps({"task_id": "s4-facts-999", "state": "working"}),
        json.dumps({"task_id": "s4-111", "state": "failed"}),
        json.dumps({"task_id": "other-222", "state": "running"}),
    ]) + "\n")
    write(repo / "claims/_config.yaml", (
        "source_paths:\n  - code\n  - custom_src\n"
        "runinfo_dir: .custom_runs\n"
        "jobs:\n"
        f"  status_cmd: \"cat '{feed}'\"\n"
        "  prefix: \"s4\"\n"
        "  done_states:\n    - done\n    - custom_done\n"
    ))
    # runinfo 写入自定义 runinfo_dir
    assert claims(repo, "runinfo", "s4").returncode == 0
    assert (repo / ".custom_runs/s4.json").exists()

    # 业务 JSON（无 kit schema 也缺 stage/commit/dirty）必须被忽略
    write(repo / "results/biz/run.json", json.dumps({"model": "vit", "epochs": 10}))

    # s4-facts 同时存在旧记录与新记录 -> 取最新时间戳；远端 s4-facts-999 命中 s4-facts 不被 s4 劫持
    write(repo / "results/s4-facts/run.json", json.dumps({
        "schema": "claims-kit-runinfo/v1", "stage": "s4-facts", "commit": "abc", "dirty": False, "created_at": 100.0,
    }))
    write(repo / "results/s4-facts/status.json", json.dumps({"state": "old_state"}))
    write(repo / ".custom_runs/s4-facts.json", json.dumps({
        "schema": "claims-kit-runinfo/v1", "stage": "s4-facts", "commit": "abc", "dirty": False, "created_at": 200.0,
    }))

    # 已 accept 登记的 exp14 -> 显示「已登记」
    assert claims(repo, "runinfo", "exp14").returncode == 0
    sh(["python3", "code/exp.py"], repo)
    assert claims(repo, "accept", "exp14").returncode == 0

    out = claims(repo, "jobs").stdout
    assert "biz" not in out and "other-222" not in out, out
    assert "| s4-facts | working |" in out, out
    assert "| s4 | failed |" in out, out
    assert "| exp14 | 已登记 |" in out, out

    # 自定义 done_states 生效
    write(feed, json.dumps({"task_id": "s4-111", "state": "custom_done"}) + "\n")
    assert claims(repo, "wait", "--every", "0.05", "--timeout", "2", "s4").returncode == 0


def test_p1_2_metric_keys_snapshot_and_check_diagnostics(repo):
    """P1-2: 点号键/JSON Pointer/len() 解析、bool/半步舍入比较、check 未知字段/缺键/聚合/未声明指标/.dvcignore/--strict。"""
    data = {
        "S3|<=0.95": {"acc": 0.91},
        "a/b": {"p99.5": 12.3},
        "violations": ["v1", "v2"],
        "ok": True,
    }
    assert claims_mod.metric_value(data, "S3|<=0.95.acc") == 0.91
    assert claims_mod.metric_value(data, "/S3|<=0.95/acc") == 0.91
    assert claims_mod.metric_value(data, "/a~1b/p99.5") == 12.3
    assert claims_mod.metric_value(data, "len(violations)") == 2
    assert claims_mod.same_as_snapshot(True, "true") is True
    assert claims_mod.same_as_snapshot(False, "TRUE") is False
    assert claims_mod.same_as_snapshot(46.25, "46.2") is True
    assert claims_mod.same_as_snapshot(46.25, "46.3") is True
    assert claims_mod.same_as_snapshot(-0.82, "-0.82") is True
    assert claims_mod.same_as_snapshot(-0.82, "0.82") is False

    # 干净仓库 --strict 通过并输出汇总与 DVC 覆盖尾行
    r_clean = claims(repo, "check", "--strict")
    assert r_clean.returncode == 0 and "DVC 覆盖: 已引用 1 / 已锁定 2 个 stage" in r_clean.stdout, r_clean.stdout

    # 构造各项 check 诊断：低阈值聚合警告、未知字段、缺指标键、未声明指标路径、目录依赖缺 .dvcignore
    write(repo / "claims/_config.yaml", "aggregate_stage_warn_threshold: 2\n")
    write(repo / "results/undeclared.json", '{"x": 1}')
    write(repo / "code/pkg/util.py", "V = 1\n")
    sh(DVC + ["stage", "add", "-q", "-f", "-n", "exp14", "-d", "code/exp.py", "-d", "code/pkg",
              "-d", "results/prep/out.json", "-M", "results/exp14/metrics.json", "python3 code/exp.py"], repo)
    write(repo / "claims/C-040.md",
          "---\nid: C-040\nstatement: 诊断测试\ndepend_on: []\ndepends_on: []\nevidence:\n"
          "  - stage: exp14\n    metric: results/exp14/metrics.json:summary.no_such_key\n    value: \"1\"\n"
          "  - stage: exp14\n    metric: results/undeclared.json:x\n    value: \"1\"\n---\n")
    r_diag = claims(repo, "check")
    assert r_diag.returncode == 1, r_diag.stdout
    for expected in (
        "C-040: 未知字段「depend_on」",
        "C-040: 指标 results/exp14/metrics.json:summary.no_such_key 解析失败",
        "指标文件 results/undeclared.json 未声明在实验 exp14",
        "实验 exp14 挂了 4 条有效证据（超过阈值 2）",
        "建议在 .dvcignore 中忽略 __pycache__/ 与 *.py[cod]",
        "错误分类：",
        "警告分类：",
        "DVC 覆盖:",
    ):
        assert expected in r_diag.stdout, (expected, r_diag.stdout)

    # 仅留警告（无错误）时普通 check 返回 0，--strict 返回 1
    write(repo / "claims/C-040.md",
          "---\nid: C-040\nstatement: 仅警告\ndepend_on: []\ndepends_on: []\nevidence: []\n---\n")
    assert claims(repo, "check").returncode == 0
    assert claims(repo, "check", "--strict").returncode == 1


def test_p1_3_decision_kind_dvc_coverage_and_archive_reset(repo):
    """P1-3: D-nnn 决策语义与下游依赖、RESEARCH.md DVC 覆盖行、archive-reset 高水位防编号冲突。"""
    decision(repo, "D-002", basis="external", source="IEEE Std", scope="全实验")
    claim(repo, "C-025", deps=["D-002"])
    assert claims(repo, "check").returncode == 0
    assert "# D-002（决策）" in claims(repo, "show", "D-002", "--no-stale").stdout
    assert "# C-025（已支撑）" in claims(repo, "show", "C-025", "--no-stale").stdout
    assert "D-002  决策" in claims(repo, "ls", "--kind", "D", "--no-stale").stdout

    assert claims(repo, "index").returncode == 0
    head = (repo / "RESEARCH.md").read_text(encoding="utf-8")
    full = (repo / "RESEARCH_ALL.md").read_text(encoding="utf-8")
    assert "决策 2 条" in head and "DVC 覆盖: 已引用 1 / 已锁定 2 个 stage" in head, head
    assert "## 决策与前提（D-）" in full and "| D-002 | 外部背书 | 决策 |" in full, full

    # archive-reset 迁移活跃条目并记录水位 D=2, C=25, Q=0，新建不复用旧编号
    r_ar = claims(repo, "archive-reset", "_archive/phase1")
    assert r_ar.returncode == 0, r_ar.stdout + r_ar.stderr
    assert (repo / "_archive/phase1/claims/C-025.md").exists()
    assert (repo / "_archive/phase1/RESEARCH.md").exists()
    assert not (repo / "claims/C-025.md").exists()
    assert "high_water:" in (repo / "claims/_state.yaml").read_text(encoding="utf-8")

    r_new = claims(repo, "new", "--kind", "C", "--statement", "归档后新结论")
    assert r_new.returncode == 0 and "C-026" in r_new.stdout and (repo / "claims/C-026.md").exists()
    r_new_d = claims(repo, "new", "--kind", "D", "--basis", "external", "--source", "Std", "--statement", "归档后新决策")
    assert r_new_d.returncode == 0 and "D-003" in r_new_d.stdout and (repo / "claims/D-003.md").exists()
    r_dup = claims(repo, "new", "--kind", "C", "--id", "C-010", "--statement", "复用旧号应失败")
    assert r_dup.returncode == 1 and "历史水位" in r_dup.stderr


def test_p1_4_lifecycle_new_supersede_sync_values_and_impact(repo):
    """P1-4: new / supersede / sync-values (预演与 --apply) / impact (紧凑、--verbose、--max-depth)。"""
    # 1) new 生成合规文件且自动越过现有最大号 C-020 -> C-021
    r_new = claims(repo, "new", "--kind", "C", "--statement", "新结论", "--scope", "case39",
                   "--depends-on", "D-001:沿用前提",
                   "--evidence", "exp14:results/exp14/metrics.json:summary.median_ratio:0.82")
    assert r_new.returncode == 0 and (repo / "claims/C-021.md").exists(), r_new.stdout + r_new.stderr
    assert claims(repo, "check").returncode == 0

    # 2) supersede 联动更新并列出下游与 .tex 引用
    write(repo / "paper/main.tex", PAPER + "补充引用。 %C-009\n")
    r_sup = claims(repo, "supersede", "C-009", "C-021")
    assert r_sup.returncode == 0, r_sup.stdout + r_sup.stderr
    assert "status: superseded" in (repo / "claims/C-009.md").read_text(encoding="utf-8")
    assert "supersedes: C-009" in (repo / "claims/C-021.md").read_text(encoding="utf-8")
    assert "需要迁移的下游 depends_on：C-012" in r_sup.stdout
    assert "paper/main.tex:4" in r_sup.stdout

    # 3) sync-values：先预演不改文件，再 --apply 就地更新并保持引号与正文
    edit(repo / "code/prep.py", '"scale": 1.0', '"scale": 1.1')
    sh(DVC + ["repro", "-q"], repo)
    before_c21 = (repo / "claims/C-021.md").read_text(encoding="utf-8")
    r_dry = claims(repo, "sync-values", "C-021")
    assert r_dry.returncode == 0 and "'0.82' -> '0.902'" in r_dry.stdout and "预演模式" in r_dry.stdout
    assert (repo / "claims/C-021.md").read_text(encoding="utf-8") == before_c21
    r_app = claims(repo, "sync-values", "C-021", "--apply")
    assert r_app.returncode == 0 and "已更新 1 处" in r_app.stdout
    after_c21 = (repo / "claims/C-021.md").read_text(encoding="utf-8")
    assert 'value: "0.902"' in after_c21
    assert "C-021" not in claims(repo, "stale").stdout

    # 4) impact 紧凑默认截断（>20 条）、--verbose 全展开、--max-depth 限制深度
    for i in range(100, 125):
        claim(repo, f"C-{i}", deps=["C-012"])
    claim(repo, "C-200", deps=["C-100"])
    claim(repo, "C-201", deps=["C-200"])
    r_cmp = claims(repo, "impact", "C-009")
    assert r_cmp.returncode == 0 and "另有" in r_cmp.stdout and "--verbose" in r_cmp.stdout
    r_v = claims(repo, "impact", "C-009", "--verbose")
    assert "另有" not in r_v.stdout and "C-201" in r_v.stdout
    r_md = claims(repo, "impact", "C-009", "--max-depth", "2", "--verbose")
    assert "C-100" in r_md.stdout and "C-200" not in r_md.stdout and "--max-depth 2" in r_md.stdout


def test_p1_5_p1_6_find_root_fallback_root_flags_and_uv_help(tmp_path):
    """P1-5 & P1-6: 非 git 父目录调用子仓脚本自动回退 find_root()、-C/--root 前置与后置均有效、uv run --help 走锁文件正常。"""
    parent = tmp_path / "non_git_workspace"
    sub = mini_repo(parent / "subproject")
    decision(sub, "D-001")
    commit_all(sub, "init sub")

    # 从无 .git 也无 claims/ 的父目录直接调用 subproject/tools/claims.py
    r_fb = subprocess.run([sys.executable, str(sub / "tools/claims.py"), "check"],
                          cwd=parent, capture_output=True, text=True)
    assert r_fb.returncode == 0 and "共 1 条（决策 1" in r_fb.stdout, r_fb.stdout + r_fb.stderr

    # -C / --root 放在子命令前或后均可
    r_pre = subprocess.run([sys.executable, str(SCRIPT), "-C", str(sub), "check"],
                           cwd=parent, capture_output=True, text=True)
    r_post = subprocess.run([sys.executable, str(SCRIPT), "check", "--root", str(sub)],
                            cwd=parent, capture_output=True, text=True)
    assert r_pre.returncode == 0 and "共 1 条" in r_pre.stdout, r_pre.stdout + r_pre.stderr
    assert r_post.returncode == 0 and "共 1 条" in r_post.stdout, r_post.stdout + r_post.stderr

    # P1-6: uv run -p 3.13 template/tools/claims.py --help 及全部子命令 --help 均正常渲染
    for subcmd in (
        "check", "trace", "impact", "stale", "index", "show", "ls", "recent",
        "new", "resolve", "supersede", "sync-values", "archive-reset", "runinfo",
        "accept", "accept-lock", "attest-compat", "hook", "jobs", "wait", "export", "import",
    ):
        rh = subprocess.run([sys.executable, str(SCRIPT), subcmd, "--help"],
                            cwd=KIT, capture_output=True, text=True)
        assert rh.returncode == 0, (subcmd, rh.stderr)
    if shutil.which("uv"):
        r_uv = subprocess.run(["uv", "run", "-p", "3.13", str(SCRIPT), "--help"],
                              cwd=KIT, capture_output=True, text=True)
        assert r_uv.returncode == 0 and "trace" in r_uv.stdout and "resolve" in r_uv.stdout and "accept-lock" in r_uv.stdout, r_uv.stderr


def test_check_skips_live_metric_key_for_inactive_claims(repo):
    """已被替代/已撤回条目跳过现行磁盘指标键解析；活跃条目仍报错，且格式语法错误仍拦截。"""
    write(
        repo / "claims/C-030.md",
        "---\nid: C-030\nstatement: 旧口径结论\ndepends_on: []\nevidence:\n"
        "  - stage: exp14\n    metric: results/exp14/metrics.json:summary.removed_key\n    value: \"1\"\n---\n",
    )
    r_act = claims(repo, "check")
    assert r_act.returncode == 1 and "C-030: 指标" in r_act.stdout and "解析失败" in r_act.stdout, r_act.stdout

    # 标记 C-030 为 superseded 并由 C-031 替代，同时加一条 retracted 条目
    write(
        repo / "claims/C-030.md",
        "---\nid: C-030\nstatus: superseded\nstatement: 旧口径结论\ndepends_on: []\nevidence:\n"
        "  - stage: exp14\n    metric: results/exp14/metrics.json:summary.removed_key\n    value: \"1\"\n---\n",
    )
    write(
        repo / "claims/C-031.md",
        "---\nid: C-031\nstatement: 新口径结论\ndepends_on: []\nsupersedes: C-030\nevidence:\n"
        "  - stage: exp14\n    metric: results/exp14/metrics.json:summary.median_ratio\n    value: \"0.82\"\n---\n",
    )
    write(
        repo / "claims/C-032.md",
        "---\nid: C-032\nstatus: retracted\nstatement: 已撤回结论\ndepends_on: []\nevidence:\n"
        "  - stage: exp14\n    metric: results/exp14/metrics.json:summary.removed_key\n    value: \"1\"\n---\n",
    )
    r_ok = claims(repo, "check")
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    r_strict = claims(repo, "check", "--strict")
    assert r_strict.returncode == 0, r_strict.stdout + r_strict.stderr

    # 非活跃条目若 metric 语法本身非法（缺冒号），仍须报错
    write(
        repo / "claims/C-032.md",
        "---\nid: C-032\nstatus: retracted\nstatement: 格式非法\ndepends_on: []\nevidence:\n"
        "  - stage: exp14\n    metric: results/exp14/metrics.json\n    value: \"1\"\n---\n",
    )
    r_bad = claims(repo, "check")
    assert r_bad.returncode == 1 and "metric 应写成 文件路径:键" in r_bad.stdout, r_bad.stdout


def test_fast_mode_dvc_add_interpolation_yaml12_and_small_dir_deps(repo):
    """回归：含 .dvc 数据源、foreach/${...} 模板、YAML 1.2 科学计数法与小目录依赖时，--fast 与全量一致。"""
    # 1) 子目录 dvc add 数据源（无 .name 属性的 Stage）
    write(repo / "data/sub/raw.txt", "alpha=1\n")
    sh(DVC + ["add", "-q", "data/sub/raw.txt"], repo)

    # 2) 小代码目录依赖与 .dvcignore
    write(repo / ".dvcignore", "__pycache__/\n*.py[cod]\n.DS_Store\n.claims/\n")
    write(repo / "code/lib/helper.py", "FACTOR = 1.0\n")
    write(
        repo / "code/run_case.py",
        "import json, pathlib, sys\n"
        "sys.path.insert(0, 'code/lib')\n"
        "import helper\n"
        "out = pathlib.Path(sys.argv[1])\n"
        "out.parent.mkdir(parents=True, exist_ok=True)\n"
        "out.write_text(json.dumps({'val': helper.FACTOR, 'tol': sys.argv[2]}))\n",
    )
    write(
        repo / "params.yaml",
        "volt:\n  tol_v: 1.0e-9\n  tol_p: 1e-06\n  flag: true\ncases:\n  c1:\n    src: data/sub/raw.txt\n",
    )
    dvc_yaml = (repo / "dvc.yaml").read_text(encoding="utf-8")
    dvc_yaml += (
        "  eval_case:\n"
        "    foreach: ${cases}\n"
        "    do:\n"
        "      cmd: python3 code/run_case.py results/case_${key}/m.json ${volt.tol_v}\n"
        "      deps:\n"
        "        - code/run_case.py\n"
        "        - code/lib\n"
        "        - ${item.src}\n"
        "      params:\n"
        "        - volt\n"
        "      metrics:\n"
        "        - results/case_${key}/m.json:\n"
        "            cache: false\n"
    )
    write(repo / "dvc.yaml", dvc_yaml)
    sh(DVC + ["repro", "-q", "eval_case@c1"], repo)
    write(
        repo / "claims/C-050.md",
        "---\nid: C-050\nstatement: 模板与小目录依赖测试\ndepends_on: []\nevidence:\n"
        "  - stage: eval_case@c1\n    metric: results/case_c1/m.json:val\n    value: \"1.0\"\n---\n",
    )
    commit_all(repo, "add dvc data stage, foreach interpolation, yaml12 params, and dir dep")

    # 3) 验证 DvcGraph 正确加载 .dvc 数据源并接入上游 DAG，且纯 YAML 回退也能展开模板
    g = claims_mod.DvcGraph(repo)
    assert "data/sub/raw.txt.dvc" in g.stages and g.stages["data/sub/raw.txt.dvc"].is_data_source
    assert g.stages["data/sub/raw.txt.dvc"].outs == ["data/sub/raw.txt"]
    assert "data/sub/raw.txt.dvc" in g.upstreams["eval_case@c1"]
    assert "1e-09" in str(g.named_stages["eval_case@c1"].cmd) or "1e-9" in str(g.named_stages["eval_case@c1"].cmd)
    pure = claims_mod._parse_dvc_yaml_pure(repo)
    assert "eval_case@c1" in pure and "data/sub/raw.txt" in pure["eval_case@c1"].deps
    assert "${" not in str(pure["eval_case@c1"].cmd)

    # 4) 干净状态下全量与 --fast 均返回 0（无命令插值误报，无 YAML 1.1/1.2 1.0e-9 vs 1e-09 误报）
    r_full = claims(repo, "stale")
    r_fast = claims(repo, "stale", "--fast")
    assert r_full.returncode == 0, r_full.stdout + r_full.stderr
    assert r_fast.returncode == 0, r_fast.stdout + r_fast.stderr

    # 5) 同字节修改小代码目录内文件：--fast 与全量均捕获 code/lib modified
    edit(repo / "code/lib/helper.py", "FACTOR = 1.0", "FACTOR = 2.0")
    r_full_dir = claims(repo, "stale")
    r_fast_dir = claims(repo, "stale", "--fast")
    assert r_full_dir.returncode == 1 and "code/lib modified" in r_full_dir.stdout, r_full_dir.stdout
    assert r_fast_dir.returncode == 1 and "code/lib modified" in r_fast_dir.stdout, r_fast_dir.stdout

    # 6) 还原目录后把 bool true 改为 int 1：--fast 也能区分 bool 与 int
    edit(repo / "code/lib/helper.py", "FACTOR = 2.0", "FACTOR = 1.0")
    edit(repo / "params.yaml", "flag: true", "flag: 1")
    r_fast_bool = claims(repo, "stale", "--fast")
    assert r_fast_bool.returncode == 1 and "params.yaml:volt modified" in r_fast_bool.stdout, r_fast_bool.stdout


# ============================================================================
# v2 升级测试（纯体系三：D-.basis / Q- Defeater / 论文禁 work/ 门禁 / trace AST）
# ============================================================================


def test_v2_rejects_retired_a_prefix_and_enforces_d_basis(repo):
    """v2 退役 A- 编号，强校验 D-.basis 三选一及 assumed 染色暴露与可选体检证据降级。"""
    # 1) A-001 报错
    write(repo / "claims/A-001.md", "---\nid: A-001\nstatement: 旧前提\ndepends_on: []\nevidence: []\n---\n")
    r_a = claims(repo, "check")
    assert r_a.returncode == 1 and "v2 仅支持 D-（决策/前提）、C-（结论）、Q-（质疑/反证）" in r_a.stdout, r_a.stdout
    (repo / "claims/A-001.md").unlink()

    # 2) D- 缺 basis / external 缺 source / empirical 缺证据或依赖
    write(repo / "claims/D-010.md", "---\nid: D-010\nstatement: 缺 basis\ndepends_on: []\nevidence: []\n---\n")
    decision(repo, "D-011", basis="external", source="")
    decision(repo, "D-012", basis="empirical", source="")
    r_bad = claims(repo, "check")
    assert r_bad.returncode == 1
    for msg in (
        "D-010: D- 必须写 basis",
        "D-011: basis=external 必须提供 source",
        "D-012: basis=empirical 必须提供 evidence 或 depends_on",
    ):
        assert msg in r_bad.stdout, (msg, r_bad.stdout)

    # 清理无效测试条目，改为合法 empirical 与 assumed
    (repo / "claims/D-010.md").unlink()
    decision(repo, "D-011", basis="external", source="Kundur 1994 Ch.12")
    decision(repo, "D-012", basis="empirical", source="", stage="exp14", value="0.82")
    # assumed 缺 scope 与正文 -> 告警；写明边界 -> 0 告警
    write(repo / "claims/D-013.md", "---\nid: D-013\nbasis: assumed\nstatement: 分母线负荷均分\ndepends_on: []\nevidence: []\n---\n")
    r_warn = claims(repo, "check")
    assert r_warn.returncode == 0 and "D-013: basis=assumed 建议在 scope 或正文写明适用边界" in r_warn.stdout, r_warn.stdout

    # 给 D-013 补边界与可选体检证据，下游 C-050 应染成「有条件支撑」并在 RESEARCH.md 曝光
    decision(repo, "D-013", basis="assumed", source="", scope="仅 case39 静态断面", stage="exp14", value="0.82")
    claim(repo, "C-050", deps=["D-013"])
    assert claims(repo, "check", "--strict").returncode == 0
    assert "# D-013（暂定假设）" in claims(repo, "show", "D-013").stdout
    out_c50 = claims(repo, "show", "C-050").stdout
    assert "# C-050（有条件支撑：依赖暂定假设 D-013）" in out_c50, out_c50
    assert "风险染色：暂定假设 D-013" in out_c50, out_c50
    assert claims(repo, "index").returncode == 0
    head = (repo / "RESEARCH.md").read_text(encoding="utf-8")
    assert "## 假设与残余风险暴露" in head
    assert "- 暂定假设 D-013（影响 1 条结论）：D-013 的陈述 [边界: 仅 case39 静态断面]" in head, head
    assert "有条件支撑 1" in head, head

    # D-013 挂的体检证据过期 -> D-013 与下游 C-050 退化为待验证
    edit(repo / "code/prep.py", '"scale": 1.0', '"scale": 1.3')
    assert "# D-013（待验证：证据过期或数值已变" in claims(repo, "show", "D-013").stdout
    assert "# C-050（待验证：依赖的 D-013 未支撑）" in claims(repo, "show", "C-050").stdout

    # new --kind D 必须指定 --basis
    assert claims(repo, "new", "--kind", "D", "--statement", "无 basis").returncode == 1
    assert claims(repo, "new", "--kind", "D", "--basis", "external", "--source", "IEEE 2020", "--statement", "标准口径").returncode == 0


def test_v2_question_defeater_lifecycle_and_auto_reopen(repo):
    """v2 Q- 独立质疑全生命周期：open 阻断传导、impact、resolve、证据/依据失效自动重开、residual_risk 染色、校验拦截。"""
    # 1) 新建 open 质疑挂载到 C-009
    r_newq = claims(repo, "new", "--kind", "Q", "--target", "C-009", "--statement", "样本覆盖是否足够")
    assert r_newq.returncode == 0 and (repo / "claims/Q-001.md").exists(), r_newq.stdout + r_newq.stderr

    # C-009 及其下游 C-012 / C-015 全部受质疑；无关的 C-020 不受影响
    assert "# C-009（受质疑：存在未决质疑 Q-001）" in claims(repo, "show", "C-009").stdout
    assert "# C-012（受质疑：依赖的 C-009（Q-001） 受质疑）" in claims(repo, "show", "C-012").stdout
    assert "# C-015（受质疑：" in claims(repo, "show", "C-015").stdout
    assert "# C-020（已支撑）" in claims(repo, "show", "C-020").stdout

    # check 普通模式 0 错，--strict 因未决质疑返回 1
    assert claims(repo, "check").returncode == 0
    r_st = claims(repo, "check", "--strict")
    assert r_st.returncode == 1 and "未决质疑：Q-001" in r_st.stdout and "受质疑：C-009、C-012、C-015" in r_st.stdout, r_st.stdout

    # RESEARCH.md 置顶未决质疑与受质疑条目
    assert claims(repo, "index").returncode == 0
    head = (repo / "RESEARCH.md").read_text(encoding="utf-8")
    assert "- 未决质疑：Q-001（目标 C-009）：样本覆盖是否足够" in head, head
    assert "- 受质疑：C-009（存在未决质疑 Q-001）" in head, head
    assert "受质疑 3" in head and "未决 1" in head, head

    # impact Q-001 反向追踪所有受影响下游且不改动文件
    before = digest(repo / "claims")
    r_imp = claims(repo, "impact", "Q-001")
    assert r_imp.returncode == 0 and "C-009" in r_imp.stdout and "C-015 → C-012 → C-009 → Q-001" in r_imp.stdout, r_imp.stdout
    assert digest(repo / "claims") == before

    # 2) resolve --status resolved 必须带依据
    assert claims(repo, "resolve", "Q-001", "--status", "resolved").returncode == 1
    claim(repo, "C-030", stage="exp14", value="0.82")
    r_res = claims(repo, "resolve", "Q-001", "--status", "resolved", "--resolved-by", "C-030")
    assert r_res.returncode == 0, r_res.stdout + r_res.stderr
    assert "# Q-001（已解决）" in claims(repo, "show", "Q-001").stdout
    assert "# C-009（已支撑）" in claims(repo, "show", "C-009").stdout
    assert "# C-015（已支撑）" in claims(repo, "show", "C-015").stdout
    assert claims(repo, "check", "--strict").returncode == 0

    # 3) 自动重开 #1：解决依据 C-030 被撤回 -> Q-001 自动重开，下游自动重新受质疑
    set_status(repo, "C-030", "retracted")
    out_q1 = claims(repo, "show", "Q-001").stdout
    assert "# Q-001（未决质疑：解决依据未满足：C-030(已撤回)）" in out_q1, out_q1
    assert "# C-009（受质疑：存在未决质疑 Q-001）" in claims(repo, "show", "C-009").stdout
    assert "# C-012（受质疑：" in claims(repo, "show", "C-012").stdout

    # 4) 转为 residual_risk：解除受质疑，下游转为「有条件支撑」并在首页风险区曝光
    assert claims(repo, "resolve", "Q-001", "--status", "residual_risk").returncode == 0
    assert "# Q-001（残余风险）" in claims(repo, "show", "Q-001").stdout
    assert "# C-009（有条件支撑：含残余风险 Q-001）" in claims(repo, "show", "C-009").stdout
    assert "# C-015（有条件支撑：含残余风险 Q-001）" in claims(repo, "show", "C-015").stdout
    assert claims(repo, "index").returncode == 0
    head2 = (repo / "RESEARCH.md").read_text(encoding="utf-8")
    assert "- 残余风险 Q-001（涉及 C-009）：样本覆盖是否足够" in head2, head2

    # 5) 自动重开 #2：凭 DVC evidence 解决的 Q-002，当证据过期时自动重开
    question(repo, "Q-002", ["C-020"], status="resolved", stage="exp14", value="0.82")
    assert "# Q-002（已解决）" in claims(repo, "show", "Q-002").stdout
    assert "# C-020（已支撑）" in claims(repo, "show", "C-020").stdout
    edit(repo / "code/prep.py", '"scale": 1.0', '"scale": 1.4')
    assert "# Q-002（未决质疑：解决证据已过期或数值已变" in claims(repo, "show", "Q-002").stdout
    assert "# C-020（受质疑：存在未决质疑 Q-002）" in claims(repo, "show", "C-020").stdout

    # 6) check 拦截非法 Q- 配置（Q- 写进 depends_on、缺 targets、resolved 无依据、非法 resolved_by）
    claim(repo, "C-090", deps=["Q-001"])
    write(repo / "claims/Q-003.md", "---\nid: Q-003\nstatus: resolved\nstatement: 缺目标无依据\ntargets: []\nevidence: []\n---\n")
    question(repo, "Q-004", ["C-999"], status="resolved", resolved_by=["not_a_commit_or_id"])
    r_err = claims(repo, "check")
    assert r_err.returncode == 1
    for expected in (
        "C-090: 不能把质疑 Q-001 写进 depends_on",
        "Q-003: Q- 必须提供非空列表 targets",
        "Q-003: status=resolved 必须提供 evidence 或 resolved_by",
        "Q-004: targets 中的 C-999 不存在",
        "Q-004: resolved_by 中的「not_a_commit_or_id」既不是现有条目编号，也不是 7–40 位提交哈希",
    ):
        assert expected in r_err.stdout, (expected, r_err.stdout)


def test_v2_bridge_propagates_challenged_and_taints(pair):
    """v2 跨仓 Bridge 穿透传导上游 assumed 染色、open Q- 受质疑阻断与 residual_risk 残余风险。"""
    up, down, pin = pair
    # 上游新增 assumed 决策与受其染色的结论 C-005
    decision(up, "D-002", basis="assumed", source="", scope="上游边界")
    claim(up, "C-005", deps=["D-002"])
    pin2 = commit_all(up, "add assumed D-002 and C-005")
    ext_claim(down, "C-020", "p31a:C-005", pin2)
    commit_all(down, "pin C-005")

    out_c20 = claims(down, "show", "C-020").stdout
    assert "# C-020（有条件支撑：依赖暂定假设 p31a:D-002）" in out_c20, out_c20
    assert f"p31a:C-005（上游有条件支撑，锁定 {pin2[:8]}）" in out_c20, out_c20

    # 上游对已锁定的 C-001 新增独立 Q-001（未改动 C-001.md），下游 C-010/C-011 立即受质疑
    question(up, "Q-001", ["C-001"], status="open")
    out_c10 = claims(down, "show", "C-010").stdout
    assert "# C-010（受质疑：依赖的 p31a:C-001（存在未决质疑 Q-001） 受质疑）" in out_c10, out_c10
    assert "上游受质疑" in out_c10, out_c10
    assert "# C-011（受质疑：" in claims(down, "show", "C-011").stdout

    # 上游将 Q-001 转为 residual_risk -> 下游 C-010/C-011 自动解除受质疑并染上 p31a:Q-001
    assert claims(up, "resolve", "Q-001", "--status", "residual_risk").returncode == 0
    assert "# C-010（有条件支撑：含残余风险 p31a:Q-001）" in claims(down, "show", "C-010").stdout
    assert "# C-011（有条件支撑：含残余风险 p31a:Q-001）" in claims(down, "show", "C-011").stdout


def test_v2_paper_auto_gate_blocks_work_and_allows_exploratory(repo):
    """v2 论文自动门禁：未进论文的探索结论可自由引用 work/；一旦被 paper/ 引用即自动拦截，且不受无关 Q- 兄弟目标误伤。"""
    write(repo / "work/probe.py", 'import json, os\nos.makedirs("work/out", exist_ok=True)\njson.dump({"v": 1}, open("work/out/m.json", "w"))\n')
    sh(DVC + ["stage", "add", "-q", "-n", "probe_work", "-d", "work/probe.py",
              "-M", "work/out/m.json", "python3 work/probe.py"], repo)
    sh(DVC + ["repro", "-q", "-s", "probe_work"], repo)

    # 1) 未进论文的探索结论 C-080 指向 work/ -> 放行
    write(repo / "claims/C-080.md",
          "---\nid: C-080\nstatement: 探索性试算\ndepends_on: []\nevidence:\n"
          "  - stage: probe_work\n    metric: work/out/m.json:v\n    value: \"1\"\n---\n")
    # 即使有 Q-010 同时指向进论文的 C-009 和探索区的 C-080，也不得把 C-080 的 work/ 误算到 C-009 头上
    question(repo, "Q-010", ["C-009", "C-080"], status="open")
    assert claims(repo, "check").returncode == 0

    # 2) 一旦下游 C-081 通过 paper: 或 .tex %C-081 进论文，自动报错拦截 work/
    claim(repo, "C-081", deps=["C-080"], extra='paper: "Sec 4.2"\n')
    r_blk = claims(repo, "check")
    assert r_blk.returncode == 1
    assert "论文引用的 C-081 关联了排除探索路径（work/" in r_blk.stdout, r_blk.stdout
    assert "C-009 关联了排除探索路径" not in r_blk.stdout, r_blk.stdout

    # 3) 上游 D- 的 refs 指向 work/ 且被论文结论依赖时同样拦截
    (repo / "claims/C-081.md").unlink()
    decision(repo, "D-080", basis="assumed", source="", scope="边界", extra='refs:\n  - "work/probe.py"\n')
    claim(repo, "C-082", deps=["D-080"])
    write(repo / "paper/extra.tex", "正文引用。 %C-082\n")
    r_blk2 = claims(repo, "check")
    assert r_blk2.returncode == 1 and "论文引用的 C-082 关联了排除探索路径（work/probe.py）" in r_blk2.stdout, r_blk2.stdout


def test_v2_scope_block_and_trace_ast_reverse_extraction(repo):
    """v2 RESEARCH.md 顶部范围边界块 + claims.py trace 全景自动抽离（DVC DAG + Python AST 常量/调用图 + .m 回退 + 覆盖对账 + 失效 refs）。"""
    write(repo / "claims/_config.yaml", (
        "project_scope: \"仅研究静态 N-1 安全边界计算，不含暂态机电仿真\"\n"
        "out_of_scope:\n"
        "  - \"暂态功角稳定\"\n"
        "  - \"通信延时建模\"\n"
    ))
    write(repo / "params.yaml", "model:\n  tol: 0.005\n")
    write(repo / "code/math_lib.py", (
        "def compute_margin(x):\n"
        "    for i in range(5):\n"
        "        pass\n"
        "    scale = 0.73\n"
        "    offset = -2.5\n"
        "    return round(x * scale + offset + 1 + 0.5, 4)\n\n"
        "def helper_unused():\n"
        "    return 999.9\n"
    ))
    write(repo / "code/pipeline.py", (
        "import json, os\n"
        "from math_lib import compute_margin\n\n"
        "def parse_args():\n"
        "    return None\n\n"
        "def main():\n"
        "    parse_args()\n"
        "    v = compute_margin(10)\n"
        "    os.makedirs('results/pipe', exist_ok=True)\n"
        "    json.dump({'margin': v}, open('results/pipe/m.json', 'w'))\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    ))
    write(repo / "code/legacy.m", "function y = calc_bus_split(x)\n  y = x * 0.5;\nend\n")
    sh(DVC + ["stage", "add", "-q", "-n", "s_pipe", "-d", "code/pipeline.py", "-d", "code/math_lib.py",
              "-d", "code/legacy.m", "-p", "model.tol", "-M", "results/pipe/m.json",
              "python3 code/pipeline.py"], repo)
    sh(DVC + ["repro", "-q", "-s", "s_pipe"], repo)
    write(repo / "claims/C-060.md",
          "---\nid: C-060\nstatement: 管道裕度结论\nscope: case39\npaper: Sec 4\n"
          "depends_on: []\nevidence:\n"
          "  - stage: s_pipe\n    metric: results/pipe/m.json:margin\n    value: \"6.3\"\n---\n")

    # 1) RESEARCH.md 顶部渲染「研究范围边界」
    assert claims(repo, "index").returncode == 0
    head = (repo / "RESEARCH.md").read_text(encoding="utf-8")
    assert "## 研究范围边界" in head and "仅研究静态 N-1 安全边界计算" in head and "暂态功角稳定；通信延时建模" in head, head
    assert head.index("## 研究范围边界") < head.index("## 待处理")

    # 2) trace C-060：默认仅折叠 parse_args（不默认藏 main）、抽离非平凡常量（且 -2.5 不重复出 2.5）、标出未覆盖缺口、支持 .m 回退
    r_tr = claims(repo, "trace", "C-060")
    assert r_tr.returncode == 0, r_tr.stdout + r_tr.stderr
    out = r_tr.stdout
    assert "核心范围：仅研究静态 N-1 安全边界计算" in out, out
    assert "## 概览与复审热点" in out, out
    assert "[s_pipe]" in out and "⚠ 流程无 D- 依据（待复审）" in out, out
    assert "`code/math_lib.py::compute_margin`" in out and "0.73, -2.5" in out, out
    assert ", 2.5]" not in out and "helper_unused" not in out, out
    assert "`code/pipeline.py::main`" in out and "`code/pipeline.py::parse_args`" not in out, out
    assert "`code/legacy.m::calc_bus_split`" in out and "非 Python 脚本" in out, out
    assert "参数 `params.yaml:model.tol` = `0.005`" in out, out
    assert "⚠ 函数无 D- 覆盖（待复审）" in out, out

    # 3) --all-funcs 展开被折叠的 parse_args
    r_all = claims(repo, "trace", "C-060", "--all-funcs")
    assert r_all.returncode == 0 and "`code/pipeline.py::main`" in r_all.stdout and "`code/pipeline.py::parse_args`" in r_all.stdout, r_all.stdout

    # 4) 补挂 D-060 的 stages 与 refs（含一条故意写错的失效 ref）并用 --paper 复审对账
    decision(repo, "D-060", basis="assumed", source="", scope="仅 case39",
             extra='stages:\n  - s_pipe\nrefs:\n  - "code/math_lib.py::compute_margin"\n  - "code/math_lib.py::ghost_fn"\n')
    write(repo / "claims/C-060.md",
          "---\nid: C-060\nstatement: 管道裕度结论\nscope: case39\npaper: Sec 4\n"
          "depends_on:\n  - id: D-060\n    why: 采用该裕度公式\nevidence:\n"
          "  - stage: s_pipe\n    metric: results/pipe/m.json:margin\n    value: \"6.3\"\n---\n")
    r_paper = claims(repo, "trace", "--paper")
    assert r_paper.returncode == 0, r_paper.stdout + r_paper.stderr
    pout = r_paper.stdout
    assert "D-060[assumed ✓]" in pout, pout
    assert "✓ D-060[assumed]（函数级）" in pout, pout
    assert "⚠ 暂定假设 D-060：D-060 的陈述 [边界: 仅 case39]" in pout, pout
    assert "D-060 的 refs 失效：`code/math_lib.py::ghost_fn` 不存在" in pout, pout


# ============================================================================
# v2.1 实战修复测试（refs 粒度 / 严格忽略与无截断 / 函数内导入 / Q- 自指与真哈希 / 热点与 --diff）
# ============================================================================


def test_v2_1_refs_granularity_strict_ignore_and_no_const_truncation(repo):
    """v2.1: 区分函数级 ✓ 与文件级通配 ~；trace_ignore_funcs 含常量亦严格生效；trace_ignore_paths 支持 glob；常量不被 [:8] 截断。"""
    write(repo / "claims/_config.yaml", (
        "trace_ignore_funcs:\n"
        "  - parse_args\n"
        "  - main\n"
        "  - style_ax\n"
        "trace_ignore_paths:\n"
        "  - \"**/make_*figs*.py\"\n"
    ))
    write(repo / "code/viz/make_demo_figs.py", (
        "def plot_curve():\n"
        "    dpi = 300\n"
        "    alpha = 0.72\n"
        "    return dpi + alpha\n"
    ))
    write(repo / "code/algo.py", (
        "import json, os\n"
        "from viz.make_demo_figs import plot_curve\n\n"
        "def style_ax():\n"
        "    return 0.55 + 14.5\n\n"
        "def core_fn():\n"
        "    vals = [11.1, 12.2, 13.3, 14.4, 15.5, 16.6, 17.7, 18.8, 19.9, 20.1, 21.2, 22.3]\n"
        "    return sum(vals)\n\n"
        "def extra_fn():\n"
        "    return 0.42\n\n"
        "def main():\n"
        "    seed = 20261227\n"
        "    style_ax()\n"
        "    plot_curve()\n"
        "    v = round(core_fn() + extra_fn() + seed * 0, 2)\n"
        "    os.makedirs('results/algo', exist_ok=True)\n"
        "    json.dump({'v': v}, open('results/algo/m.json', 'w'))\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    ))
    sh(DVC + ["stage", "add", "-q", "-n", "s_algo", "-d", "code/algo.py", "-d", "code/viz/make_demo_figs.py",
              "-M", "results/algo/m.json", "python3 code/algo.py"], repo)
    sh(DVC + ["repro", "-q", "-s", "s_algo"], repo)
    # D-070 只写文件级路径，D-071 只精确点名 core_fn
    decision(repo, "D-070", basis="empirical", source="", stage="s_algo", value="200.42",
             extra='refs:\n  - "code/algo.py"\n')
    decision(repo, "D-071", basis="empirical", source="", stage="s_algo", value="200.42",
             extra='refs:\n  - "code/algo.py::core_fn"\n')
    write(repo / "claims/C-070.md",
          "---\nid: C-070\nstatement: 粒度与忽略验证\ndepends_on:\n  - id: D-070\n    why: 文件级\n  - id: D-071\n    why: 函数级\n"
          "evidence:\n  - stage: s_algo\n    metric: results/algo/m.json:v\n    value: \"200.42\"\n---\n")

    r = claims(repo, "trace", "C-070", "--no-stale")
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout
    # 1) 严格忽略：含常量的 main / style_ax 以及 glob 命中的 make_demo_figs.py 全部从函数列表隐藏
    func_sec = out.split("## 2. 本仓函数与非平凡常量")[1]
    assert "`code/algo.py::main`" not in out and "`code/algo.py::style_ax`" not in out, out
    assert "plot_curve" not in out and "make_demo_figs.py" not in func_sec, out
    # 2) 函数级 ✓ 与文件级通配 ~ 明确区分
    assert "✓ D-071[empirical]（函数级）" in out, out
    assert "~ D-070[empirical]（文件级通配）" in out, out
    assert "函数级精覆盖 1 / 文件级通配 1 / 未覆盖 0 / 共 2 项" in out, out
    # 3) 12 个常量全部展示，第 9-12 个不被 [:8] 吞掉
    assert "19.9, 20.1, 21.2, 22.3" in out, out

    # 4) --all-funcs 展开被忽略函数与 glob 路径
    r_all = claims(repo, "trace", "C-070", "--no-stale", "--all-funcs")
    assert r_all.returncode == 0
    for sym in ("`code/algo.py::main`", "`code/algo.py::style_ax`", "`code/viz/make_demo_figs.py::plot_curve`"):
        assert sym in r_all.stdout, (sym, r_all.stdout)


def test_v2_1_local_imports_submodule_and_callback_ast(repo):
    """v2.1: 函数体内延迟 import（含带 __init__.py 的子模块导入）、高阶回调符号捕获与 .cpp 依赖文件可见。"""
    write(repo / "code/pkg/__init__.py", "PKG_VER = 1\n")
    write(repo / "code/pkg/submod.py", "def sub_calc(x):\n    return x * 0.618\n")
    write(repo / "code/pkg/lazy_lib.py", (
        "def lazy_kernel(x):\n"
        "    return x * 0.314\n\n"
        "def cb_worker(x):\n"
        "    return x + 2.718\n"
    ))
    write(repo / "code/ext.cpp", "double fast_op(double x) { return x * 1.5; }\n")
    write(repo / "code/run_lazy.py", (
        "import json, os, sys\n"
        "sys.path.insert(0, 'code')\n\n"
        "def run_step():\n"
        "    from pkg import submod\n"
        "    from pkg.lazy_lib import lazy_kernel, cb_worker\n"
        "    dispatch = {'w': cb_worker}\n"
        "    v = round(submod.sub_calc(1) + lazy_kernel(1) + list(map(dispatch['w'], [1]))[0], 3)\n"
        "    return v\n\n"
        "def main():\n"
        "    v = run_step()\n"
        "    os.makedirs('results/lazy', exist_ok=True)\n"
        "    json.dump({'v': v}, open('results/lazy/m.json', 'w'))\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    ))
    sh(DVC + ["stage", "add", "-q", "-n", "s_lazy", "-d", "code/run_lazy.py", "-d", "code/ext.cpp",
              "-M", "results/lazy/m.json", "python3 code/run_lazy.py"], repo)
    sh(DVC + ["repro", "-q", "-s", "s_lazy"], repo)
    write(repo / "claims/C-075.md",
          "---\nid: C-075\nstatement: 延迟导入与回调验证\ndepends_on: []\n"
          "evidence:\n  - stage: s_lazy\n    metric: results/lazy/m.json:v\n    value: \"4.65\"\n---\n")

    r = claims(repo, "trace", "C-075", "--no-stale")
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout
    assert "`code/pkg/submod.py::sub_calc`" in out and "0.618" in out, out
    assert "`code/pkg/lazy_lib.py::lazy_kernel`" in out and "0.314" in out, out
    assert "`code/pkg/lazy_lib.py::cb_worker`" in out and "2.718" in out, out
    assert "`code/ext.cpp`" in out and "非 Python 文件" in out, out


def test_v2_1_q_self_reference_fake_commit_and_memo_isolation(repo):
    """v2.1: Q- resolved_by 拦截自指/下游闭环、git cat-file 验真 commit 哈希、Status 破环不污染 memo、原地修复单凭 evidence 即可闭环。"""
    assert claims(repo, "new", "--kind", "Q", "--target", "C-009", "--statement", "核查原地修复闭环").returncode == 0

    # 1) CLI resolve 拒绝指向自身 target、下游、及伪造 commit hash
    r_self = claims(repo, "resolve", "Q-001", "--status", "resolved", "--resolved-by", "C-009")
    assert r_self.returncode == 1 and "自指死锁" in r_self.stderr, r_self.stderr
    r_down = claims(repo, "resolve", "Q-001", "--status", "resolved", "--resolved-by", "C-012")
    assert r_down.returncode == 1 and "自指死锁" in r_down.stderr, r_down.stderr
    r_fake = claims(repo, "resolve", "Q-001", "--status", "resolved", "--resolved-by", "deadbeef")
    assert r_fake.returncode == 1 and "在当前 git 仓库中不存在" in r_fake.stderr, r_fake.stderr

    # 2) 手改写入自指与伪造哈希：check 全部拦截，且 show 与求值顺序无关（不污染 memo）
    question(repo, "Q-001", ["C-009"], status="resolved", resolved_by=["C-009"])
    question(repo, "Q-002", ["C-020"], status="resolved", resolved_by=["abcdef1"])
    r_chk = claims(repo, "check")
    assert r_chk.returncode == 1
    assert "Q-001: resolved_by 不能指向自身质疑目标 C-009" in r_chk.stdout, r_chk.stdout
    assert "Q-002: resolved_by 中的提交哈希「abcdef1」在当前 git 仓库中不存在" in r_chk.stdout, r_chk.stdout
    assert "未决质疑：解决依据未满足：C-009(自指闭环)" in claims(repo, "show", "Q-001", "--no-stale").stdout
    assert "# C-009（受质疑：存在未决质疑 Q-001）" in claims(repo, "show", "C-009", "--no-stale").stdout

    # 3) 仅凭通过校验的 DVC evidence（无需 resolved_by）或真实 git HEAD 哈希均可干净闭环
    (repo / "claims/Q-002.md").unlink()
    question(repo, "Q-001", ["C-009"], status="resolved", stage="exp14", value="0.82")
    assert claims(repo, "check", "--strict").returncode == 0
    assert "# C-009（已支撑）" in claims(repo, "show", "C-009").stdout

    real_head = sh(["git", "rev-parse", "--short=10", "HEAD"], repo).stdout.strip()
    question(repo, "Q-001", ["C-009"], status="open")
    r_ok = claims(repo, "resolve", "Q-001", "--status", "resolved", "--resolved-by", real_head)
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    assert claims(repo, "check", "--strict").returncode == 0


def test_v2_1_trace_summary_hotspots_and_incremental_diff(repo):
    """v2.1: trace --summary 热点 Top-10 摘要与 --diff <ref> AST 语义增量复审（免疫纯行号偏移）。"""
    write(repo / "code/inc.py", (
        "import json, os\n\n"
        "def stable_fn():\n"
        "    return 11.1 + 22.2\n\n"
        "def evolve_fn():\n"
        "    return 3.14\n\n"
        "def main():\n"
        "    v = round(stable_fn() + evolve_fn(), 2)\n"
        "    os.makedirs('results/inc', exist_ok=True)\n"
        "    json.dump({'v': v}, open('results/inc/m.json', 'w'))\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    ))
    sh(DVC + ["stage", "add", "-q", "-n", "s_inc", "-d", "code/inc.py",
              "-M", "results/inc/m.json", "python3 code/inc.py"], repo)
    sh(DVC + ["repro", "-q", "-s", "s_inc"], repo)
    write(repo / "claims/C-090.md",
          "---\nid: C-090\nstatement: 增量复审测试\ndepends_on: []\n"
          "evidence:\n  - stage: s_inc\n    metric: results/inc/m.json:v\n    value: \"36.44\"\n---\n")
    base_commit = commit_all(repo, "baseline for trace diff")

    # 1) 纯注释与空行移动 stable_fn 位置（AST 不变），修改 evolve_fn 常量并新增 brand_new_fn
    write(repo / "code/inc.py", (
        "import json, os\n"
        "# 新增几行注释导致下方行号整体偏移\n\n\n"
        "def stable_fn():\n"
        "    return 11.1 + 22.2\n\n"
        "def brand_new_fn():\n"
        "    return 42.5\n\n"
        "def evolve_fn():\n"
        "    return 6.28 + 9.81 + brand_new_fn()\n\n"
        "def main():\n"
        "    v = round(stable_fn() + evolve_fn(), 2)\n"
        "    os.makedirs('results/inc', exist_ok=True)\n"
        "    json.dump({'v': v}, open('results/inc/m.json', 'w'))\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    ))

    # 2) --summary 输出热点 Top-10 且不含冗长的逐 stage/逐函数全表
    r_sum = claims(repo, "trace", "C-090", "--no-stale", "--summary")
    assert r_sum.returncode == 0, r_sum.stdout + r_sum.stderr
    assert "## 概览与复审热点" in r_sum.stdout and "常量最密集函数 Top-10" in r_sum.stdout, r_sum.stdout
    assert "## 1. 流程与数据流" not in r_sum.stdout and "## 2. 本仓函数与非平凡常量" not in r_sum.stdout, r_sum.stdout

    # 3) --diff <base_commit>：跳过纯行号偏移的 stable_fn，精准报出 evolve_fn 的增删常量与 brand_new_fn 新增
    r_diff = claims(repo, "trace", "C-090", "--no-stale", "--diff", base_commit)
    assert r_diff.returncode == 0, r_diff.stdout + r_diff.stderr
    dout = r_diff.stdout
    assert f"## 增量复审（相对 `{base_commit}`）" in dout, dout
    assert "stable_fn" not in dout.split("## 增量复审")[1], dout
    assert "[改动]" in dout and "`code/inc.py::evolve_fn`" in dout, dout
    assert "新增常量: [6.28, 9.81]" in dout and "删去常量: [3.14]" in dout, dout
    assert "[新增]" in dout and "`code/inc.py::brand_new_fn`" in dout and "新增常量: [42.5]" in dout, dout

    # 4) --diff 指向不存在的 ref 时退出码 1
    r_bad_ref = claims(repo, "trace", "C-090", "--no-stale", "--diff", "nonexistent_ref_xyz")
    assert r_bad_ref.returncode == 1 and "不存在" in r_bad_ref.stderr, r_bad_ref.stderr


def test_v2_2_trace_check_figs_hardcoded_and_metric_write(repo):
    """v2.2: trace --check-figs 穿透 trace_ignore_paths 拦截绘图脚本硬编码数据数组与写指标文件，且放行合法布局常量。"""
    write(repo / "claims/_config.yaml", "trace_ignore_paths:\n  - \"code/viz/**\"\n")
    write(repo / "code/viz/make_bad_figs.py", (
        "import json, os\n\n"
        "def plot_bad():\n"
        "    scores = [0.812, 0.845, 0.923]\n"
        "    os.makedirs('results/fig_bad', exist_ok=True)\n"
        "    json.dump({'v': scores[0]}, open('results/fig_bad/m.json', 'w'))\n\n"
        "if __name__ == '__main__':\n"
        "    plot_bad()\n"
    ))
    write(repo / "code/viz/make_clean_figs.py", (
        "import json, os\n\n"
        "def plot_clean():\n"
        "    data = json.load(open('results/exp14/metrics.json'))\n"
        "    figsize = (6.4, 4.8, 1.25)\n"
        "    dot_offs = [-0.095, -0.055, 0.085]\n"
        "    ax_box = inset_axes([0.045, 0.24, 0.415, 0.62])\n"
        "    os.makedirs('figs', exist_ok=True)\n"
        "    open('figs/ok.png', 'wb').write(b'PNG')\n"
        "    return data, figsize, dot_offs, ax_box\n\n"
        "def inset_axes(box):\n"
        "    return box\n\n"
        "if __name__ == '__main__':\n"
        "    plot_clean()\n"
    ))
    sh(DVC + ["stage", "add", "-q", "-n", "s_fig_bad", "-d", "code/viz/make_bad_figs.py",
              "-M", "results/fig_bad/m.json", "python3 code/viz/make_bad_figs.py"], repo)
    sh(DVC + ["repro", "-q", "-s", "s_fig_bad"], repo)
    sh(DVC + ["stage", "add", "-q", "-n", "s_fig_clean", "-d", "code/viz/make_clean_figs.py",
              "-d", "results/exp14/metrics.json", "-o", "figs/ok.png",
              "python3 code/viz/make_clean_figs.py"], repo)
    sh(DVC + ["repro", "-q", "-s", "s_fig_clean"], repo)

    write(repo / "claims/C-091.md",
          "---\nid: C-091\nstatement: 绘图违规测试\ndepends_on: []\n"
          "evidence:\n  - stage: s_fig_bad\n    metric: results/fig_bad/m.json:v\n    value: \"0.812\"\n---\n")
    write(repo / "claims/C-092.md",
          "---\nid: C-092\nstatement: 绘图合规测试\ndepends_on: []\n"
          "evidence:\n  - stage: s_fig_clean\n    metric: results/exp14/metrics.json:summary.median_ratio\n    value: \"0.82\"\n---\n")

    r_bad = claims(repo, "trace", "C-091", "--no-stale", "--summary", "--check-figs")
    assert r_bad.returncode == 1, r_bad.stdout + r_bad.stderr
    assert "硬编码数据数组 `code/viz/make_bad_figs.py:L4` (scores)" in r_bad.stdout, r_bad.stdout
    assert "绘图脚本写数据/指标 `code/viz/make_bad_figs.py:L6` 调用 `dump(...)`" in r_bad.stdout, r_bad.stdout

    r_ok = claims(repo, "trace", "C-092", "--no-stale", "--summary", "--check-figs")
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    assert "✓ 未检出硬编码数据数组或指标写入" in r_ok.stdout, r_ok.stdout


def test_v2_2_verify_doc_md_pptx_conflicts_retired_and_stale_rev(repo):
    """v2.2: verify-doc 支持 .md/.pptx 绑定认证、冲突红牌、已替代旧数拦截、分诊不误杀与 git_rev 滞后门禁。"""
    import zipfile

    old_rev = sh(["git", "rev-parse", "--short=7", "HEAD"], repo).stdout.strip()
    # 增加一条已替代旧条目 C-008（旧数值 0.734），触发 claims/ 提交推进 HEAD
    claim(repo, "C-008", status="superseded", stage="exp14", value="0.734",
          extra="superseded_by: C-009\n")
    sh(["git", "add", "claims/C-008.md"], repo)
    sh(["git", "commit", "-qm", "add superseded C-008"], repo)

    # 1) 合规 Markdown（含精确小数、百分比、互补值与未入账背景数分诊）
    write(repo / "docs/clean.md", (
        f"# 汇报\n- git_rev: `{old_rev}`\n\n"
        "在 case39 上，C-009 的 summary.median_ratio 为 0.82（即 82.0%，降幅 18.0%），参考背景阈值 12.34。\n"
    ))
    r_clean = claims(repo, "verify-doc", "docs/clean.md")
    assert r_clean.returncode == 0, r_clean.stdout + r_clean.stderr
    assert "⚠ 文档基线滞后" in r_clean.stdout, r_clean.stdout
    assert "✓ 未检出与台账矛盾或已撤回旧数残留" in r_clean.stdout, r_clean.stdout
    assert "✓ L4 `0.82` ↔ C-009" in r_clean.stdout and "✓ L4 `82.0%` ↔ C-009" in r_clean.stdout, r_clean.stdout
    assert "? L4 `12.34`" in r_clean.stdout, r_clean.stdout

    # --fail-on-stale-rev 遇滞后 git_rev 返回退出码 1；--json 返回结构化报告
    r_stale = claims(repo, "verify-doc", "--fail-on-stale-rev", "--json", "docs/clean.md")
    assert r_stale.returncode == 1, r_stale.stdout + r_stale.stderr
    payload = json.loads(r_stale.stdout)
    assert payload["stale_rev_docs"] == 1 and payload["hard_conflicts"] == 0, payload

    # 2) 合规 .pptx（纯标准库生成最小 slide1.xml）
    pptx_path = repo / "docs/deck.pptx"
    pptx_path.parent.mkdir(parents=True, exist_ok=True)
    slide_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<p:cSld><p:spTree><p:sp><p:txBody><a:p>'
        '<a:r><a:t>case39 C-009 median_ratio = 0.82</a:t></a:r>'
        '</a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>'
    )
    with zipfile.ZipFile(pptx_path, "w") as zf:
        zf.writestr("ppt/slides/slide1.xml", slide_xml)
    r_ppt = claims(repo, "verify-doc", "docs/deck.pptx")
    assert r_ppt.returncode == 0 and "✓ L1 `0.82` ↔ C-009" in r_ppt.stdout, r_ppt.stdout

    # 3) 显式引用冲突、无编号叶子复合键冲突、以及已替代旧数残留均触发红牌（exit 1）
    write(repo / "docs/bad_active.md", "case39 上 C-009 的结果为 0.65。\n")
    r_bad1 = claims(repo, "verify-doc", "docs/bad_active.md")
    assert r_bad1.returncode == 1 and "L1 `0.65` [与最新台账冲突] → C-009" in r_bad1.stdout, r_bad1.stdout

    write(repo / "docs/bad_key.md", "在 case39 实验 exp14 上测得 median_ratio = 0.65。\n")
    r_bad2 = claims(repo, "verify-doc", "docs/bad_key.md")
    assert r_bad2.returncode == 1 and "L1 `0.65` [与最新台账冲突] → C-009" in r_bad2.stdout, r_bad2.stdout

    write(repo / "docs/bad_retired.md", "在 case39 实验 exp14 上，早期结论仍写成 0.734。\n")
    r_bad3 = claims(repo, "verify-doc", "docs/bad_retired.md")
    assert r_bad3.returncode == 1 and "L1 `0.734` [疑似残留已撤回/替代旧数] → C-008" in r_bad3.stdout, r_bad3.stdout


def test_v2_2_impact_sibling_premise_rescan(repo):
    """v2.2: impact 对结论或 Q- 质疑自动输出同前提（共用上游 D-）兄弟条目证伪回扫清单，且不修改仓库。"""
    claim(repo, "C-095", deps=["D-001"])
    question(repo, "Q-095", targets=["C-009"], status="open")
    before = digest(repo / "claims")

    r_c = claims(repo, "impact", "C-009")
    assert r_c.returncode == 0, r_c.stdout + r_c.stderr
    assert "## 同前提/跨仓关联条目（证伪回扫提示，仅供核对）" in r_c.stdout, r_c.stdout
    assert "C-095（已支撑）：C-095 的陈述；共依前提 D-001" in r_c.stdout, r_c.stdout

    r_q = claims(repo, "impact", "Q-095")
    assert r_q.returncode == 0, r_q.stdout + r_q.stderr
    assert "C-095（已支撑）：C-095 的陈述；共依前提 D-001" in r_q.stdout, r_q.stdout
    assert digest(repo / "claims") == before


def test_v2_2_expected_matrix_contract_in_check(repo):
    """v2.2: claims/_config.yaml 可选 expected_matrix 在 check 中拦截缺文件、缺键与样本分母缩水。"""
    write(repo / "claims/_config.yaml", (
        "expected_matrix:\n"
        "  - name: core_benchmark\n"
        "    file: results/matrix/summary.json\n"
        "    required_keys:\n"
        "      - grid_a.auroc\n"
        "      - grid_b.auroc\n"
        "    min_counts:\n"
        "      grid_a.n_samples: 100\n"
    ))

    # 1) 必交文件缺失
    r1 = claims(repo, "check")
    assert r1.returncode == 1
    assert "研究契约 core_benchmark: 必交指标文件 results/matrix/summary.json 不存在" in r1.stdout, r1.stdout

    # 2) 缺失必交键 + 样本缩水
    write(repo / "results/matrix/summary.json", json.dumps({
        "grid_a": {"auroc": 0.91, "n_samples": 45},
        "grid_b": {"auroc": None},
    }))
    r2 = claims(repo, "check")
    assert r2.returncode == 1
    assert "研究契约 core_benchmark: 必交指标键 results/matrix/summary.json:grid_b.auroc 为空" in r2.stdout, r2.stdout
    assert "研究契约 core_benchmark: 样本/分母缩水 results/matrix/summary.json:grid_a.n_samples = 45 < 契约下限 100" in r2.stdout, r2.stdout

    # 3) 全部满足时零报错通过
    write(repo / "results/matrix/summary.json", json.dumps({
        "grid_a": {"auroc": 0.91, "n_samples": 120},
        "grid_b": {"auroc": 0.88},
    }))
    r3 = claims(repo, "check")
    assert r3.returncode == 0, r3.stdout + r3.stderr
    assert "错误 0 个" in r3.stdout, r3.stdout



