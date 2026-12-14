---
id: C-000            # 与文件名一致；A=前提假设，C=结论，D=方法/工程决策；编号永不复用（建议用 claims.py new 生成）
# status: retracted  # 平时不写（已支撑 / 待验证由工具自动算）；仅撤回（retracted）或被替代（superseded）时写
statement: 一句话写清结论、前提或决策本身
scope: 算例与版本；工况范围；求解器与容差；重复次数
depends_on:          # 成立所需依赖；每条必填 why；无依赖写 []
  - id: A-001
    why: 说明本条为何依赖它
  # - id: upstream:C-012        # 跨仓依赖：别名在 claims/_links.yaml 登记，commit 须加引号且为 7-40 位十六进制哈希
  #   commit: "a1b2c3d4"
  #   why: 说明跨仓依赖理由
evidence:            # 支撑实验（A-/D- 通常为 []）；stage 为 dvc.yaml 中的独立实验名
  - stage: exp01
    metric: results/exp01/metrics.json:summary.key   # 文件:键；支持含小数点键名、JSON Pointer（:/a/b）与 len(path)
    value: "0.00"    # 必须加引号；stale 按此位数比较（也支持布尔值如 "true" 与科学计数法）
supersedes: null     # 替代旧条目时填旧编号（建议用 claims.py supersede 联动更新）
# paper: §4.2 第2段  # 非 LaTeX 稿手写位置；LaTeX 稿在对应句旁加注释 %C-000
---
判断理由、已知反例、待查事项（正文不超过 20 行）。
