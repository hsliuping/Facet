# Facet · Agent / SDK 接入指南

## 1. 概述

Facet 是 OpenAI / Anthropic 兼容的模型网关。下游 Agent、SDK 或脚本只需连接 Facet，由网关根据模型名、路由链、渠道状态、套餐余量和计费优先级选择上游，并在失败时按配置切换渠道。

> 本文面向直接调用 HTTP API 的 Agent / SDK。Claude Code、Codex、Trae、Cline、OpenCode 等工具的配置模板，请在控制台「模型接入 → 接入配置生成」中复制；新手部署见控制台右上角「用户手册」。

## 2. 认证与连通性

- **调用密钥**：在控制台「API Keys」页创建或复制，对应配置中的 `listen.api_key` / 成员密钥。
- **管理密钥**：用于控制台和管理 API，与调用密钥不是同一把，不能混用。
- 如果实例启用了调用密钥校验，请求携带：

```http
Authorization: Bearer <gateway_key>
```

- 未启用校验时，本机请求可以不带密钥；但监听 `0.0.0.0`、局域网或公网时必须设置密钥，并建议同时启用 HTTPS 或置于可信反向代理之后。
- 用下面的请求验证地址和密钥（能返回模型列表即通过）：

```bash
curl -s http://127.0.0.1:8787/v1/models \
  -H "Authorization: Bearer ${GATEWAY_KEY}"
```

## 3. 核心端点

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/v1/models` | 列出当前可用的模型名及协议等信息。 |
| `POST` | `/v1/chat/completions` | OpenAI 兼容对话接口，支持 `stream: true`。 |
| `POST` | `/v1/messages` | Anthropic Messages 兼容接口，供 Claude Code 等工具使用。 |
| `POST` | `/v1/messages/count_tokens` | 本地启发式 token 估算，不调用上游；响应头为 `X-Token-Estimate: local-heuristic`。 |
| `POST` | `/v1/completions` | 遗留 Completions 形状，会转换为对话请求。 |
| `POST` | `/v1/responses` | OpenAI Responses 形状，按上游协议能力转发。 |
| `POST` | `/v1/embeddings` | 向量接口；模型名使用 `facet-embedding` 或已映射的向量模型。 |
| `POST` | `/v1/rerank` | 重排序接口。 |
| `POST` | `/v1/audio/speech` | 语音合成（TTS）。 |
| `POST` | `/v1/audio/transcriptions` | 语音识别 / 转写。 |
| `POST` | `/v1/audio/translations` | 语音翻译。 |
| `GET` | `/health` | 网关与渠道健康检查。 |

音频转写和翻译使用 `multipart/form-data`；其余接口通常使用 `application/json`。具体可用能力取决于已配置渠道及其上游协议。

## 4. 模型名与路由

### 4.1 内置调度名

| 模型名 | 行为 |
|---|---|
| `facet-auto` | 使用 `default` 路由链自动选择，适合通用对话和 Agent。 |
| `facet-cheap` | 使用 `cheap` 路由链，优先低成本 / 免费能力；具体顺序由控制台路由链决定。 |
| `facet-free` | 使用 `free` 路由链，只在免费候选中选择；免费额度耗尽时不会悄悄转为付费。 |
| `facet-agent` | 在 `default` 链基础上使用 Agent 候选排序：优先支持工具调用的模型，再考虑免费、Agent 能力分、稳定性和上下文；不支持对话或工具调用的模型会被过滤。 |
| `facet-embedding` | 使用 `embedding` 路由，仅用于向量请求。 |

`facet-agent` 不是某一家的具体模型，也不保证每次命中同一上游。需要固定模型、核对费用或复现问题时，请使用具体模型名。

### 4.2 显式模型名

直接填写 `glm-5.4`、`deepseek-v4-pro` 等具体模型名时：

1. 未指定 `X-Route`：在所有启用且协议匹配的渠道中，查找 `models` 映射了该名字的渠道。
2. 指定 `X-Route: <链名>`：只在该路由链内查找同名映射。
3. 多个渠道声明同一模型时，这些渠道构成隐式故障转移列表；计费优先级、套餐到期和余量会影响尝试顺序。
4. 同名渠道全部不可用时是否转入内部调度，由「模型接入 → 模型策略」的 **未知模型回退**（`models.fallback_unknown`）决定：
   - **关闭（配置缺省值）**：如实返回无可用渠道或模型未映射，不会擅自换成另一个模型；
   - **开启**：找不到可用显式候选时，回退到 `fallback_route` 指定的内部链。

如果客户端会自行校验响应中的模型名，建议保持回退关闭，并使用明确的 `facet-auto` / `facet-agent` 或具体模型名。

Claude Code 等客户端会固定发送 `claude-opus-5-5`、`claude-sonnet-4-5` 这类
模型名。若渠道里没有（或已停用）对应上游，不要打开未知模型回退，而是在
「模型接入 → 模型策略 → 自有模型名」逐行添加 `模型名=default`：

```text
claude-opus-5-5=default
claude-sonnet-5=default
claude-sonnet-4-5=default
claude-haiku-5-5=default
```

这些名字随后按 `default` 链内部调度，其余未知名字仍被拒绝。注意别名不能与
渠道显式模型键重名；停用渠道里残留的旧映射要先清理，否则会提示冲突。

### 4.3 指定路由链

对支持自定义请求头的 SDK，可增加：

```http
X-Route: default
```

`X-Route` 只限制路由链，不是厂家名。响应头 `X-Routed-Via` 会给出实际尝试成功的 `渠道/上游模型`，便于排查。

未传 `X-Route` 的 `facet-auto` / `auto` 请求还可以使用意图路由：由独立分类器建议 `default`、`cheap` 等链，`facet-cheap`、`facet-free`、`facet-agent`、`auto:xxx`、其他 branded 名和具体模型名不受影响。该功能默认 `off`，建议先以 `shadow` 观察；会话 ID、预算、审计字段和排障状态见 [意图路由接入指南](https://github.com/hsliuping/Facet/blob/main/docs/intent-routing.md)。

## 5. 请求示例

### 5.1 OpenAI Chat Completions

```bash
curl -s http://127.0.0.1:8787/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer ${GATEWAY_KEY}" \
  -H "X-Route: default" \
  -d '{
    "model": "facet-agent",
    "messages": [{"role": "user", "content": "用一句话解释什么是网关"}],
    "max_tokens": 256,
    "stream": false
  }'
```

流式请求设置 `"stream": true`，响应为 SSE。网关会把上游事件转换为客户端所用协议，并统计实际 token 用量。

### 5.2 Anthropic Messages

```bash
curl -s http://127.0.0.1:8787/v1/messages \
  -H "Content-Type: application/json" \
  -H "anthropic-version: 2023-06-01" \
  -H "Authorization: Bearer ${GATEWAY_KEY}" \
  -H "x-api-key: ${GATEWAY_KEY}" \
  -d '{
    "model": "facet-agent",
    "max_tokens": 256,
    "messages": [{"role": "user", "content": "只回复 OK"}]
  }'
```

Claude Code 的 `ANTHROPIC_BASE_URL` 通常填网关根地址（例如 `http://127.0.0.1:8787`），不要追加 `/v1`；`ANTHROPIC_AUTH_TOKEN` 填 Facet 调用密钥。不同客户端读取的变量可能不同，以控制台生成的配置为准。

### 5.3 响应与错误

成功响应保持对应协议的结构。OpenAI 兼容响应通常包含：

```json
{
  "id": "chatcmpl-...",
  "object": "chat.completion",
  "choices": [
    {"index": 0, "message": {"role": "assistant", "content": "..."}, "finish_reason": "stop"}
  ],
  "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20}
}
```

失败时重点查看：

- HTTP 状态码与错误消息；
- 响应中的 `failures`（各渠道状态、原因和冷却时间）；
- 控制台「请求日志 → 尝试时间线」；
- 响应头 `X-Routed-Via` 和 `X-Failover-Count`。

## 6. 错误处理建议

| 状态 / 现象 | 含义 | 处理建议 |
|---|---|---|
| `401` | 调用密钥缺失、无效或被停用 | 检查 `Authorization` / `x-api-key`，确认使用的是 API Keys 页的调用密钥。 |
| `400` | 请求格式、参数或模型映射有问题 | 先修正请求；若是模型不支持当前 API，查看请求时间线中的具体渠道错误。 |
| `429` | 上游限流、套餐窗口耗尽或渠道冷却 | 网关会切换其他可用候选；客户端不要立即并发重试同一模型。 |
| `502` | 上游错误、连接异常或首字节等待超时 | 展开尝试时间线，区分连接失败和首字节超时；不要只按“网关宕机”处理。 |
| `503` | 本次没有可完成请求的候选 | 查看 `failures`、渠道冷却、免费额度和路由链；恢复后再试。 |

默认情况下，流式请求的首字节等待为 20 秒，总超时为 120 秒，首字节后的块间空闲超时为 60 秒。可在 `router.json` 的 `defaults.first_byte_timeout`、`defaults.timeout`、`defaults.stream_idle_timeout` 中调整。

## 7. 在 Claude Code / IDE 中使用

Facet 不依赖特定 IDE 插件，也不提供 `/scheduler`、`/route`、`/free-quota`、`/billing` 等聊天斜杠命令。请使用工具自身的模型选择或环境变量：

1. 启动 Facet，并在「API Keys」页取得调用密钥。
2. 打开「模型接入」，选择 Claude Code、Codex、Trae、Cline 或 OpenCode。
3. 复制生成的 Base URL、鉴权配置和模型名；需要时把模型改为 `facet-auto`、`facet-agent`、`facet-free` 或具体模型。
4. 修改工具配置后重新启动该工具，或使用它自己的 `/model` 命令刷新模型选择。

控制台「免费模型」「套餐订阅」「运行状态」页用于查看额度、窗口重置和冷却原因，不需要在聊天中输入查询命令。

## 8. 配置文件位置

配置文件位置取决于安装方式：

- Docker：通常是挂载到容器 `/data/router.json` 的宿主目录文件（本仓库为 `data/router.json`）；
- Windows / macOS / Linux 安装包：使用安装程序或服务指定的数据目录，可从托盘菜单 / 服务配置打开；
- 源码运行：由 `facet serve --config <path>` 或默认数据目录决定。

修改后既可以在控制台保存并热加载，也可以重启服务使手工配置生效。不要把包含明文密钥的配置、诊断包或迁移包提交到 Git 或发给不可信第三方。
