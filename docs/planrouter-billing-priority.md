# PlanRouter：显式模型名的计费优先路由

状态：已实现并部署（2026-11-14；同日到期比值排序与控制台徽标为同日增强；2026-12-06 增加「真实余量 + auto 链参与 + 后台调度」的套餐烧量，见 §7.1）。本文记录设计动机、判定规则与实现位置，避免后续遗忘。

## 1. 背景与目标

用户需求原话要点：

> 「我们指定某一个模型的时候，比如 deepseek_flash 和 glm5.3-flash，系统是怎么选择上游的渠道和模型的……
> 优先使用包月的模型，优先使用包月快到期的。比如 deepseek 这个模型在多个厂家渠道都有，就要优先按到期时间越少的优先调用包月套餐类型的上级渠道当中模型，按量的模型优先级最低。」

改造前 `StateStore.pick` 只有这些排序依据：route 链序 → priority → 同优先级轮转（`_rotate_tier`）→
粘性会话置顶 → 稳定性评分（坏渠道沉底）→ 冷却 / 限速 / 禁用过滤。
**完全没有「包月还是按量」「套餐何时到期」的概念**，因此同一个模型在多个厂家出现时，
可能先打到按量付费渠道，白花现金，而包月额度到月底作废。

目标：同一个模型名被多个渠道提供时，按「先用会过期的、再用免费的、最后用花钱的」排序候选。

用户确认的两条决策：

1. 免费层排在**包月之后、按量之前**（不是最优先）。
2. **（初版决策）** 只在显式指定模型名（exact 匹配）时生效；调用 `facet-auto` /
   `facet-free` 等内部别名时保持原链内调度逻辑。2026-12-06 起这条被放宽：auto/fallback
   链在有真实套餐余量数据时也参与计费排序，见 §7.1。

## 2. 生效范围

`resolve_model()` 的 `decision.mode` 决定走哪条排序路径：

| 请求模型名形态 | mode | 是否计费排序 |
|---|---|---|
| 命中某启用渠道 `models` 的显式键（如 `deepseek-v4.1-flash`、`glm-5.3-flash`；不带 `X-Route` 头时扫**全部启用渠道**，带 `X-Route` 头时只扫该链） | `exact` | **是** |
| `facet-auto` / `facet-cheap` / `facet-free` / `facet-agent` / `auto:` / `facet:` 前缀 | `auto` / 内部调度 | **有条件**：`drain_auto_alias`（默认开）且候选中存在「到期前 `drain_window_days`（默认 14 天）窗口内、带真实余量」的套餐渠道时，仅这些临期渠道提到链首，其余保持链序轮换；窗口外/无数据保持链序（见 §7.1） |
| 未匹配任何显式键 | **拒绝（400）**——`fallback_unknown` 默认 `false`；老配置显式开启后才走内部调度 | 走内部调度时与 auto 共用同一 drain 门控 |

注意：只有**显式键**算 exact；靠通配符（`*`）映射出来的模型不属于 exact，仍按原逻辑。

## 3. 计费画像：每个渠道一个 rank

`App._refresh_billing_ranks()` 遍历 `config.channels`，为每个渠道算出一个排序键：

| rank 元组 | 含义 | 组内顺序 |
|---|---|---|
| `(0, 到期时间戳, -burn)` | 包月套餐，且有明确到期日 | 到期日**升序**，最快到期的先调用；同日到期按 burn 比值**降序**（剩得多的先调用） |
| `(1, 0.0, 0.0)` | 包月套餐，但没有到期日 | 保持链序 |
| `(2, 0.0, 0.0)` | 免费层渠道（`channel.tier == "free"`） | 保持链序 |
| `(3, 0.0, 0.0)` | 按量付费（payg）或未知 | 保持链序，最低 |

**模型级细化（2026-11-24 起）**：非包月渠道额外为每个显式 wire 生成
`"渠道名|wire"` 键，档位按 `model_tier`（模型级 `tiers` 覆盖 > 渠道级 tier，
OpenRouter 仅 `:free` 后缀算免费）判定。这样同一个聚合渠道可以「`:free` 模型
在免费组、收费模型在按量组」——请求收费模型时不会再抢在真正的免费渠道前面。
`_billing_order` 先查 pair 键，回退渠道级键（包月渠道只留渠道级键：套餐窗口
约束全渠道模型，无细化可言）。渠道级键保留，供控制台渠道卡片徽标使用。

### 3.1 数据来源与判定

- **是否包月**：`channel.business_line or channel.mode` ∈ {`coding`, `agent`}；
  或者任一**未过期**的套餐订阅通过 `channels` 字段关联到该渠道（匹配 `channel_ref(channel)`
  或 `channel.name`）——手工在订阅页登记过的渠道即使 `mode` 写的是 payg，也算包月。
- **到期时间**：所有关联且未过期的订阅中，取 `expires_at`（`YYYY-MM-DD`）的**最小值**转 epoch。
  任一关联订阅过期即跳过，不影响「包月」判定（只是失去到期日）。
- **burn 比值**（同日到期 tiebreak，`server._burn_ratio`）：
  `剩余额度比例 / 剩余天数`，其中剩余额度比例 = `(quota_limit - quota_used) / quota_limit`
  （截断到 [0,1]，quota_limit 缺失或非法记 0）。到期日按 0 天算 1。两个包月渠道同一天到期时，
  **剩余越多的越先调用**——它是「不用完就作废」风险最大的那个；没有额度记账的渠道记 0，
  退化为链序。rank 第三位存的是 `-burn`，升序排序即 burn 降序。
- **免费层**：`channel.tier == "free"`。放在 `(2, …)`，即免费额度优先于按量付费，
  但让位于「反正也会作废」的包月套餐。
- `expires_at` 解析失败/为空时，渠道降为 `(1, 0.0, 0.0)`（仍是包月，只是没有截止时间）。

### 3.2 为什么这样排

- 包月是沉没成本：不用也照扣月费，快到期就应先耗尽，边际成本为 0。
- 免费层虽有额度但可续/可换，作废损失小于包月套餐的现金损失。
- 按量是唯一按 token 产生现金流的形式，排最后。

## 4. 实现结构

| 位置 | 内容 |
|---|---|
| [core.py](../src/facet/gateway/core.py) `StateStore.__init__` | 新增 `billing_ranks: dict[str, tuple[int, float, float]]`，键为渠道 name 及 `"渠道名\|wire"` 模型级键，初值空 |
| [server.py](../src/facet/gateway/server.py) `_burn_ratio()` | 单条订阅的「剩余额度比例 / 剩余天数」，同日到期 tiebreak 用 |
| [server.py](../src/facet/gateway/server.py) `App._refresh_billing_ranks()` | 读订阅与渠道配置，**整体替换** `store.billing_ranks`（快照式，无锁撕裂） |
| [server.py](../src/facet/gateway/server.py) 调用点 | `App.__init__`（启动）、`_swap()`（配置热重载）、`save_subscriptions()`、`renew_subscription()` |
| [server.py](../src/facet/gateway/server.py) `ui_state()` | 每渠道附 `billing: {group, expiry, burn}` 供控制台渲染徽标 |
| [app.js](../src/facet/gateway/static/app.js) `billingBadge()` | 渠道卡片徽标：`包月·YYYY-MM-DD（剩约N%）` / `包月·未登记到期` / `免费档` / `按量`，tooltip 解释排序规则 |
| [core.py](../src/facet/gateway/core.py) `StateStore.pick()` | `decision.mode == "exact" and exact` → `_billing_order()`；其余路径沿用 `_by_score` / `_weighted_order` |
| [core.py](../src/facet/gateway/core.py) `_billing_order()` | 实际排序：粘性置顶 → 健康/坏对分离 → 按 rank 稳定排序 |

### 4.1 `_billing_order` 细节

1. 候选对 `< 2` 直接返回，不做无谓排序。
2. sticky 会话渠道（若已在首位）保持钉在第一位，其余参与排序。
3. 按稳定性分数 `<= DEMOTE_SCORE` 拆成健康组与坏组：坏组永远排在健康组之后
   （已知坏的渠道不该因为包月就优先踩坑），坏组内部按分数降序、再按 rank。
4. 健康组按 `billing_ranks` 升序（到期日 → burn 比值）；Python `sort` 稳定，
   因此同 rank 的渠道保持控制台链序。
5. 未登记在 map 里的渠道默认 `(3, 0.0, 0.0)`，与新渠道/临时渠道的安全默认一致。

排序**只重排候选**，不改变池子：route 链、冷却、限速、禁用、订阅过期停用、
目录缺模型软跳过等前置过滤全部照旧生效。

### 4.2 与既有策略的关系

- `lb: weighted` 只影响非 exact 路径；exact 请求统一走计费排序（避免两套排序叠加语义不清）。
- `exact` 候选全部冷却/不可用时，pick 直接返回空候选：503 响应的 `channel_status`
  列出每个同名渠道的状态，**不再回退到链内其他渠道的 auto 模型**——指定了模型名
  的请求不会被偷换成别的模型。
- 计费画像在**请求路径之外**刷新，转发请求时只读内存 dict，不产生文件 IO。

## 5. 边界与已知取舍

- **到期时间只到天粒度**（订阅记录是 `YYYY-MM-DD`）；同一天到期的渠道用 burn 比值分先后，
  比值也相同（都没记账）时保持链序。
- **多订阅关联**取最早到期日；一个渠道挂多条订阅时不累加额度。同日到期的多条订阅取 burn 比值更高的一条。
- **包月无到期日**的渠道（如 `opencodego免费`，`business_line=coding` 但未在订阅页登记）排
  `(1, 0.0, 0.0)`，位于有日期包月之后、免费层之前——符合「它是包月」的事实，只是不知道该何时催续费。
- **剩余额度数据源（2026-12-06 起）**：优先读厂家管理面套餐窗口的真实余量（由
  `PlanDrainRunner` 后台刷新到 TTL 缓存，调度路径只读缓存、不打厂家接口）；厂家数据
  缺失时才回退订阅页手工记账（`quota_limit` / `quota_used`）；两者皆无记 0，同日
  tiebreak 退化为链序。跨到期日排序也已纳入（drain 值 = 剩余率 ÷ 剩余天数），不再纯按
  到期时间。剩余率取**瓶颈窗口**（月/周/5 小时/日中剩余最小者，见 §7.2）；任一窗口耗尽
  即主动冷却到该窗口 reset。额度真正耗尽的渠道另有既有的 429 / 配额冷却机制兜底。
- **跨链候选（2026-11-24 起）**：不带 `X-Route` 时候选是全部映射了该名字的启用
  渠道（按 router.json 配置顺序进入排序），路由链不再是 exact 匹配的门槛；带
  `X-Route` 头时尊重调用方，仍只在指定链内排序。

## 6. 验证

单元测试 [tests/test_planrouter_billing.py](../tests/test_planrouter_billing.py)：

| 用例 | 断言 |
|---|---|
| `test_exact_request_drains_soonest_plan_first` | 到期升序：快到期的包月 → 晚到期包月 → 无日期包月 → 免费 → 按量 |
| `test_expired_subscription_leaves_plan_undated` | 订阅过期后渠道降为 `(1, 0.0, 0.0)`，不再参与到期排序 |
| `test_linked_subscription_marks_channel_monthly` | payg 渠道挂上订阅后 rank 变为 0 且排到最前 |
| `test_auto_alias_keeps_chain_order` | 无余量数据时 `auto` 保持控制台链序，计费排序不介入（向后兼容锚点） |
| `test_free_tier_beats_payg_but_not_plans` | 免费层在按量之前、包月之后 |
| `test_same_expiry_fuller_plan_drains_first` | 同日到期的两个包月，记账剩余多者（burn 比值高）排前 |
| `test_ui_state_exposes_billing` | `ui_state()` 每渠道带 `billing {group, expiry, burn}` |

烧量调度（2026-12-06，同文件 `PlanWindowRemainingTests` / `DrainOrderTests` / `PlanDrainRunnerTests`）：

| 用例 | 断言 |
|---|---|
| `test_percent_only_window_inverts_to_remaining` / `test_absolute_window_remaining` | `_plan_window_remaining` 反向换算与绝对窗口 |
| `test_monthly_window_preferred` / `test_fallback_to_latest_reset_window` | 窗口选择优先级 |
| `test_clamp_bounds` | percent>100、used>quota、quota=0、空 windows 边界 |
| `test_detail_distinguishes_unknown_from_exhausted` | 区分「未知」与「真实 0%」 |
| `test_auto_drains_urgent_plan_first` | 有真实余量时 auto 把最紧急套餐提到链首 |
| `test_auto_without_plan_data_keeps_chain_order` | 无快照链序不变 |
| `test_zero_remaining_no_activate` / `test_expired_not_drained` | 烧尽/过期不激活 drain |
| `test_fetch_error_fallback` / `test_sticky_channel_still_pinned_under_drain` / `test_free_alias_unaffected_under_drain` / `test_drain_auto_alias_switch_off` | 失败回退、粘滞钉首、免费豁免、开关关闭 |
| `test_constructor_refreshes_billing_with_loaded_subscriptions` | 启动期计费排序（依赖修复后的初始化顺序） |

容器实测（2026-11-14，`facet-router-1`）：

```
glm-5.3-flash      → 火山引擎codingplan0241(12-10) → 火山引擎agentplan6198(12-13) → opencodego(12-14)
deepseek-v4.1-flash→ 火山引擎codingplan0241 → 火山引擎agentplan6198 → opencodego → 百炼免费
facet-auto         → 无余量数据时保持原链序；2026-12-06 起有真实套餐余量时
                     借用计费排序（如 codingplan0241 最紧急则提到链首）
```

## 7. 已落地的演进与后续可选方向

已落地（2026-11-14 增强）：

- 同日到期 tiebreak：`_burn_ratio`（剩余额度比例 / 剩余天数），剩得多的先调用。
- 控制台渠道卡片计费徽标（`billingBadge`）+ `ui_state` 暴露 `billing` 字段。

已落地（2026-12-06 增强，见 §7.1）：

- 剩余额度参与**跨**到期日排序（drain 值 = 剩余率 ÷ 剩余天数），不再纯按到期时间。
- auto/fallback 链在有真实余量数据时参与计费排序（`drain_auto_alias` 可关）。

### 7.1 套餐到期前自动烧量（2026-12-06）

背景：用户有三个付费套餐即将到期且余量未用完，希望网关优先把流量打到「剩余量 ÷ 剩余
天数」比值最大的渠道自动烧完，到期后恢复常态。原有计费排序有两个缺口：手工记账
`quota_limit` / `quota_used` 全为 null（`_burn_ratio` 恒 0），且 auto 别名明确绕过
`_billing_order`。

实现要点：

- **数据源**：厂家管理面套餐窗口。绝对窗口 `(quota-used)/quota`；percent 型窗口
  `(100-percent)/100`（percent 是已用百分比，已实测确认方向）。窗口优先 monthly，无则取
  `reset_ts` 最晚者；clamp [0,1]。`_plan_window_remaining_detail` 区分「未知」与「真实 0%」。
- **零网络调度**：`App._peek_vendor_plan` 只读窥视 TTL 缓存（`inline=False`，无快照返回 None，
  不内联 fetch）；`PlanDrainRunner`（`ScheduledTask`，首延迟 90 秒）每 `plan_drain_hours`
  （默认 1 小时，0 关闭）后台 `refresh_plan_drain()` → `plan_for()` 预热缓存。控制台订阅页
  与 429 冷却路径也顺带预热。
- **门控**：auto/fallback 链仅在 `drain_auto_alias`（默认开）且 `_drain_active`（候选与
  `drain_ranks` 相交，即存在真实 >0 余量）时才借用 `_billing_order`；无数据完全保持链序
  （向后兼容，`test_auto_alias_keeps_chain_order` 仍绿）。exact 路径不受开关影响，始终排序。
- **临期窗口**：`drain_ranks` 只收录到期日落在 `defaults.drain_window_days`（默认 **14 天**，
  `0` = 不设窗口、恢复旧的全量账单排序）内的套餐（`App._in_drain_window`，已过期不放行）。
  auto 路径给 `_billing_order` 传 `urgent_names=set(drain_ranks)`：窗口内套餐按账单 rank 提权，
  其余候选拿同一中性键，稳定排序严格保留链序+同级轮换起点——远期套餐不会提前数周钉住链首。
  exact 路径传 `urgent_names=None`，维持全量 billing 排序。
- **自然收尾**：订阅过期后 `_refresh_billing_ranks` 跳过 + `block_expired_channels` 封锁 +
  drain_ranks 无该渠道 → 自动恢复常态。烧尽的窗口（真实 0%）退出 drain；`_plan_reset_cooldown`
  主调用点算出冷却后追加一次 `_refresh_billing_ranks` 立即让烧尽的渠道退出优先。
- **启动安全**：`App.__init__` 首次 `_refresh_billing_ranks()` 移到 `_load_vendor_quota()`
  之后——原位置会在 `plan_entries` / `_plan_lock` 初始化前经 `_peek_vendor_plan()` 访问它们，
  带套餐凭据的配置启动即 AttributeError。

### 7.2 多窗口瓶颈与主动冷却（2026-12-19）

背景：厂家套餐同时有月/周/5 小时（或日）多级窗口。2026-12-19 前烧量只读 monthly 窗口，
出现「月额度还剩约 20%，但周限额已烧满」的 agentplan 仍被提权选中、请求撞 429 后才被动
冷却的情况。

实现要点：

- **瓶颈窗口**：`_plan_windows_detail` 提取所有窗口的 `(剩余率, level, reset_ts)`；
  `_plan_effective_remaining` 取剩余率最小的窗口作为真实可用量——最紧的窗口决定此刻
  还能用掉多少，不会再拿月度余量给实际已不可用的套餐提权。`_refresh_billing_ranks`
  的 burn 改用瓶颈窗口；瓶颈为 0 时自然退出 `drain_ranks`。控制台徽标/订阅页仍按
  monthly 优先展示（`_plan_window_remaining_detail` 语义不变）。
- **主动冷却**：`_refresh_billing_ranks` 发现某窗口剩余率归零且 `reset_ts` 在可信范围内
  时，直接把渠道 `cooldown_until` 延长到最晚的耗尽窗口 reset（reason
  `plan_<window>_exhausted`，只延长不缩短），auto/exact 链在 reset 前都不会再选中它；
  reset 后窗口重填、冷却自然到期。`_plan_reset_cooldown` 复用同一 `_plan_exhausted_cooldown`。
- 测试：`test_effective_remaining_and_exhausted_cooldown_helpers`、
  `test_bottleneck_window_blocks_drain_and_cools_channel`、
  `test_bottleneck_burn_uses_tightest_window`。

### 7.3 各厂家套餐窗口口径一览（2026-12-19）

瓶颈算法与厂家无关：`windows[]` 里每个窗口只要带 `level` +（`quota`/`used` 或 `percent`）+ 可选 `reset_ts`（epoch 秒）就会自动参与瓶颈判定与耗尽冷却。下面是各家快照的实际形态，加新厂家或厂家改接口时对照：

| 厂家 / 套餐 | 采集函数 | 窗口 level | 数据形态 | reset 语义 |
|---|---|---|---|---|
| 火山方舟 Agent Plan（agent） | `ark_quota.fetch_agent_plan` | `five_hour` / `daily` / `weekly` / `monthly`（`GetAFPUsage`） | 绝对 `quota`/`used`，附换算 `percent`；已超用按 0 | 各窗口独立 `ResetTimestamp`（epoch 秒），-1 = 无重置计划 |
| 火山方舟 Coding Plan（coding） | `ark_quota.fetch_coding_plan` | `session` / `weekly` / `monthly`（`GetCodingPlanUsage`） | 仅 `percent`（已用百分比） | `ResetTimestamp`（epoch 秒，-1 = 无） |
| 阿里云百炼 Token Plan | `bailian_quota.fetch_token_plan`（`bl usage token-plan`） | `five_hour` / `daily` / `weekly` / `monthly` | 仅 `percent`（已用百分比） | `per{N}{Unit}ResetTime` |
| 腾讯混元 Token Plan | `hunyuan_quota.fetch_token_plan`（`DescribeTokenPlanPersonalPackage`） | 目前**只有** `monthly`（`TotalUsed`/`TotalCredits` 累计口径） | 绝对 `quota`/`used` + `percent` | 无窗口级 reset；周期信息（`CycleCredits`/`CurrentCycle`/`RemainCycles`）只进 summary。管理面若后续给出周 / 5 小时窗口，按同样结构补 level 即可被瓶颈算法自动识别 |
| OpenCode Go | `opencode_quota.fetch_go_plan` | `five_hour`（`rolling`）/ `weekly` / `monthly` | 仅 `percent`，附 `status`（ok/throttled…） | ISO-8601 `resetsAt` |
| 智谱 Coding Plan | `zhipu_quota.fetch_coding_plan` | `daily` / `weekly` / `monthly` | 绝对 `quota`/`used` + `percent` | `resetTime`（通常毫秒，经 `sane_reset_ts` 归一为秒） |
| MiniMax Token Plan | `minimax_quota._fetch_token_plan` | `five_hour` / `weekly`（`model_remains[0]`） | `percent`（已用）+ 可选 `used`/`quota`；`status 3` = 不限额（无剩余数据，不参与瓶颈） | `end_time` / `weekly_end_time`（毫秒→秒） |
| 智谱 BigModel（按量）/ 腾讯云钱包 / 百炼余额 / 方舟按量 | 各 `fetch_balance` | 无 `windows`（只有 summary） | — | — |

注意事项：

- **绝对窗口与 percent 窗口并存时**（方舟 Agent），`quota>0` 优先按绝对口径算，percent 仅作展示与兜底；`_plan_window_remaining_at` 的判定顺序即此。
- **reset 缺失/为 -1 的窗口**：能退出 drain（剩余 0 即瓶颈 0），但**不会**触发主动冷却（没有可信的重置点），只能靠既有 429 冷却兜底。
- **不限额窗口**（MiniMax `status 3`）不携带剩余数据，不参与瓶颈，也不应被误判为耗尽。
- percent 是**已用**百分比（方舟 Coding / 百炼 / OpenCode Go / MiniMax 一致），剩余 = `(100-percent)/100`，实测确认过方向，别再反向。

后续可选：

- 订阅页 UI 增加「计费优先级」列，让用户直接看到排序依据。
- 支持渠道级手工覆盖 rank（例如强制某渠道最优先）。
- Claude Code 内置名（`claude-sonnet-5` 等）的显式映射，让辅助调用可控可观测。
