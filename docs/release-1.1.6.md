# Facet 1.1.6 Release Notes（烧量调度、effort 转发与火山 Coding 套餐修复）

Facet 1.1.6 让网关在「套餐快到期」时自动把流量优先打到最可能作废的额度上，把
Claude Code / Codex 的思考档位真正透传到国产上游，并修复了火山 Coding 套餐模型
清单残缺导致一批渠道被目录校验误挡的问题。自 v1.1.5 共 12 个提交。

## 套餐到期前自动烧量

挂了订阅、且绑定了厂家套餐窗口的渠道（火山 Agent/Coding 套餐、OpenCode Go、智谱、
百炼等），按「剩余量 ÷ 剩余天数」动态排序：最可能浪费的套餐优先承接流量，窗口烧尽
或订阅到期后自动退出，无需人工干预。

- **真实余量取代手工记账**：排序读取厂家管理面返回的套餐窗口余量，绝对窗口按
  `(quota-used)/quota`、只有百分比的窗口按 `(100-percent)/100`（火山 Coding Plan、
  OpenCode Go 给的是「已用百分比」，需反向换算）；厂家数据缺失时才回退订阅页手工
  记账的额度。
- **显式模型名与 auto/fallback 链都参与**：点名模型请求始终走计费优先；`facet-auto`
  这类内部别名在候选中存在真实余量数据时也借用同一排序（`defaults.drain_auto_alias`
  可关，关掉即回到纯链序）。
- **调度路径零网络**：后台 `PlanDrainRunner` 每 `defaults.plan_drain_hours`（默认
  1 小时，0 关闭）拉一次厂家余量写入缓存，转发请求只读内存缓存，不在请求路径上打
  厂家接口。

## 会话粘滞默认关闭

`sticky_minutes` 默认改为 **0**：每个请求独立参与轮换与烧量排序，负载均衡优先。此前
活跃长会话会被 30 分钟续期式粘滞永久钉死在一个渠道上，使免费额度的轮换保护和套餐
烧量全部失效。

- 需要 prompt 缓存亲和时显式配置 `"sticky_minutes": 30` 之类正值；此时为**绝对过期不
  续期**——窗口结束会话重新参与调度，换渠道则重新起算窗口。
- 实测无粘滞时缓存命中率仍有 70%~80%，为多出的十几个百分点锁死调度并不划算。

## effort 档位跨协议转发

Claude Code 的 `output_config.effort` 与 Codex 的 `reasoning.effort`，在跨协议转发到
openai 协议渠道时映射为上游 `reasoning_effort` 参数（DeepSeek / GLM 等国产上游的思考
档位由此生效）；`xhigh` / `max` 降档为 `high` 保证注入值在所有 OpenAI 兼容上游合法。

- 默认关闭，`defaults.forward_reasoning_effort: true` 开启；开启后仍要求模型 registry
  判定该模型支持思考才注入，渠道可用 `"reasoning_effort": true / false` 强制开关。
- 思考开/关（thinking）参数各上游形态差异大，不做映射；显式关思考的请求会抑制注入。
- 审计日志 `requests.jsonl` 记录原始 effort 档位；控制台全局设置卡片提供开关。

## 火山 Coding 套餐模型清单修复

Coding 套餐渠道的上游 `/models` 只回一个别名，导致其精选清单长期残缺（一度只有
2 项），fallback 请求被目录软校验误挡、无法进入该渠道。

- 内置注册表 `volcengine/coding` 清单补齐到 16 个可用模型（含 `glm-5.3-flash`）。
- 新增识别并清除「套餐/地域实例标识」（如 `coding-plan_cn-beijing_personal`）——
  这类从控制台 URL 抠出来的 slug 不是模型，此前污染了清单。
- 拉取套餐模型时保留渠道已配置的映射，上游返回再简略也不会把能用的路由挤掉。

## 维护：新增模型改审核采纳

自动维护刷新厂家/套餐模型清单时，**新增候选不再直接写入注册表或订阅**，而是生成待
审核建议，由运维在控制台逐项采纳；确认下架与明确的污染项仍可自动清理。

- 理由：厂家文档和 `/models` 经常只暴露别名或部分表格，「不在响应里」不等于「退出了
  套餐」，自动删除会误伤可用模型。
- 定时刷新不再对候选发起 chat 探测（省 token），手动刷新才探测并把结果作为审核证据。
- 采纳接口按 `kind` 分流：厂家模式、订阅清单、渠道映射三类各自写入并持久化。

## 控制台：多渠道重复声明改为热备提示

渠道页的配置体检此前把「同一模型被多个启用渠道声明」报成配置冲突。实际这是多供应商
热备（按链序首选、失败或冷却自动接管），属可用性优势。现改为独立的中性横幅
「多渠道热备已启用」，可关闭，本次会话不再打扰；配置体检只保留真正要处理的密钥问题。

## 余量口径统一

渠道卡片计费徽标与「套餐订阅」表统一显示「剩 N%」，取自同一个余量窗口（优先 monthly），
不再用「burn × 到期天数」反推；区分「余量未知」与「真实 0%」，没有可用数据时不臆造 0%。
Agent 套餐窗口补 `percent` 字段，与 Coding 套餐口径一致。

## 其他

- 构建：Dockerfile / CI 基础镜像回归官方名（本地走 daemon registry-mirrors、CI 直连），
  compose 不再主动 pull 基础镜像，`.dockerignore` 排除整个 `/data`。
- registry 数据：models.dev 同步到 2026-12-05。
- 全量回归 1595 passed + 192 subtests。

## 升级说明

- 行为变化提醒：升级后**会话粘滞默认关闭**，auto/fallback 流量会更均匀地在渠道间轮换。
  若想保留原来的缓存亲和，在 `router.json` 的 `defaults` 里加 `"sticky_minutes": 30`。
- 想用烧量调度：确认套餐订阅已绑定渠道、且填了到期日；火山/智谱等需要在账号里存有
  厂家管理面凭据才能读到真实余量。
- 想用 effort 转发：`defaults.forward_reasoning_effort` 设 `true`（或在全局设置卡片开启）。

## 升级方法

| 渠道 | 升级方式 |
|---|---|
| Docker | `docker pull hsliup/facet:1.1.6`（或 `:latest`）后重建容器；数据卷保留 |
| Windows 安装包 | 到 [Releases](https://github.com/hsliuping/Facet/releases) 下载 `Facet-Setup-1.1.6.exe` |
| macOS | `git clone` 后运行 `tools/macos/install.sh`（已装环境重跑即原地升级） |
| pip | `pip install facet-models==1.1.6`（⚠️ PyPI 上另有日期版号更高的旧包 2026.9.1，裸装会解析到旧版，务必锁版本） |
| 源码 | `git pull && pip install -e .` |
