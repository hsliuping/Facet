# Facet 1.1.8 Release Notes（额度误判修复与状态持久化加固）

Facet 1.1.8 修复一套连锁问题：上游偶发的「超出/over capacity」类文案会把渠道误判
成额度耗尽而冻结 5 小时；供应商返回单位错乱的冷却时间戳会让渠道被「永久下线」；
状态文件一次写坏则静默清零冻结与额度。自 v1.1.7 共 7 个提交，无破坏性变更。

## 修复：额度误判分层（不再误冻结渠道）

`QUOTA_MARKERS` 拆成精确/弱标记两层：400/403/5xx 只有在命中「quota/额度/已用完」
等精确短语时才判定额度耗尽并长冷却；`exceeded/capacity/overloaded/billing/超出`
降级为弱标记，只在 429/529 上作为 reason 标签。此前超长 prompt 这类请求类错误只要
文案里带「超出」就能把渠道冻结 5 小时。

## 修复：冷却时间戳防呆与免费预算防回退

- `quota.py`：reset 头派生值封顶（相对秒/时长 ≤45 天），绝对时间戳须落在
  [1970, 真实时钟+1 年]；epoch 毫秒误标成秒时降回秒，荒谬值整体丢弃——渠道不再
  被每次响应重新武装成永久下线；百炼/智谱的 `reset_ts` 产出同样过合理性校验。
- `server.py`：套餐窗口冷却读取端拒绝超出 45 天窗口上限的重置点。
- `usage.py`：新增永不裁剪的 lifetime totals，`model_usage("total")` 改读累计而非
  按天求和，旧版 usage.json 启动时回填一次；保留期裁剪不再把免费预算 spent0 基线
  重置成满额（预算虚高持续烧穿免费额度）。

## 修复：中危审计修复——持久化加固与流式/进程边界

- usage/keys/maintenance/vendor_quota 落盘统一 fsync + .bak 轮转：usage.json 损坏
  回退旧副本而非静默清零；keys.json 损坏先告警存证再重写，不再被一次写操作清空
  全员 Key。
- usage flush 全程持锁并写盘后才清 dirty：崩溃窗口内不再丢失增量。
- 非流式聚合在循环内捕获 finish_reason：无 choices 事件不再 NameError，多 choice
  各自归位。
- SSE 尾部转换异常兜底：头已发出后以截断错误事件收尾并记 relay_error 审计。
- 粘滞会话绑定持锁读写：晚到的成功回调不再覆盖新绑定。
- freealign 超时整树回收进程（taskkill /T / killpg）：vendor CLI 孙进程不再残留
  烧额度。
- 维护直调空 choices 安全取值：健康渠道不再被误标 dead；HTTPError 读 body 失败
  兜底：保留 429/5xx 的冷却分类。

## 功能：跨协议回传 reasoning_content 为 Anthropic thinking 块

Claude Code 经 `/v1/messages` 调度 GLM 等 OpenAI 渠道时，上游返回的
reasoning_content 在响应转换中被丢弃，思考链路在回程断裂。

- 非流式：reasoning_content 转为前置 thinking 块，附占位签名。
- 流式：新增 thinking 块状态机，thinking_delta 后发 signature_delta 与
  content_block_stop，再开 text/tool_use 块；无 reasoning 时事件序列保持不变。
- 请求方向：显式剥离回放的 thinking/redacted_thinking 块，避免透传给 OpenAI 上游。
- `convert.py` 的 openai→anthropic 流转换增加 body_started 守卫：正文/工具块开过
  之后迟到的 reasoning_content 增量直接丢弃，不再违反 Anthropic「thinking 居首」契约。

## 文档与测试

- 完善接入/用户/密钥指南并补充 thinking 需求文档。
- 新增文档完整性回归测试（厂家章节、总览序号、96 张图片、过期指令、HTML 资源）。

## 发布流水线

- README 版本号同步到 1.1.7。
- 移除遗留调试文件（tests/*.js、list_providers.py）。
- 构建依赖钉版本上界（setuptools/pytest/jsonschema/cryptography/build/twine）。
- Docker 镜像支持 linux/arm64：libstdc++ 按架构通配复制，发布工作流改双平台。

## 升级说明

- 行为变化：只读「精确额度短语」才冻结渠道；荒谬冷却时间戳被丢弃而非永久下线；
  Claude Code 走 OpenAI 渠道时 thinking 链路完整回传。
- 升级后 usage.json 会回填一次 lifetime totals，免费预算基线不重置——此前被预算
  虚高烧穿的免费额度恢复正常。

## 升级方法

| 渠道 | 升级方式 |
|---|---|
| Docker | `docker pull hsliup/facet:1.1.8`（或 `:latest`）后重建容器；数据卷保留 |
| Windows 安装包 | 到 [Releases](https://github.com/hsliuping/Facet/releases) 下载 `Facet-Setup-1.1.8.exe` |
| macOS | `git clone` 后运行 `tools/macos/install.sh`（已装环境重跑即原地升级） |
| pip | `pip install facet-models==1.1.8`（⚠️ PyPI 上另有日期版号更高的旧包 2026.9.1，裸装会解析到旧版，务必锁版本） |
| 源码 | `git pull && pip install -e .` |
