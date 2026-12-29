# research-claims-kit v2（结论台账与纵向复审工具包）

面向工科论文、技术报告、实验与工程基线仓库的轻量级纯文本证据台账、DVC 核查与纵向复审工具，专为**人与 Coding Agent 协作的长期研究工作区**设计。

基于 **GSN v3 / ISO/IEC/IEEE 15026-2 / Assurance 2.0** 极简落地，只用 **3 类节点**（决策/前提 `D-`、结论 `C-`、独立质疑/反证 `Q-`）与 **1 条纵向抽离命令**（`trace`），解决四件事：

1. **溯源与时效**：每条结论由哪些 DVC 实验与指标支撑，改动代码、参数或数据后哪些证据过期或数值漂移；
2. **防拍脑袋与防无限追证**：`D-` 强制三选一封口依据（`external` 外部出处即停手 / `empirical` 必挂实证 / `assumed` 允许暂定但首页高亮染色暴露）；
3. **反确认偏误**：独立 `Q-` 质疑按三值逻辑自动阻断目标及下游 `C-` 绿灯，只允许凭证据/新条目关闭（`resolved`）或显式暴露为 `residual_risk`；
4. **平时零手填、复审不漏网**：`claims.py trace` 直接联合 `dvc.yaml` 与 Python AST 自动反抽「数据流 + 流程 stage + 实际调用的本仓函数与非平凡常量」，与 `D-` 账本做差集标出未覆盖项，配合进论文结论自动禁 `work/` 门禁，堵死绕路与跨代拼装。

---

## 核心设计

- **单文件、零侵入、零日常函数维护税**：核心引擎仅单个 `tools/claims.py`（PEP 723 声明依赖，`uv run -p 3.13` 自动隔离）；平时开发不强迫手填函数/参数映射，复审时靠 `trace` 从 `dvc.yaml` + Python AST 自动反抽。
- **短页首页高可见度暴露**：`RESEARCH.md` 顶部固定呈现研究范围边界（`project_scope` / `out_of_scope`，防上下文压缩跑偏）、待处理阻断项（含未决质疑 `Q-` 与受质疑结论）及全部 `assumed` 暂定假设与 `residual_risk` 残余风险；全表在 `RESEARCH_ALL.md`。
- **状态全自动计算**：结论四态（`已支撑` / `有条件支撑` / `受质疑` / `待验证`）完全由证据时效、数值比对、依赖链与质疑状态自动核算，禁止手写。
- **适配真实算力与大缓存**：保留 stage 级 `accept`、大缓存精简拉回 `accept-lock` + `remote_only_ok`、兼容重构豁免 `attest-compat`、`--fast` 快速核查、二进制安全 `export`/`import` 与跨仓库哈希锁定桥接（v2 支持跨仓传播受质疑与假设染色）。

---

## 仓库落盘结构与示例

```text
<研究仓库>/
├── AGENTS.claims.md          # 面向 Agent 的核心规则（< 2 KB，单源挂载至多端入口）
├── RESEARCH.md               # 自动生成：短页状态索引（范围边界 + 待处理 + 风险暴露 + 概况）
├── RESEARCH_ALL.md           # 自动生成：D-/C-/Q- 全表（按节定位）
├── dvc.yaml / dvc.lock       # DVC 实验流水线与锁文件
├── .dvc/config               # 预置 analytics=false 与 cache.type=reflink,copy
├── .dvcignore                # 排除 __pycache__/、*.py[cod]、.claims/ 等运行期噪声
├── tools/
│   ├── claims.py             # 单文件 CLI 引擎（v2）
│   └── claims.py.lock        # 依赖锁定（dvc==3.67.1、pyyaml）
├── claims/
│   ├── _config.yaml          # 项目级外置配置（含 project_scope / out_of_scope / excluded_paths）
│   ├── _template.md          # D-/C-/Q- 条目模板
│   ├── _guide.md             # 按需查阅的完整使用手册
│   ├── _state.yaml           # （自动维护）D/C/Q 编号高水位
│   ├── _attestations.yaml    # （自动维护）回归等价豁免记录
│   ├── _links.yaml           # （可选）跨仓库 upstreams / downstreams 映射
│   ├── D-001.md              # 决策/前提（basis: external | empirical | assumed）
│   ├── C-012.md              # 研究结论
│   └── Q-001.md              # 独立质疑/反证（status: open | resolved | residual_risk）
└── .claims/runs/             # runinfo 默认写入目录
```

三条典型文件示例：

```markdown
---
id: D-001
basis: external
source: "DOI:10.1109/TPWRS.2020.0000001"
stages: [prep]
statement: 沿用经典牛顿-拉夫逊潮流求解器
scope: IEEE 39/118/2000 节点，收敛容差 1e-6
depends_on: []
evidence: []
---
标准件直接复用成熟实现。
```

```markdown
---
id: C-012
statement: 方法 B 在基准数据集上较基线降低 MAE 18%
scope: dataset v2；seed 0-4
depends_on:
  - id: D-001
    why: 沿用基准求解器与收敛口径
evidence:
  - stage: exp01
    metric: results/exp01/metrics.json:summary.mae_ratio
    value: "0.82"
---
判断理由与边界条件（正文控制在 20 行内）。
```

```markdown
---
id: Q-001
status: open
targets: [C-012]
statement: exp01 中阈值 0.25 尚未做敏感性验证
---
独立复审发现源码硬编码经验系数，待补敏感性实验或降级为残余风险。
```

LaTeX 文稿在对应句子旁加注释 `%C-012`（转义 `\%` 不算注释）即可关联节位置并自动启用进论文禁 `work/` 门禁；非 LaTeX 稿写 `paper: §4.2 第2段`。

---

## 快速上手

### 环境要求
- `git`
- [`uv`](https://docs.astral.sh/uv/)（推荐 Python `3.13`；`claims.py.lock` 锁定 `dvc==3.67.1` 与 `pyyaml`）

### 初始化新研究仓库

```bash
# 0. 获取工具包
git clone https://github.com/NatsUIJM/research-claims-kit.git
KIT="$(pwd)/research-claims-kit"

# 1. 复制脚本、配置与文档模板
cd <你的研究仓库>
mkdir -p tools claims
cp "$KIT/template/tools/claims.py" "$KIT/template/tools/claims.py.lock" tools/
cp "$KIT/template/claims/_config.yaml" "$KIT/template/claims/_template.md" "$KIT/template/claims/_guide.md" claims/
cp "$KIT/template/AGENTS.claims.md" .

# 2. 初始化 DVC 并落地默认配置与忽略规则
uvx dvc init
cp "$KIT/template/.dvc/config" .dvc/config
cp "$KIT/template/.dvcignore" .dvcignore

# 3. 挂载 Agent 规则（单源复用 AGENTS.claims.md）
cat AGENTS.claims.md >> AGENTS.md              # 通用 / Codex
printf '\n@AGENTS.claims.md\n' >> CLAUDE.md    # Claude Code
mkdir -p .agents/rules && ln -sf ../../AGENTS.claims.md .agents/rules/claims.md  # Antigravity

# 4. 安装托管标记块 pre-commit hook 并执行首次检查
uv run -p 3.13 tools/claims.py hook            # 大缓存仓库可加 --fast
uv run -p 3.13 tools/claims.py check
```

> **v1 → v2 说明**：v2 架构干净重构，废除 `A-` 前缀并新增 `D-.basis` 与 `Q-` 质疑机制；历史 v1 仓库建议保留旧版 `tools/claims.py`（本仓已打 `v1-baseline` 标签），新研究仓库直接启用 v2。

### 运行约定
- 统一用 `uv run -p 3.13 tools/claims.py <子命令>`，不要写成 `uv run python tools/claims.py`。
- 若 shell 预设了 `UV_PROJECT_ENVIRONMENT`，先清空：`UV_PROJECT_ENVIRONMENT= uv run -p 3.13 tools/claims.py check`。
- 任意子命令前后均可传 `-C <目录>` / `--root <目录>`。

---

## 命令速查

### 核查、纵向复审、检索与索引

| 命令 | 作用 |
|---|---|
| `check [--strict]` | 核查 `D-/C-/Q-` 格式、`D-.basis` 合规性、`Q-` 闭合要件、指标键可解析性、依赖环、`.dvcignore`、可选 `expected_matrix` 事前研究契约与**进论文结论禁 `work/` 门禁**；`--strict` 对警告、过期、未决质疑、受质疑或待验证均返回 `1` |
| `trace [编号...] [--paper] [--summary] [--diff REF] [--check-figs] [--no-stale] [--fast] [--all-funcs]` | **纵向复审全景抽离**：从 `dvc.yaml` + Python AST（含函数内延迟 `import`）自动反抽数据流、实际调用的本仓函数与非平凡常量，区分函数级/文件级覆盖、输出热点 Top-10，支持 `--summary`、`--diff REF` 增量复审与 `--check-figs` 绘图脚本硬编码/写指标静态审计 |
| `verify-doc <文档...> [--fail-on-stale-rev] [--json]` | **确定性数值-文档反漂移校验**：支持 `.md`/`.tex`/`.txt`/`.pptx`，对候选数值做 ±15 词上下文重叠与 10 组邻近诱饵校准匹配，拦截与最新台账矛盾及已撤回/替代旧数残留（未匹配仅入分诊队列，不直接判造假） |
| `impact <编号> [--verbose] [--max-depth N]` | 沿 `depends_on`（或从 `Q-` 的 `targets`）反向列出全部下游受影响条目（含跨仓）、共实验结论与同前提/跨仓证伪回扫提示 |
| `stale [--fast] [--verbose]` | 进程内批量检查 DVC 状态与指标快照漂移（含跨仓）；锁冲突重试 3 次后返回 `2` |
| `index [--no-stale] [--fast]` | 原子生成短页 `RESEARCH.md`（范围边界 + 待处理 + 假设与残余风险暴露 + 概况）与全表 `RESEARCH_ALL.md` |
| `show <编号> [--no-stale] [--fast]` | 按需查目标条目的状态、依据、质疑、染色来源、依赖、证据、下游与论文位置 |
| `ls [--status 状态] [--kind D/C/Q] [--stage 实验] [--text 文字] [--no-stale] [--fast]` | 按条件过滤列出条目（支持中英文状态名） |
| `recent [-n 20]` | 从 git 历史只读列出近期修改过的活跃条目 |

### 条目生命周期与质疑闭环

| 命令 | 作用 |
|---|---|
| `new --kind D\|C\|Q --statement "..." [--basis external\|empirical\|assumed] [--source ...] [--stage ...] [--ref ...] [--target ...] [--depends-on ...] [--evidence ...]` | 按历史高水位自动分配编号并生成合规条目 |
| `resolve <Q-编号> --status open\|resolved\|residual_risk [--resolved-by ID或哈希 ...] [--evidence ...]` | 确定性更新 `Q-` 质疑状态并校验闭合依据 |
| `supersede <旧编号> <新编号>` | 联动标记旧条目 `superseded`、新条目写 `supersedes` 并列出待迁移引用 |
| `sync-values [编号...] [--apply]` | 预览或就地更新指标快照 `value` |
| `archive-reset <目标目录>` | 归档活跃条目与索引，记录 `D/C/Q` 高水位并重建空索引 |

### 远端运行、外部改稿与 Git 集成

| 命令 | 作用 |
|---|---|
| `runinfo` / `accept` / `accept-lock` / `attest-compat` | 远端运行记录、stage 级洁净度校验、大缓存精简合锁与兼容重构等价豁免 |
| `jobs` / `wait` | 汇总本地 runinfo 与远端作业队列，支持后台轮询等待终态 |
| `export` / `import` | 二进制安全打包 `paper/` 外部润色并三方合并回来，自动生成宏/标注/数字/强弱词审查清单 |
| `hook [--force] [--fast]` | 托管标记块 git pre-commit hook，兼容 git worktree |

---

## 测试

```bash
PYTHONDONTWRITEBYTECODE=1 uv run -p 3.13 --with pytest --with pyyaml --with "dvc==3.67.1" pytest -q -p no:cacheprovider tests/
```

---

## 非目标（暂不做）

内置 LLM 复核 Agent、静态分析猜源码语义、强制全仓参数认领清单、多组互斥支撑体系、PROV / RO-Crate 导出、依赖图可视化、MCP 封装。需要时再按需扩展。
