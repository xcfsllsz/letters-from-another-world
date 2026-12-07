# 把这份改动同步到公网需要什么

这份文档说明：把本分支「回信上下文」改动发布到公网实例 `https://119.28.133.87/` 需要哪些**权限与配置**，以及发布、验证、回滚的步骤。改动本身只涉及后端 Python 与测试，**不需要新增任何环境变量或依赖**。

## 1. 需要向服务器维护者要什么

| 要什么 | 用途 | 是否必需 |
| --- | --- | --- |
| SSH 登录方式（临时私钥，或临时密码）+ 用户名 + 端口 | 上传代码包、重建容器、看日志 | 必需 |
| 该账号能 `sudo docker compose` | 部署命令本身 | 必需 |
| 部署目录的绝对路径（zip 解压到哪，例如 `/opt/letters`） | 替换代码、保留回滚副本 | 必需 |
| 腾讯云轻量控制台 / 仅 Lighthouse 权限的子账号 | 仅在拿不到 SSH 时用于重置密码、检查 80/443 防火墙 | 备用 |
| GitHub 仓库写权限（PAT 或 deploy key） | 仅当改用 `git pull` 部署；走 zip 包时不需要 | 可选 |

公网 IP 已知（`119.28.133.87`）。HTTPS 由 Certbot 签发的 IP 证书自动续期，**不需要证书私钥**。

## 2. 不需要要、也不许换的东西

- `LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY`：公网已配置并在工作，本次改动不读也不改。重新申请或更换只会扩大故障面。
- `IMAGE_*`（硅基流动生图）、`ZHIHU_ACCESS_SECRET`：同理，已配置，保持不变。
- **`SESSION_SIGNING_SECRET`：绝对不能改。** 它是所有游客凭据的签名密钥（`backend/main.py` 的 `local_signing_key`），一换，所有存档立刻打不开，包括评委正在玩的那局。
- 数据库连接：服务器用 SQLite，数据在 Compose 卷 `world_data` 里，没有连接串或密码需要配置。

## 3. 服务器上应有的运行配置（只核对键名，不要贴在工单里）

`.env` 需要存在且权限 `0600`，键名与本仓库 `.env.example` 一致：

```
LLM_BASE_URL LLM_MODEL LLM_API_KEY
IMAGE_BASE_URL IMAGE_API_KEY IMAGE_MODEL IMAGE_API_STYLE IMAGE_SIZE IMAGE_ART
ZHIHU_ACCESS_SECRET
SESSION_SIGNING_SECRET
DATABASE_PATH=/data/world.db
ALLOWED_ORIGINS=https://119.28.133.87
TICK_SECONDS DECISION_WAIT_HOURS
```

本次改动**没有新增变量**，也没有改数据库结构（`backend/schema.sql` 未变），因此**不需要迁移**。

## 4. 构建与发布

`compose.yaml` 里后端与前端各自构建。**本次只重建 backend**：

```sh
docker compose up -d --build backend --wait
```

原因：`deploy/frontend.Dockerfile` 会在容器里跑 `npm ci && next build`，2 GB 内存的机器有 OOM 风险（`docs/lighthouse.md` 已注明）；本次没有前端改动，不要顺手重建它。

打包方式（在工作站执行）：

```powershell
.venv\Scripts\python scripts/cloudbase_package.py --target lighthouse deploy/letters-lighthouse.zip
```

包内包含 `backend/**`（不含 tests）与 `frontend/**` 源码、Compose 与 Dockerfile；**不含 `.env`**。上传解压到部署目录后执行上面的 `up -d --build backend`。若改用 `git pull`，等价于 `git fetch && git checkout <本分支> && docker compose up -d --build backend`。

## 5. 发布前备份（必须）

```sh
docker run --rm \
  -v letters-from-another-world_world_data:/data:ro \
  -v /root:/backup alpine \
  tar czf /backup/world_data-$(date +%F-%H%M).tar.gz -C /data .
cp -a /opt/letters /opt/letters.prev-$(date +%F-%H%M)
```

`world_data` 里同时有 SQLite 存档、照片和本地签名密钥；`docker compose down -v` 会删卷，任何情况下都不要用。

## 6. 发布后验证

1. `curl --fail http://127.0.0.1:3000/api/health` → `{"ok":true,"model_configured":true,"database":"sqlite"}`；
2. 打开公网页面新建一局，等角色来信提出一个问题（例如「你觉得老王会不会知道传送门的事？」），只回三个字（例如「知道的吧」）；
3. 期望：回信**先接住这个问题**，不再出现「那条热榜我看过了」这种把频道消息当成自己经历的回答；
4. 观察台里 `chat_messages` 的 `message_kind='zhihu_context'` 仍然存在，只是不再进入角色语气；
5. 若回信仍是模板句，说明 `LLM_*` 没生效（`model_configured` 会是 `false`），先查 `.env` 与容器环境变量，不要回滚代码。

## 7. 回滚

```sh
cd /opt/letters.prev-<时间戳> && docker compose up -d --build backend
```

或回到旧提交后重建。数据卷不受影响；本次改动不写新表、不改旧字段，回滚后旧代码可以直接读现有存档。

## 8. 本次改动的内容

| 文件 | 变化 |
| --- | --- |
| `backend/service.py` | 频道消息（`zhihu_context`）不再进入 `recent_letters` / `avoid_openings` / 问句判断；回信 prompt 新增 `replying_to`、`answer_first`、`channel_news`；短回复不再被压成一句；`temperature` 1.05 → 0.85；固定文案增加「先直接回应」；对方只写几个字时禁止无来由附和（`is_terse` / `AGREEMENT_ECHO`） |
| `backend/executor.py` | 记忆从「最新 8 条」改为相关度 / 重要度 / 新近度加权检索（`rank_memories`，纯标准库，无新依赖）；`next_chapter` 只切换章节状态，不再写固定问句 |
| `backend/main.py` | `/chapter/continue` 改走 `WorldService.begin_chapter` |
| `backend/tests/test_letter_context.py` | 7 项新测试：频道消息不混入角色语气、短回复必须正常长度、记忆优先取相关且重要的、章节开场不再问「上次说到哪里」、模型写的开场问句会被裁掉、短消息不被附和、正常消息不被误伤 |
| `frontend/public/kanshan/official-still.jpg` | 补上官方刘看山素材，头像不再显示占位框 |

章节开场现在是：模型可用时由模型写一句「此刻在哪、打算做什么」，并强制去掉结尾问句；模型不可用时退化为「第 N 章开始了。我还在<地点>。」——**任何情况下都不会再问「上次说到哪里来着」**。

对方只写几个字（如「又可能」）时：模型会先判断这是不是在回答上一句，对不上就请对方补一句；即使模型写出了「你说的那个也可能」这类附和，也会被后处理整封替换成「你这条我没看明白，是想说什么？」。

`python -m pytest -q backend/tests` 现在为 **26 passed, 3 skipped**（3 项跳过的是需要 PostgreSQL 的用例）。

## 9. 还没做、因此仍可能出现的

- 没有用真实模型跑过改前/改后对比：本次只保证 prompt 结构与上下文正确，**文字质量仍取决于 `LLM_MODEL`**；
- 前端仍把 `zhihu_context` 渲染成角色气泡，只靠后端不让它进角色语气；要彻底分开需要前端配合；
- 反思/滚动摘要（把一章压成几条「我最近在意的事」）未实现，长会话仍可能出现话题漂移；
- 没有把「是否接得上上一句」做成自动评分，回归仍靠人工与这 3 项结构断言。
