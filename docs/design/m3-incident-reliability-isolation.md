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

## 2. P0 磁盘容量只读盘点与低风险清理候选

报告位于（本轮只读复测后更新，未执行任何清理）：

- `.local/project-assistant/m3-incident-closeout-20261229/capacity-report.md`
- `.local/project-assistant/m3-incident-closeout-20261229/capacity-report.json`

本轮复核整改只做只读测量：C 盘总约 475.71 GiB，可用约 **3.074 GiB（3,300,470,784 bytes）**。精确、可直接从文件系统回收的低风险候选为 `uv/cache` 3,188,956,450 B（2.970 GiB）、`npm-cache` 1,372,448,616 B（1.278 GiB）、`pip/cache` 114,951,519 B（0.107 GiB），小计 **4,676,356,585 B（4.356 GiB）**；另有条件性候选 `Temp\DockerDesktop` 旧更新临时文件 508,174,437 B（484.6 MB，需确认无活跃更新）。Docker daemon 另报 Build Cache 可回收 4.581 GB（十进制 GB、位于 VHDX 内），不与上述文件系统数值相加，也不保证立即等量释放 C 盘。`.lmstudio` 30.94 GiB 为私人模型、`.cache/huggingface` 3.28 GiB 为模型缓存、`Roaming\npm\node_modules` 2.88 GiB 为已安装 CLI 包（**不是缓存**），均不纳入低风险清理。`docker_data.vhdx` 文件长度约 98.09 GiB，**不再将 55–70 GiB 作为已验证回收量**；VHDX 维护需另约停机窗口、备份与恢复验证，若影响 P1-03 则推迟。全部清理项等待维护者确认，本轮未删除、停止或修改任何资源，且严禁批量删卷、删模型和实验档案。

## 3. P0 采集器可靠性整改

新增 `backend/scripts/m3_validation_collection_guard.py`，为后续采集器提供可复用的写入磁盘协议与恢复核对，不连接真实服务：

1. **发送前持久化尝试身份与并发独占**：`CollectorJournal.prepare_attempt()` 在调用任何请求发送函数前，将 `sequence / 冻结 plan_entry / plan_identity_sha256 / attempt_id / request_sha256 / status=requesting` 使用 `O_EXCL` 独占创建（`write_json_exclusive`，绝不覆盖已有记录）并 `fsync`，同时用进程级线程锁 + `.collector.lock` 操作系统文件锁（跨进程）串行化整个准备阶段。锁内重新核对冻结计划、本序号无已有 journal/孤证、所有前序序号均为有效 `completed`、无后续序号状态；并发两个线程或两个独立进程竞争同一单元时只有一次发送回调，异常/未知/跳序状态不能继续发送，终态和证据不可被后到者覆盖。
2. **存储空间预检（禁止静默默认为零）**：默认要求 `free_bytes >= 512 MiB + 16 MiB`（`DEFAULT_MIN_FREE_BYTES + DEFAULT_RESERVED_RESPONSE_BYTES`）；`min_free_bytes`/`reserved_response_bytes` 为 0、负数、布尔或非整数、`storage_paths` 为空均直接抛 `CollectorGuardConfigError`；`free_bytes` 读取异常、返回 None/负数/非整数也阻断。`storage_paths` 中每个宿主机证据路径与运行时写入路径分别检查（不同文件系统也分别检查），不满足则返回 `blocked_storage`，不创建 attempt、不发送请求，并保留失败记录所需余量。
3. **响应后写盘保护与统一证据校验**：原始 request/trace 通过临时文件 `fsync` + 原子替换写盘，保存 `request_sha256`、`response_sha256`、规范化 `trace_id`；`completed` 提交前调用与恢复共用的 `_validate_evidence_bundle()`，并记录 request/trace 文件字节 SHA-256。若响应已收到但写盘失败（如 ENOSPC），返回 `failed`、`attempted=true`、`reviewable=false`、`resend_allowed=false`，持久 `requesting` journal 保留为尝试证据；禁止重发。
4. **完整证据恢复与服务端 Trace 核对**：`reconcile_recovery()` 只依据冻结 60 步计划、journal、实际 raw 证据和只读的服务端 Trace 查询回调逐项核对；**不把 `partial.json` 行数作为恢复位置依据**（报告显式 `partial_file_used=false`）。正常完成与恢复共用同一校验：核验 journal 身份/序号/冻结计划/attempt_id、请求摘要与原始请求内容、响应非空且摘要一致、`trace` 非空且兼容真实 Trace 的 `id` 字段（与 `trace_id` 冲突拒绝）、证据文件存在且字节摘要匹配；缺失证据、缺摘要、空响应、空 trace、错误请求或 Trace ID 不一致均不得记为 `completed`，也不得从服务端 Trace 补造 SSE。`requesting` 状态恢复时：
   - 服务端匹配必须唯一且带非空 ID（兼容 `id`/`trace_id`/唯一 `matches`/`trace_ids`，空或冲突直接拒绝）；
   - 服务端找到 Trace 且本地证据完整合法、Trace ID 匹配 → 恢复为 `completed`，不重发（保留原生 `id` 恢复用例）；
   - 服务端找到 Trace 但本地证据缺失/不完整/不匹配 → `failed` 或 `blocked`（非 `reviewable`），不重建原始响应；
   - 服务端找不到 Trace、匹配不唯一或查询不可用 → `ambiguous`/`blocked`，`resume_allowed=false`，不自动重发；
   - 只要存在 `failed / guard_rejected / ambiguous / blocked` 任一语义，整体 `resume_allowed=false`；进度计数按语义 disposition 统计，不按文件数量，出现跳序、孤证、摘要篡改、身份不匹配均阻断。
5. **守卫拒绝检查点**：`guard_fn` 拒绝时持久化 `guard_rejected` 终态并在恢复报告计数；若检查点写盘失败则按 `failed/guard_rejected_checkpoint_failed` 停止，不遗漏。

确定性反例测试：`backend/tests/test_m3_collection_reliability_isolation.py`（仅临时目录与注入函数，不联网、不接触 Docker/数据库/真实证据）。已迁入复核 17 项验收反例并补充正式测试：默认容量与零可用空间阻断、非法容量/探测异常/多路径分别预检、并发线程与跨进程只发送一次、跳序/ambiguous 后禁止发送、原生 `id` 恢复及各缺失/冲突/篡改恢复反例、响应后 ENOSPC 与检查点写盘失败非复核且禁止重试、进程中断恢复、guard_rejected、孤证、`.tmp` 残留与 journal 身份不匹配、60 步事故回归、隔离卷/网络元数据缺失与错误项目、停止容器、额外挂载、主仓泄漏、卷别名、后端共享 endpoint、live/offline 模式区分。

## 4. P1 实验隔离整改

新增 `backend/scripts/m3_experiment_isolation_guard.py` 及联合入口 `backend/scripts/m3_guarded_collection.py`，任何发送前先校验隔离快照，失败即零 journal 写入、零发送：

- **独立工作树与主仓身份**：`worktree_root` 与 `main_repo_root` 必须存在、非空、互不相同且不能互相包含；CLI live 模式再用 `git rev-parse` 校验两者 toplevel 且 worktree 为 linked worktree（git-dir != common-dir）。backend 的 `/app` 必须是专用 worktree 下的 `backend` 真实绝对路径，禁止主仓或其它 worktree；`/app/data`、`/app/logs` 必须位于专用 worktree 内；额外挂载若指向主仓直接拒绝。
- **容器、网络与卷元数据归属**：快照必须显式包含 `volumes` 与 `networks` 元数据（缺失直接拒绝）；volume 与 network 的 Compose project 标签必须等于本批项目名；六个必需容器（backend/postgres/milvus/minio/etcd/redis）的 Compose project 标签必须等于本批项目名且 `State.Running=true`；各容器只能接入本批专用 network。卷名唯一性同时由 policy（同角色不得映射到同一卷）和运行时同名卷复用检查保证。
- **独立数据卷与 Redis**：PostgreSQL `/var/lib/postgresql/data`、Milvus `/var/lib/milvus`、MinIO `/minio_data`、etcd `/etcd` 必须挂载各自专用 named volume，名称须匹配本批 policy 的精确名称与统一卷前缀，且存在相应的 Compose project 标签元数据；共享 `rag-dev_*`/`rag-prod_*` 卷直接拒绝。Redis 必须使用专用 tmpfs（默认）或带专用前缀的独立 named volume；任何共享/持久化卷在 tmpfs 模式或卷名不匹配均拒绝。
- **额外挂载白名单与后端目标**：必需挂载之外的每个挂载都必须精确匹配 `allowed_extra_mounts` 中对应角色白名单（默认全部拒绝）；backend 环境变量中的 `POSTGRES_HOST/PORT`、`MILVUS_HOST/PORT`、`MINIO_ENDPOINT`、`REDIS_HOST/PORT`、`ETCD_ENDPOINTS` 必须指向本批隔离服务，拒绝 `host.docker.internal`、`localhost`、`127.0.0.1`、`rag-dev*`、共享端口（如 5433）及其他项目 endpoint，policy 可用 `expected_backend_endpoints` 覆盖期望值。
- **live 与 offline 证据区分**：`validate_isolation_snapshot(..., validation_mode="offline_snapshot"|"live_docker_inspect")` 在报告写入 `validation_mode` 与 `is_live_pre_run_evidence`；CLI 不带 `--snapshot` 时只读调用 `docker inspect --type container/volume/network` 并执行 git worktree 身份校验，带 `--snapshot` 时标记为 offline。policy 需声明 `expected_project_name / expected_network_name / expected_instance_id / worktree_root / main_repo_root / volume_prefix / expected_containers / expected_volumes / redis_mount_mode`。后续新验证批次必须先创建独立 worktree 与独立 Compose 项目并在任何请求前由联合入口验证通过。

隔离与联合反例已纳入正式测试：正确隔离通过；backend 挂载主仓、共享 `rag-dev_postgres_data_dev` 卷、共享 `rag-dev_monitoring` 网络、Redis 共享卷、错误实例 ID/项目标签、停止容器、缺失卷/网络元数据、错误网络项目标签、额外挂载白名单、卷别名、主仓路径缺失、后端共享 endpoint、live/offline 模式区分；联合离线模拟覆盖“隔离校验失败零发送零 journal、合法隔离完成、ambiguous 后隔离仍通过也绝不重发、按语义计数”。

## 5. 验证与边界

- 正式测试文件本轮扩展为 **66 项通过**（迁移复核 17 项验收反例并补充并发/内容一致性/联合离线模拟）：`python -m pytest -p no:cacheprovider backend/tests/test_m3_collection_reliability_isolation.py`；加冻结预登记与授权相关测试合计 **73 passed**。
- 复核方独立验收脚本 `test_pr136_acceptance.py`：**17 passed**；独立探针 `synthetic_probes.py` 输出符合预期（合法原生 id 恢复 `resume=True`，其他缺失/冲突/篡改均拒绝，默认零空间 `sends=0`，并发 `send callbacks=1`，隔离 clean 通过且各反例 rejected）。
- 冻结预登记 `backend/tests/fixtures/m3_independent_validation_prereg_v1.json`、授权文件、原始采集证据目录、题目/判据/执行顺序/默认 `TOP_K` 均未修改。
- 本轮不执行任何真实采集或隔离容器启动；不恢复旧实验、不重发 seq-46、不补跑 47–60；原 `backend-m3-ind-exp`、`redis-m3-ind-exp` 等运行实例保持原状，不触碰 P1-03 私人试用环境；不删除/停止任何资源。
- 整改完成后提交复核；新独立验证方案与授权范围另行决定，不拼接本批结果。
