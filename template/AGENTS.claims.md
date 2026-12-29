# 结论台账规则（v2）

本仓用 `claims/` 记三类条目：`D-`（决策/前提，必填 `basis`）、`C-`（结论）、`Q-`（质疑/反证），DVC 管实验；状态由 `tools/claims.py` 计算。

## 开工与恢复
- 开工及压缩后 2 步恢复：读 `RESEARCH.md`（先看「研究范围边界」与「假设与残余风险暴露」）+ `git log --oneline -n 10`。
- 严禁在 `out_of_scope` 明确不做项上跑偏；按号读所需 `claims/`（`show`/`ls`/`recent`/`trace`），不整读 `results/`。

## 禁止越线
- **严禁**手改 `RESEARCH*.md`；**严禁**对 `D-`/`C-` 手写 `status: supported/conditional`（仅撤回写 `retracted`，被替代写 `superseded`）。
- **严禁**将探索目录（`work/`）产物或脚本带入论文引用的 `C-`；**严禁**绕过 `accept`/`accept-lock` 裸跑 `dvc commit` 或 `git commit --no-verify`。
- 单阶段 `dvc repro` **必加 `-s`**，防级联覆盖上游大产物。

## 证据充分度与复审闭环
- `D-` 必选 `basis`：① `external`（标准件有文献/教材/跨仓提交即停，禁重证）；② `empirical`（核心创新/实证选择，必挂 `evidence` 或依赖 `C-`，禁拍脑袋凑数）；③ `assumed`（局部工程规则/暂定假设，写边界，动机合理+不冲突+结果体检无病态即停，首页自动曝光）。
- 平时零手填函数账；**冒烟定型**与**论文收口前**跑 `claims.py trace --paper --check-figs`（大仓先加 `--summary` 或二轮用 `--diff <ref>`），由人或独立只读审查 Agent 复审自动抽离的 stage、本仓函数/常量、绘图脚本只读约束与指标；疑似拍脑袋即建 `Q-`（`open` 阻断下游绿灯），仅允许 `resolve` 为 `resolved`（附证据或修复提交/新条目）或 `residual_risk`（首页曝光）。
- 凡跨仓消费上游数据，须建显式上游物理前提节点（如 `D-UP-*`）让下游 `C-` 显式 `depends_on`；对外汇报/PPT/蓝图定稿前必跑 `claims.py verify-doc <文档...>` 防文案-真源漂移。
- 读写统一 `uv run -p 3.13 tools/claims.py`；建条/关质疑/替代/同步用 `new`/`resolve`/`supersede`/`sync-values`；方向反转、撤回或删依赖前先跑 `impact` 交给人（含同前提回扫提示）。远端/跨仓细则见 `claims/_guide.md`。
