# 结论台账规则

本工作区（论文、报告、实验、工程基线）用 `claims/` 记前提（`A-`）、结论（`C-`）与决策（`D-`），DVC 管实验；「已支撑 / 待验证」由 `tools/claims.py` 自动计算。

## 开工与压缩恢复
- 会话开始及长会话上下文压缩后，2 步恢复现场：读 `RESEARCH.md` + `git log --oneline -n 10`。
- 只按编号读所需 `claims/` 文件（`show`/`ls`/`recent`，全表看 `RESEARCH_ALL.md`），不整读 `results/`。

## 禁止越线
- **严禁**手改 `RESEARCH.md` / `RESEARCH_ALL.md`；**严禁**手写 `status: supported` / `verified`（仅撤回写 `retracted`，被替代写 `superseded`）。
- **严禁**绕过 `claims.py accept` / `accept-lock` 直接裸跑 `dvc commit`；**严禁** `git commit --no-verify`。
- 单阶段重跑 `dvc repro` **必加 `-s`**，防级联误删上游大产物。

## 标准读写闭环
- 用 `uv run -p 3.13 tools/claims.py` 执行（不插 `python`，防覆盖 `UV_PROJECT_ENVIRONMENT`）；跨目录加 `-C <根>`。
- 建条/替代/同步数值用 `new`/`supersede`/`sync-values`；`depends_on` 必填 `why`；改方向或范围新建替代，改代码参数后跑 `stale`。
- worktree 隔离下不把 `claims.py` 与 `git` 拼成同一条复合命令；提交信息以编号开头（如 `[C-012] ...`）。

## 人机决策边界
- 结果出来前定判据与前提；「待验证」由 Agent 自行补证、重跑或改依赖。
- **仅**结论方向反转、撤回、与判据冲突或删依赖时，先跑 `impact <编号>` 交给人，不擅改下游。

## 远端与跨仓速引
- 远端先 `runinfo`、结果拉回后 `accept`（大缓存精简用 `accept-lock`）；兼容重构用 `attest-compat`。
- 详细配置、作业队列、外部改稿与跨仓桥接按需查阅 `claims/_guide.md`。
