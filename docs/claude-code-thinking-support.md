# Facet 网关支持 Claude Code 深度思考（thinking 回传）需求文档

- 需求方：Claude Code 接入场景
- 目标版本：v4 网关（`src/facet/gateway/convert.py`、`server.py`）
- 状态：待评估 / 待实现
- 日期：2026-12-08

## 1. 背景与问题现象

Claude Code 通过 Facet 网关的 Anthropic 协议入口（`/v1/messages`）调度 GLM-5.4 等 OpenAI 协议渠道时，出现两个问题：

1. **没有思考深度**：模型不会在回答与工具调用之间展示推理过程，多步任务表现为"答一句、调一次工具"，缺乏规划；
2. **自动化不完整**：长链路自动化任务容易跑偏、断裂。

**根因已定位**：网关已完成请求方向的协议转换与思考意图注入（OpenAI 渠道能收到"要思考"的意图），但**响应方向**上游返回的思考内容（OpenAI 系 `reasoning_content` 字段）在 Anthropic 协议转换时被整体丢弃。Claude Code 收不到 Anthropic 格式的 `thinking` 内容块，深度思考链路在回程断掉。

## 2. 现状核实（对照当前代码）

| 环节 | 现状 | 代码位置（当前版本行号，可能漂移，以函数名为准） |
|---|---|---|
| Anthropic 协议入口 + 请求跨协议转换 | 已有 | `convert.py` → `_to_anthropic` / `_to_openai`（约 L142） |
| effort 提取、`thinking: disabled` 处理 | 已有 | `convert.py` → `effort_from_anthropic`（约 L38-L50） |
| 思考意图注入上游参数 | 已有 | `server.py` 约 L8399（`output_config`/`thinking` 意图注入） |
| 跨协议流式转换框架 | 已有 | `convert.py` → `_OpenAIToAnthropicStream`（约 L586-L736） |
| **非流式响应回传 thinking 块** | **缺失** | `convert.py` → `_response_to_anthropic`（约 L399-L430）只生成 text + tool_use |
| **流式响应回传 thinking 事件** | **缺失** | `_OpenAIToAnthropicStream._line` 只处理 `delta.content` 与 `delta.tool_calls`，忽略 `delta.reasoning_content` |
| **请求方向容忍 thinking 回放** | 未验证 | Claude Code 第二轮会回放 thinking 块，需确认 `_to_openai` 不会 400 或透传给上游 |

## 3. 协议契约（Anthropic thinking 格式）

Claude Code 只认 Anthropic Messages API 的思考表达方式：

**非流式响应**，`content` 数组中的思考块（必须位于 text/tool_use 块之前）：

```json
{
  "type": "thinking",
  "thinking": "推理过程全文",
  "signature": "非空签名字符串"
}
```

**流式响应**，事件序列：

```
event: content_block_start
data: {"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":""}}

event: content_block_delta
data: {"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"推理片段..."}}

event: content_block_delta
data: {"type":"content_block_delta","index":0,"delta":{"type":"signature_delta","signature":"..."}}

event: content_block_stop
data: {"type":"content_block_stop","index":0}
```

之后才允许出现 text / tool_use 块。

**签名（signature）说明**：签名校验发生在真实 Anthropic API 服务端，Claude Code 客户端不校验。上游是 OpenAI 系渠道（GLM 等）时没有签名，网关固定填非空占位串即可（如 `"facet-placeholder"`）。`redacted_thinking` 块同理。

## 4. 需求清单

### R1 非流式响应回传 thinking 块（`_response_to_anthropic`）

当 `choices[].message.reasoning_content` 非空时，在 text 块之前插入：

```json
{"type": "thinking", "thinking": "<reasoning_content 原文>", "signature": "facet-placeholder"}
```

usage 计费映射不变（思考输出已计入 `completion_tokens`）。

### R2 流式响应回传 thinking 事件（`_OpenAIToAnthropicStream._line`，核心需求）

1. 首次收到 `delta.reasoning_content` 片段时：关闭当前打开的块（若有），发出 `content_block_start`（`type: "thinking"`），index 共用现有 `block_index` 递增序列；
2. 后续 reasoning 片段以 `content_block_delta` + `thinking_delta` 回传；
3. reasoning 流结束（出现 `content` 或 `tool_calls`，或上游停止吐 reasoning）时：先发一次 `signature_delta`（占位签名），再发 `content_block_stop`；
4. 块顺序：thinking 块先于 text/tool_use 打开（GLM 先思考后输出，天然满足）；
5. 若上游未输出任何 reasoning_content，事件序列与现状完全一致（向后兼容）。

### R3 请求方向容忍思考回放（`_to_openai`）

Claude Code 在多轮工具调用时会把上一轮的 `thinking` / `redacted_thinking` 块原样回放进 `messages`。要求：

- `_to_openai` 转换时**剥离**这两类块，不得原样透传给 OpenAI 系上游（会 400），也不得自身报错；
- 顶层 `thinking` 参数（`enabled`/`budget_tokens`）与 `output_config.effort` 沿用现有注入逻辑（server.py 约 L8399）。

### R4 确认思考意图注入对 GLM 渠道的参数形态

现有注入逻辑需对照 GLM chat completions 实测确认用哪种形态生效（三选一，以渠道实测为准）：

- `thinking: {"type": "enabled"}`
- `enable_thinking: true`
- `reasoning_effort: "high"`

## 5. CLI 侧配套说明（网关无法解决，需求方自处理）

Claude Code 的 `Effort` 档位控件只对 `claude-*` 官方模型显示，自定义模型条目（如 GLM-5.4）不会出现该控件。替代激活方式：

```powershell
setx MAX_THINKING_TOKENS 16384   # 重启 Claude Code 生效
```

设置后 Claude Code 每轮请求都会携带 thinking 配置，由 R3 的注入逻辑转成上游参数。

## 6. 验收标准

1. **非流式**：`POST /v1/messages`（`"thinking": {"type":"enabled","budget_tokens":4096}` + "先思考再回答"提示）→ 响应 `content[0].type == "thinking"`，且位于 text 块之前；
2. **流式**：同请求 `stream: true` → 事件序列含 `content_block_start(thinking)` → 多条 `thinking_delta` → `signature_delta` → `content_block_stop` → text/tool 块；`message_delta.stop_reason` 正确；
3. **多轮回放**：把第一轮响应（thinking + tool_use 块）原样回放进第二条 `messages` 再请求 → 网关不报 400，正常转发；
4. **向后兼容**：上游无 reasoning 输出时，响应结构与改造前一致；
5. **端到端**：Claude Code + GLM-5.4 会话中出现思考折叠块；多步工具任务每步之间有推理；`--dangerously-skip-permissions` 长链路自动化不中断。

## 7. 实现评估

改动集中在 `convert.py` 的两个函数（`_response_to_anthropic`、`_OpenAIToAnthropicStream`）与请求剥离逻辑，预计 60-80 行，不需要动渠道层与配额层。流式转换器已有完整的块开闭状态机（`open_block`/`block_index`），新增 thinking 块状态可直接复用该模式。
