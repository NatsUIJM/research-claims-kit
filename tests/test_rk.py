"""Comprehensive unit & adversarial end-to-end test suite for research-claims-kit v3 (`rk`)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from rk.cli import main as rk_main


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _init_git_repo(tmp_path: Path, name: str = "proj") -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "RK Tester")
    return repo


def _commit_all(repo: Path, msg: str = "commit") -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _run_rk(repo: Path, argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    rc = rk_main(["-C", str(repo), *argv])
    out = capsys.readouterr()
    return rc, out.out + out.err


def test_provenance_auto_sys_modules_and_late_edit_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Tests `rk run` auto sys.modules capture, dirty/sealed gating, and 3-2A late-edit prevention."""
    monkeypatch.setenv("RK_BLIND_LEDGER", str(tmp_path / "blind_ledger.jsonl"))
    repo = _init_git_repo(tmp_path)
    assert rk_main(["-C", str(repo), "init"]) == 0
    capsys.readouterr()

    (repo / "exp").mkdir()
    (repo / "data").mkdir()
    (repo / "data" / "in.txt").write_text("10\n", encoding="utf-8")
    (repo / "exp" / "helper.py").write_text("SCALE = 2.0\ndef compute(x): return x * SCALE\n", encoding="utf-8")
    (repo / "exp" / "unrelated.py").write_text("UNUSED = 999\n", encoding="utf-8")
    (repo / "exp" / "run_exp.py").write_text(
        "import json, pathlib, sys\n"
        "sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))\n"
        "import helper\n"
        "x = float(pathlib.Path('data/in.txt').read_text().strip())\n"
        "out = {'methods': {'proposed': {'score': helper.compute(x)}, 'baseline': {'score': 15.0}}, 'passed': True}\n"
        "pathlib.Path('results').mkdir(exist_ok=True)\n"
        "pathlib.Path('results/e1.json').write_text(json.dumps(out))\n",
        encoding="utf-8",
    )

    # 1. Running on dirty tree works (exploration) but marks manifest unsealed
    rc, _ = _run_rk(
        repo,
        ["run", "exp01", "--in", "data/in.txt", "--out", "results/e1.json", "--", sys.executable, "exp/run_exp.py"],
        capsys,
    )
    assert rc == 0
    m1 = json.loads((repo / "runs" / "exp01.manifest.json").read_text(encoding="utf-8"))
    assert m1["sealed"] is False
    assert m1["git"]["dirty"] is True
    assert "exp/helper.py" in m1["code_deps"]
    assert "exp/run_exp.py" in m1["code_deps"]
    assert "exp/unrelated.py" not in m1["code_deps"]

    # 2. Commit code cleanly -> re-run -> SEALED!
    _commit_all(repo, "clean code")
    rc, _ = _run_rk(
        repo,
        ["run", "exp01", "--in", "data/in.txt", "--out", "results/e1.json", "--", sys.executable, "exp/run_exp.py"],
        capsys,
    )
    assert rc == 0
    m2 = json.loads((repo / "runs" / "exp01.manifest.json").read_text(encoding="utf-8"))
    assert m2["sealed"] is True
    assert m2["git"]["dirty"] is False

    # Status is fresh
    rc, txt = _run_rk(repo, ["status", "--json"], capsys)
    assert rc == 0
    assert json.loads(txt)["runs"]["exp01"]["state"] == "fresh"

    # 3. Modifying an UNRELATED file does NOT cause false staleness (zero need for attest-compat!)
    (repo / "exp" / "unrelated.py").write_text("UNUSED = 1234\n", encoding="utf-8")
    rc, txt = _run_rk(repo, ["status", "--json"], capsys)
    assert rc == 0
    assert json.loads(txt)["runs"]["exp01"]["state"] == "fresh"

    # 4. Modifying an imported helper AFTER run (3-2A 19s late-edit bug) immediately marks STALE!
    (repo / "exp" / "helper.py").write_text("SCALE = 3.0\ndef compute(x): return x * SCALE\n", encoding="utf-8")
    rc, txt = _run_rk(repo, ["status", "--json"], capsys)
    assert rc == 1
    st = json.loads(txt)["runs"]["exp01"]
    assert st["state"] == "stale"
    assert any("exp/helper.py" in r for r in st["reasons"])


def test_single_step_default_vs_explicit_cascade_and_dag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Recipe mode defaults to single-step (like dvc repro -s) and only cascades with --cascade."""
    monkeypatch.setenv("RK_BLIND_LEDGER", str(tmp_path / "blind_ledger.jsonl"))
    repo = _init_git_repo(tmp_path)
    assert rk_main(["-C", str(repo), "init"]) == 0
    capsys.readouterr()

    (repo / "exp").mkdir()
    (repo / "exp" / "s1.py").write_text(
        "import pathlib; pathlib.Path('results').mkdir(exist_ok=True); "
        "pathlib.Path('results/s1.txt').write_text('v1\\n')\n",
        encoding="utf-8",
    )
    (repo / "exp" / "s2.py").write_text(
        "import pathlib; v = pathlib.Path('results/s1.txt').read_text().strip(); "
        "pathlib.Path('results/s2.txt').write_text(v + '_done\\n')\n",
        encoding="utf-8",
    )
    (repo / "rk.yaml").write_text(
        f"""steps:
  step1:
    cmd: "{sys.executable} exp/s1.py"
    out: [results/s1.txt]
  step2:
    cmd: "{sys.executable} exp/s2.py"
    in: [results/s1.txt]
    out: [results/s2.txt]
""",
        encoding="utf-8",
    )
    _commit_all(repo, "add recipes")

    assert _run_rk(repo, ["run", "step1"], capsys)[0] == 0
    assert _run_rk(repo, ["run", "step2"], capsys)[0] == 0
    assert (repo / "results" / "s2.txt").read_text().strip() == "v1_done"

    # Mutate step1 script -> step1 & step2 both stale
    (repo / "exp" / "s1.py").write_text(
        "import pathlib; pathlib.Path('results').mkdir(exist_ok=True); "
        "pathlib.Path('results/s1.txt').write_text('v2\\n')\n",
        encoding="utf-8",
    )
    _commit_all(repo, "update s1")

    # Running `rk run step2` WITHOUT --cascade does NOT touch step1!
    assert _run_rk(repo, ["run", "step2"], capsys)[0] == 0
    assert (repo / "results" / "s1.txt").read_text().strip() == "v1"

    # Running `rk run step2 --cascade` rebuilds step1 first, then step2!
    assert _run_rk(repo, ["run", "step2", "--cascade"], capsys)[0] == 0
    assert (repo / "results" / "s1.txt").read_text().strip() == "v2"
    assert (repo / "results" / "s2.txt").read_text().strip() == "v2_done"

    # Multi-target DAG rendering works without error (fixes `dvc dag` multi-arg bug)
    rc, dag_txt = _run_rk(repo, ["status", "--dag", "step1", "step2"], capsys)
    assert rc == 0
    assert "step2 [fresh]" in dag_txt and "step1 [fresh]" in dag_txt


def test_out_of_repo_blind_lock_blocks_second_touch_across_outdirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Out-of-repo blind lock refuses 2nd touch BEFORE running, even with a brand-new run_id & outdir."""
    ledger = tmp_path / "ext_ledger" / "blind.jsonl"
    monkeypatch.setenv("RK_BLIND_LEDGER", str(ledger))
    repo = _init_git_repo(tmp_path)
    assert rk_main(["-C", str(repo), "init"]) == 0
    capsys.readouterr()

    (repo / "exp").mkdir()
    (repo / "exp" / "blind.py").write_text(
        "import pathlib, sys; p = pathlib.Path(sys.argv[1]); p.parent.mkdir(parents=True, exist_ok=True); "
        "p.write_text('{\"r1u\": 0.005}')\n",
        encoding="utf-8",
    )
    _commit_all(repo, "blind script")

    # 1st touch succeeds
    rc, _ = _run_rk(
        repo,
        ["run", "blind_v1", "--blind", "c118pg:T", "--out", "results/b1/out.json", "--", sys.executable, "exp/blind.py", "results/b1/out.json"],
        capsys,
    )
    assert rc == 0
    assert (repo / "results" / "b1" / "out.json").is_file()

    # 2nd touch with DIFFERENT run_id and DIFFERENT out-dir is BLOCKED pre-execution!
    rc, out = _run_rk(
        repo,
        ["run", "blind_v2", "--blind", "c118pg:T", "--out", "results/b2/out.json", "--", sys.executable, "exp/blind.py", "results/b2/out.json"],
        capsys,
    )
    assert rc == 2
    assert "BLOCKED" in out
    assert not (repo / "results" / "b2" / "out.json").exists()

    # Explicit --allow-retest with reason succeeds and surfaces warning in RESEARCH.md & rk check
    rc, _ = _run_rk(
        repo,
        [
            "run", "blind_v2", "--blind", "c118pg:T", "--allow-retest", "--retest-reason", "fixed HVDC bug",
            "--out", "results/b2/out.json", "--", sys.executable, "exp/blind.py", "results/b2/out.json",
        ],
        capsys,
    )
    assert rc == 0
    assert _run_rk(repo, ["index"], capsys)[0] == 0
    assert "BLIND RETEST WARNING" in (repo / "RESEARCH.md").read_text(encoding="utf-8")


def test_full_json_falsification_rank_honesty_and_expected_matrix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Tests full-JSON sentinel detection, fake `#1` rank catch (C-019), and expected_matrix."""
    monkeypatch.setenv("RK_BLIND_LEDGER", str(tmp_path / "blind.jsonl"))
    repo = _init_git_repo(tmp_path)
    assert rk_main(["-C", str(repo), "init"]) == 0
    capsys.readouterr()

    (repo / "exp").mkdir()
    (repo / "exp" / "eval.py").write_text(
        "import json, pathlib\n"
        "pathlib.Path('results').mkdir(exist_ok=True)\n"
        "data = {\n"
        "  'n_samples': 50,\n"
        "  'n_n0_est_fail': 2,\n"
        "  'cf5': {'passed': False},\n"
        "  'methods': {\n"
        "    'proposed': {'auprc': 0.838, 'cost': 0.25},\n"
        "    'old_baseline': {'auprc': 0.848, 'cost': 0.22}\n"
        "  }\n"
        "}\n"
        "pathlib.Path('results/eval.json').write_text(json.dumps(data))\n",
        encoding="utf-8",
    )
    (repo / "rk.yaml").write_text(
        """storage: git_only
expected_matrix:
  - name: main_bench
    file: results/eval.json
    required_keys: ["methods.proposed", "methods.missing_linear"]
    min_counts: {"n_samples": 100}
""",
        encoding="utf-8",
    )
    _commit_all(repo, "setup eval")

    assert _run_rk(
        repo,
        ["run", "e_eval", "--out", "results/eval.json", "--", sys.executable, "exp/eval.py"],
        capsys,
    )[0] == 0

    # Create a claim falsely bragging `#1` while hiding `cf5.passed=False` and `n_n0_est_fail=2`
    rc, _ = _run_rk(
        repo,
        [
            "claim", "new", "C", "Proposed method ranks #1 on AUPRC",
            "--evidence", "e_eval:results/eval.json:methods.proposed.auprc:0.838",
        ],
        capsys,
    )
    assert rc == 0

    rc, out = _run_rk(repo, ["check", "--strict", "--json"], capsys)
    assert rc == 1
    rep = json.loads(out)
    cats = {(f["severity"], f["category"]) for f in rep["findings"]}
    msgs = " | ".join(f["message"] for f in rep["findings"])
    assert ("error", "rank_gate") in cats
    assert ("warning", "json_gate") in cats
    assert ("error", "matrix") in cats
    assert "old_baseline" in msgs
    assert "n_n0_est_fail" in msgs
    assert "cf5.passed" in msgs
    assert "denominator shrinkage" in msgs
    assert "missing_linear" in msgs


def test_zero_config_ast_anti_silent_scanner_and_allow_pragma(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Zero-config AST scanner catches silent except, SIGSEGV swallow, V_true fallback, and hardcoded fig."""
    monkeypatch.setenv("RK_BLIND_LEDGER", str(tmp_path / "blind.jsonl"))
    repo = _init_git_repo(tmp_path)
    assert rk_main(["-C", str(repo), "init"]) == 0
    capsys.readouterr()

    (repo / "exp").mkdir()
    (repo / "exp" / "bad_code.py").write_text(
        "def run(g, res, proc, xs):\n"
        "    V_hat = res.V if res.ok else g.V_true\n"
        "    if proc.returncode in (-11, 139):\n"
        "        pass\n"
        "    try:\n"
        "        1 / 0\n"
        "    except Exception:\n"
        "        pass\n"
        "    n_fail = 0\n"
        "    for x in xs:\n"
        "        try:\n"
        "            x()\n"
        "        except Exception:\n"
        "            continue\n"
        "    for x in xs:\n"
        "        try:\n"
        "            x()\n"
        "        except Exception:\n"
        "            n_fail += 1\n"
        "            continue\n"
        "    try:\n"
        "        1 / 0\n"
        "    except Exception:  # rk: allow(silent-except-pass): intentional demo\n"
        "        pass\n"
        "    return V_hat, n_fail\n",
        encoding="utf-8",
    )
    (repo / "exp" / "make_fig1.py").write_text(
        "def plot(ax):\n"
        "    ax.text(0.5, 0.5, 'Iwamoto 36/36 (100.0%)')\n",
        encoding="utf-8",
    )
    _commit_all(repo, "bad code")

    rc, out = _run_rk(repo, ["check", "--all-code", "--json"], capsys)
    assert rc == 1
    rep = json.loads(out)
    ast_msgs = [f["message"] for f in rep["findings"] if f["category"] == "ast_gate"]
    joined = "\n".join(ast_msgs)
    assert "truth fallback `V_true`" in joined
    assert "SIGSEGV" in joined
    assert "silent `except Exception: pass`" in joined
    assert "silent `except Exception: continue`" in joined
    assert "hardcoded metric literal" in joined
    # Only ONE silent-except-pass (the allowed one must be suppressed), and ONE silent-except-continue (counted one ok)
    assert sum("silent `except Exception: pass`" in m for m in ast_msgs) == 1
    assert sum("silent `except Exception: continue`" in m for m in ast_msgs) == 1


def test_claim_ergonomics_cross_repo_bind_audit_and_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Tests multi-ID show, 1-step supersede, Q- lifecycle, cross-repo commit pin, bind, audit, and auto-index hook."""
    monkeypatch.setenv("RK_BLIND_LEDGER", str(tmp_path / "blind.jsonl"))

    # Upstream repo
    up = _init_git_repo(tmp_path, "upstream")
    assert rk_main(["-C", str(up), "init"]) == 0
    capsys.readouterr()
    assert _run_rk(up, ["claim", "new", "D", "Standard IEEE case", "--basis", "external", "--source", "IEEE"], capsys)[0] == 0
    up_sha = _commit_all(up, "up init")

    # Downstream paper repo
    repo = _init_git_repo(tmp_path, "paper_repo")
    assert rk_main(["-C", str(repo), "init", "--hook"]) == 0
    capsys.readouterr()
    (repo / "exp").mkdir()
    (repo / "paper").mkdir()
    (repo / "exp" / "model.py").write_text(
        "MAGIC_COEFF = 2.40\n"
        "def score(): return 0.9612\n",
        encoding="utf-8",
    )
    (repo / "exp" / "main.py").write_text(
        "import json, pathlib, sys\n"
        "sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))\n"
        "import model\n"
        "pathlib.Path('results').mkdir(exist_ok=True)\n"
        "pathlib.Path('results/m.json').write_text(json.dumps({'acc': model.score()}))\n",
        encoding="utf-8",
    )
    (repo / "rk.yaml").write_text(
        """project_scope: "Test paper"
out_of_scope: ["proprietary data"]
storage: git_only
links:
  upstreams:
    up: ../upstream
bindings:
  mainAcc:
    run: main_run
    metric: results/m.json:acc
    fmt: ".2f"
    scale: 100.0
    suffix: "%"
""",
        encoding="utf-8",
    )
    _commit_all(repo, "init paper")

    assert _run_rk(
        repo, ["run", "main_run", "--out", "results/m.json", "--", sys.executable, "exp/main.py"], capsys
    )[0] == 0

    assert _run_rk(
        repo,
        [
            "claim", "new", "C", "Model achieves 96.12% accuracy",
            "--depends-on", f"up:D-001@{up_sha[:10]}:uses IEEE case",
            "--evidence", "main_run:results/m.json:acc:0.9612",
            "--paper", "§4.1",
        ],
        capsys,
    )[0] == 0

    # Open Q blocks C-001 as challenged
    assert _run_rk(repo, ["claim", "new", "Q", "MAGIC_COEFF=2.40 unablated", "--target", "C-001"], capsys)[0] == 0
    rc, show_out = _run_rk(repo, ["claim", "show", "C-001", "Q-001", "--json"], capsys)
    assert rc == 0
    items = {x["id"]: x for x in json.loads(show_out)["items"]}
    assert items["C-001"]["status"] == "challenged"
    assert items["Q-001"]["status"] == "open"

    # Resolve Q-001 as residual_risk -> C-001 becomes conditional
    assert _run_rk(repo, ["claim", "resolve", "Q-001", "residual_risk", "--note", "disclosed in Limitations"], capsys)[0] == 0
    rc, show_out = _run_rk(repo, ["claim", "show", "C-001", "--json"], capsys)
    assert json.loads(show_out)["items"][0]["status"] == "conditional"

    # 1-step supersede C-001 -> C-002!
    rc, sup_out = _run_rk(
        repo,
        ["claim", "supersede", "C-001", "Updated model achieves 96.12% accuracy", "--evidence", "main_run:results/m.json:acc:0.9612"],
        capsys,
    )
    assert rc == 0
    assert "Superseded C-001 -> C-002" in sup_out

    # Forward bind exports LaTeX macro
    rc, bind_out = _run_rk(repo, ["bind", "--strict", "--json"], capsys)
    assert rc == 0
    assert json.loads(bind_out)["bindings"]["mainAcc"]["formatted"] == "96.12%"
    tex_txt = (repo / "paper" / "generated" / "metrics.tex").read_text(encoding="utf-8")
    assert r"\newcommand{\mainAcc}{96.12\%}" in tex_txt

    # Doc drift check catches mention of retired C-001
    (repo / "paper" / "draft.md").write_text("As shown in C-001, accuracy was high.\n", encoding="utf-8")
    rc, drift_out = _run_rk(repo, ["bind", "--check-doc", "paper/draft.md", "--json"], capsys)
    assert rc == 1
    assert json.loads(drift_out)["issues"][0]["kind"] == "retired_claim_ref"

    # Audit extracts real imported `exp/model.py` and non-trivial const 2.40!
    rc, aud_out = _run_rk(repo, ["audit", "--paper", "--json"], capsys)
    assert rc == 0
    aud = json.loads(aud_out)
    files_by_name = {f["file"]: f for f in aud["files"]}
    assert "exp/model.py" in files_by_name
    assert any(2.4 in fn["consts"] for fn in files_by_name["exp/model.py"]["uncovered"])

    # Advancing upstream HEAD breaks pinned cross-repo commit!
    (up / "dummy.txt").write_text("change\n", encoding="utf-8")
    _commit_all(up, "advance upstream")
    rc, show_out = _run_rk(repo, ["claim", "show", "C-002", "--json"], capsys)
    assert json.loads(show_out)["items"][0]["status"] == "pending"


def test_blob_store_small_file_guard_restore_and_gc(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Tests optional blob store: CoW storage, restore, small-file explosion guard, and zombie GC."""
    repo = _init_git_repo(tmp_path)
    assert rk_main(["-C", str(repo), "init", "--storage", "blob"]) == 0
    capsys.readouterr()
    (repo / "rk.yaml").write_text("storage: blob\nblob_max_dir_files: 5\n", encoding="utf-8")

    # 1. File add + delete + restore
    (repo / "data").mkdir()
    big = repo / "data" / "big.bin"
    big.write_bytes(b"ABCD1234" * 1024)
    assert _run_rk(repo, ["blob", "add", "data/big.bin"], capsys)[0] == 0
    assert (repo / "data" / "big.bin.rkblob").is_file()
    big.unlink()
    assert not big.exists()
    assert _run_rk(repo, ["blob", "restore"], capsys)[0] == 0
    assert big.read_bytes() == b"ABCD1234" * 1024

    # 2. Small-file explosion guard blocks >5 files directory
    tiny_dir = repo / "data" / "tiny_many"
    tiny_dir.mkdir()
    for i in range(6):
        (tiny_dir / f"f{i}.txt").write_text(f"{i}\n", encoding="utf-8")
    rc, out = _run_rk(repo, ["blob", "add", "data/tiny_many"], capsys)
    assert rc == 1
    assert "small-file guard" in out

    # 3. GC reclaims zombie blob after pointer overwritten
    big.write_bytes(b"ZZZZ9999" * 1024)
    assert _run_rk(repo, ["blob", "add", "data/big.bin"], capsys)[0] == 0
    rc, out = _run_rk(repo, ["blob", "gc", "--json"], capsys)
    assert rc == 0
    gc_res = json.loads(out)
    assert gc_res["removed_blobs"] == 1
    assert gc_res["kept_blobs"] == 1


def test_python_library_context_manager_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tests native `with rk.run(...) as ctx: ctx.save_json(...)` Python API."""
    import rk

    monkeypatch.setenv("RK_BLIND_LEDGER", str(tmp_path / "blind.jsonl"))
    repo = _init_git_repo(tmp_path)
    assert rk_main(["-C", str(repo), "init"]) == 0
    _commit_all(repo, "clean")

    with rk.run("py_api_test", root=repo) as ctx:
        out_p = ctx.save_json("results/native.json", {"score": 0.99})

    assert out_p.is_file()
    saved = json.loads(out_p.read_text(encoding="utf-8"))
    assert saved["_provenance"]["run_id"] == "py_api_test"
    assert saved["_provenance"]["git_dirty"] is False
    assert (repo / "runs" / "py_api_test.manifest.json").is_file()


def test_precommit_hook_auto_stages_index_and_blocks_real_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Managed pre-commit hook refreshes RESEARCH.md in-place (no 2x commit!) and blocks real errors."""
    import shutil

    if not shutil.which("rk"):
        pytest.skip("global `rk` not installed yet")

    repo = _init_git_repo(tmp_path, "hook_repo")
    assert rk_main(["-C", str(repo), "init", "--hook"]) == 0
    capsys.readouterr()
    _commit_all(repo, "initial")

    # Add a valid D- claim WITHOUT manually running `rk index`, then commit -> must SUCCEED in 1 shot!
    (repo / "claims" / "D-001.md").write_text(
        "---\nid: D-001\nbasis: external\nsource: DOI:10.1000/test\nstatement: Use standard solver\ndepends_on: []\nevidence: []\n---\n",
        encoding="utf-8",
    )
    _git(repo, "add", "claims/D-001.md")
    proc = subprocess.run(["git", "-C", str(repo), "commit", "-m", "add D-001"], capture_output=True, text=True)
    assert proc.returncode == 0, f"Hook should auto-refresh index and allow commit: {proc.stdout}\n{proc.stderr}"
    assert "D-001" in (repo / "RESEARCH_ALL.md").read_text(encoding="utf-8")

    # Now add a BROKEN claim (missing basis on D-002) -> hook MUST block commit!
    (repo / "claims" / "D-002.md").write_text(
        "---\nid: D-002\nstatement: Broken decision without basis\ndepends_on: []\nevidence: []\n---\n",
        encoding="utf-8",
    )
    _git(repo, "add", "claims/D-002.md")
    proc2 = subprocess.run(["git", "-C", str(repo), "commit", "-m", "broken D-002"], capture_output=True, text=True)
    assert proc2.returncode != 0

