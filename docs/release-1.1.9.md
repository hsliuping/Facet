# Facet 1.1.9 Release Notes（意图路由与上游参数自适应）

Facet 1.1.9 带来意图路由（intent routing）能力：按消息内容判断任务意图，把请求分到不同的路由链，支持 shadow（只观察不改路由）与 on（生效）两档；同时修复上游拒收参数导致的 400、控制台与后端「未知模型回退」默认值不一致的问题，并新增渠道级首字节超时与订阅提醒静音。自 v1.1.8 共 6 个提交，无破坏性变更——意图路由默认关闭，行为与 1.1.8 一致。

## 功能：意图路由（shadow / on 双模式）

按用户消息的意图（如「写代码」「翻译」「长文档」）把请求分到不同路由链，而不是所有请求共用一条链。

- **核心**：`IntentConfig`、消息提取、答案解析、结果缓存、会话复用、预算限制、熔断器与统计。
- **解析**：`resolve_model(intent_hint)` 按协议选择目标链；目标链必须在当前请求协议下存在。
- **服务端**：分类器传输（probe / internal 两种，非递归、不干扰 wheel）、`_evaluate_intent`、会话切分、审计字段。
- **审计字段**：`intent`、`intent_route`、`intent_confidence`、`intent_status`、`classifier_ms`、`route_source`——每次请求的分类结果与耗时都落日志。
- **控制台**：「模型 → 意图路由」卡片，含规则编辑器与统计面板。

规则与安全边界：

- **默认 off**；`shadow` 只记录分类结果、不改变路由决策，可先观察一段时间再切 `on`；`on` 需要配置分类器模型。
- 分类器复用网关的渠道、协议映射与额度：非流式、`temperature=0`、`max_tokens=128`、超时 4s、熔断 30s、最多 2 个候选渠道——分类本身的开销被压到最低且不会拖垮主链路。
- **优先级**：`X-Route`、品牌名（branded）、显式模型名 都高于意图提示——已经明确指定路由的请求不受影响。
- 文档见 `docs/intent-routing.md`（控制面、JSON 配置、管理 API、会话头、审计字段、排障、灰度清单、隐私与成本）。

## 功能：订阅到期提醒可静音

`reminder_muted` 字段加入订阅记录，被静音的续费提醒与低额度告警从摘要、健康检查、CLI 检查与通知投递中过滤；到期横幅、订阅表格、订阅编辑器都有单条开关，接口 `POST /api/subscriptions/<id>/reminder`。

静音只影响提醒，**不影响到期拦截**：到期渠道仍然被阻断、不会被静默放行——避免「关掉提醒 = 关掉保护」的误解。

## 修复：上游拒收参数自动剥离重试

NVIDIA NIM 等上游会对部分参数返回 400 `Unsupported parameter(s)`。现在网关会：

- 识别该错误并按「渠道 + 模型」记录被拒参数；
- 下次转发前主动剥离这些参数，不再重复踩同一个 400；
- `reasoning.effort` 尽量转换为上游认识的 `reasoning_effort` 形式。

## 修复：渠道级首字节超时

新增渠道级 `first_byte_timeout`：响应慢的模型（大上下文 prefill、厂家排队）可以单独放宽首字节窗口，不必把全局默认 20s 调大——避免慢模型被误判超时、同时不让全局超时掩盖真正的连接问题。控制台渠道编辑器保存时会继承该高级字段。

## 修复：控制台「未知模型回退」默认值与后端一致

`normalizeConfig` 曾把缺失的 `fallback_unknown` 补成 `true`、渲染层把 `undefined` 当勾选——老配置文件在控制台保存一次，就会被静默改成「未知模型走内部调度」。现在统一为**仅显式 `true` 才开启**，与后端默认拒绝行为一致。

## 文档

- README 版本号同步到 1.1.8（安装渠道表、PyPI 锁版本示例、Docker tag 说明）。
- 固化 Claude 系模型名别名策略：README 品牌模型名章节补 Claude Code 别名示例与重名约束；接入文档补「模型名 = default」配置步骤与停用渠道冲突提示；架构文档说明 `branded` 可承接客户端固定发送的模型名；`docker/router.example.json` 预置 `claude-opus-5-5` / `claude-sonnet-5` 别名。

## 测试

- 上游参数剥离与渠道级超时：新增 6 个单元测试。
- 未知模型默认拒绝：新增回归测试。
- 意图路由：单元测试 + 真实 `ThreadingHTTPServer` 的 E2E。
- 订阅静音：持久化、恢复、校验与「拦截行为不变」测试。
- 全量回归：1644+ passed（详见发版记录）。

## 升级方法

| 方式 | 命令 |
|---|---|
| Docker | `docker pull hsliup/facet:1.1.9` |
| Windows 安装包 | 下载 `Facet-Setup-1.1.9.exe`（GitHub / Gitee Releases 或官网 https://www.aifacet.cn/ ） |
| macOS | 下载对应 `.dmg` / 安装包（见 Releases） |
| pip（Linux 服务器） | `pip install facet-models==1.1.9`（务必带版本号，PyPI 上日期版包排序更高） |
| 源码 | `git clone https://github.com/hsliuping/Facet && cd Facet && pip install -e .` |

升级后无需迁移配置：意图路由默认关闭，行为与 1.1.8 一致；渠道级 `first_byte_timeout` 缺省沿用全局值。
