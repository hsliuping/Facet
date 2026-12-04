# Facet 1.1.3 Release Notes（安装包签名与升级通知按部署形态分流）

Facet 1.1.3 是 v1.1.2 的修复版：补上 Windows 安装包的 Ed25519 签名（消息中心「下载安装包」不再报「安装包未通过签名校验」），升级通知按部署形态给出正确的操作指引。自 v1.1.2 起共 1 个提交。

## 升级通知

- **按部署形态分流**：Docker / Windows / macOS / Linux 四种形态的升级方式不同，通知不再一律提示下载安装包——Docker 提示 `docker pull`、macOS 提示重跑安装脚本、Linux 提示 pip 升级、Windows 才给安装包下载按钮。
- **带发布时间戳**：消息卡片显示版本发布时间，便于判断新旧。
- **新版本提醒替换旧版本**：连续发版时消息中心只保留最新一条升级提醒，不再逐条堆积。

## 发布流水线

- **安装包 Ed25519 签名**：CI 构建 Windows 安装包后用账本私钥签名并随 Release 上传 `Facet-Setup-*.exe.sig`；客户端下载前验签，修复 v1.1.2 安装包因缺少签名文件被拒绝下载的问题。
- **幂等发布**：Release 已存在时改为 `--clobber` 补传产物，重跑/补传场景不再失败。

## 界面修正

- **消息页中心设置排版修复**：复选框曾被全局输入框样式拉伸成整行（勾选图标悬在行中央、标签被挤到最右侧）；现改为两列表单布局，勾选项收纳进带边框的分组面板，窄屏自动单列。

## 升级方法

| 渠道 | 升级方式 |
|---|---|
| Docker | `docker pull hsliup/facet:1.1.3`（或 `:latest`）后重建容器；数据卷保留 |
| Windows 安装包 | 消息中心点「下载安装包」（验签通过），或到 [Releases](https://github.com/hsliuping/Facet/releases) 下载 |
| macOS | `git clone` 后运行 `tools/macos/install.sh`（已装环境重跑即原地升级） |
| pip | `pip install -U facet-models==1.1.3` |
| 源码 | `git pull && pip install -e .` |
