# P4 真实本地模型协议接入方案：LM Studio / Ollama 适配、安全边界与合成验收

> 状态：草稿（2027-01-02；P4-C 已实现 LM Studio 非流式协议映射与最小化投影，默认关闭且仅本机模拟 HTTP 验收；不调用真实模型。已按 review-d963b72f 补齐每变体服务端校验/请求间短事务门禁与严格响应约束，非流式取消与响应大小上限已落实；Ollama 原生流式字段已修正为 `message.content`，Ollama 协议与流式仍未实现；真实模型试跑须另行授权）
>
> 配套验收集：[p4-local-protocol-synthetic-acceptance.md](p4-local-protocol-synthetic-acceptance.md) ｜ 机器可读清单：[p4-local-protocol-fixtures/manifest.json](p4-local-protocol-fixtures/manifest.json)
>
> 基线提交：`b268bab2`（PR #180 合入后）。复核依据：主仓未入库证据 `.local/project-assistant/review-b268bab2.md`「真实服务前的边界」「下一步」。

## 1. 背景与本批范围

### 1.1 已落地的现状（基线事实）

P3a/P3c 已为个人写作生成链路落地**默认关闭、可注入 transport** 的本地模型适配层，本方案只在其之上设计真实协议映射，不重写既有安全机制：

- 配置默认关闭：[personal_generation_config.py](../../backend/src/services/personal_generation_config.py) 中 `PERSONAL_WRITING_GENERATION_ENABLED`、`PERSONAL_WRITING_LOCAL_MODEL_ENABLED` 默认 `false`；路由白名单 `PERSONAL_WRITING_MODEL_ROUTES` 未配置时用内置 `{default, local}`，**显式空字符串/`[]` 解析为空集合且不回退默认**。
- 工厂三层 AND 门禁：[personal_generation_provider.py](../../backend/src/services/personal_generation_provider.py) 的 `get_provider` 仅在总开关、`local` 路由白名单、适配器开关同时满足时构造 `LocalModelAdapter`，且当前**不传 transport**；否则返回 `DisabledProvider`。
- 回环校验与 HTTP transport：[personal_local_model_adapter.py](../../backend/src/services/personal_local_model_adapter.py) 已实现 `validate_loopback_endpoint`（仅 `127.0.0.1`/`::1` 字面量与解析结果全部 loopback 的 `localhost`，拒绝 userinfo/query/fragment/外部主机）、`LoopbackHttpTransport`（stdlib `http.client`，不跟随 3xx、无外部回退、不发送 Authorization/Cookie）、适配器超时轮询与取消任务回收、响应信封归一化与自由文本 `error_code` 丢弃。
- 服务层终态与原子性：[personal_writing_service.py](../../backend/src/services/personal_writing_service.py) 在模型调用前后做预检、取消优先判定、权威状态重校验、固定错误码白名单、严格 Schema/引用校验、写草稿前契约守卫，两变体在同一 savepoint 写入，失败零稿；批次终态带 `attempt_count` 执行权与行锁。
- 离线回归：[test_p3c_local_adapter_contract.py](../../backend/tests/test_p3c_local_adapter_contract.py)、[test_p3a_local_model_adapter_offline.py](../../backend/tests/test_p3a_local_model_adapter_offline.py)、[test_p3c_local_adapter_postgres.py](../../backend/tests/test_p3c_local_adapter_postgres.py) 覆盖默认关闭、非法 endpoint、拒答 marker 净化、非法契约、重定向拒绝、连接失败、进程内回环模拟 HTTP 服务、超时与双稿原子性。

### 1.2 复核指出、真实接通前必须补齐的缺口

`review-b268bab2.md` 已明确：当前默认路径 `/v1/generate` 是**内部测试协议**，工厂只构造不带 transport 的适配器，真实协议映射与装配尚未完成；并点名以下事项（属后续 A 线 P1 修复与本方案的实施前置，**本批文档 PR 不修复代码**）：

1. 服务层结果检查要早于第一次读取字段，并覆盖持久化类型（非空 variants 列表/`status=[]`/`None` 等注入反例；token 计数按 PG integer 上限 `2147483647`、费用按 BigInteger 范围校验，拒绝 bool/负数/字符串/超界）。
2. 端口校验不一致：`localhost:99999` 等非法显式端口需统一收敛为 400、零批次零调用（不能只对两个 IP 字符串特判）。
3. `_send_sync` 整体 `response.read()` 无响应大小上限；`asyncio.to_thread` 等待任务取消与底层 HTTP 调用实际终止需要分层验证。
4. 模块头仍表述为“没有 HTTP transport”，与已新增的 `LoopbackHttpTransport` 实现不同步（实施 PR 一并修正）。
5. “真实服务前的边界”：实际请求/响应格式需在接入 PR 明确；保留回环、无重定向、禁外部回退、限制响应读取大小。

### 1.3 本批交付与非目标

**阶段 0 交付（仅文档/合成夹具/设计文件；P4-C 的 LM Studio 非流式实现见后续 PR 与本文件变更记录）**：

- 本方案文档；
- [合成素材验收集说明与验收清单](p4-local-protocol-synthetic-acceptance.md)；
- [静态合成夹具目录](p4-local-protocol-fixtures/)（JSON/YAML + 机器可读 manifest + 只读校验脚本）；
- 同步 [docs/README.md](../README.md) 设计文档状态表与目录树。

**阶段 0 不做（P4-C 实现 PR 仍遵守不调用真实模型/不接入私人数据边界，仅新增 LM Studio 非流式映射与模拟 HTTP 测试）**：

- 不修改任何业务代码、测试代码、CI 与 `.env.example`；
- 不调用 LM Studio/Ollama 或任何真实/模拟模型服务，不发起真实本地 HTTP 请求（夹具为静态文件，校验脚本只读本地文件）；
- 不接入私人笔记、P1-03 实例、M3 事故环境数据，不接默认 TOP_K 检索链路；
- 不创建真实凭据、不提交 `.local/` 证据、不合并 PR。

## 2. 目标与非目标

### 2.1 目标

1. 明确 LM Studio（OpenAI 兼容）与 Ollama（原生 `/api/chat`，兼述 `/api/generate` 与 OpenAI 兼容 `/v1`）的请求/响应映射、模型发现与显式配置优先级。
2. 把既有回环、禁重定向、禁外部回退、错误净化、零稿原子性等边界延伸到真实协议装配。
3. 定义**请求最小化第二层投影**：内部测试信封不等于真实 wire 报文，真实出站必须经字段白名单与占位符脱敏。
4. 定义非流式/流式的超时、取消分层验证与失败终态、幂等重试边界。
5. 给出接入前门禁、分阶段计划与可机器核对的合成验收清单。

### 2.2 非目标

- 不做云端/外部模型 provider 接入（`model-provider-registry-2026-10.md` 的管理面注册表白名单与 API Key 能力属于另一信任域，不复用到本链路）。
- 不做模型自动下载、自动选择、负载均衡或跨主机故障转移。
- 不改变个人写作生成的业务契约（批次、幂等、双变体、引用核对、导出）。
- 不承诺真实模型在本机的时延/吞吐数字；此类数字只能在授权试跑后带口径记录，未测前一律标注（未测）。

## 3. 协议适配设计

### 3.1 内部测试协议 `/v1/generate` 与真实服务协议的边界

| 维度 | 当前内部测试协议（已实现） | 真实本地服务协议（本方案设计，待实施） |
|---|---|---|
| 用途 | 进程内 fake transport 与 `127.0.0.1:0` 模拟 HTTP 服务的契约验证 | LM Studio / Ollama 真实本机服务 |
| 路径 | `POST /v1/generate`（`DEFAULT_HTTP_PATH`，可在构造期配置但须为合法同源路径） | LM Studio `POST /v1/chat/completions`；Ollama `POST /api/chat`（或 `/api/generate`） |
| 请求体 | 适配器白名单复制的内部信封：`variants/outline/materials/...`，含 `cancel_check`（不序列化）等服务端上下文字段 | 协议映射器生成的**最小 messages/options 报文**，见 §4.2；不得直接转发内部信封 |
| 响应体 | `{status, variants, token_usage, error_code}` 的 `ProviderResult` 信封 | 各服务原生响应（`choices[].message.content` / `message.content` 等），由映射器归一为 `ProviderResult` |
| 模型名 | 构造参数 `local-offline-adapter` 仅为测试占位 | 仅来自服务端 env `PERSONAL_WRITING_LOCAL_MODEL`，不得使用占位名请求真实服务 |
| 装配 | 工厂当前构造无 transport 的 `LocalModelAdapter`（503）；测试注入 transport | 未来由独立协议开关装配 `LoopbackHttpTransport` 的真实协议子类/映射器，**默认关闭** |

边界原则：`/v1/generate` 是仓库内合成契约，**不是** LM Studio 或 Ollama 的标准端点；实施 PR 不得把该路径当作真实服务路径，也不得让真实协议映射复用 `SimulatedGenerationModel` 的合成正文逻辑。

### 3.2 LM Studio（OpenAI 兼容）适配

- 默认 endpoint 占位：`http://127.0.0.1:1234/v1`（仅占位，实际以服务端 env 为准；现有 [docker-compose.dev-lmstudio.yml](../../docker-compose.dev-lmstudio.yml) 使用 `host.docker.internal:1234` 供容器内 RAG 模型注册表访问，**不属于**个人写作适配器，见 §5.4）。
- 只读发现：`GET /v1/models`，期望 `{object:"list", data:[{id,...}]}`，与 [model_config_service.py](../../backend/src/services/model_config_service.py) `test_provider` 的 OpenAI 兼容分支一致，但本链路**不发送 Authorization**（本机 LM Studio 默认无鉴权；若未来本机开启鉴权，也只能由服务端密钥管理注入，且需另案复核，本工作线不实现、不转发请求体覆盖的 key）。
- 生成：`POST /v1/chat/completions`，关键字段映射：

| 内部概念 | LM Studio wire 字段 | 说明 |
|---|---|---|
| 模型名 | `model` | 仅服务端配置；拒绝请求体覆盖 |
| 任务指令 + 提纲/段落 | `messages: [{role:"system"},{role:"user"}]` | 固定任务模板作 system/user 指令；数据按 §4.2 最小化投影，不发内部 ID 与原始笔记 |
| 变体（variants） | 推荐**每变体一次请求**，`user` 指令中带 `variant` 枚举 | 单次请求要求模型同时输出多变体对象会放大解析失败与响应体积；双稿原子性仍由服务层保证（任一失败整批零稿） |
| 结构化输出 | `response_format: {type:"json_schema", json_schema:{...strict:true}}`（版本支持时） | 不支持时降级为“指令约束 JSON + 服务端严格解析”，解析失败按 `model_invalid_response` 零稿；不得放宽 Schema |
| 非流式 | `stream:false` | 整体响应受总超时与大小上限约束（§4.4）；单候选要求恰好一个 `assistant` 消息、`finish_reason=stop`、无明示拒答/工具调用，段落顺序与角色须与提纲一致（§3.5） |
| 流式 | `stream:true` + `stream_options.include_usage:true`（支持时） | SSE `choices[].delta.content` 拼接；`[DONE]` 结束；usage 可能仅在末块出现或缺失 |
| token usage | `usage.prompt_tokens` / `completion_tokens` / `total_tokens` | 缺失时归一为 `{}`（**不伪造**）；经 §4.3 范围校验后落库 |

### 3.3 Ollama 适配

- 默认 endpoint 占位：`http://127.0.0.1:11434`。
- 只读发现：`GET /api/tags`，期望 `{models:[{name,model,...}]}`（仓库启动校验与 `test_provider` 已使用同一端点，属 RAG 注册表信任域）。
- 生成优先使用 `POST /api/chat`：

| 内部概念 | Ollama wire 字段 | 说明 |
|---|---|---|
| 模型名 | `model`（`name:tag` 形式，如合成占位 `synth-ollama-writing-model:latest`） | 显式配置优先；`/api/tags` 仅校验存在性，不自动 pull |
| 消息 | `messages:[{role,content}]` | 同 §3.2 最小化原则；`/api/generate` 的 `prompt` 单字段形态作为备选，不优先 |
| 结构化输出 | `format:"json"` 或 JSON Schema 对象（按 Ollama 版本能力） | 服务端仍执行 `personal_generation_validation` 严格校验，模型自报结构不作为信任来源 |
| 采样参数 | `options.temperature` 等 | 仅发送服务端允许的固定参数；不接受请求体覆盖 |
| 非流式 | `stream:false` | 响应 `message.content` 为正文；首版只实现非流式 |
| 流式（后续） | `stream:true`（NDJSON；原生 `/api/chat` 逐行解析每条 NDJSON 的 `message.content` 收集，末块 `done:true`；不要写成 `message.delta.content`。OpenAI 兼容 `/v1` 才是 SSE `choices[].delta.content`） | 取消与关闭语义见 §4.5；首版不实现流式 |
| token usage | 末块 `prompt_eval_count` / `eval_count` | 分别映射 `prompt_tokens` / `completion_tokens`；`total_tokens` 仅在两者均为非负整数时求和，否则留空；`load_duration` 等不入库到 token 字段 |

Ollama 亦提供 OpenAI 兼容 `/v1/chat/completions`；实施时可作为同一映射器的协议变体，但默认协议标识应显式区分 `ollama`（原生）与 `lms`（OpenAI 兼容），避免把 `/api/tags` 与 `/v1/models` 混用。

### 3.4 模型发现与显式配置优先级

未来真实装配已引入独立协议标识 `PERSONAL_WRITING_LOCAL_PROTOCOL`（取值 `""`（默认，不装配真实 transport）/ `lms`（LM Studio 非流式，已实现）/ `ollama`（设计保留，尚未实现；显式配置会以 `model_invalid_request` 400 拒绝）），发现模式 `PERSONAL_WRITING_LOCAL_DISCOVERY`（设计建议默认 `off`，可选 `verify`/`list`，尚未落地）。`lms` 已接入工厂但三层开关（总开关/路由白名单/`PERSONAL_WRITING_LOCAL_MODEL_ENABLED`）任一不满足仍返回 `DisabledProvider` 或 400 预检拒绝；`PERSONAL_WRITING_LOCAL_MODEL` 在协议非空时必须显式配置（占位名 `local-offline-adapter` 会被拒绝）。

优先级（高 → 低）：

1. **显式配置模型名** `PERSONAL_WRITING_LOCAL_MODEL`（服务端 env；真实协议下必填，禁止使用 `local-offline-adapter` 测试占位名发起请求）。
2. **只读发现校验**（仅当 `discovery=verify`）：启动/建批次前对 loopback endpoint 发一次 `GET /v1/models` 或 `/api/tags`，校验显式模型名存在；发现请求短超时（建议 5s，未实测）、响应上限 1 MiB、不跟随重定向、无鉴权头。
3. **发现列表展示**（`list`）：仅用于管理/调试展示，不参与自动选择。
4. 未配置模型且发现关闭：不构造真实 transport，保持当前 503 行为。

失败行为（不得回退）：

- 发现端点不可达/超时/非 2xx：`model_unavailable`（503），**不切换外部主机、不切换模型、不重试到其他 endpoint**；
- 发现成功但显式模型不存在：`model_invalid_request`（400，配置错误，零批次零调用），修正 env 后以同一请求键可立即提交（沿用 P3c 预检语义）；
- 发现接口不触发模型下载（Ollama `pull`），不发送任何写操作；
- `localhost` 解析必须全部为 loopback（现状），真实建连时另需 §4.1 的解析 IP 固定加固。

### 3.5 响应归一化映射

协议映射器把原生响应转换为既有 `ProviderResult`，再进入现有服务端流程：

| 原生情况 | 归一化 `status` / `error_code` | 服务端终态（沿用现状） |
|---|---|---|
| 2xx 且解析出完整变体信封 | `ok` + `variants` + 合法 `token_usage` | 严格 Schema/引用校验通过后双稿原子提交 |
| 模型明确拒答、空 content、空 variants、`message.refusal` 非空、`finish_reason=content_filter` | `refused` / 固定 `model_refused` | 409 failed，零稿 |
| `finish_reason` 缺失/非 stop、`message.role` 非 assistant、工具调用、多 choice、段落顺序或角色与提纲冲突 | `model_invalid_response`（批次端点 409） | failed，零稿 |
| 缺变体、`finish_reason=length`、JSON 截断/部分内容 | `partial` / `model_partial_output`（适配器层）；服务层 `output_partial` | 409 failed，**不保留已返回的第一变体** |
| 非 2xx、3xx、非法 JSON、结构非法、usage 非法 | `model_invalid_response`（502；批次端点 409） | failed，零稿；不读取/回显错误响应体 |
| 连接失败/拒绝/DNS/协议错误 | `model_unavailable`（503） | failed，零稿；无外部回退 |
| 超时 | `model_timeout`（504，`retryable=true`） | failed，零稿；不自动 POST 重试（§4.6） |
| 用户取消 | `cancelled_by_user`（409） | `cancelled`，零稿，终态优先于晚到结果 |

`error_code` 只允许固定枚举（适配器 `_coerce_result` 与服务层 `safe_provider_messages` 已建立白名单）；模型自由文本 `error`、`message`、`marker` 一律丢弃，不进入异常、批次字段、progress、轮询、重放、导出与日志。

## 4. 安全边界与请求最小化

### 4.1 网络边界：仅回环、禁重定向、禁外部回退

- 仅允许 `127.0.0.1`、`::1` 字面量与 `localhost`（解析结果**全部**为 loopback）；拒绝 URL userinfo、query、fragment、非 http(s) scheme、外部主机与外部 IP 字面量（现状 `validate_loopback_endpoint`）。
- 显式端口必须为 1–65535，未指定才按 scheme 取默认端口；**`localhost:99999` 等非法端口统一 400 是 review 点名的接入前 P1**，不能依赖当前 `urlsplit.port` 抛出的未收敛异常。
- 不跟随任何 3xx（含 Location 仍指向回环的情况，现状已在 transport 显式拒绝）；不配置、不尝试任何外部主机/模型回退；连接失败只报固定 503。
- **DNS rebinding 加固（实施项，未实现）**：当前校验与 `http.client` 建连分别解析主机名，存在校验后、建连前解析结果被改变的 TOCTOU 窗口。真实 async transport 应固定已校验的解析 IP（pinning）并以该 IP 建连、保留 `Host` 头，或注入受控 resolver；`localhost` 分支在每次建连时复用同一校验结果。
- 不发送 `Authorization`/`Cookie`，不接受请求体中的 `endpoint/base_url/model/api_key/token/authorization/headers/transport` 覆盖（适配器与 transport 双层拒绝，现状已有）。

### 4.2 请求最小化：两层白名单与占位符策略

**第一层（已存在）**：`LocalModelAdapter._build_transport_payload` 复制服务端内部上下文白名单（`batch_id/variants/snapshot_id/trusted_title/outline/outline_paragraphs/materials/...`），供可注入 transport 与离线模拟器使用。

**第二层（真实协议新增，设计要求）**：真实 LM Studio/Ollama 映射器**不得直接序列化第一层信封**，必须再做出站投影 `build_wire_messages()`：

- **允许发送**：
  - 服务端固定任务指令模板（不含任何用户数据与内部系统提示/密钥）；
  - `variant` 枚举名（`original_voice`/`literary_prose`，非用户内容）；
  - 必要提纲与**目标修改段落**的 `role`/`text`（最小上下文：目标段 + 必要邻接段，由服务端按场景裁剪）；
  - 结构化输出 schema（结构约束，不含数据）；
  - 服务端配置的模型名与固定采样参数。
- **默认禁止发送**：
  - `batch_id`、`snapshot_id`、`user_id`、`writing_id`、`client_request_id` 等身份/关联 ID；
  - `note_id`、memory/记忆条目 ID、`note_version`、`quote_hash`、`paragraph_id`、`outline_bindings` 等来源定位与哈希；
  - `materials`/`snapshot_items` 原始笔记全文（引用核对在服务端独立完成，模型输出的 citation 仅作建议；如未来某场景确需发送原文，须单独授权并做字段级评审，不在本方案默认范围）；
  - `cancel_check` 协程、`timeout_sec` 等内部控制字段；
  - 任何 API key、Authorization、Cookie、内部系统提示原文。
- **脱敏/占位符策略**：
  - 内部段落 ID 替换为顺序占位符 `[P1]`、`[P2]`，来源定位替换为一次性 `[S1]`；占位符到真实 ID/区间的映射仅存于本次请求内存，不写日志、不进响应、不持久化；
  - 作品标题默认不发送（`trusted_title` 是受信治理后的标题，但仍属作品标识）；如未来显式开启 `send_title`，也只发送治理后的中性标题，不发送作品 ID；
  - 出站文本做长度上限与控制字符清洗（不改变语义），超长在构造阶段即拒绝，不截断后冒充完整请求；
  - 夹具 [04-wire-minimization.expected.json](p4-local-protocol-fixtures/requests/04-wire-minimization.expected.json) 给出两类服务的期望报文样例；LM Studio 非流式已由 `backend/src/services/personal_lmstudio_protocol.py` 实现（每变体一次请求、`[Pn]`/`[Sn]` 占位、严格非空 `properties` JSON Schema、回包违规拒绝、引用 `[Sn]` 回连权威 citation），并由 `backend/tests/test_p4_lmstudio_protocol.py` 对模拟 HTTP 原始字节验收。

### 4.3 响应与用量净化

- 响应体只按固定 schema 解析；未知字段不回显、不拼接进错误信息；`error_code` 仅接受固定枚举，自由文本丢弃（现状 `_coerce_result`）。
- token 用量必须是 `{str: 非负整数}`，拒绝 bool/浮点/字符串/负数；持久化前再按字段上限校验：token 计数 `0..2147483647`（PG integer），费用 `estimated_cost_micros` 按 BigInteger 范围；适配层与服务层复用同一校验（review P1）。
- LM Studio 可能不返回 usage、Ollama 仅给 `prompt_eval_count/eval_count`：缺失时归一为空对象或按已知字段映射，**不得填造数字**；`total_tokens` 仅在可由两个合法非负计数求和时写入。
- 非 2xx 响应现状不读取错误体（避免不受信自由文本进入异常与日志），实施时延续；3xx 在读取 body 前拒绝。

### 4.4 读取大小、超时与连接上限

- **响应大小上限（非流式已实现）**：`LoopbackHttpTransport._read_limited` 以 64 KiB 分块读取并累计，超过 `MAX_RESPONSE_BYTES = 2 MiB` 立即抛 `model_invalid_response` 502 中止读取，`finally` 关闭响应/连接；超限 body 不进异常、日志、progress。
  - 尚未实现：`Content-Length` 读取前预检拒绝（当前在分块累计超限时才中止）、SSE 流式累计上限（流式未实现）、每 endpoint 连接池/并发上限。
- **超时分层**（建议默认值，未实测，最终以配置与试跑校准）：
  - 连接超时 5s；读取/块间空闲超时 30s（socket recv 间隔，而非总时长）；总超时沿用 `PERSONAL_WRITING_BATCH_TIMEOUT_SEC`（默认 60s，配置下限 5s）；
  - 流式另设首字节超时与总时长上限，避免服务端慢速滴水长期占用；
  - 每 endpoint 连接数受限（建议 1–2，未实测），连接池不跨主机；真实 async client 显式 `follow_redirects=False`。
- **日志/审计**：只记录固定事件码、variant、字节数（可选）、耗时、HTTP 状态、批次 ID（本地审计关联用，不发往模型）；不记录 messages、段落正文、quote、响应正文、Authorization 与密钥；日志级别与既有 `rag_system` 审计口径一致。

### 4.5 取消机制：任务层与底层终止分层验证

现状（非流式分层已实现）：适配器与 `LoopbackHttpTransport` 共享可观察取消标记；工作线程在**建连前、发布 socket 后、实际发送前**均复核取消，连接已建立时取消路径 shutdown 在途 socket 并关闭 `http.client.auto_open` 防止隐式重连；协程侧用 `asyncio.shield` 保留真实 `to_thread` 工作任务，取消/超时先发终止信号并关闭连接，再以 5 秒有界时限等待并核实工作线程退出；超时返回布尔值不声称所有不可控阻塞都能在 5 秒内终止，等待到期记录固定事件 `local_adapter.worker_join_timeout`（取消标记仍阻止恢复后的发送）。阻塞读取中取消通常可使工作线程退出，但**已经发出的请求无法追回**。

真实接入要求分两层验证并留存证据：

1. **任务层（离线测试覆盖）**：`cancel_check` 返回真 → 适配器抛 `cancelled_by_user`（409），服务层落 `cancelled` 批次、零稿，取消优先于晚到成功结果；两次变体请求之间还会复核取消与执行权。
2. **底层终止层（非流式已实现；流式待实现）**：
   - 非流式：经 `asyncio.to_thread(_send_sync)` 共享取消标记 + shutdown 在途 socket + 禁用 `auto_open`；建连前/建连后发布 socket/发送前复核取消，服务端观测到连接建立前取消时零请求；
   - 流式：尚未实现；未来 `stream=True` 时需在取消路径 `aclose()` SSE 流并关闭 socket，不能只停止消费 chunk；
   - 验证方法：进程内绑定 `127.0.0.1:0` 的合成慢服务记录请求计数/连接关闭事件；用例见 [HTTP-STREAM-CANCEL](p4-local-protocol-fixtures/http/03-stream-cancel.exchange.yaml) 与 [HTTP-TIMEOUT](p4-local-protocol-fixtures/http/02-timeout.exchange.yaml)。该验证不连接真实模型。
3. **终态收敛**：取消/超时/失败均通过 `_persist_batch_terminal` 以 `attempt_count` 执行权 + 行锁收敛；已取消、已回收、已失效终态不被晚到结果覆盖；租约回收 `reclaim_stale_batches` 处理 worker 崩溃遗留的 running 批次。

### 4.6 失败零稿、双稿原子性与重试/幂等边界

- **零稿**：拒答、partial、非法状态/用量、Schema/citation 失败、超时、取消、HTTP 错误、超限均整批失败，`PersonalWritingVersion` draft 计数为 0（服务层在 savepoint 前完成全部校验，见 `_execute_generation`）。
- **双稿原子性**：两个变体全部校验通过后，在同一 `begin_nested()` savepoint 内逐版插入并同事务提交来源链接；任一失败整体回滚，不残留第一版；批次 `succeeded` 终态与版本提交在同一外层事务。review P1 还要求对“批次终态写入失败”做故障注入，确认不存在“已提交草稿但批次仍活动”的中间态，必要时回滚后用独立短事务复核执行权再收敛。
- **幂等与重放**：
  - 同 `client_request_id` + `request_digest` 重放返回既有批次（失败批次同键重放为 replay 体，**不会再次外发模型请求**）；预检失败（如 endpoint 非法）不落幂等批次，修正配置后同键可立即提交；
  - 新请求键才会创建新批次并调用模型；
  - **POST 生成不做自动重试**：超时等不确定结果可能已在服务端产生计费/输出，自动重试会造成重复生成与双稿风险；由用户显式发起新请求。仅 GET 只读发现允许有限重试；
  - 流式取消后不自动续传，取消即终态。

## 5. 未来装配开关与部署边界

### 5.1 开关矩阵（默认关闭）

真实协议装配必须同时满足（全部为服务端 env，请求体不可覆盖）：

1. `PERSONAL_WRITING_GENERATION_ENABLED=true`（总开关，默认 false）；
2. `PERSONAL_WRITING_MODEL_ROUTES` 显式包含 `local`（显式空集合硬拒绝，不回退默认）；
3. `PERSONAL_WRITING_LOCAL_MODEL_ENABLED=true`（适配器开关，默认 false）；
4. 未来新增 `PERSONAL_WRITING_LOCAL_PROTOCOL=lms|ollama`（默认空 = 不装配真实 HTTP transport）；
5. endpoint 通过回环校验、模型名显式配置且发现校验（如启用）通过。

任一不满足时，工厂返回 `DisabledProvider` 或无 transport 的 `LocalModelAdapter`，`generate` 在任何网络调用前 503（现状测试已锁定）。

### 5.2 与 `.env.example` 的差距（后续实施 PR 处理）

当前 [.env.example](../../.env.example) 个人写作段（约 451–460 行）列出总开关、路由、超时、配额等，但**尚未列出** `PERSONAL_WRITING_LOCAL_MODEL_ENABLED/ENDPOINT/MODEL` 与未来协议/发现变量。本批为遵守“只提交文档/夹具/设计文件”不修改该文件；实施 PR 应补注释样例（仅 loopback 占位，不含真实地址与密钥），并通过 CI 的 env consistency 校验。

### 5.3 与模型注册表（RAG 链路）的隔离

[docker-compose.dev-lmstudio.yml](../../docker-compose.dev-lmstudio.yml) 与 `backend/configs/model_registry.dev-lmstudio.json` 服务于 RAG/对话模型注册表（`MODEL_REGISTRY_FILE`、`OLLAMA_HOST=host.docker.internal`、`TOP_K=3` 等），其 provider 可配置 `external`、API Key 与管理面连接测试，属于**另一个信任域**。个人写作 local 适配器：

- 不复用注册表的外部 provider/密钥/回退能力；
- 不读取注册表中的 `base_url` 作为请求覆盖；
- 不接入默认 TOP_K 检索与 RAG 上下文。

### 5.4 容器网络注意

`host.docker.internal` 在容器内解析为宿主机网关，**不是 loopback**，会被本适配器拒绝。若未来个人写作链路容器化并访问宿主机 LM Studio/Ollama，需要：Linux 下 `network_mode: host`（或等价的 loopback 代理 + 解析固定），并重新做安全复核；不得通过放宽 loopback 校验或加外部回退来“打通”。现有 compose 叠加文件不能直接作为本链路的部署方案。

## 6. 接入前门禁与分阶段计划

### 阶段 0：文档与合成验收（本 PR，2027-01-01）

- 交付本方案、验收集说明、静态夹具与校验脚本；
- 校验：夹具 JSON/YAML 可解析、manifest 引用完整、无外发端点/密钥形态；文档相对链接存在；`scripts/check_docs_claims.py` 通过；CI 全绿（含 gitleaks 工作树扫描）；
- 证据保存于主仓 `.local/project-assistant/p4-local-protocol/`（gitignored，不入库）。

### 阶段 1：P1 修复与方案复核（先行，独立 PR）

- 合入 review-b268bab2.md 的 A 线 P1：结果检查先于字段读取并覆盖持久化类型；token/费用范围校验；端口校验统一；终态写入失败故障注入；同步模块头说明；
- 本方案经负责人复核确认协议映射、最小化投影、超时取消分层与开关设计；
- 复核通过前不进入真实服务试跑。

### 阶段 2：授权合成素材小规模试跑（另行书面授权）

- 仅使用本验收集的合成提纲/段落与 `127.0.0.1:0` 模拟服务；如授权访问本机真实 LM Studio/Ollama，也只使用合成素材与专用合成模型，不读取私人笔记；
- 顺序：① 进程内模拟服务非流式单变体 → ② 非流式双变体原子性 → ③ 流式单变体与取消（含 socket 关闭取证）→ ④ 超时/超限/重定向/非法响应负例 → ⑤ 只读发现（`/v1/models`、`/api/tags`）；
- 每步留存请求/响应**脱敏摘要**、服务端连接关闭证据、批次与草稿计数、CI/测试输出到 `.local/project-assistant/p4-local-protocol/`；
- 不接入私人数据、P1-03 实例、M3 环境，不启用默认 TOP_K。

### 阶段 3：装配 PR 与灰度（默认仍关闭）

- 实现协议映射器、第二层出站投影、响应大小上限、async 取消与连接管理、env 样例与离线测试（夹具可被测试消费，但本批不改动测试代码）；
- 验收清单 [AC-01～AC-15](p4-local-protocol-synthetic-acceptance.md#5-验收清单) 逐项有证据；
- 仅在显式 env 开启的开发/试跑环境启用；是否默认开启由后续决策，本方案不预设。

## 7. 风险与未决问题

| 项 | 现状/风险 | 处置 |
|---|---|---|
| DNS rebinding（未测） | 校验与建连分离，存在 TOCTOU 窗口 | 阶段 3 实现解析 IP 固定/受控 resolver，补离线单测 |
| 流式/线程取消终止（非流式已缓解；流式未实现） | 线程不可强杀，已实现取消标记 + shutdown 在途 socket + 5s 有界等待与固定超时事件；不可控阻塞可能超过 5s，已发出的请求无法追回 | 流式取消待实现（`aclose()` + 关闭 socket 并取证 AC-06）；不声称所有阻塞都能 5s 内终止 |
| 响应体无上限（非流式已实现） | 非流式按 2 MiB 分块累计上限中止；尚无 `Content-Length` 读取前预检、流式累计上限与连接池上限 | 流式/连接池实现时补齐（AC-11）；超限固定码零稿 |
| LM Studio 结构化输出/usage 差异（未测） | 版本能力不同，usage 可能缺失 | 能力探测 + 降级解析 + 缺失归一，不伪造用量 |
| Ollama 字段与版本差异（未测） | `format` schema、流式末块字段随版本变化 | 以 `/api/tags` 版本与合成服务契约测试锁定，不兼容时固定错误码 |
| 真实模型输出质量（未测） | 合成夹具不能代表真实改写质量与拒答率 | 授权试跑后带口径记录；质量问题不改变安全边界 |
| 容器网络 | `host.docker.internal` 非 loopback | 不放宽校验；host 网络/loopback 代理另案复核 |
| 凭据 | 本机服务默认无鉴权；未来若开启 | 仅服务端密钥管理注入，禁止请求体覆盖与日志记录 |

## 8. 参考

- 复核：`.local/project-assistant/review-b268bab2.md`（主仓未入库证据）
- 代码：[personal_local_model_adapter.py](../../backend/src/services/personal_local_model_adapter.py)、[personal_generation_config.py](../../backend/src/services/personal_generation_config.py)、[personal_generation_provider.py](../../backend/src/services/personal_generation_provider.py)、[personal_generation_validation.py](../../backend/src/services/personal_generation_validation.py)、[personal_writing_service.py](../../backend/src/services/personal_writing_service.py)、[model_config_service.py](../../backend/src/services/model_config_service.py)
- 测试：[test_p3c_local_adapter_contract.py](../../backend/tests/test_p3c_local_adapter_contract.py)、[test_p3a_local_model_adapter_offline.py](../../backend/tests/test_p3a_local_model_adapter_offline.py)、[test_p3c_local_adapter_postgres.py](../../backend/tests/test_p3c_local_adapter_postgres.py)
- 部署/配置：[docker-compose.dev-lmstudio.yml](../../docker-compose.dev-lmstudio.yml)、[.env.example](../../.env.example)、[model_registry.dev-lmstudio.json](../../backend/configs/model_registry.dev-lmstudio.json)
- 验收集：[使用说明与验收清单](p4-local-protocol-synthetic-acceptance.md)、[manifest.json](p4-local-protocol-fixtures/manifest.json)、[scenarios.yaml](p4-local-protocol-fixtures/scenarios.yaml)

## 9. 变更记录

| 日期 | 版本 | 内容 |
|---|---|---|
| 2027-01-01 | 草稿 v1 | 基于 `b268bab2` 与 review-b268bab2 编写；仅文档与合成夹具，无真实调用 |
| 2027-01-01 | 草稿 v2 | 修正 Ollama 原生流式字段为 `message.content`（与 OpenAI 兼容 `choices[].delta.content` 区分）；补齐 LM Studio 非空 JSON Schema；记录 LM Studio 非流式协议映射实现与模拟 HTTP 验收（无真实模型调用） |
| 2027-01-02 | 草稿 v3 | 按 review-d963b72f 完成定向整改：每变体返回后立即服务端单版校验与请求间短事务门禁（授权/取消/提纲确认/执行权，结束即释放连接）；严格 `finish_reason`/`message.refusal`/角色/工具调用/段落顺序与角色校验；回环模拟 HTTP 计数测试（首版失败 1 次、次版失败 2 次零稿）；同步非流式取消与响应上限实际实现，修正试跑申请路由与发送范围说明 |
