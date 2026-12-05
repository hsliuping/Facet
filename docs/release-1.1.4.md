# Facet 1.1.4 Release Notes（跨协议回退与 pip 渠道恢复）

Facet 1.1.4 让 anthropic 入口吃到整个 openai 渠道池，并恢复 PyPI 安装渠道。自 v1.1.3 共 8 个提交。

## 跨协议回退

- **anthropic 入口调度 openai 渠道池**：Claude Code 只讲 anthropic 协议，而渠道池以 openai 协议为主，此前本协议候选全空时直接 503。现在 `defaults.cross_protocol_fallback`（默认开）会改用另一协议的同名路由链再选一次，转换（请求/响应/流式/工具调用）在渠道边界由转换层现场完成。
- **exact 请求绝不降级**：只有另一协议也精确映射同名模型才回退，绝不落到另一条链的 auto 模型。
- **回退与直选同一套过滤**：免费额度、付费预算、目录、视觉过滤两条路径完全一致。
- **可观测**：审计新增 `cross_protocol` 字段，响应头 `X-Routed-Cross-Protocol` 标记回退，503 报错注明已尝试跨协议。
- Claude Code `tool_result` 内图片块（截图场景）转为紧随的 user 消息，`tool` 消息 content 归一为字符串。

## pip 渠道恢复（1.1.x 断档修复）

- **release.yml 新增 PyPI 上传**：wheel 与 GitHub Release 同源同版本发布，`pip install facet-models==1.1.4` 起真实可用（此前 PyPI 停在 1.0.4，1.1.x 只能走 Releases 手动装 whl）。
- PyPI 项目页新增 Documentation / Repository / Changelog 三个链接入口。
- README 安装表与「pip 装完的三步」按新口径重写；版本号三处（pyproject / facet / facet.gateway）统一到 1.1.4（gateway 停留在 1.1.0 的欠账一并补齐）。

## 界面修正

- 消息页中心设置排版修复：复选框曾被全局输入框样式拉伸成整行；现改为两列表单面板，窄屏自动单列。
- 控制台静态资源缓存版本升至 20261205-01。

## 发布流水线（1.1.3 补发记录）

- Docker `:1.1.3` 于 2026-12-04 补发（v1.1.3 tag 推送未触发 publish-image，Docker Hub 曾停在 1.1.2）；本机与生产容器均已切至正式镜像。

## 升级方法

| 渠道 | 升级方式 |
|---|---|
| Docker | `docker pull hsliup/facet:1.1.4`（或 `:latest`）后重建容器；数据卷保留 |
| Windows 安装包 | 消息中心点「下载安装包」（验签通过），或到 [Releases](https://github.com/hsliuping/Facet/releases) 下载 `Facet-Setup-1.1.4.exe` |
| macOS | `git clone` 后运行 `tools/macos/install.sh`（已装环境重跑即原地升级） |
| pip | `pip install facet-models==1.1.4`（⚠️ PyPI 上另有日期版号更高的旧包 2026.9.1，裸装会解析到旧版，务必锁版本） |
| 源码 | `git pull && pip install -e .` |
