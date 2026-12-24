# p1a-2026-12-24 采集结果说明

本目录四份 JSON 是 **旧版 `collect_section_scores.py`** 产出的采集结果，使用时注意：

- `summary[].answered` 只统计了**未被 skip 触发**的题（v1 为 4/10、v2 为 1/10），
  其余题在该阈值下 `coverage=None`；旧脚本没有把 skip 题按基准结果计入汇总，
  因此 `avg_coverage` 的分母不是全部题，不能直接与基准或其它轮次比较。
- 文件 `config` 只记录了命令行参数，没有记录实际生效的 `KB_MULTI_QUERY_ENABLED`、
  `KB_RERANK_ENABLED` 与改写查询；无法从文件确认多查询/重排当时的真实开关状态。
- 因此这组数据**只能作为描述性记录**，不能用来把 2.64pp 的覆盖率差异归因于
  「子查询感知重排」，也不能据此改动默认开关。

脚本已修复（2026-12-24）：记录 `runtime_config` 与逐题 `rewritten_queries`，多查询走
`QueryRewriter.rewrite_for_kb` 并传入检索，skip 题复用基准覆盖率使汇总覆盖全部题。
需要结论时请用修复后的脚本重新采集（`--answer --rounds 3`，且确认运行时环境变量）。
