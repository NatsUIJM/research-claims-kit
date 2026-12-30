---
id: C-000            # 与文件名一致；D=决策，C=结论，Q=质疑；由 `rk claim new` 自动分配
# basis: external    # 仅 D- 必填：external | empirical | assumed
# source: "DOI:..."  # D-(external) 必填外部出处（或跨仓 depends_on）
# targets: [C-001]   # 仅 Q- 必填：受质疑的 D-/C- 编号列表
# status: open       # D-/C- 平时不写（仅 superseded / retracted 时写）；Q- 为 open / resolved / residual_risk
# resolved_by: []    # Q- 标为 resolved 时填新条目编号或提交 SHA（或挂 evidence）
statement: 一句话写清决策、结论或质疑本身
scope: 算例与版本；工况范围；求解器与容差；失效边界
depends_on:
  - id: D-001
    why: 说明依赖理由
  # - id: upstream:C-012
  #   commit: "a1b2c3d4"
  #   why: 跨仓依赖理由
evidence:
  - run: exp01
    metric: results/exp01/metrics.json:methods.proposed.score
    value: "0.95"
    # macro: mainScore               # 可选：由 `rk bind` 导出为 \mainScore
    # rank_higher_is_better: true    # 可选：显式指定排名方向
# disclosed: []      # 可选：显式声明已核实并透明披露的同文件 JSON 告警字段路径
# paper: §4.2
---
判断理由、物理动机、已知反例或边界条件。
