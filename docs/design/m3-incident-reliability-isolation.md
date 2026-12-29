# M3 采集事故收尾、采集器可靠性与实验隔离整改

对应 `review-4751521/incident-seq46/decision.md` 的停止决定和后续要求。本轮 **不进行真实采集、不重启原采集器、不重发 seq-46、不补跑剩余单元、不发布模型效果结论**；不修改冻结预登记、题目、判据、执行顺序、默认 `TOP_K`，不触碰 P1-03 私人试用环境，不启动后续冻结阶段。

## 1. P0 事故收尾（固定计划分母 60）

事故收尾报告位于：

- `.local/project-assistant/m3-incident-closeout-20261229/incident-report.md`
- `.local/project-assistant/m3-incident-closeout-20261229/incident-report.json`

结果固定为：

| TOP_K | 计划 | attempted | completed（证据完整） | failed | not_run |
|---|---:|---:|---:|---:|---:|
| 3 | 30 | 23 | 22 | 1 | 7 |
| 6 | 30 | 23 | 23 | 0 | 7 |
| 合计 | 60 | 46 | 45 | 1 | 14 |

- seq-46（`r3-CR-2`，TOP_K=3，round=3）尝试已完成模型请求，服务端 Trace 旁证为 `dadc101b-e3a6-4f10-b8ba-04e2b2e1ec60`，但响应后的本地证据持久化失败；按 `failed`、`reviewable=false` 记录，服务端 Trace 仅作旁证，不重建原始 SSE。
- 对复核 `incident.json` 中 103 项源文件 SHA-256 重新只读核验：**103/103 匹配，0 不一致，0 缺失**；原始证据未改动。
- 本批只生成异常报告，`official_metrics=false`，不计算准确率或因果结论。

## 2. P0 磁盘容量只读盘点与安全清理方案

报告位于：

- `.local/project-assistant/m3-incident-closeout-20261229/capacity-report.md`
- `.local/project-assistant/m3-incident-closeout-20261229/capacity-report.json`

审计为只读，未删除/停止任何容器、卷、镜像、归档、模型或私人数据。关键发现：C 盘总约 475.71 GiB，审计期间可用低至约 0.201 GiB（报告时约 3.31 GiB）；Docker WSL `docker_data.vhdx` 占 98.09 GiB，而 Docker 内部镜像+容器+卷+构建缓存合计约 26 GB，存在大量可安全回收的虚拟分配空间；`.lmstudio` 30.94 GB 属私人模型不得删除；`.local`、`backend/data`、实验日志与所有实验证据保留。清理方案逐项列出预计回收量与风险，**全部需要维护者确认后才执行**，并明确禁止 `diskpart` 分区/格式化、强制 `--allow-unsafe` sparse 和批量删除数据卷。

## 3. P0 采集器可靠性整改

新增 `backend/scripts/m3_validation_collection_guard.py`，为后续采集器提供可复用的写入磁盘协议与恢复核对，不连接真实服务：

1. **发送前持久化尝试身份**：`CollectorJournal.prepare_attempt()` 在调用任何请求发送函数前，将 `sequence / 冻结 plan_entry / plan_identity_sha256 / attempt_id / request_sha256 / status=requesting` 以临时文件 + `fsync` + 原子替换写入 `journal/seq-XX.json`。没有这个持久记录就绝不发送；已有记录或孤证直接拒绝，杜绝重复发送。
2. **存储空间预检**：发送前要求 `free_bytes >= min_free_bytes + reserved_response_bytes`；不满足则返回 `blocked_storage`，不创建 attempt、不发送请求。预检阈值可按实验配置。
3. **响应后写盘保护**：原始 request/trace 先通过临时文件 `fsync` + 原子替换写盘，再单独原子提交 `completed` 检查点并记录两个证据文件 SHA-256。若响应已收到但写盘失败（如 ENOSPC），返回 `failed`、`attempted=true`、`reviewable=false`、`resend_allowed=false`，持久 `requesting` journal 保留为尝试证据；禁止重发。
4. **异常恢复与服务端 Trace 核对**：`reconcile_recovery()` 只依据冻结 60 步计划、journal、实际 raw 证据和只读的服务端 Trace 查询回调进行逐项核对；**不把 `partial.json` 作为恢复位置依据**（报告显式 `partial_file_used=false`）。未完成且 journal 为 `requesting` 时：
   - 服务端找到 Trace 但本地证据不完整或 attempt 不匹配 → `failed`（非 `reviewable`），不重建原始响应；
   - 服务端找不到 Trace 或查询不可用 → `ambiguous`，`resume_allowed=false`，不自动重发；
   - 证据两件均已完整落盘但检查点未提交（进程中断）→ 核验 attempt_id、sequence、Trace ID 后恢复为 `completed`，不重发；
   - 只要存在 `failed / guard_rejected / ambiguous / blocked` 任一语义，整体 `resume_allowed=false`；出现跳序、孤证、摘要篡改、身份不匹配均阻断。
5. **守卫拒绝检查点**：`guard_fn` 拒绝时持久化 `guard_rejected` 终态并在恢复报告计数；若检查点写盘失败则按 `failed/guard_rejected_checkpoint_failed` 停止，不遗漏。

确定性反例测试：`backend/tests/test_m3_collection_reliability_isolation.py`（仅临时目录与注入函数，不联网、不接触 Docker/数据库/真实证据）。覆盖预检不足不发送、发送前身份落盘、响应后 ENOSPC 失败非复核且禁止重试、进程中断后证据恢复、响应丢失为 ambiguous 不自动重发、服务端查询异常、guard_rejected 检查点、孤证/已有 attempt 禁止发送、部分 `.tmp` 与已完成证据篡改、journal 身份不匹配、非连续顺序、fresh 批次从 sequence 1 起（忽略伪造 partial 长度）、以及冻结 60 步计划下 `45 completed / 1 failed / 14 not_run` 的事故回归。

## 4. P1 实验隔离整改

新增 `backend/scripts/m3_experiment_isolation_guard.py`，在运行前用实际 Docker inspect（只读）快照校验挂载归属，失败即抛 `IsolationError`/CLI 退出码 1：

- **独立工作树**：backend 的 `/app` 必须是专用 worktree 下的 `backend` 真实绝对路径，禁止主仓或其它 worktree；`/app/data`、`/app/logs` 必须位于专用 worktree 内；任何 backend 挂载指向主仓或非专用卷均拒绝。
- **独立实例与网络**：backend `APP_INSTANCE_ID` 必须等于本批实验实例；backend、postgres、milvus、minio、etcd、redis 只能接入本批专用 network，混入 `rag-dev`/`rag-prod` 等共享网络即拒绝。
- **独立数据卷**：PostgreSQL `/var/lib/postgresql/data`、Milvus `/var/lib/milvus`、MinIO `/minio_data`、etcd `/etcd` 必须挂载各自专用 named volume，名称须匹配本批 policy 的精确名称与统一卷前缀，且 volume 的 Compose project 标签必须等于本批项目名；共享 `rag-dev_*`/`rag-prod_*` 卷直接拒绝。
- **独立 Redis**：必须使用专用 tmpfs（默认）或带专用前缀的独立 named volume；任何共享/持久化卷在 tmpfs 模式或卷名不匹配均拒绝。
- **运行前实际检查**：CLI 可用 `--policy <policy.json>` 直接只读调用 `docker inspect` 收集实际容器/卷快照并验证，或用 `--snapshot <snapshot.json>` 离线验证。policy 需声明 `expected_project_name / expected_network_name / expected_instance_id / worktree_root / main_repo_root / volume_prefix / expected_containers / expected_volumes / redis_mount_mode`。后续新验证批次必须先创建独立 worktree 与独立 Compose 项目（专用 network + 专用命名卷 + 专用 tmpfs Redis），并在任何请求前由守卫验证通过。

隔离验证的确定性反例已覆盖：正确隔离通过；backend 挂载主仓被拒；共享 `rag-dev_postgres_data_dev` 卷被拒；共享 `rag-dev_monitoring` 网络被拒；Redis 使用共享卷被拒；错误实例 ID 与错误 Compose project 标签被拒；backend 额外挂载主仓路径被拒；Redis 专用 named volume 模式通过。

## 5. 验证与边界

- 新增测试文件共 **22 项通过**：`python -m pytest -p no:cacheprovider backend/tests/test_m3_collection_reliability_isolation.py`。
- 冻结预登记 `backend/tests/fixtures/m3_independent_validation_prereg_v1.json`、授权文件、原始采集证据目录、题目/判据/执行顺序/默认 `TOP_K` 均未修改。
- 本轮不执行任何真实采集或隔离容器启动；原 `backend-m3-ind-exp`、`redis-m3-ind-exp` 等运行实例保持原状。
- 整改完成后提交复核；新独立验证方案与授权范围另行决定，不拼接本批结果。
