# `rk`（research-claims-kit v3）使用速查

## 1. 常用命令

| 场景 | 命令 |
| :--- | :--- |
| 初始化新仓（论文仓默认零 DVC） | `rk init --hook`（大底座仓加 `--storage blob`） |
| 运行实验并自动自证 | `rk run exp01 --in data/a.csv --out results/e1.json -- uv run python exp/e1.py` |
| 按 `rk.yaml` 配方单步运行 | `rk run exp01`（需要级联重跑上游时显式加 `--cascade`） |
| 运行盲测并加仓外原子锁 | `rk run blind_t --blind c118:T --out results/t.json -- uv run python exp/t.py` |
| 无锁查过期 / 看依赖图 | `rk status` / `rk status --dag exp01 exp02` |
| 四合一硬门禁（终审加 `--strict`） | `rk check --strict`（加 `--all-code` 扫全部 `source_paths`） |
| 建条 / 批量查 / 一步替代 / 关质疑 / 影响 | `rk claim new C "..."` / `rk claim show D-001 C-001` / `rk claim supersede C-001 "..."` / `rk claim resolve Q-001 resolved --by C-002` / `rk claim impact D-001` |
| 正向导出论文宏 / 查文档漂移 | `rk bind` / `rk bind --check-doc paper/main.tex docs/report.md` |
| 真实导入链源码终审抽离 | `rk audit --paper --summary`（增量用 `--diff <ref>`） |
| 大文件存储与僵尸缓存清理（底座仓） | `rk blob add data/big.parquet` / `rk blob restore` / `rk blob gc` |

## 2. 跨机运行（Mac + Windows 工作站 / Colab）
1. 在工作站或 Colab 上用同一命令 `rk run <id> ...` 执行（要求干净提交 `git_dirty == false`）；
2. 将小结果 JSON 与 `runs/<id>.manifest.json` 拷回本机仓库直接 `git commit`；
3. 无需 `runinfo`、`accept`、`accept-lock` 或 `--force`。

## 3. 代码行级豁免语法
若 AST 扫雷误报了确有合理依据的语句，可在同行或前一行添加可审计注释：
```python
except Exception:  # rk: allow(silent-except-pass): optional GUI cleanup
    pass
```
