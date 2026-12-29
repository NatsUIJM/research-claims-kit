# 结论台账使用手册（v2）

本文件是 `AGENTS.claims.md` 的按需查阅手册，涵盖 v2 纯体系三（GSN / ISO 15026-2 / Assurance 2.0）证据模型、`trace` 自动纵向复审、项目配置、`dvc.yaml` 规范、远端大缓存闭环、外部改稿与跨仓桥接。日常规则以 `AGENTS.claims.md` 为准；本文件以 `_` 开头，不会被当作结论条目读取。

## 1. v2 三类节点、封口依据与状态计算

v2 废弃冗余的 `A-` 前缀，收敛为 **3 类平级条目**（`D- / C- / Q-`）：

### 1.1 `D-nnn`（决策与前提，GSN `Away / Solution / Assumption`）
承载一切非结论的前置设定（流程为什么这么做、建模简化、核心算法选择、实验协议、结果体检约定），**必填 `basis`**（三选一）：
- **`external`（外部背书，对应 GSN `Away`）**：标准件、经典教材、同行评审文献或上游锁定仓。`check` 强制校验具备 `source`（文献/教材/标准号）或跨仓 `depends_on`；**不要求挂 `evidence`，查到靠谱出处即合法停手**。
- **`empirical`（实证选定，对应 GSN `Solution`）**：靠实验、消融、数据探测+物理复核或敏感性分析确定的方法/参数。`check` 强制校验具备 `evidence` 或 `depends_on`，并随 DVC 过期与数值漂移自动降级。
- **`assumed`（暂定假设/局部工程规则，对应 GSN `Assumption`）**：当前故意不证的简化、工程兜底规则（如母线分裂分配约束）或预注册协议。允许不挂 `evidence`（合法防无限倒退），但**自动全量高亮暴露在 `RESEARCH.md` 顶部并沿 `depends_on` 向下游 `C-` 染色**。也支持挂载可选 `evidence` 作为结果无病态体检断言（如 `isolated_islands == "0"`），一旦脚本改坏立即爆红。

可选字段：`stages: [...]`（声明覆盖的 `dvc.yaml` stage）与 `refs: ["code/file.py::func"]`（声明覆盖的脚本或函数），**平时开发无需手填**，在 `trace` 复审确认后按需登记以折叠已审项。

### 1.2 `C-nnn`（研究结论，GSN `Goal`）
平时**不手写 `status`**（仅撤回写 `retracted`，被替代写 `superseded`），由工具按优先级自动核算四态：
1. **受质疑（`challenged`）**：自身或上游依赖挂有活跃 `open` 状态的 `Q-`；
2. **待验证（`proposed`）**：无证据且无依赖、证据过期/数值漂移或上游未支撑；
3. **有条件支撑（`conditional`）**：证据与依赖均满足且无未决质疑，但上游含 `D-(basis: assumed)` 或 `Q-(status: residual_risk)`（自动列出编号）；
4. **已支撑（`supported`）**：证据新鲜、数值匹配、上游全满足、零未决质疑且零未证假设/残余风险染色。

**自动上论文门禁**：凡被 `paper/**/*.tex` 的 `%C-nnn` 或 YAML `paper:` 字段引用的活跃条目，`check` 自动沿其 `depends_on` 闭包与 DVC 传递依赖检查是否触碰 `excluded_paths`（默认 `work/`），触碰直接报错，堵死探索草稿绕开 DVC 混入论文。

### 1.3 `Q-nnn`（独立质疑与反证，Assurance 2.0 `Defeater`）
独立存放于 `claims/Q-nnn.md`，不改动原条目即可挂载质疑：
- **必填 `targets`**：受质疑的 `D-`/`C-` 编号列表；质疑不能写入 `depends_on`。
- **三种生命周期状态**：
  - `open`（默认）：阻断目标及全部下游 `C-`（置为「受质疑」），`check --strict` 返回 `1`；
  - `resolved`：附 `evidence` 或 `resolved_by`（二者满足其一即可；`resolved_by` 填独立新条目编号或真实存在的 7–40 位 git 提交哈希，严禁指向自身 `targets` 或其下游以免自指死锁；原地修 Bug 直接挂新 DVC `evidence` 或修复 commit 即可）。若解决所依赖的 DVC 证据过期或 `resolved_by` 条目失效，**引擎自动将其重开为 `open`**；
  - `residual_risk`：解除阻断防死循环，但自动在 `RESEARCH.md` 首页高亮曝光并将受影响 `C-` 染为「有条件支撑」。

## 2. 纵向复审工作流（`claims.py trace` + 四条实操标尺）

平时探索期零手填函数账；在**工程小算例冒烟定型**或**论文收口成文前**运行：
```bash
uv run -p 3.13 tools/claims.py trace --paper --check-figs # 全篇进论文结论（含热点 Top-10 与绘图脚本静态审计）
uv run -p 3.13 tools/claims.py trace --paper --summary    # 重型仓库先看覆盖汇总、热点 Top-10 与风险
uv run -p 3.13 tools/claims.py trace --paper --diff <ref> # 增量复审：仅列相对 <ref> 新增/改动函数与新增常量
uv run -p 3.13 tools/claims.py verify-doc docs/report.md docs/slides.pptx  # 数值-文档反漂移校验
uv run -p 3.13 tools/claims.py trace C-012 --all-funcs    # 展开全部函数（含忽略列表中的杂役函数）
```
`trace` 联合 `dvc.yaml` 传递闭包与 Python 标准库 `ast`（含函数体内延迟 `import` 与轻量回调符号追踪），自动输出纵审底稿（保持退出码 `0` 作复审底稿，硬门禁由 `check --strict` 与 `Q-` 承担）：
1. **概览与复审热点**：汇总阶段覆盖、函数级精覆盖（`✓`）/文件级通配（`~`）/未覆盖（`⚠`）计数，以及常量最密集函数 Top-10；
2. **流程与数据流（Stage ↔ Data）**：按拓扑序展示输入/输出数据与入口脚本（便于一眼识别跨代模型混用），标出未关联 `D-` 的 `⚠ 流程待复审` stage；
3. **本仓函数与非平凡常量**：从入口脚本沿本仓 `import` 递归抽离实际调用的本仓函数与非平凡数值常量（非 Python 如 `.m`/`.cpp` 按文件/顶层函数级列出），明确区分 `✓（函数级）`、`~（文件级通配）` 与 `⚠ 函数无 D- 覆盖`；
4. **参数、指标与风险质疑**：列出 `dvc.yaml` 引用的全部 `params` 当前值、指标快照，以及未决 `Q-`、残余风险、暂定假设、失效 `refs` 与探索路径违例。

复审者（人工或独立只读审查 Agent）对照 4 条标尺逐项处置标 `⚠` 项：
- **标准件** → 查到靠谱教材/顶刊文献即补 `D-(external)` 停手，严禁在 `out_of_scope` 方向跑偏；
- **文献未写死的局部工程规则** → 物理动机写成显式约束 + 与主流/课题不冲突 + 附结果全量统计/抽样直读体检（可选挂 `evidence`），无病态即补 `D-(assumed)` 停手；
- **核心创新点** → 严禁拍脑袋凑系数，须有白盒推导、纯学习或“数据探测→物理复核”实证（`D-(empirical)`）；
- **发现疑似问题** → 立即 `claims.py new --kind Q --target <编号> --statement "..."` 挂起阻断，用 `claims.py resolve` 闭环。

## 3. 配置体系（`claims/_config.yaml`）

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `project_scope` | `""` | 1–2 行核心研究范围，固定显示在 `RESEARCH.md` 顶部防压缩跑偏 |
| `out_of_scope` | `[]` | 明确不做项列表，固定显示在 `RESEARCH.md` 顶部 |
| `excluded_paths` | `["work"]` | 禁止进论文结论关联的探索目录前缀 |
| `trace_ignore_funcs` | `["parse_args", "_build_parser"]` | `trace` 严格折叠的杂役函数名（不默认隐藏 `main`） |
| `trace_ignore_paths` | `[]` | `trace` 严格折叠的杂役路径（支持前缀与 glob，如 `**/make_*figs*.py`；加 `--check-figs` 仍审计其硬编码与写指标行为） |
| `expected_matrix` | `[]` | 可选事前研究契约（仅开放式主实验填写，声明 `file`、`required_keys` 与 `min_counts`，`check` 自动拦缺失与分母缩水） |
| `claims_dir` | `"claims"` | 结论文件目录 |
| `paper_dir` | `"paper"` | 文档/论文目录 |
| `source_paths` | `["code", "data", "params.yaml", "dvc.yaml"]` | 非 DVC `runinfo` 与 `accept --strict-repo` 核对范围 |
| `generated_files` | `[]` | 自动生成的文档/宏文件（`import` 监控篡改） |
| `runinfo_dir` | `".claims/runs"` | `runinfo` 默认输出目录 |
| `remote_only_ok` | `true` | 允许大产物留远端缓存且本地指标匹配锁文件时不判过期 |
| `aggregate_stage_warn_threshold` | `25` | 单 stage 有效证据超阈告警 |
| `jobs.*` | 见模板 | 远端作业状态查询配置（`CLAIMS_JOBS_CMD` / `CLAIMS_JOBS_PREFIX` 优先覆盖） |

YAML 头白名单字段：`id`、`kind`、`status`、`statement`、`scope`、`basis`、`source`、`stages`、`refs`、`targets`、`resolved_by`、`depends_on`、`evidence`、`paper`、`supersedes`、`created`、`updated`、`tags`、`note`。

## 4. `dvc.yaml` 规范、指标解析与 CLI 原语

- **一表/一图一独立 stage**，细粒度声明 `deps`/`params`，`.dvcignore` 排除 `__pycache__/` 与 `*.py[cod]`，`.dvc/config` 启用 `reflink,copy`，单阶段重跑必加 `-s`（`uvx dvc repro -s <stage>`）。
- **`metric` 键路径**：支持含小数点键名（逐层优先完整匹配）、JSON Pointer（`:/a/b`）与 `len(path)`；`value` 必须加引号，按快照小数位半末位容差比对。
- 常用读写命令：
```bash
# 新建外部背书 D- / 暂定假设 D- / 结论 C- / 质疑 Q-
uv run -p 3.13 tools/claims.py new --kind D --basis external --source "DOI:10.1109/..." --stage s1 --statement "沿用经典牛顿-拉夫逊潮流求解"
uv run -p 3.13 tools/claims.py new --kind D --basis assumed --scope "仅静态热稳定" --ref "code/split.py::split_bus" --statement "母线分裂按负载均衡约束分配"
uv run -p 3.13 tools/claims.py new --kind C --depends-on "D-001:求解底座" --evidence "exp01:results/exp01/metrics.json:summary.mae:0.12" --statement "方法 B 降低 MAE"
uv run -p 3.13 tools/claims.py new --kind Q --target C-001 --statement "split_bus 阈值 0.25 未做敏感性验证"

# 关闭质疑（反驳/修复 或 接受为残余风险）
uv run -p 3.13 tools/claims.py resolve Q-001 --status resolved --resolved-by C-005
uv run -p 3.13 tools/claims.py resolve Q-001 --status residual_risk

# 纵向复审、替代、同步快照、归档重置
uv run -p 3.13 tools/claims.py trace --paper
uv run -p 3.13 tools/claims.py supersede C-001 C-005
uv run -p 3.13 tools/claims.py sync-values C-005 --apply
uv run -p 3.13 tools/claims.py archive-reset _archive/phase1
```

## 5. 远端算力、大缓存、回归豁免、外部改稿与跨仓桥接

- **远端登记**：提交同步 → `runinfo <stage>` → 跑完拉回 → `accept <stage...>`（或大缓存精简拉回 `metrics.json` + 远端 `dvc.lock` 后 `accept-lock`）；终审加 `--strict-repo`。严禁裸跑 `dvc commit`。
- **兼容重构豁免**：`attest-compat <stage> --test-cmd "<回归命令>" --reason "<原因>"`，退出码 0 后锁定当前 `deps` 哈希，后续再改自动失效。
- **作业队列**：`jobs` 汇总本地合规 runinfo 与远端状态；`wait <作业...> --every 30 --timeout 3600 --missing-limit 3` 后台等待（0=完成、1=失败/缺失、2=超时）。
- **外部改稿**：`export out/paper.zip [--tag ...]` 与 `import out/revised.zip`，二进制安全三方合并并生成含宏/标注/数字/强弱词的审查清单。
- **跨仓库桥接**：在 `claims/_links.yaml` 登记 `upstreams`/`downstreams`，`depends_on` 写 `id: study-a:C-012` + 7–40 位十六进制 `commit`（加引号）。上游若受质疑或含暂定假设/残余风险，v2 会自动穿透传播至本仓状态。**上游语义前提显式建点**：跨仓消费上游数据时须建显式上游前提节点（如 `D-UP-*`，写清上游数据生成的核心物理假设）并让所有依赖该数据的下游 `C-` 挂 `depends_on`；任何条目被证伪时，`impact` 会自动列出同前提/跨仓兄弟条目供回扫。
- **运行排错**：统一用 `uv run -p 3.13 tools/claims.py`（不插 `python`；若设了 `UV_PROJECT_ENVIRONMENT` 先清空）；DVC 锁冲突重试 3 次后返回退出码 `2`；大缓存仓可用 `--fast` 加速 `stale`/`index`/`show`/`ls`/`trace`/`hook`。
