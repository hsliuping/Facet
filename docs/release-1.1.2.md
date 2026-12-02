# Facet 1.1.2 Release Notes（快速添加、视觉数据闸与 macOS 安装增强）

Facet 1.1.2 聚焦**接入效率与跨平台体验**：不预置厂家也能秒建自定义渠道，带图请求零配置自动放行，macOS 一键安装补齐 DSH 捆绑。自 v1.1.1 起共 6 个提交。

## 渠道快速添加

- **自定义渠道秒建**：厂家与计费模式同时留空即视为自定义渠道——只填 base_url、API Key 和模型名（渠道名可选）即可保存，不再强制从预置厂家中选择，任意 OpenAI 兼容端点即插即用。
- 厂家留空但选了计费模式时仍给出提示，防止误配置。

## 视觉能力：数据驱动，零配置放行

- **注册表数据直通视觉闸**：带图请求的渠道筛选改为三层优先级——人工配置标注 > 模型注册表模态数据 > 实拍验证兜底。qwen3.7-flash、qwen3.8-omni-flash 等已收录模型带图请求**无需任何配置**即可路由，不再因能力库未验证而 503。
- 此前表现为「模型明明在渠道里、控制台测试也正常，带图却报无可用渠道」的问题就此根治。

## 控制台与网络可靠性

- **拉取模型列表自动重试**：控制台添加渠道拉取上游模型名时，连接/超时类瞬时错误自动重试 3 次（Docker Desktop VM 到国内厂家偶发 TLS 握手丢包的场景实测有效）；401/404 等确定性错误不重试，后台巡检保持单次。

## macOS 安装增强

- **一键安装捆绑 DSH**：`tools/macos/install.sh` 现自带 portable node 与 @deepseek-ai/dsh（版本与 Windows 安装器对齐），Mac 用户装完控制台「启动 DSH」开箱即用；下载失败只警告不阻塞网关安装，重跑脚本可补装。
- GitHub Actions macos arm64 真机冒烟覆盖两条安装路径的 DSH 断言。

## 升级方法

| 渠道 | 升级方式 |
|---|---|
| Docker | `docker pull hsliup/facet:1.1.2`（或 `:latest`）后重建容器；数据卷保留 |
| Windows 安装包 | 到 [Releases](https://github.com/hsliuping/Facet/releases) 下载（构建机产出后补传） |
| macOS | `git clone` 后运行 `tools/macos/install.sh`（已装环境重跑即原地升级） |
| pip | `pip install facet-models==1.1.2` |
| 源码 | `git pull && pip install -e .` |
