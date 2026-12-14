# 结论台账使用手册

本文件是 `AGENTS.claims.md` 的按需查阅手册，涵盖项目配置、`dvc.yaml` 规范、结论与证据语法、远端大缓存闭环、外部改稿、跨仓桥接与常见排错。日常规则以 `AGENTS.claims.md` 为准；本文件以 `_` 开头，不会被当作结论条目读取。

## 1. 配置体系（`claims/_config.yaml`）

仓库结构与行为差异统一放在 `claims/_config.yaml`，不要直接改 `tools/claims.py` 源码。配置文件可选，缺省字段回退到内置默认值。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `claims_dir` | `"claims"` | 结论文件目录（相对仓库根） |
| `paper_dir` | `"paper"` | 文档/论文目录（`export`/`import` 与 LaTeX 标注扫描范围） |
| `source_paths` | `["code", "data", "params.yaml", "dvc.yaml"]` | 非 DVC 作业 `runinfo` 与 `accept --strict-repo` 核对的源文件范围 |
| `generated_files` | `[]` | 脚本自动生成的文档或宏文件；`import` 会自动提取其中宏定义并监控外部篡改 |
| `runinfo_dir` | `".claims/runs"` | `runinfo` 默认输出目录，避免污染 `results/` |
| `remote_only_ok` | `true` | 允许远端缓存大产物：仅 `outs` 缺失本地缓存且本地指标匹配 `dvc.lock`（或 `cache: false`）时不判过期 |
| `aggregate_stage_warn_threshold` | `25` | 单个 stage 关联的有效证据超过此条数时，`check` 报聚合 stage 警告 |
| `jobs.status_cmd` | `""` | 读取远端作业状态的 shell 命令（每行一个 JSON，含 `task_id` 或 `name`、`state`） |
| `jobs.prefix` | `""` | 仅列 `task_id` 以此前缀开头的远端作业（多项目共享队列时用） |
| `jobs.done_states` | `["done", "completed", "succeeded"]` | `wait` 判定为成功完成的 `state` 值 |
| `jobs.terminal_states` | `["done", "completed", "succeeded", "failed", "canceled", "cancelled", "quarantined", "timeout"]` | `wait` 判定为已结束（停止等待）的 `state` 值 |

环境变量覆盖：
- `CLAIMS_JOBS_CMD` 优先覆盖 `jobs.status_cmd`。
- `CLAIMS_JOBS_PREFIX` 优先覆盖 `jobs.prefix`。
- 脚本发起的所有 DVC 调用均自动注入 `DVC_NO_ANALYTICS=1`。

工具在 `claims/` 下维护的其余 `_` 辅助文件：
- `claims/_state.yaml`：`archive-reset` 与 `new` 维护的编号高水位（`high_water: {A, C, D}`），防止归档后编号复用。
- `claims/_attestations.yaml`：`attest-compat` 记录的回归等价豁免清单。
- `claims/_links.yaml`：跨仓库桥接的 `upstreams` / `downstreams` 映射表。

## 2. `dvc.yaml` 最佳实践与缓存卫生

1. **一表或一图对应一个独立实验 stage**：禁止把全仓多个实验的结论证据统一挂在单一末端汇总 `report` stage 上。聚合 stage 会把单处局部改动放大为全仓爆炸式过期。`check` 会在单 stage 有效证据超过 `aggregate_stage_warn_threshold`，或某条证据的 `metric` 文件未声明在该 stage 的 `metrics`/`outs` 中时发出警告。
2. **细粒度声明 `deps` 与 `params`**：`deps` 同时列入口脚本和共享函数目录；求解器/工具链版本写入 `params.yaml` 并在脚本开头断言版本一致，避免依赖静默漂移。
3. **`.dvcignore` 排除运行期噪声**：当 `dvc.yaml` 依赖代码目录时，根目录 `.dvcignore` 须排除 `__pycache__/`、`*.py[cod]`、`.DS_Store`、`octave-workspace`、`.claims/`，否则解释器缓存会引发假过期（`check` 会主动检查目录依赖是否漏配）。
4. **APFS / CoW Reflink 去重**：模板 `.dvc/config` 预置 `cache.type = reflink,copy` 与 `core.analytics = false`，在 macOS APFS 与支持 CoW 的 Linux 文件系统上避免工作区与 `.dvc/cache` 存双份物理拷贝。
5. **单阶段重跑必加 `-s`**：本机仅重跑某个实验 stage 时必须执行 `uvx dvc repro -s <stage>`；省略 `-s` 会级联触发上游重跑，可能清空已拉回或耗时重建的上游大产物。

```yaml
# dvc.yaml 示例
stages:
  exp01:
    cmd: uv run -p 3.13 code/exp01.py --solver-ver ${env.solver_ver}
    deps:
      - code/exp01.py
      - code/lib
    params:
      - env.solver_ver
    metrics:
      - results/exp01/metrics.json:
          cache: false
```

## 3. 结论、证据写法与 CLI 原语

### 3.1 三类条目与状态规则
- `A-nnn`（前提假设）：始终计为「前提」，下游依赖只要求其未撤回或未被替代。
- `C-nnn`（结论）：**不手写** `status: supported` / `verified`。工具自动计算：有证据或依赖、全部证据未过期且数值匹配、全部依赖已满足时记「已支撑」，否则记「待验证」并给原因。仅撤回写 `status: retracted`，被替代写 `status: superseded`。
- `D-nnn`（方法/工程决策）：轻量记录实验设计、参数取舍或工程约定，语义与 `A-` 相同（未撤回/未被替代即有效，可被 `C-` 依赖）。

YAML 头白名单字段：`id`、`kind`、`status`、`statement`、`scope`、`depends_on`、`evidence`、`paper`、`supersedes`、`created`、`updated`、`tags`、`note`。未知字段会触发 `check` 警告；正文控制在 20 行内。

文档定位：LaTeX 稿在对应句子旁加注释 `%C-012`（转义 `\%` 不算注释），`index` 记到所在节（`\label` 或节标题），排版改行号不触发索引抖动；非 LaTeX 稿在 YAML 头写 `paper: §4.2 第2段`。

### 3.2 `metric` 键路径与快照比对
`evidence` 中每条 `metric` 写作 `文件路径:键路径`；文件在本地存在时，`check` 会实时验证键路径可解析（缺失直接报错）。

- **点路径（支持含小数点的键名）**：每层字典先尝试完整匹配剩余键名，再按 `.` 拆分。例如 `results/exp01/metrics.json:summary.acc_p<=0.05` 或 `results/exp01/metrics.json:latency.p99.5` 均可直接解析。
- **JSON Pointer（RFC 6901）**：键路径以 `/` 开头，如 `results/exp01/metrics.json:/metrics/a~1b`（`~1` 转义 `/`，`~0` 转义 `~`），适合含特殊分隔符的键。
- **长度断言 `len(path)`**：对列表、字典或字符串取长度，如 `results/exp01/metrics.json:len(failed_cases)` 搭配 `value: "0"`。
- **快照比对**：`value` 必须加引号。数值按快照小数位数采用半末位容差（兼容四舍五入与银行家舍入边界，支持正负号与科学计数法）；布尔值忽略大小写比对（如 `"true"` / `"false"`）。

### 3.3 常用读写与维护原语
```bash
# 新建条目（自动分配严格高于现存及归档高水位的编号）
uv run -p 3.13 tools/claims.py new --kind C \
  --statement "方法 B 在基准集上误差更低" \
  --scope "dataset v2; seed 0-4" \
  --depends-on "A-001:沿用基准划分" \
  --evidence "exp01:results/exp01/metrics.json:summary.mae:0.12"

# 替代旧条目（联动更新 status: superseded 与 supersedes，并列需迁移引用）
uv run -p 3.13 tools/claims.py supersede C-003 C-018

# 数值微调、方向不变时批量对齐快照（默认预览，加 --apply 写回）
uv run -p 3.13 tools/claims.py sync-values C-012 --apply

# 查看近期提交改动过的现存结论（替代 RESEARCH.md 滚动提交区）
uv run -p 3.13 tools/claims.py recent -n 20

# 阶段归档重置（迁移活跃条目与索引，写入高水位并重建空索引）
uv run -p 3.13 tools/claims.py archive-reset _archive/phase1

# 校验与影响分析
uv run -p 3.13 tools/claims.py check --strict
uv run -p 3.13 tools/claims.py impact C-009 --max-depth 3 --verbose
```

## 4. 远端算力、大缓存与回归豁免闭环

### 4.1 标准远端登记（stage 级校验）
1. 本地提交代码，远端切到同一 commit。
2. 远端作业开始时记录快照：
   ```bash
   uv run -p 3.13 tools/claims.py runinfo exp01
   # 默认写 .claims/runs/exp01.json；非 DVC 探索作业可加 --out work/<名>/run.json
   ```
   `runinfo` 写入 `schema: "claims-kit-runinfo/v1"`、`commit`、`created_at` 及针对该 stage 传递 `deps`/`params`/`dvc.yaml` 片段计算的 `stage_dirty`。
3. 拉回产物后登记（支持一次传多个 stage 批登记）：
   ```bash
   uv run -p 3.13 tools/claims.py accept exp01 exp02
   ```
   - 省略 `--run` 时自动按 `<runinfo_dir>/<slug>.json` → stage 首个产物目录 `run.json` → `results/<slug>/run.json` 顺序定位。
   - 默认仅核对目标 stage 自身及上游传递的 `deps`/`params`/`dvc.yaml` 片段，无关模块的本地未提交改动不阻塞登记。
   - 若产物目录中存在 mtime 早于 `runinfo.created_at` 的陈旧文件会发出警告。
   - 终审需验证全仓 `source_paths` 洁净度时加 `--strict-repo`。
   - 通过核对后由工具调用 `dvc commit -f <stage>`，严禁手动裸跑 `dvc commit`。

### 4.2 大缓存精简拉回（`remote_only_ok` + `accept-lock`）
远端产生大型中间产物时，无需整包拉回本地：
1. 远端跑完后，仅将小体积 `metrics.json` 与远端生成的 `dvc.lock` 拉回本地。
2. 执行原子锁合并：
   ```bash
   uv run -p 3.13 tools/claims.py accept-lock path/to/remote_dvc.lock exp01 exp02
   ```
   工具执行与 `accept` 相同的 stage 级洁净度校验（支持 `--strict-repo` 全仓核对）后，仅把目标 stage 的锁项原子合入本地 `dvc.lock`。
3. 在默认 `remote_only_ok: true` 下，只要该 stage 及上游 `deps`/`params`/`cmd` 均干净，且证据引用的 `metric` 文件在本地存在并匹配 `dvc.lock`（或声明为 `cache: false`），大产物 `outs` 留在远端缓存不会判为过期，在 `show` 与 `RESEARCH_ALL.md` 标注为 `远端缓存`。

### 4.3 兼容重构的回归等价豁免（`attest-compat`）
对公共代码做等价重构（如格式化、注释、无语义变化的性能优化）导致昂贵实验出现 `changed deps` 时：
```bash
uv run -p 3.13 tools/claims.py attest-compat exp01 \
  --test-cmd "uv run -p 3.13 pytest -q tests/test_equiv.py" \
  --reason "公共工具函数等价重构，数值回归误差 < 1e-12"
```
命令退出码为 0 后，工具对当前工作区中 `exp01` 的 `deps` 计算哈希并写入 `claims/_attestations.yaml`。当 `stale` 发现某 stage **仅**发生 `changed deps` 且当前工作区哈希与记录完全一致时，判为有效并标注 `回归等价豁免`。一旦相关 `deps` 再次被修改，豁免立即自动失效。

### 4.4 作业队列与等待（`jobs` / `wait`）
- `jobs` 汇总 `<runinfo_dir>/*.json`、`work/**/run.json`、`results/**/run.json`（只识别 `schema: "claims-kit-runinfo/v1"` 或含 `stage`/`commit`/`dirty` 的合法记录，不误读业务 JSON）与远端状态。同名按最新记录去重，按最长作业名前缀匹配远端 `task_id`；对应 DVC stage 已与当前 `dvc.lock` 一致时显示 `已登记`。
- 远端状态脚本每行输出一个 JSON，字段：`task_id`（或 `name`）、`state`，可选 `started_at`、`updated_at`/`leased_until`、`exit_code`、`err_summary`、`progress: {done, total}`。
- 等作业完成用后台运行：
  ```bash
  uv run -p 3.13 tools/claims.py wait job_a job_b --every 30 --timeout 3600 --missing-limit 3
  ```
  识别 `done_states`（含 `completed`/`succeeded`）与 `terminal_states`（含 `quarantined`/`timeout`）；连续 `--missing-limit` 次轮询均为「未找到」直接失败退出。退出码：0=全部完成，1=存在失败/缺失，2=超时。不要在前台手写 `sleep` 轮询循环。

## 5. 外部改稿与跨仓库桥接

### 5.1 外部改稿（`export` / `import`）
- **导出**：`uv run -p 3.13 tools/claims.py export out/paper.zip [--tag submit-1]`。要求 `paper/` 干净，在包内写 `CLAIMS_BASE.txt` 并为基线提交打 tag。
- **导入**：`uv run -p 3.13 tools/claims.py import out/revised.zip [--base <commit>] [--note "审稿修改"]`。在基线开临时分支合并回当前分支（暂存不提交）。
  - 自动跳过编译产物，严格检测文本性，**绝不对图片/PDF 等二进制文件做 CRLF 转换**。
  - 若 `git merge` 发生硬失败（如未跟踪文件冲突、非零退出且无 `MERGE_HEAD`），直接输出错误并以非零退出码中止。
  - 在 `imports/` 生成审查清单：文件增删、取数宏（除 `\claimval{...}` 外，自动提取 `generated_files` 中定义的 `\newcommand`/`\renewcommand`/`\def`）与结论标注增删、数字变动（支持正负号与科学计数法）、强弱词改动。

### 5.2 跨仓库桥接（`claims/_links.yaml`）
项目拆成多仓库时，在 `claims/_links.yaml` 登记相对本仓库根的路径：
```yaml
# 下游仓库
upstreams:
  study-a: ../study-a

# 上游仓库（仅需向下游做 impact 时登记）
downstreams:
  project-main: ../project-main
```
在下游结论的 `depends_on` 写 `id: study-a:C-012` 并锁定 `commit`（**必须加引号且为 7–40 位十六进制提交哈希**，`HEAD`/分支名/tag 会在 `check` 报错）：
```yaml
depends_on:
  - id: study-a:C-012
    commit: "a1b2c3d4e5f6"
    why: 本结论沿用上游已验证的误差上界
```
`stale` 报上游在锁定提交后有变更时，先核对上游改动；结论方向不变才更新 `commit`，方向变化则走 `impact` 交给人处理。跨仓数据/结果文件引用仍用 `dvc import`。

## 6. 常见排错与多客户端挂载

- **PEP 723 启动命令**：始终使用 `uv run -p 3.13 tools/claims.py ...`。不要写 `uv run python tools/claims.py`（会绕过脚本头依赖声明）；若当前 shell 预设了 `UV_PROJECT_ENVIRONMENT` 导致找不到 `pyyaml`/`dvc`，先清空该变量：
  ```bash
  UV_PROJECT_ENVIRONMENT= uv run -p 3.13 tools/claims.py check
  ```
- **目录定位与 `--root` / `-C`**：默认从当前目录向上找 `claims/` 或 `.git`，从非 git 父目录调用子项目脚本（如 `uv run -p 3.13 sub/tools/claims.py check`）时自动回退到脚本所在仓库根；也可在子命令前或后传 `--root <dir>` / `-C <dir>`。
- **DVC 并发锁冲突（退出码 `2`）**：后台正运行 `dvc repro` 等写入任务时，脚本自动退避重试 3 次（0.5s / 1.5s / 3.0s）；仍被占用则以退出码 `2` 终止并报 stderr，绝不把锁错误写入 `RESEARCH.md`。待另一 DVC 任务释放锁后重跑即可。
- **快速模式（`--fast`）**：默认 `stale` / `index` 在进程内一次性批量读取 DVC 状态并确定性排序（不依赖 `PYTHONHASHSEED`）。当本机存在数十 GB 产物时，可用 `index`/`stale`/`show`/`ls`/`hook` 的 `--fast` 选项基于 `dvc.yaml`/`dvc.lock`/`params.yaml` 及文件存在性/mtime/size 快速核查，跳过全仓重哈希；完整校验仍以不带 `--fast` 的 `stale` 为准。
- **pre-commit hook（托管标记块）**：`hook [--force] [--fast]` 使用 `# >>> research-claims-kit >>>` ... `# <<< research-claims-kit <<<` 标记块幂等更新；已有自定义 hook 时加 `--force` 仅在末尾追加，不覆写原有逻辑，并兼容 git worktree。
- **多客户端单源挂载**：将 `AGENTS.claims.md`（`< 2 KB`）作为唯一真源接入不同工具：
  - 通用 / Codex：在根目录 `AGENTS.md` 中包含或引用
  - Claude Code：在根目录 `CLAUDE.md` 中包含或用 `@AGENTS.claims.md` 引入
  - Antigravity：复制或软链到 `.agents/rules/claims.md`
