# Facet 1.1.7 Release Notes（模型级冷却与非对话模型过滤）

Facet 1.1.7 修复两个影响日常使用的调度问题：聊天流量反复打到翻译/3D/视频等
非对话模型并反复冷却；大上下文请求被 10 秒首字节窗口误判 502。自 v1.1.6 共 2 个提交。

## 修复：非对话模型反复被选中

厂家目录会列出全部注册 id，`hitem3d`、`doubao-seed-translation` 等工具模型此前
会被聊天自动选路反复调度；上游返回的「该模型不支持此 API」是确定性错误，旧逻辑
却只按瞬时 400 冷却渠道 30 秒，导致每 30 秒重试一次、failover 也持续选中它们。

- **统一过滤**：`is_chat_model` 判定上提到 core（新增 `translation` / `3d` 片段），
  聊天自动选路、同渠道替补、免费额度替补与 Agent 候选统一排除翻译、3D、视频、
  向量等非对话模型，并跳过冷却中的线模型；`embedding` 路由明确豁免，向量请求不受影响。
- **模型级长冷却**：明确的「模型不支持此 API / `model` 参数无效」400/422 按
  `not_found_cooldown_hours`（默认 24 小时）只冷却该线模型，同渠道其他文本模型不受
  牵连；普通瞬时 400 仍为 30 秒短冷却。

## 修复：流式首字节超时 10 秒 → 20 秒

近期 502 多为上游在首字节窗口内未完成建连、响应头或第一块输出——大上下文 prefill、
厂家排队和链路抖动都会触发，并非网络断开。默认 `defaults.first_byte_timeout` 调整为
20 秒；总超时仍 120 秒、首字节后的块间空闲仍 60 秒，可按部署情况在 `router.json` 覆盖。

## 升级说明

- 行为变化：点过名的非对话模型会安静冷却 24 小时而不是每 30 秒刷一次错误；
  请求日志里 `model_api_unsupported` 原因即此机制。
- 若上游确有低于 20 秒就应判死的需求，`defaults.first_byte_timeout` 可调回。

## 升级方法

| 渠道 | 升级方式 |
|---|---|
| Docker | `docker pull hsliup/facet:1.1.7`（或 `:latest`）后重建容器；数据卷保留 |
| Windows 安装包 | 到 [Releases](https://github.com/hsliuping/Facet/releases) 下载 `Facet-Setup-1.1.7.exe` |
| macOS | `git clone` 后运行 `tools/macos/install.sh`（已装环境重跑即原地升级） |
| pip | `pip install facet-models==1.1.7`（⚠️ PyPI 上另有日期版号更高的旧包 2026.9.1，裸装会解析到旧版，务必锁版本） |
| 源码 | `git pull && pip install -e .` |
