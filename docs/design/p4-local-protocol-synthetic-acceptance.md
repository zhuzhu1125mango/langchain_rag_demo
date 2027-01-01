# P4 本地模型协议：合成素材验收集使用说明与验收清单

> 状态：草稿（2027-01-01；静态夹具与清单已就绪，**本批不连接任何模型服务、不发起真实本地请求**；运行类验收待 P1 修复与另行授权的合成试跑，见[接入方案](p4-local-model-protocol-plan.md) §6）
>
> 机器可读清单：[p4-local-protocol-fixtures/manifest.json](p4-local-protocol-fixtures/manifest.json) ｜ 场景索引：[scenarios.yaml](p4-local-protocol-fixtures/scenarios.yaml) ｜ 校验脚本：[validate_fixtures.py](p4-local-protocol-fixtures/validate_fixtures.py)

## 1. 完全合成声明

本验收集全部文件均为**人工编写的合成数据与设计样例**：

- 不包含任何真实用户笔记、作品、账号、凭据、token、内部 ID 或私人数据；所有 ID、标题、正文、模型名、marker 均为 `synth-*` / `SYNTHETIC_*` / 占位文本。
- 夹具是**静态文件**，本身不发起网络请求；校验脚本只读取本地文件。夹具中的 URL 仅允许 `127.0.0.1`、`localhost`、`::1` 回环占位与 RFC 2606 保留域名 `.invalid`（不可路由）。
- 夹具**不是已执行的测试结果**：它描述“应返回什么/应发生什么”。仓库现有离线 pytest 对其中部分行为已有覆盖（见清单“现有覆盖”列），其余运行类项需在后续阶段用进程内回环模拟服务或授权的本机模型验证。
- 禁止把真实笔记、真实 API Key、真实账号信息填入本目录；如未来授权试跑，输入仍须为合成材料，脱敏摘要与日志放到主仓 `.local/project-assistant/p4-local-protocol/`（gitignored，不入库）。

## 2. 目录结构

```text
docs/design/p4-local-protocol-fixtures/
├── manifest.json                         # 机器可读：夹具清单 + AC-01~AC-15 验收项
├── scenarios.yaml                        # 人类可读场景索引（与 manifest 对齐）
├── validate_fixtures.py                   # 离线校验：解析/登记/URL 与密钥形态/链接
├── requests/
│   ├── 01-minimal-outline.request.json   # 最小提纲内部信封
│   ├── 02-paragraph-revision.request.json# 段落修改/待核对
│   ├── 03-forbidden-overrides.request.json# 连接/鉴权覆盖负例
│   └── 04-wire-minimization.expected.json# LM Studio/Ollama 出站最小化投影期望
├── responses/
│   ├── 01-ok-two-variants.internal.json  # 成功双变体
│   ├── 02-refused.internal.json          # 拒答 + 自由文本 marker 净化
│   ├── 03-partial.internal.json          # 部分输出整批零稿
│   ├── 04-invalid-status.internal.json   # 非法状态枚举
│   ├── 05-invalid-token-usage.internal.json # token 用量非法/边界集合
│   └── 06-oversized-response.declaration.json # 响应大小上限声明（不造大文件）
├── raw/
│   └── 01-malformed-json.response.txt    # 截断非法 JSON
├── http/
│   ├── 01-redirect-302.exchange.yaml      # 3xx 不跟随
│   ├── 02-timeout.exchange.yaml          # 连接/读取/总超时分层
│   └── 03-stream-cancel.exchange.yaml    # 流式取消任务层 + socket 层
├── discovery/
│   ├── 01-lmstudio-models.response.json  # GET /v1/models
│   └── 02-ollama-tags.response.json      # GET /api/tags
└── config/
    ├── 01-default-off.env.yaml           # 默认关闭开关矩阵
    ├── 02-loopback-allowed.yaml           # 合法回环 endpoint
    └── 03-external-rejected.yaml         # 非法 endpoint 负例
```

## 3. 离线校验（不联网）

在仓库根目录（或任意目录使用绝对路径）执行：

```powershell
python docs/design/p4-local-protocol-fixtures/validate_fixtures.py
```

脚本会：

1. 解析 `manifest.json` 并双向核对夹具文件登记；
2. 解析全部 `.json`（标准库）与 `.yaml/.yml`（需要 PyYAML；缺失时退出码 2 并提示，不跳过 YAML）；
3. 校验结构化夹具带 `"synthetic": true` 标记；
4. 扫描全部夹具文本中的 URL 主机（仅 loopback/`.invalid`）、邮箱（仅 `.invalid`）与高置信密钥形态（`SYNTHETIC_*`/`PLACEHOLDER` 占位放行）；
5. 校验验收项字段与夹具引用完整；
6. 检查同级两份 P4 文档的相对 Markdown 链接目标存在。

退出码：`0` 通过；`1` 校验错误；`2` 缺少 YAML 解析依赖。脚本不访问网络、不启动服务。

> 本 PR 的实际校验输出保存于主仓 `.local/project-assistant/p4-local-protocol/fixture-validation.txt`（不入库）。CI 另会运行 `scripts/check_docs_claims.py`（文档无口径判断扫描）与 gitleaks 工作树密钥扫描。

## 4. 夹具如何被使用

### 4.1 现阶段（文档 PR）

- 作为方案评审与后续实现 PR 的**契约样本**：实现协议映射器时，以 `requests/04` 的出站投影为字段最小化基线，以 `responses/` 与 `http/` 为归一化与错误映射基线。
- 可被人工评审或未来的离线测试参数化消费；**本 PR 不修改 `backend/tests/`**，因此这些夹具当前不被 pytest 自动执行。

### 4.2 后续实现/试跑阶段（须另行授权）

1. 先以进程内 `127.0.0.1:0` 模拟 HTTP 服务（参考 `backend/tests/test_p3c_local_adapter_contract.py` 的 `_LoopbackModelServer`）回放 `http/`、`responses/`、`discovery/` 夹具，不依赖真实模型；
2. 再在授权后访问本机 LM Studio/Ollama，仅使用合成提纲（`requests/01`、`02`）与合成模型名；
3. 每个场景按第 5 节清单记录：请求摘要（脱敏）、响应状态/错误码、批次状态、草稿计数、服务端连接关闭证据、耗时；
4. 证据统一放主仓 `.local/project-assistant/p4-local-protocol/`，不得放入工作树提交。

### 4.3 禁止事项

- 禁止把真实笔记正文、memory ids、用户/作品标识、凭据、Cookie、Authorization 写入夹具或日志；
- 禁止为“打通”而放宽 loopback 校验、跟随重定向、配置外部回退或把 `host.docker.internal` 当作 loopback；
- 禁止在未授权情况下对真实模型服务发起调用；本批 CI 与本地校验均不产生此类调用。

## 5. 验收清单

状态含义：**静态就绪**＝夹具/方案已覆盖，待实现或试跑；**离线测试已有**＝仓库现有 pytest 覆盖，以 CI 为准；**待授权试跑**＝需阶段 2 合成试跑取证；**待实现**＝当前代码缺口，属后续 PR；**本 PR 流程**＝文档交付门禁。

| ID | 验收项 | 逐项预期 | 对应夹具/证据 | 状态 |
|---|---|---|---|---|
| AC-01 | 路由默认关闭 | 总开关/白名单/local 开关/协议标识任一不满足即 `DisabledProvider` 或无 transport 适配器；调用前 503，零批次零草稿 | `config/01-default-off.env.yaml`；`test_default_config_is_disabled_and_local_route_still_unavailable`、`test_factory_without_injected_transport_still_unavailable` | 离线测试已有 |
| AC-02 | 请求字段最小化 | 真实 wire 仅含固定指令、必要提纲/目标段、变体枚举、schema；用户/作品标识、memory/note ID、内部 ID、hash、materials、cancel_check、密钥、系统提示不外发；ID 顺序占位且映射仅存内存 | `requests/01`、`02`、`04`、`responses/07` | 离线测试已有（LM Studio 非流式：`test_p4_lmstudio_protocol.py` 捕获模拟 HTTP 原始字节；Ollama 仍为设计样例） |
| AC-03 | 无外发/无外部回退 | 仅 loopback；拒绝 userinfo/query/fragment/非 http(s)/外部主机；连接失败固定 503，不切换主机或模型 | `config/02`、`03`、`requests/03`；`test_http_transport_rejects_unsafe_endpoint`、`test_http_transport_maps_connection_failure_without_external_fallback` | 离线测试已有（DNS pinning 待实现） |
| AC-04 | 无重定向 | 3xx 一律 502 `model_invalid_response`；即使 Location 为回环也不发第二次请求，不回显 Location | `http/01-redirect-302.exchange.yaml`；`test_http_transport_does_not_follow_redirects` | 离线测试已有 |
| AC-05 | 超时分层 | 连接/读取空闲/总超时分离；超时 504 `model_timeout`、零稿、不自动 POST 重试；超时关闭底层连接 | `http/02-timeout.exchange.yaml`、`responses/06`；现有 `test_http_transport_real_loopback_timeout_maps_504` 仅覆盖总超时映射 | 部分已有，socket 关闭待取证 |
| AC-06 | 取消实际终止 | 任务层 `cancelled_by_user`/409/`cancelled`/零稿；socket/stream 层关闭并由模拟服务观测到断连，阻塞调用退出；流式与非流式分别验证 | `http/03-stream-cancel.exchange.yaml`；现有 `test_http_transport_async_sender_cancel_propagates` 仅覆盖 async 任务取消 | 待授权试跑/实现 |
| AC-07 | 失败零稿 | 拒答、partial、非法状态/用量、畸形 JSON、超时、取消、HTTP 错误、超限均 failed/cancelled 且 draft 计数为 0，可轮询终态 | `responses/02~06`、`raw/01`、`http/02`、`http/03`；`test_p3c_local_adapter_contract.py` 多个零稿用例 | 离线测试已有（超限/流式待补） |
| AC-08 | 双写原子性 | 两变体全部通过校验后同一 savepoint 写 2 稿；任一失败整体回滚无残留；终态与版本同事务；终态写入失败故障注入（P1） | `responses/01`、`03`、`07`、`08`；`test_service_over_real_loopback_http_success_atomic_two_drafts`、`test_service_over_real_loopback_http_500_zero_drafts` | 离线测试已有（LM Studio 非流式每变体一次请求/第二版失败零稿见 `test_p4_lmstudio_protocol.py`；终态故障补偿见独立 PR） |
| AC-09 | 响应净化 | 自由文本 `error_code`、错误体、异常文本、marker、正文、quote、密钥不进响应/库/progress/轮询/重放/导出/日志 | `responses/02`、`04`、`requests/03`；`test_refused_free_text_error_code_hidden_everywhere` | 离线测试已有 |
| AC-10 | 模型发现只读与优先级 | `/v1/models`、`/api/tags` 仅 GET、短超时、1 MiB 上限、不跟随重定向、无密钥；显式模型名优先；失败 503，不自动选择/pull/回退 | `discovery/01`、`02`、`config/01`；`model_config_service.test_provider`（独立信任域参考） | 静态就绪（个人写作装配待实现） |
| AC-11 | 读取大小/连接上限 | 默认 2 MiB、硬上限 8 MiB（建议值，未实测）；Content-Length 预检 + 分块累计 + SSE 双上限；连接数受限、无跨主机池 | `responses/06-oversized-response.declaration.json` | 待实现（当前 `_send_sync` 整体 read 无上限） |
| AC-12 | 幂等/重放/重试边界 | 同键同摘要重放不再次外发；预检失败不落批次、改配置后同键可提交；POST 超时不自动重试；GET 发现可有限重试 | `config/01`；`test_invalid_endpoint_preflight_creates_no_batch_and_retry_succeeds` 与拒答 replay 断言 | 离线测试已有（不确定超时语义阶段 2 复核） |
| AC-13 | 日志/审计最小化 | 仅事件码/variant/字节数/耗时/状态/本地批次关联 ID；不记 messages、正文、quote、密钥；出站正文日志策略在实现 PR 复核 | `requests/04`、`responses/02`、`08`；caplog marker 断言 | 离线测试已有（LM Studio 非流式出站最小化与终态异常日志脱敏；流式日志策略后续） |
| AC-14 | 无真实模型调用与真实网络请求证据 | 阶段 0 仅含 docs/design 文档、合成夹具与状态表；P4-C 实现 PR 仅新增离线协议映射与本机模拟 HTTP 测试；校验脚本只读本地文件；证据目录 `.local/project-assistant/` 保存校验输出与 CI 链接，不提交凭据/真实数据 | `ALL` | 离线测试/P4-C 流程门禁 | `git diff --stat`、`validate_fixtures.py`、pytest 与 `gh pr checks` 输出（主仓 `.local`，不入库） |
| AC-15 | 接入前门禁与数据边界 | 先合入 review-b268bab2 P1 并复核方案；真实模型另行授权且仅用合成材料；不接私人数据/P1-03/M3/默认 TOP_K | 方案 §6；`config/03` | 阻断中（P1 + 授权） |

## 6. 验收记录模板（阶段 2 试跑时复制使用）

每次授权试跑在 `.local/project-assistant/p4-local-protocol/` 下新建 `trial-YYYYMMDD-HHMM.md`，至少记录：

1. 授权范围、时间、操作人、基线 commit 与分支；
2. 目标服务类型（模拟服务/LM Studio/Ollama）、endpoint（仅 loopback）、合成模型名；
3. 逐场景 AC 编号、请求/响应**脱敏摘要**（禁止正文与密钥）、批次状态、草稿计数、耗时；
4. AC-06 的服务端断连证据（模拟服务日志或 socket 关闭断言）；
5. 失败与偏差、是否触发零稿/原子回滚；
6. 结论：通过/不通过/待补测；未执行项明确标“未测”，不得写成已验证。

## 7. 与 CI 的关系

- 本 PR 为 docs-only 变更，但 CI 仍按仓库配置运行全部 job（`env-consistency`、`lint`（含 `check_docs_claims.py`）、`secrets-scan`（gitleaks 工作树）、`backend-unit`、`backend-integration`、`rag-eval`、`frontend`）；以最新 head 的全部检查为合入前置，本 PR 不合并。
- 夹具校验脚本不在 CI 中（避免为文档目录引入新的 CI 步骤），其本地输出作为 PR 证据保存；后续若实现 PR 消费夹具，再由对应测试 job 执行。
