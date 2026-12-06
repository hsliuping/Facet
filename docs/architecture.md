# 项目架构与部署拓扑

本文描述 Facet 双项目架构与各部署环境的关系，避免混淆「哪个项目、哪台机器、哪个环境」。

## 两个项目

| 项目 | 性质 | 位置 | 说明 |
|---|---|---|---|
| **facet** | 客户端，开源（本仓库） | `d:\code\Facet`，GitHub `hsliuping/Facet` | 网关本体，可独立部署（Docker / Windows 安装包 / macOS 脚本 / pip） |
| **facet-center** | 服务端，私有（不公开） | 开发机 `D:\code\facet-center`；服务器 `/opt/facet-center` | 中心服务：情报账本采集/渲染/签名、发版管理、客户端更新分发 |

facet 是独立可用的客户端；facet-center 是配套的私有服务端，负责给 facet 分发账本（registry/intel）与发版编排。两者通过 `CENTER_*` 配置与 `/v1/intel.json`、`/admin/release/*` 接口对接。

## 服务器（生产）

- **地址**：`118.89.187.218`（SSH：`ssh ubuntu@118.89.187.218`，~/.ssh/config 已配置）
- **域名**：`https://center.aifacet.cn/`（facet-center 管理后台 + 账本分发入口；旧域名 center.skillgo.cn 并存）
- **部署内容**：facet-center 服务端（systemd 服务，配置 `/etc/facet-center.env`，含 `CENTER_ADMIN_TOKEN`、`CENTER_GITHUB_TOKEN` 等）+ 一套生产 facet 网关
- 账本产物在 `/opt/facet-center/render/`，采集配置在 `/etc/facet-center-collect.env`；服务器直连 GitHub/Docker Hub 不通，外网资源需本机下载后 scp 上传（代理走本机 Xray，白名单分流）

## 本机（开发与测试）

- **开发机**：`d:\code\Facet`（facet 仓库）
- **测试环境**：本地 Docker compose 起一套 facet 网关（容器 `facet-router-1`，`127.0.0.1:8787`，配置 bind mount 在 `./data/`），仅用于本机验证代码改动
- 验证代码改动**不重新构建镜像**：`docker cp src/facet/. <容器>:/usr/local/lib/python3.12/site-packages/facet/` 整包同步后 restart（详见项目记忆）

## 发布链路（全自动，构建在 GitHub Actions）

```
本机开发 → push main
  ├─ tag v*        → publish-image.yml：构建并推送 Docker Hub（hsliup/facet:<ver> + latest）
  └─ 中心后台「发版」→ repository_dispatch(release_publish)
                      → release.yml：构建 wheel + Windows 安装包（windows-latest job）
                        + 渲染签名情报账本 → 全部上传 GitHub Release
门禁：发版前本机跑 tools/release/verify.py --center https://center.aifacet.cn
      --token <CENTER_ADMIN_TOKEN> 上报验证结果，状态「已验证」后后台才放行
部署：服务器 deploy/deploy.sh 从 GitHub Release 拉取产物（经代理），客户端下个同步周期收到更新
```

## 历史踩坑提醒

- SSH 配置里另有其他主机（如 206.119.172.17），**均与本仓库发布链路无关**，facet-center 只在 118.89.187.218
- 本地 Docker 里的 facet 网关是测试环境，改它的配置（`data/router.json`）不影响生产
