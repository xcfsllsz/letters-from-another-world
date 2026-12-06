# 香港轻量服务器部署

使用 Ubuntu 24.04、Docker Compose 与 Nginx。只有 Nginx 对外提供 HTTP 和 HTTPS。Next.js 在主机的 `127.0.0.1:3000` 提供前端和同源 API，FastAPI 在 Compose 内运行一个 worker，SQLite、照片和本地签名密钥保存在 `world_data` 卷。

## 部署应用

在工作站执行：

```powershell
.venv\Scripts\python scripts/cloudbase_package.py --target lighthouse deploy/letters-lighthouse.zip
```

在服务器解压到固定目录，使用具有 `0600` 权限的 `.env`，根据 `.env.example` 配置模型、图片和知乎服务。留空 `DATABASE_URL` 和 `ZHIHU_CLI_PATH`，容器会使用 SQLite 和镜像自带的 Linux CLI。`ALLOWED_ORIGINS` 设置为最终 HTTPS 地址。建议首轮公开联调将模型和图片的每日全局调用额度设为 120 和 12，再按实际消耗调整。

```sh
docker compose up -d --build --wait
curl --fail http://127.0.0.1:3000/api/health
```

本地健康接口须返回 `database: sqlite`。如果从 2 GB 服务器构建前端遇到内存不足，可以在工作站构建对应架构的镜像，再通过 SSH 上传并导入。

## 配置 HTTPS

在腾讯云防火墙允许 TCP 80 和 443，SSH 限制为维护者来源。安装 Nginx 和 Certbot 5.4 或以上。首次签发前，先以仅包含模板中 80 端口 `server` 的临时配置提供 `/var/www/letters-acme`，确认验证路径可从公网访问。将 `IP` 设置为本实例的固定公网 IPv4，再签发证书。

```sh
sudo certbot certonly --webroot --webroot-path /var/www/letters-acme \
  --ip-address "$IP" --preferred-profile shortlived --cert-name "$IP"
```

将 `deploy/letters.nginx.conf` 中的 `LETTERS_HOST` 替换为该 IP，安装到 Nginx 站点配置目录。执行 `sudo nginx -t` 后重载。启用 Certbot 的续期定时器，将 `systemctl reload nginx` 配为签发或续期成功后的部署钩子，并测试续期。使用域名时改用对应的 DNS A 记录和域名证书。IP 证书有效期为 160 小时。 [Let's Encrypt 配置说明](https://letsencrypt.org/2026/03/11/shorter-certs-certbot)

## 验收与备份

- 通过内地手机网络从 HTTPS 创建游客存档，测试聊天、关页后角色继续行动，以及用原游客凭据在服务重启后恢复存档。
- 在知乎草稿预览验证体验链接。正式发布时使用已经验收的固定地址。
- 使用 SQLite 在线备份把 `world.db` 的一致性快照写到单独位置，并将照片和签名密钥副本保存在受控的独立位置。保留 Compose 卷和现有存档时可执行 `docker compose restart` 或升级镜像，避免使用会移除卷的 `docker compose down -v`。 [SQLite 在线备份](https://sqlite.org/backup.html)
