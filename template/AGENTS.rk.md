# 研究台账与运行自证规则（`rk` v3）

本仓使用全局 CLI **`rk`**（零 DVC 耦合、免疫 `UV_PROJECT_ENVIRONMENT`）：`runs/*.manifest.json` 负责运行期自证，`claims/` 记 `D-`（决策，必填 `basis`）/ `C-`（结论）/ `Q-`（独立质疑）。

## 开工与恢复
- 开工及上下文压缩后首步：读 `RESEARCH.md`（范围边界 + 阻断项 + 暂定假设/残余风险/盲测重触告警）+ `git log --oneline -n 10`。
- 严禁在 `out_of_scope` 明确不做项上跑偏；查单条/多条直接 `rk claim show C-001 C-002`。

## 运行与防漂移（零事后补锁）
- 所有进台账的实验统一经 **`rk run <id> [--in ...] [--out ...] [--blind KEY] -- <cmd>`**（或在 `rk.yaml` 配 `steps:` 后直接 `rk run <step>`，默认严格单步，显式 `--cascade` 才重跑上游）。
- Python 实际导入的本仓 `.py` 依赖由 `rk run` 自动捕获，无需手填 `deps:`；跨机（工作站/Colab）跑完后直接拷回结果 JSON 与 `runs/<id>.manifest.json` 提交即可。
- **严禁**以脏工作区产物（`sealed: false`）作为终稿证据；**严禁**手改 `RESEARCH*.md` 或绕过 `--blind` 仓外盲测锁。

## 论证闭环、反挑报与论文绑定
- `D-` 必选 `basis`：`external`（外部出处即停）| `empirical`（必挂证据/依赖）| `assumed`（首页高亮曝光）。
- 建条/关质疑/一步替代/影响分析：`rk claim new C "..."` / `rk claim resolve Q-001 resolved --by ...` / `rk claim supersede C-001 "..."` / `rk claim impact C-001`。
- 锁表与出稿前必跑：
  1. `rk status`（无锁毫秒级查过期）；
  2. `rk check --strict`（联查台账 + 全 JSON 失败哨兵与 `#1` 排名验真 + 零配置 AST 反静默扫雷）；
  3. `rk bind`（正向导出 `paper/generated/metrics.tex` 供 `\input`，杜绝手抄数字与绘图硬编码）；
  4. `rk audit --paper --summary`（基于真实导入链复核源码函数与常量）。
