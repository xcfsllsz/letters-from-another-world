# CloudBase 部署与验收

《异界来信》通过一个 CloudBase 云托管服务交付 Next.js 和 FastAPI。Next.js 对外监听 8080，并把同源 `/api` 转发到容器内部的 FastAPI。后端保持一个 worker。将云托管实例数固定在 1，给角色调度器保留常驻运行环境。

## 云端配置

- 当前 `DATABASE_URL` 部署方式需要支持 TCP 直连的 PostgreSQL 环境。CloudBase 体验版默认提供的共享实例只支持 SDK 和 HTTPS 网关，控制台不会提供内网地址。该环境需要对应的网关后端才能持久保存存档。[CloudBase PostgreSQL 实例形态](https://docs.cloudbase.net/ai/cloudbase-ai-toolkit/mcp-tools)
- 创建或选择支持 PostgreSQL 连接的 CloudBase 环境。FastAPI 使用 PostgreSQL 协议连接控制台提供的数据库连线，连接信息写入服务端 `DATABASE_URL`。应用默认创建并使用独立的 `letters` schema。[CloudBase PostgreSQL 连接说明](https://docs.cloudbase.net/database/postgresql/connecting-to-postgresql)
- 服务端设置强随机值 `SESSION_SIGNING_SECRET` 并跨版本保留。按 `.env.example` 配置所需的 DeepSeek、知乎及生图变量。数据库连接串和服务密钥均通过云托管环境变量注入。
- 使用云托管「本地代码部署」上传 `deploy/letters-cloudbase.zip`。归档根目录已包含 Dockerfile，服务端口设为 8080，最小和最大实例数都设为 1。健康检查可访问 `/api/health`，响应应包含 `"database":"postgresql"`。[云托管部署方式](https://docs.cloudbase.net/run/deploy/deploy/introduce) · [云托管服务开发说明](https://cloud.tencent.com/document/product/1243/53551)
- 默认 HTTPS 域名适用于评审访问测试，初次打开会有访问提示。使用移动网络完成一次真实访问验收。[默认域名说明](https://docs.cloudbase.net/service/alias)

## 本地兼容与部署包

开发时沿用 SQLite WAL。云端显式设置 `DATABASE_URL` 后切换到 PostgreSQL。会话、任务、图片与消息存储在同一持久化数据库中，图片通过原有登录校验后读取。

```powershell
.venv\Scripts\python -m pytest -q backend/tests
.venv\Scripts\python scripts/cloudbase_package.py deploy/letters-cloudbase.zip
```

测试 PostgreSQL 路径时，设置 `LETTERS_TEST_POSTGRES_URL` 指向测试数据库。测试为每一用例创建独立 schema，结束时清理对应 schema。

默认评审环境从空存档启动。确需复制旧存档时，先取得 SQLite 一致性快照和对应 `photos` 目录，再将 `DATABASE_URL` 指向目标并运行 `python -m backend.migrate_postgres <snapshot>`。迁移保留主键、事件、存档及照片，跳过不了缺失的关联照片。导入工具要求目标 schema 为空，重跑会拒绝覆盖。已有会话凭据要继续有效时，需在云端通过密钥配置沿用其原签名密钥。

## 发布验收

1. 通过公网前端创建新存档，并用另一个游客凭据验证隔离。
2. 触发图书馆求助，关闭网页。到期后重开，核对真实的超时结算、角色来信、世界时间与事件序号。
3. 重启云托管实例，核对原存档归属、事件、图片及后续调度。
4. 检查公网默认域名或已绑定域名在桌面和手机网络均能走完核心路径。
