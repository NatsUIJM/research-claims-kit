# research-claims-kit（结论台账工具包）

面向论文、技术报告、实验与工程基线仓库的轻量级纯文本结论台账与 DVC 证据核查工具，专为**人与 Coding Agent 协作的长期研究工作区**设计。

把工作区中的「前提（`A-`）、结论（`C-`）、决策（`D-`）、依赖关系与实验证据」落盘为结构化 Markdown，让人和 Agent 都能确定性地核查三件事：

1. **溯源**：每条结论由哪些实验与指标支撑，落在文档哪一节；
2. **时效**：改动代码、参数或数据后，哪些证据过期、哪些数值相对快照发生漂移；
3. **影响**：推翻或修改某条结论，会牵连本仓及下游仓库中的哪些结论。

依赖关系由人或 Agent 显式声明；工具只核算事实，**结论的「已支撑 / 待验证」完全由证据时效、数值比对与依赖链自动计算，不手写**。

---

## 核心设计

- **单文件、零侵入、配置外置**：核心引擎仅单个 `tools/claims.py`（PEP 723 头部声明依赖，`uv run` 自动隔离环境），项目级路径与策略全放在 `claims/_config.yaml`，无需修改工具源码或业务代码结构。
- **双索引省上下文**：`RESEARCH.md` 是开工与上下文压缩后 2 步恢复现场的短页（待处理折叠摘要、各状态统计与 DVC 覆盖率）；`RESEARCH_ALL.md` 是按节定位的全表（排版改行号不抖动）。
- **人机决策边界清晰**：`< 2 KB` 的 `AGENTS.claims.md` 可单源挂载到 Codex / Claude Code / Antigravity；常规补证、重跑、数值对齐由 Agent 闭环完成，涉及方向反转、撤回或删依赖时先跑 `impact` 交给人裁决。
- **适配真实算力与大缓存场景**：提供 stage 级局部洁净校验（`accept`）、大缓存精简拉回（`accept-lock` + `remote_only_ok`）、等价重构豁免（`attest-compat`）、大仓库快速核查（`--fast`）与跨仓库哈希锁定桥接。

---

## 仓库落盘结构与示例

接入工具包后，一个典型研究仓库的台账相关目录如下：

```text
<研究仓库>/
├── AGENTS.claims.md          # 面向 Agent 的核心规则（单源挂载至 AGENTS.md / CLAUDE.md / .agents/rules/）
├── RESEARCH.md               # 自动生成：短页状态索引（会话开工先读这一页）
├── RESEARCH_ALL.md           # 自动生成：结论全表（按节定位）
├── dvc.yaml / dvc.lock       # DVC 实验流水线与锁文件
├── .dvc/config               # 预置 analytics=false 与 cache.type=reflink,copy 零拷贝去重
├── .dvcignore                # 排除 __pycache__/、*.py[cod]、.claims/ 等运行期噪声
├── tools/
│   ├── claims.py             # 单文件 CLI 引擎
│   └── claims.py.lock        # 依赖锁定（dvc==3.67.1、pyyaml）
├── claims/
│   ├── _config.yaml          # 项目级外置配置
│   ├── _template.md          # 结论条目模板
│   ├── _guide.md             # 按需查阅的完整使用手册
│   ├── _state.yaml           # （自动维护）编号历史高水位，防止归档后复用
│   ├── _attestations.yaml    # （自动维护）回归等价豁免记录
│   ├── _links.yaml           # （可选）跨仓库 upstreams / downstreams 映射
│   ├── A-001.md              # 前提假设
│   ├── D-001.md              # 方法 / 工程决策
│   └── C-012.md              # 研究结论
└── .claims/runs/             # runinfo 默认写入目录（不污染 results/）
```

一条结论文件示例（`claims/C-012.md`，以 `_` 开头的文件不会作为条目读取）：

```markdown
---
id: C-012
statement: 方法 B 在基准数据集上较基线降低 MAE 18%
scope: dataset v2；seed 0-4；solver v1.4，容差 1e-6
depends_on:
  - id: A-001
    why: 沿用基准数据集划分与预处理口径
evidence:
  - stage: exp01
    metric: results/exp01/metrics.json:summary.mae_ratio
    value: "0.82"
supersedes: null
---
判断理由、已知反例与边界条件（正文控制在 20 行内）。
```

LaTeX 文稿在对应句子旁加注释 `%C-012`（转义 `\%` 不算注释）即可自动关联节位置与行号；非 LaTeX 文稿（如 Word / Markdown）在 YAML 头写 `paper: §4.2 第2段`。

---

## 快速上手

### 环境要求

- `git`
- [`uv`](https://docs.astral.sh/uv/)（推荐使用 Python `3.13`；脚本头部声明 `requires-python >= 3.10`，`claims.py.lock` 锁定 `dvc==3.67.1` 与 `pyyaml`，无需向全局 Python 环境装包）

### 初始化新研究仓库

```bash
# 0. 获取工具包
git clone https://github.com/NatsUIJM/research-claims-kit.git
KIT="$(pwd)/research-claims-kit"

# 1. 进入目标研究仓库并复制脚本、配置与文档模板
cd <你的研究仓库>
mkdir -p tools claims
cp "$KIT/template/tools/claims.py" "$KIT/template/tools/claims.py.lock" tools/
cp "$KIT/template/claims/_config.yaml" "$KIT/template/claims/_template.md" "$KIT/template/claims/_guide.md" claims/
cp "$KIT/template/AGENTS.claims.md" .

# 2. 初始化 DVC 并落地默认配置与忽略规则
uvx dvc init
cp "$KIT/template/.dvc/config" .dvc/config
cp "$KIT/template/.dvcignore" .dvcignore

# 3. 挂载 Agent 规则（单源复用 AGENTS.claims.md，按客户端择一或组合）
cat AGENTS.claims.md >> AGENTS.md              # 通用 / Codex
printf '\n@AGENTS.claims.md\n' >> CLAUDE.md    # Claude Code（也可直接拼接）
mkdir -p .agents/rules && ln -sf ../../AGENTS.claims.md .agents/rules/claims.md  # Antigravity

# 4. 安装托管标记块 pre-commit hook 并执行首次检查
uv run -p 3.13 tools/claims.py hook            # 大缓存仓库可加 --fast
uv run -p 3.13 tools/claims.py check
```

### 从旧版升级已有仓库

若已有研究仓库正在使用早期版本的 `claims.py`，按以下顺序增量更新即可（不会改动现有 `claims/*.md` 条目）：

```bash
cp "$KIT/template/tools/claims.py" "$KIT/template/tools/claims.py.lock" tools/
cp "$KIT/template/claims/_guide.md" "$KIT/template/claims/_template.md" claims/
cp "$KIT/template/AGENTS.claims.md" .
# 仅在不存在时补齐外置配置与 DVC 卫生模板（已有自定义内容请手动合并）
[ -f claims/_config.yaml ] || cp "$KIT/template/claims/_config.yaml" claims/
[ -f .dvcignore ] || cp "$KIT/template/.dvcignore" .dvcignore
# 幂等刷新托管标记块 pre-commit hook，并重新核查与生成索引
uv run -p 3.13 tools/claims.py hook
uv run -p 3.13 tools/claims.py check
uv run -p 3.13 tools/claims.py index
```

### 运行约定

- 统一用 `uv run -p 3.13 tools/claims.py <子命令>` 执行，**不要**写成 `uv run python tools/claims.py`（中间插入 `python` 会绕过 PEP 723 依赖环境）。
- 若当前 shell 预设了 `UV_PROJECT_ENVIRONMENT` 导致找不到 `pyyaml`/`dvc`，先清空再执行：`UV_PROJECT_ENVIRONMENT= uv run -p 3.13 tools/claims.py check`。
- 任意子命令前或后均可传 `-C <目录>` / `--root <目录>`；未指定时自动向上查找 `claims/` 或 `.git`，从非 git 父目录调用子仓脚本时自动回退到脚本所在仓库根。

---

## 仓库文件一览

| 文件 | 用途 |
|---|---|
| `template/tools/claims.py` | 单文件 CLI 引擎（PEP 723 头部声明依赖，`uv run -p 3.13` 自动准备环境） |
| `template/tools/claims.py.lock` | 依赖锁定文件（`dvc==3.67.1`、`pyyaml`） |
| `template/claims/_config.yaml` | 项目级外置配置模板（目录、源文件范围、远端缓存与作业队列等） |
| `template/claims/_template.md` | 结论条目模板（支持 `A-` / `C-` / `D-`） |
| `template/claims/_guide.md` | 按需查阅的完整使用手册（配置、DVC 规范、远端闭环、排错） |
| `template/AGENTS.claims.md` | 面向 Agent 的核心规则（`< 2 KB`，可挂载至多端规则入口） |
| `template/.dvc/config` | DVC 默认配置（关闭匿名统计并启用 `reflink,copy` 零拷贝去重） |
| `template/.dvcignore` | DVC 默认忽略规则（排除 `__pycache__/`、`*.py[cod]`、`.DS_Store`、`octave-workspace`、`.claims/`） |
| `tests/test_claims.py` | 端到端测试套件 |

---

## 命令速查

### 核查、检索与索引

| 命令 | 作用 |
|---|---|
| `check [--strict]` | 核查格式、未知头字段、编号与悬空引用、依赖环、活跃条目的 `metric` 键可解析性、聚合 stage 与 `.dvcignore`，汇总状态与 DVC 覆盖率；有错误返回 `1`，`--strict` 对警告/待验证/过期也返回 `1` |
| `stale [--fast] [--verbose]` | 进程内批量检查 DVC 状态与上游传递依赖，按快照小数位核对指标；确定性排序且按 `(结论, stage)` 去重。有发现返回 `1`，DVC 锁冲突重试 3 次后返回 `2` |
| `impact <编号> [--verbose] [--max-depth N]` | 沿 `depends_on` 反向列出全部下游结论（含跨仓下游）与共实验条目，默认紧凑输出；只读不改文件 |
| `index [--no-stale] [--fast]` | 原子生成短页 `RESEARCH.md`（待处理折叠摘要、状态计数与 DVC 覆盖率）与全表 `RESEARCH_ALL.md`（按节定位） |
| `show <编号> [--no-stale] [--fast]` | 按需只查目标结论关联的 DVC 子图，输出状态、原因、依赖、证据（含远端缓存/豁免标记）、直接下游与文档行号 |
| `ls [--status 状态] [--kind A/C/D] [--stage 实验] [--text 文字] [--no-stale] [--fast]` | 按条件过滤列出结论，每条一行（`--status` 支持中英文状态名） |
| `recent [-n 20]` | 从 git 历史只读列出近期修改过的现存结论（不写入 `RESEARCH.md`，避免提交滞后循环与已归档幽灵编号） |

### 条目生命周期

| 命令 | 作用 |
|---|---|
| `new --kind A/C/D --statement "..." [--scope "..."] [--id 编号] [--depends-on ID:理由 ...] [--evidence STAGE\|STAGE:文件:键:值 ...]` | 自动分配严格高于现存条目及归档高水位的编号，生成合规 Markdown 文件 |
| `supersede <旧编号> <新编号>` | 联动标记旧条目 `status: superseded`、在新条目写入 `supersedes`，并列出待迁移的下游依赖与 `.tex` 标注 |
| `sync-values [编号...] [--apply]` | 对比当前指标与结论快照，默认只预览 `old -> new` 差异，加 `--apply` 就地更新加引号的 `value` |
| `archive-reset <目标目录>` | 将活跃条目与 `RESEARCH*.md` 迁往归档目录，更新 `claims/_state.yaml` 高水位并重建空索引 |

### 远端运行、大缓存与作业队列

| 命令 | 作用 |
|---|---|
| `runinfo <作业名> [--out 路径]` | 作业开始时记录 `claims-kit-runinfo/v1` 快照（默认写 `.claims/runs/<slug>.json`），按传递依赖单独计算 `stage_dirty` |
| `accept <实验...> [--run 路径] [--force] [--strict-repo]` | 核对目标 stage 传递 `deps`/`params`/`dvc.yaml` 洁净度（无关模块改动不阻塞；`--strict-repo` 核对全仓 `source_paths`）并告警陈旧产物，通过后执行 `dvc commit -f` |
| `accept-lock <远端dvc.lock> [实验...] [--run 路径] [--force] [--strict-repo]` | 经与 `accept` 相同的 stage 级核对后，把远端 `dvc.lock` 中目标 stage（省略则全部）原子合入本地 `dvc.lock`，配合 `remote_only_ok` 实现大缓存精简拉回 |
| `attest-compat <实验> --test-cmd "<命令>" --reason "<原因>"` | 回归测试通过（退出码 `0`）后将当前工作区 `deps` 哈希写入 `claims/_attestations.yaml`；仅 `changed deps` 且哈希匹配时豁免重跑，后续再改即自动失效 |
| `jobs` | 合并本地合规 runinfo 与远端作业状态（同名最新去重、最长前缀匹配 `task_id`、已锁 stage 显示 `已登记`） |
| `wait <作业...> [--every 30] [--timeout 0] [--missing-limit 3]` | 后台等作业至终态（支持 `completed`/`succeeded`/`quarantined`/`timeout`），连续缺失达限即失败退出；退出码 `0`=全部完成、`1`=失败/缺失、`2`=超时 |

### 外部改稿与 Git 集成

| 命令 | 作用 |
|---|---|
| `export <包.zip或目录> [--tag 名]` | 打包已提交的 `paper/` 供仓外修改，写入 `CLAIMS_BASE.txt` 并打基线 tag |
| `import <包> [--base 提交] [--note 说明]` | 按基线三方合并回 `paper/`（暂存不提交，保护二进制文件、拦截硬合并失败），在 `imports/` 生成含宏/标注/数字/强弱词审计的审查清单 |
| `hook [--force] [--fast]` | 用 `# >>> research-claims-kit >>>` 托管标记块安装或幂等更新 git pre-commit hook；已有自定义 hook 时加 `--force` 仅安全追加，兼容 git worktree |

---

## 关键机制

### 状态计算规则

结论文件平时**不写 `status`**，由工具实时核算：

- **`A-`（前提假设）与 `D-`（方法/工程决策）**：只要未撤回或未被替代即视为有效，可被下游依赖。
- **`C-`（结论）**：具备证据或依赖、全部证据未过期且数值匹配、全部依赖均已满足时记为「已支撑」，否则记为「待验证」并给出具体原因。
- 仅在撤回或被替代时手写 `status: retracted` / `superseded`（历史文件中遗留的 `proposed` / `supported` 读入时忽略）。

### 项目配置（`claims/_config.yaml`）

所有仓库结构与行为定制均外置在 `claims/_config.yaml`（可选，缺省回退默认值）：`claims_dir`、`paper_dir`、`source_paths`、`generated_files`、`runinfo_dir`、`remote_only_ok`、`aggregate_stage_warn_threshold` 与 `jobs.*`。

支持的环境变量覆盖：
- `CLAIMS_JOBS_CMD` / `CLAIMS_JOBS_PREFIX`：优先覆盖 `jobs.status_cmd` / `jobs.prefix`。
- `CLAIMS_PYTHON`：在托管 pre-commit hook 中覆盖执行解释器（默认 `uv run --quiet -p 3.13`）。

完整配置说明与示例见 [`template/claims/_guide.md`](template/claims/_guide.md)。

### `dvc.yaml` 规范、指标解析与 `--fast` 模式

- **一表/一图一独立 stage**：避免把全仓结论挂在单一末端汇总 `report` stage 上，防止局部改动放大为全仓过期；超阈值时 `check` 自动告警。
- **细粒度依赖与零拷贝卫生**：`deps` 声明入口脚本和共享函数目录，求解器/依赖版本写入 `params.yaml`；根目录 `.dvcignore` 排除运行期缓存，`.dvc/config` 启用 `cache.type = reflink,copy` 在 macOS APFS / Linux CoW 文件系统上避免双份物理占用。
- **单阶段重跑防误删**：本机单独重跑 stage 必加 `-s`（`uvx dvc repro -s <stage>`），避免级联覆盖上游大产物。
- **`metric` 键路径与快照比对**：写法为 `文件路径:键路径`，支持含小数点的键名（逐层优先精确匹配剩余键）、RFC 6901 JSON Pointer（`:/a/b`）与 `len(path)` 长度断言；快照数值采用半末位容差比对（支持负号、科学计数法与布尔值）。`check` 会实时核验活跃条目的指标键可解析性，对已替代/已撤回条目跳过现行磁盘键解析（仍校验语法格式）。
- **`--fast` 快速模式**：不加 DVC 锁、跳过大文件全量哈希，同时对 `<= 1 MB` 的小文件与小目录（`<= 1 MB` 且 `<= 500` 文件）仍计算 MD5，可捕获同字节数的代码修改；兼容 `.dvc` 数据源（`dvc add`）、`foreach`/`${...}` 模板展开、YAML 1.2 科学计数法（如 `1e-09` 与 `1.0e-9`）及布尔值/整数类型区分。

### 远端运行、大缓存与回归豁免

1. **标准流程**：提交代码并同步远端 → 作业前执行 `runinfo <stage>` → 跑完拉回产物 → 执行 `accept <stage...>`（默认只核对目标 stage 的传递依赖与参数，不因其他模块未提交改动受阻；终审加 `--strict-repo`）。禁止绕过 `accept` 直接裸跑 `dvc commit`。
2. **大缓存精简拉回**：远端产出数十 GB 中间产物时，仅拉回小体积指标与远端 `dvc.lock`，用 `accept-lock <remote_dvc.lock> [stages...]` 原子合入本地锁。在默认 `remote_only_ok: true` 下，只要 stage 及上游 `deps`/`params`/`cmd` 干净且本地指标匹配 `dvc.lock`（或 `cache: false`），大 `outs` 留远端缓存不判过期（标注为 `远端缓存`）。
3. **兼容重构豁免**：共享代码等价重构导致昂贵 stage 仅触发 `changed deps` 时，用 `attest-compat` 经回归测试通过后登记 `deps` 哈希豁免（标注为 `回归等价豁免`），此后任何新改动自动令豁免失效。

### 外部改稿（`export` / `import`）

面向合作者或外部编辑器润色 `paper/` 时，用 `export` 记录基线提交与 tag，改回后用 `import` 做三方合并并暂存（不自动提交）。导入阶段自动跳过 LaTeX 编译产物，严格识别二进制文件（PDF/图片等绝不做 CRLF 转换），遇 `git merge` 硬失败直接以非零退出码拦截，并在 `imports/` 生成审查清单——自动提取 `generated_files` 中定义的 LaTeX 宏，追踪宏、结论标注、数字（含正负号与科学计数法）及强弱词改动。

### 跨仓库桥接（`claims/_links.yaml`）

多仓库协同可在 `claims/_links.yaml` 登记相对本仓库根的路径映射：

```yaml
# 下游仓库
upstreams:
  study-a: ../study-a

# 上游仓库（仅需向下游执行 impact 时登记）
downstreams:
  project-main: ../project-main
```

下游结论在 `depends_on` 中写 `id: study-a:C-012` 并锁定 `commit`（**必须加引号且为 7–40 位十六进制提交哈希**，`HEAD`、分支名或 tag 会在 `check` 报错）：

```yaml
depends_on:
  - id: study-a:C-012
    commit: "a1b2c3d4e5f6"
    why: 沿用上游已验证的收敛界结论
```

`check`、`stale`、`show`、`ls`、`index` 均会自动核查上游锁定提交及支撑状态；`impact` 沿 `downstreams` 递归穿透至下游仓库。跨仓数据与指标文件引用仍由 `dvc import` 负责。

---

## 测试

```bash
PYTHONDONTWRITEBYTECODE=1 uv run -p 3.13 --with pytest --with pyyaml --with "dvc==3.67.1" pytest -q -p no:cacheprovider tests/
```

测试套件端到端覆盖：配置外置与目录自动探测、进程内批量 DVC 与确定性排序、DVC 并发锁退避与错误隔离、`--fast` 模式（含 `.dvc` 数据源、`foreach`/`${...}` 模板、YAML 1.2 与小目录 MD5）、stage 级 `accept` / `accept-lock` / `remote_only_ok` / `attest-compat`、`A-/C-/D-` 状态计算与 `metric` 键解析、`new`/`supersede`/`sync-values`/`recent`/`archive-reset` 生命周期原语、托管标记块 pre-commit hook 与 worktree 兼容、`jobs`/`wait` 终态与缺失保护、二进制安全 `export`/`import` 及宏审计、以及严格哈希锁定的跨仓库桥接。

---

## 非目标（暂不做）

单条结论挂载多组互斥支撑体系、适用范围独立建节点、语义漂移自动判别、PROV / RO-Crate 导出、依赖图可视化、MCP 封装、内置复核 Agent。需要时再按需扩展。
