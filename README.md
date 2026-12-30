# research-claims-kit v3 (`rk`)

> **Provenance-first research claims, falsification gates, and paper binding — zero DVC coupling.**  
> 历史版本已永久保留于 Git 标签 `v1-baseline` 与 `v2.2-baseline`。v3 基于 4,109 份真实 Coding Agent 轨迹日志的深度遥测审计彻底重构，不背向上兼容包袱。

---

## 为什么做 v3（源自真实使用遥测的 5 次断舍离）

在 4,109 份历史会话（150 个实战会话、1,785 次 `claims.py`、1,103 次 `dvc` 调用）审计中，v2 架构暴露出 5 个根源性矛盾：
1. **强绑 DVC 但跨机跑不动 `dvc repro`**：被迫写出 1,408 行事后补锁代码（`runinfo`/`accept`/`accept-lock`/`attest-compat`），结果 `accept` 有 **30.3% 被 `--force` 穿透**，且仍放过“出 JSON 后 19 秒改代码再锁仓”与“命令行参数漂移”；5 仓 `.dvc/cache` 堆积 **98 GB** 与 **67.9 万碎文件**、触发 21 次写锁冲突。
2. **单仓拷贝 + PEP 723 冲突**：与项目 `UV_PROJECT_ENVIRONMENT` 冲突产生 **551 次手写清空咒语** 与 **49 次缺包报错**，4 个仓演化出 4 个版本。
3. **只验自选键的假全绿**：`check` 放过同 JSON 里的 `passed=false` / 违约指标 / 虚假 `#1` 宣称，也缺少反静默 AST 拦截与仓外前置盲测锁。
4. **近半命令零生产调用**：`export`/`import`/`jobs`/`wait`/`archive-reset`/`recent`/`dvc push/pull/gc/diff/metrics/params` 生产调用实质为 0。
5. **CLI 反直觉**：`supersede` 失败率 **56.5%**、`show` 不支持多 ID、`pre-commit hook` 反复因未刷 `RESEARCH.md` 拒绝提交。

---

## 核心架构（6 个正交命令，纯 Python + `pyyaml`）

1. **全局单一安装，零环境冲突**：通过 `uv tool install` 安装为全局命令 `rk`，自带隔离环境，完全免疫 `UV_PROJECT_ENVIRONMENT`。
2. **运行期原子自证（`rk run`）取代 `dvc.yaml`/`dvc.lock` + `runinfo`/`accept`**：
   * 无论在本机、Windows 工作站还是 Colab，实验经 `rk run <id> [--in ...] [--out ...] [--blind KEY] -- <cmd>`（或 `rk.yaml` 中的单步 `steps:`）执行；
   * 启动瞬间锁定 `git_sha`/`git_dirty`/`argv`/`host`，Python 退出前通过注入轻量 `sitecustomize` **自动从 `sys.modules` 捕获本次实际导入的全部本仓 `.py` 文件与 SHA-256**，退出瞬间原子写入 3 KB `runs/<id>.manifest.json`；
   * 默认严格单步执行（显式 `--cascade` 才重跑上游）；`--blind KEY` 在读数据**前**以 `fcntl.flock` 原子写入仓外只读账本（`~/.local/state/rk/blind_ledger.jsonl`），杜绝换目录归零与多触盲测。
3. **无锁毫秒级状态检查（`rk status`）**：直接比对 `runs/*.manifest.json`，零锁并发安全；大文件（>50 MB）默认 O(1) 抽样指纹（`--full-hash` 可全量哈希）；自动从输出→输入重叠推导 DAG（`--dag` 原生支持多目标）。
4. **真牙齿门禁（`rk check [--strict]`）**：四合一拦截——① Assurance 2.0 `D-/C-/Q-` 论证图与跨仓 `@commit` 桥接；② `sealed`（`git_dirty==false`）与论文禁 `work/` 门禁；③ **全 JSON 失败哨兵扫描 + `#1`/最优排名真伪核验** + `expected_matrix`；④ **零配置 AST 反静默扫雷**（拦截 `except: pass/continue`、吞 SIGSEGV `-11/139`、`V_true` 回退与绘图脚本硬编码）。
5. **正向论文绑定 + 真实导入审计（`rk bind` / `rk audit`）**：`rk bind` 直接从密封运行产出生成 `paper/generated/metrics.tex` 宏与 `metrics.json`（`--check-doc` 拦截文档残留过期数）；`rk audit` 沿真实导入链抽离函数与非常量。
6. **可选大文件存储（`rk blob`）**：论文仓默认 `storage: git_only`（**0 缓存负担**）；大底座仓启用 `storage: blob`，使用 APFS CoW / 硬链接存 `.rk/blobs/`，内置 **单目录碎文件爆炸拦截（默认 >1,000 文件拒存）** 与 **`rk blob gc`** 安全回收僵尸对象。

---

## 安装与快速上手

```bash
# 一次全局安装（推荐 editable 模式，升级即时生效）
uv tool install --editable ~/Developer/research-claims-kit

# 在任意研究仓库初始化（论文仓默认 git_only；大底座仓加 --storage blob）
cd <your-repo>
rk init --hook

# 运行实验并自动密封运行清单（无需手写 deps:）
rk run exp01 --in data/raw.csv --out results/exp01/metrics.json -- uv run python exp/run.py

# 也可在 Python 脚本内原生调用
# with rk.run("exp01", inputs=["data/raw.csv"]) as ctx:
#     ctx.save_json("results/exp01/metrics.json", result_dict)

# 建条、多 ID 查看、一步替代、关质疑、查影响
rk claim new D "Use Newton-Raphson AC power flow" --basis external --source "MATPOWER 8.1"
rk claim new C "Proposed method achieves #1 score" --depends-on D-001:solver --evidence exp01:results/exp01/metrics.json:methods.proposed.score:0.95
rk claim show D-001 C-001
rk claim supersede C-001 "Updated claim statement" --evidence exp01:results/exp01/metrics.json:methods.proposed.score:0.96
rk claim impact D-001

# 锁表与出稿前门禁
rk status --dag
rk check --strict
rk bind
rk audit --paper --summary
```

---

## 运行测试

```bash
cd ~/Developer/research-claims-kit
uv run --group dev pytest -q
```
