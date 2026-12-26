---
id: C-000            # 与文件名一致；D=决策/前提，C=结论，Q=独立质疑/反证；编号永不复用（建议用 claims.py new 生成）
# basis: external    # 仅 D- 必填：external（必带 source 或跨仓依赖）| empirical（必带 evidence 或依赖）| assumed（首页高亮暴露）
# source: "DOI:..."  # D-(external) 必填外部出处（文献 DOI / 教材章节 / 标准号，支持字符串或列表）
# stages: [exp01]    # 可选（D-）：声明覆盖的 dvc.yaml stage，供 trace 流程对账
# refs:              # 可选（D-）：声明覆盖的代码文件或函数，供 trace 增量复审折叠
#   - "code/model.py::solve"
# targets: [C-012]   # 仅 Q- 必填：受质疑的 D-/C- 编号列表
# status: open       # D-/C- 平时不写（仅撤回 retracted 或被替代 superseded 时写）；Q- 写 open / resolved / residual_risk
# resolved_by: []    # Q- 标为 resolved 时填新条目编号或 7-40 位提交哈希（也可改挂 evidence）
statement: 一句话写清决策、结论或质疑本身
scope: 算例与版本；工况范围；求解器与容差；失效边界
depends_on:          # 成立所需依赖（Q- 通常不写）；每条必填 why；无依赖写 []
  - id: D-001
    why: 说明本条为何依赖它
  # - id: upstream:C-012        # 跨仓依赖：别名在 claims/_links.yaml 登记，commit 须加引号且为 7-40 位十六进制哈希
  #   commit: "a1b2c3d4"
  #   why: 说明跨仓依赖理由
evidence:            # 支撑实验或结果体检断言（D-(external) 通常为 []）；stage 为 dvc.yaml 中的独立实验名
  - stage: exp01
    metric: results/exp01/metrics.json:summary.key   # 文件:键；支持含小数点键名、JSON Pointer（:/a/b）与 len(path)
    value: "0.00"    # 必须加引号；stale 按此位数比较（也支持布尔值如 "true" 与科学计数法）
supersedes: null     # 替代旧条目时填旧编号（建议用 claims.py supersede 联动更新）
# paper: §4.2 第2段  # 非 LaTeX 稿手写位置；LaTeX 稿在对应句旁加注释 %C-000（被论文引用将自动触发禁 work/ 门禁）
---
判断理由、物理动机、已知反例或边界条件（正文不超过 20 行）。
