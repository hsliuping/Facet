# Facet 1.1.5 Release Notes（安装包瘦身：DSH 按需安装）

Facet 1.1.5 把 Windows 安装包从 190 MB 瘦身到 ~35 MB，并修复安装包夹带 npm 构建垃圾的问题。DSH 客户端改为控制台一键按需安装。自 v1.1.4 共 1 个主题提交。

## 安装包瘦身（190 MB → ~35 MB）

- **不再捆绑 node + @deepseek-ai/dsh**：原安装包 98% 体积是 DSH 客户端及其依赖（node 102 MB + dsh 729 MB），且多数用户不用 DSH。现在控制台「DSH 验证」卡未安装时主按钮变「安装 DSH」，点击后网关后台下载（npmmirror 主源 + nodejs.org 兜底，node 36 MB）→ 解压 → npm 安装，进度实时显示；完成自动翻回「启动 DSH」。
- **构建垃圾清理**：npm 安装会在 `node_modules/@deepseek-ai/` 下留下 `.dsh-*` 临时工作副本（实测 746 MB 纯重复），曾被完整打进安装包。构建脚本现主动清理，Inno 打包再加 `Excludes` 双保险。
- **手册 PNG 无损压缩**：三份手册 96 张截图拷入安装包时 PIL optimize 重存，66 MB → 44 MB，浏览体验不变。
- **离线兜底**：安装机无法联网时，手动下载 node zip 放到 `data\dsh-node.zip` 再点「安装 DSH」即可（含 zip 前缀自适应与 zip-slip 防护）。
- macOS 安装脚本同步移除 DSH 捆绑（升级用户已有捆绑保留可用）；Docker 镜像维持预装不变。
- **只使用 Facet 自有运行时**：DSH 检测不再搜索系统 PATH、`%APPDATA%\npm` 等全局位置，避免复用旧版/不明版本；node 与 dsh 一律安装到 Facet 安装目录（`runtime\Lib`）。点「启动 DSH」时若发现缺失，会自动下载安装，完成后自动启动，无需先点「安装 DSH」。容器镜像仍使用镜像内预装版本。
- **下载代理自适应**：读取 `HTTPS_PROXY`、Windows 系统代理及 PAC 中的 `PROXY` 配置，失败时轮换候选并回退直连；npm 安装复用同一代理。修复 PAC 环境下 Python 直连导致 DNS 失败/假 404 的问题。
- 版本常量对齐：`dsh.py` 按需安装使用 node **22.23.5**（原 24.22.3 不存在导致 404），DSH 为 0.2.2-rc.1；Docker 继续使用 node:22 系列预装。

## 升级说明

- 旧版升级到 1.1.5 后，如果之前已用「启动 DSH」，捆绑的 node + dsh 仍在其安装目录里，行为不变。
- 全新安装想用 DSH：控制台点「安装 DSH」等几分钟即装好。
- 不用 DSH 的用户直接受益：下载快 5 倍、装得快、磁盘占用小。

## 升级方法

| 渠道 | 升级方式 |
|---|---|
| Docker | `docker pull hsliup/facet:1.1.5`（或 `:latest`）后重建容器；数据卷保留 |
| Windows 安装包 | 到 [Releases](https://github.com/hsliuping/Facet/releases) 下载 `Facet-Setup-1.1.5.exe` |
| macOS | `git clone` 后运行 `tools/macos/install.sh`（已装环境重跑即原地升级） |
| pip | `pip install facet-models==1.1.5`（⚠️ PyPI 上另有日期版号更高的旧包 2026.9.1，裸装会解析到旧版，务必锁版本） |
| 源码 | `git pull && pip install -e .` |
