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

> **维护前历史记录（2026-12-29 盘点；勿据此再次清理）**：以下 3.05 GiB / 3.074 GiB 可用空间、98.09 GiB `docker_data.vhdx`、约 2.78 GiB 预计可回收量及“回收后可用约 5.8 GiB”均为维护前历史口径。维护者随后于 2026-12-29 完成 Docker 虚拟盘维护：`docker_data.vhdx` 降至 **27.43 GiB**，恢复服务后 C 盘可用 **72.00 GiB**，2026-12-30 01:17（UTC+8）最新复测 C 盘可用约 **84.96 GiB**；可用空间随运行波动，不计入该次维护释放量。维护记录见 `.local/project-assistant/maintenance-20261229/README.md`，旧容量报告已标记为维护前历史档案，不再执行重复清理。

报告位于（维护前只读盘点，未执行任何清理）：

- `.local/project-assistant/m3-incident-closeout-20261229/capacity-report.md`
- `.local/project-assistant/m3-incident-closeout-20261229/capacity-report.json`

本轮复核整改只做只读测量：C 盘总约 475.71 GiB，复核时可用约 **3.05 GiB**（前次精确测量 3,300,470,784 bytes = 3.074 GiB，清理前仍需实时复测）。报告把**目录逻辑占用**与**考虑硬链接去重后的预计可释放量**分开：`uv/cache` 逻辑占用 3,188,956,450 B（2.970 GiB），但按文件身份去重并核对硬链接后，45,711 个唯一文件仍存在目录外链接（约 1.417 GiB 不会因删除 uv 目录而释放），全部链接均在目录内的唯一文件约 1.395 GiB；`npm-cache` 逻辑占用 1,372,451,010 B（1.278 GiB）、`pip/cache` 114,951,519 B（0.107 GiB），三目录逻辑合计 4,676,358,979 B（4.356 GiB），但**预计可回收约 2.78 GiB**（uv ~1.395 + npm ~1.278 + pip ~0.107 GiB，仍受分配单元/压缩/活跃进程影响，最终以清理前后实时可用空间差额为准）。即使回收后 C 盘可用约 **5.8 GiB**，`512 MiB + 16 MiB` 也只是单次写入下限，**不是** 60 次整批实验、容器镜像与日志的完整预算。另有条件性候选 `Temp\DockerDesktop` 旧更新临时文件逻辑占用 508,174,437 B（484.6 MB，需确认无活跃更新与硬链接，未计入 2.78 GiB）。Docker daemon 另报 Build Cache 可回收 4.581 GB（十进制 GB、位于 VHDX 内），不与上述文件系统数值相加，也不保证立即等量释放 C 盘。`.lmstudio` 30.94 GiB 为私人模型、`.cache/huggingface` 3.28 GiB 为模型缓存、`Roaming\npm\node_modules` 2.88 GiB 为已安装 CLI 包（**不是缓存**），均不纳入低风险清理。`docker_data.vhdx` 文件长度约 98.09 GiB，**不再将 55–70 GiB 作为已验证回收量**；VHDX 维护需另约停机窗口、备份与恢复验证，若影响 P1-03 则推迟。全部清理项等待维护者确认，本轮未删除、停止或修改任何资源，且严禁批量删卷、删模型和实验档案。

## 3. P0 采集器可靠性整改

新增 `backend/scripts/m3_validation_collection_guard.py`，为后续采集器提供可复用的写入磁盘协议与恢复核对，不连接真实服务：

1. **发送前持久化尝试身份与并发独占**：`CollectorJournal.prepare_attempt()` 在调用任何请求发送函数前，将 `sequence / 冻结 plan_entry / plan_identity_sha256 / attempt_id / request_sha256 / status=requesting` 使用 `O_EXCL` 独占创建（`write_json_exclusive`，绝不覆盖已有记录）并 `fsync`，同时用进程级线程锁 + `.collector.lock` 操作系统文件锁（跨进程）串行化整个准备阶段。锁内重新核对冻结计划、本序号无已有 journal/孤证、所有前序序号均为有效 `completed`、无后续序号状态；并发两个线程或两个独立进程竞争同一单元时只有一次发送回调，异常/未知/跳序状态不能继续发送，终态和证据不可被后到者覆盖。
2. **存储空间预检（禁止静默默认为零）**：默认要求 `free_bytes >= 512 MiB + 16 MiB`（`DEFAULT_MIN_FREE_BYTES + DEFAULT_RESERVED_RESPONSE_BYTES`）；`min_free_bytes`/`reserved_response_bytes` 为 0、负数、布尔或非整数、`storage_paths` 为空均直接抛 `CollectorGuardConfigError`；`free_bytes` 读取异常、返回 None/负数/非整数也阻断。`storage_paths` 中每个宿主机证据路径与运行时写入路径分别检查（不同文件系统也分别检查），不满足则返回 `blocked_storage`，不创建 attempt、不发送请求，并保留失败记录所需余量。
3. **响应后写盘保护与统一证据校验**：原始 request/trace 通过临时文件 `fsync` + 原子替换写盘，保存 `request_sha256`、`response_sha256`、规范化 `trace_id`；`completed` 提交前调用与恢复共用的 `_validate_evidence_bundle()`，并记录 request/trace 文件字节 SHA-256。若响应已收到但写盘失败（如 ENOSPC），返回 `failed`、`attempted=true`、`reviewable=false`、`resend_allowed=false`，持久 `requesting` journal 保留为尝试证据；禁止重发。
4. **完整证据恢复与服务端 Trace 核对**：`reconcile_recovery()` 只依据冻结 60 步计划、journal、实际 raw 证据和只读的服务端 Trace 查询回调逐项核对；**不把 `partial.json` 行数作为恢复位置依据**（报告显式 `partial_file_used=false`）。正常完成与恢复共用同一校验：核验 journal 身份/序号/冻结计划/attempt_id、请求摘要与原始请求内容、响应非空且摘要一致、`trace` 非空且兼容真实 Trace 的 `id` 字段（与 `trace_id` 冲突拒绝）、证据文件存在且字节摘要匹配；缺失证据、缺摘要、空响应、空 trace、错误请求或 Trace ID 不一致均不得记为 `completed`，也不得从服务端 Trace 补造 SSE。`requesting` 状态恢复时：
   - 服务端匹配必须唯一且带非空 ID（兼容 `id`/`trace_id`/唯一 `matches`/`trace_ids`，空或冲突、顶层与 matches 混用身份不一致、attempt_id 冲突、session_id 冲突、回答内容冲突均为 `invalid` 并阻断）；
   - 服务端找到 Trace 且本地证据完整合法、Trace ID 匹配、attempt/session/answers 全部一致 → 在批次锁内**重新读取并核对**原 attempt、冻结计划、服务端匹配、两份原始证据，以 `FileStore.write_json_atomic` 原子提交 `completed` 及新计算的 `evidence_sha256`（不重写原始证据），才报告可续跑；同题两臂交换、跨题错配、重复/缺失身份、旧包配新标签等都在提交或统计前被拒绝；
   - 服务端找到 Trace 但本地证据缺失/不完整/不匹配（含空回答、回答内容与 Trace 不一致、回应/Trace 的 session_id 冲突、无任何有效回答）→ `failed` 或 `blocked`（非 `reviewable`），不重建原始响应；
   - 服务端找不到 Trace、匹配不唯一或查询不可用 → `ambiguous`/`blocked`，`resume_allowed=false`，不自动重发；
   - 只要存在 `failed / guard_rejected / ambiguous / blocked / pending_commit` 任一语义，整体 `resume_allowed=false`；进度计数按语义 disposition 统计，不按文件数量，出现跳序、孤证、摘要篡改、身份/会话/回答不一致均阻断。
5. **R1 恢复提交闭环与幂等性**：`reconcile_recovery(..., commit_recovered=True)` 默认在返回 `resume_allowed=true` 前完成上述原子提交；`commit_recovery()` 与 `CollectorJournal.commit_recovered_attempt()` 提供显式提交步骤，已完成的记录只重新校验摘要、不写盘、不再查询服务端（幂等）；只读核对 `commit_recovered=False` 返回 `pending_commit`、`reviewable=false`、`resume_allowed=false`，不得直接续跑；提交失败（如再次写盘 ENOSPC）返回 `failed/recovery_commit_write_failed`，journal 保持 `requesting`、原始证据不变且禁止续跑，之后用健康存储重试成功后才放行。重启后仅允许已完成且摘要校验通过的前序，下一单元只发送一次；`requesting` 前序不可被忽略。
6. **R2 全身份、会话与回答内容一致性**：服务端 lookup 的顶层与唯一 `matches` 中所有已出现的 `id`/`trace_id`/`trace_ids`、`attempt_id`/`attempt`、`session_id`/`session`、回答字段（`final_answer/answer/content/text`）都收集并比较，任一内部矛盾、空值、冲突或无法与本地证据核对即拒绝；本地 response/trace 的 `trace_id`/`trace_ids`、嵌套 attempt_id、session_id 和所有显式回答字段也逐一核对。显式空回答（`""` 或全空白）不再当作“缺失字段”跳过，而是 `empty_answer`；任何双方均无有效回答的证据以 `answer_missing` 拒绝，均不得成为 `completed/reviewable`。正常完成与恢复共用同一 `_validate_evidence_bundle()` 规则。
7. **守卫拒绝检查点**：`guard_fn` 拒绝时持久化 `guard_rejected` 终态并在恢复报告计数；若检查点写盘失败则按 `failed/guard_rejected_checkpoint_failed` 停止，不遗漏。

确定性反例测试：`backend/tests/test_m3_collection_reliability_isolation.py`（仅临时目录与注入函数，不联网、不接触 Docker/数据库/真实证据）。已迁入复核 17 项验收反例并补充正式测试：默认容量与零可用空间阻断、非法容量/探测异常/多路径分别预检、并发线程与跨进程只发送一次、跳序/ambiguous 后禁止发送、原生 `id` 恢复及各缺失/冲突/篡改恢复反例、响应后 ENOSPC 与检查点写盘失败非复核且禁止重试、进程中断恢复、guard_rejected、孤证、`.tmp` 残留与 journal 身份不匹配、60 步事故回归；第三轮新增 R1 恢复提交落盘/只读 pending/显式幂等提交/核对后证据变化拒绝/提交写盘失败保持 requesting/并发提交串行化/重启后仅下一单元发送一次，R2 服务端顶层与 matches 的 trace_id/trace_ids/attempt/session/answer 冲突及空回答/缺失回答/本地会话冲突/正常完成同规则/原生 id 对齐恢复，以及 R3 完整端点与别名映射/live 现场入口采集与目标绑定/离线标签不可升级/现场核验失败零写入零发送等反例。

## 4. P1 实验隔离整改

新增 `backend/scripts/m3_experiment_isolation_guard.py` 及联合入口 `backend/scripts/m3_guarded_collection.py`，任何发送前先校验隔离快照，失败即零 journal 写入、零发送：

- **独立工作树与主仓身份**：`worktree_root` 与 `main_repo_root` 必须存在、非空、互不相同且不能互相包含；CLI live 模式再用 `git rev-parse` 校验两者 toplevel 且 worktree 为 linked worktree（git-dir != common-dir）。backend 的 `/app` 必须是专用 worktree 下的 `backend` 真实绝对路径，禁止主仓或其它 worktree；`/app/data`、`/app/logs` 必须位于专用 worktree 内；额外挂载若指向主仓直接拒绝。
- **容器、网络与卷元数据归属**：快照必须显式包含 `volumes` 与 `networks` 元数据（缺失直接拒绝）；volume 与 network 的 Compose project 标签必须等于本批项目名；六个必需容器（backend/postgres/milvus/minio/etcd/redis）的 Compose project 标签必须等于本批项目名且 `State.Running=true`；各容器只能接入本批专用 network。卷名唯一性同时由 policy（同角色不得映射到同一卷）和运行时同名卷复用检查保证。
- **独立数据卷与 Redis**：PostgreSQL `/var/lib/postgresql/data`、Milvus `/var/lib/milvus`、MinIO `/minio_data`、etcd `/etcd` 必须挂载各自专用 named volume，名称须匹配本批 policy 的精确名称与统一卷前缀，且存在相应的 Compose project 标签元数据；共享 `rag-dev_*`/`rag-prod_*` 卷直接拒绝。Redis 必须使用专用 tmpfs（默认）或带专用前缀的独立 named volume；任何共享/持久化卷在 tmpfs 模式或卷名不匹配均拒绝。
- **额外挂载白名单与后端目标**：必需挂载之外的每个挂载都必须精确匹配 `allowed_extra_mounts` 中对应角色白名单（默认全部拒绝）；backend 环境变量中 **全部 8 个必需端点** `POSTGRES_HOST/PORT`、`MILVUS_HOST/PORT`、`MINIO_ENDPOINT`、`REDIS_HOST/PORT`、`ETCD_ENDPOINTS` 必须存在且指向本批隔离 Compose 服务：缺失即拒绝；host 只允许对应角色的专用 Compose 别名或预期容器名（默认 `backend/postgres/milvus-standalone/minio/redis/etcd` 别名须映射到 policy 预期同角色容器；自定义别名须由 `compose_service_aliases` 显式映射到预期同角色容器）；端口必须是各服务隔离规范端口（5432/19530/9000/6379/2379），拒绝 `host.docker.internal`、`localhost`、`127.0.0.1`、`0.0.0.0`、`rag-dev*`/`rag-prod*`/`*-dev`/`*-prod`、5433 及其他共享/开发/生产目标；`expected_backend_endpoints` 只能改用通过同等校验的专用目标，**不能覆盖放行共享或禁用目标**。
- **live 与 offline 证据严格区分**：`validate_isolation_snapshot(..., validation_mode="offline_snapshot")` 是唯一允许的离线校验模式，任何调用方传入 `live_docker_inspect` 或其他标签都抛 `IsolationError`，离线报告恒为 `is_live_pre_run_evidence=false`；`execute_guarded_attempt` 是纯离线模拟入口，合法离线完成报告同样带 `isolation_is_live_pre_run_evidence=false`。真正的现场入口是 `validate_live_isolation()` 与 `execute_live_guarded_attempt()`：不接受外部传入 snapshot 或 mode 字符串，在同一次调用内自行执行 git worktree 实时校验（含 linked worktree 及 common git dir 必须为主仓 `.git`）、只读 `docker inspect --type container/volume/network` 即时采集并校验完整快照，并绑定 `request_target` 的 `instance_id/project_name/endpoint` 与请求体中的任何同名字段到 policy；任一步失败均在创建 journal 或发送前返回 `blocked_isolation`（零 journal 写入、零发送）。CLI 不带 `--snapshot` 时走同一 `validate_live_isolation()` 流程，带 `--snapshot` 时仅做离线校验。policy 需声明 `expected_project_name / expected_network_name / expected_instance_id / worktree_root / main_repo_root / volume_prefix / expected_containers / expected_volumes / redis_mount_mode`。后续新验证批次必须先创建独立 worktree 与独立 Compose 项目并在任何请求前由联合入口验证通过；测试可通过 `git_verifier`/`snapshot_collector` 注入确定性替身，但现场入口内部仍必须实际执行两者并绑定请求目标。

隔离与联合反例已纳入正式测试：正确隔离通过（含完整 8 端点与合法 Compose 别名映射）；缺失任一必需端点、无端点、共享端点在环境或 policy 覆盖中放行、开发/生产别名、错误别名映射、backend 挂载主仓、共享 `rag-dev_postgres_data_dev` 卷、共享 `rag-dev_monitoring` 网络、Redis 共享卷、错误实例 ID/项目标签、停止容器、缺失卷/网络元数据、错误网络项目标签、额外挂载白名单、卷别名、主仓路径缺失等均拒绝；离线标签不能升级为 live；现场入口调用记录证明实际执行 git 校验与即时 Docker 采集、绑定请求目标/实例，git 失败、采集失败、非法快照、缺失端点、错误实例、共享目标、请求体目标不一致等场景均零 journal 零发送；联合离线模拟覆盖“隔离校验失败零发送零 journal、合法离线隔离完成且 live=false、ambiguous 后隔离仍通过也绝不重发、按语义计数”。

## 5. 验证与边界

- 正式测试文件本轮扩展为 **98 项通过**（在上一轮 66 项基础上迁入第三轮 R1/R2/R3 共 32 项验收场景）：`python -m pytest -p no:cacheprovider backend/tests/test_m3_collection_reliability_isolation.py`；加冻结预登记与授权相关测试合计 **105 passed**。
- 复核方本轮独立验收脚本 `review-8ac9d5c/test_continuation.py`：**9 passed**（含 R1 重启续跑、R2 五类错例、R3 缺失/共享覆盖/caller-label 拒绝与合法离线通过）；`check_recovery.py` 输出符合预期：正常/一致恢复后磁盘 `completed` 且重启只发送下一序号一次，mixed_ids/mixed_matches 阻断，blank/wrong_session/wrong_attempt 失败且不续跑，no_endpoints/shared_policy/caller_label 拒绝，valid_offline 以 `live=False` 完成。上一轮 17 项验收 `test_pr136_acceptance.py` 仍 **17 passed**；上一轮旧探针中的 clean 夹具未含新要求的 8 个必需端点，按 R3 新规被拒绝属预期收紧，替代验收见本轮正式测试与 `check_recovery.py`。
- 冻结预登记 `backend/tests/fixtures/m3_independent_validation_prereg_v1.json`、授权文件、原始采集证据目录、题目/判据/执行顺序/默认 `TOP_K` 均未修改。
- 本轮不执行任何真实采集或隔离容器启动；不恢复旧实验、不重发 seq-46、不补跑 47–60；原 `backend-m3-ind-exp`、`redis-m3-ind-exp` 等运行实例保持原状，不触碰 P1-03 私人试用环境；不删除/停止任何资源，未执行磁盘清理。
- 整改完成后提交复核；新独立验证方案与授权范围另行决定，不拼接本批结果。
