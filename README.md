# 异界来信

你创造世界与人物，角色照着那里的规则生活。你可以写信提供建议，关闭网页后，后端仍会推进角色的世界。

公网体验：<https://119.28.133.87/>（腾讯云香港轻量服务器，HTTPS，部署说明见 [轻量服务器](docs/lighthouse.md) 与 [CloudBase](docs/cloudbase.md)）。

## 本地运行

从仓库根目录安装后端依赖并启动 FastAPI。Windows 使用以下命令。

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r backend/requirements.txt
.venv\Scripts\python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

在另一个终端启动 Next.js，然后访问 [本地接收台](http://localhost:3000)。

```powershell
npm --prefix frontend ci
npm --prefix frontend run dev
```

快速体验可一键开启刘看山或修仙预设。首次创建后，角色通常每 60 秒自主行动一次。收到求助时，用户可以回复或等待角色自行决定。「演示：跳过 3 小时」用于演示虚拟时间，使用同一套执行器和裁定规则。技术观察台展示只读规则检查、实际已提交的裁定及两者各自的证据。

## 配置和部署

- 用 `.env.example` 对照配置本地 `.env`，公网部署时将密钥放在托管平台的服务端配置中。
- 设置 `LLM_BASE_URL`、`LLM_MODEL` 和模型服务所需的 `LLM_API_KEY`，启用模型创世与角色决策。未配置时两个预设仍可运行，角色采用规则决策，创世回退预览需明确确认。
- 设置 `IMAGE_BASE_URL`、`IMAGE_MODEL` 及服务所需的 `IMAGE_API_KEY`，启用事件照片。默认按 OpenAI 兼容的 `/images/generations` 取 `b64_json`；用硅基流动时设 `IMAGE_API_STYLE=siliconflow`，它会按 `image_size` 请求并直接返回图片 URL，后端立刻下载存到 `data/photos`，不依赖 URL 的一小时有效期。`IMAGE_ART` 选画风，默认 `anime`（日式动画电影场景原画），可切 `photo`（实拍）。`IMAGE_TIMEOUT_SECONDS` 默认 45 秒，生图在后台队列里跑，不阻塞世界推进。
- 公网部署使用支持常驻服务和持久化磁盘的主机。容器方案使用 `docker compose up -d --build`，SQLite 的 `world_data` 卷保存存档。由主机上的 HTTPS 反向代理连接本机的 `3000` 端口。后端只启动一个调度进程。
- 如分开部署前后端，将前端构建时的 `BACKEND_ORIGIN` 指向实际 FastAPI 地址。前端统一使用同源 `/api`，后端密钥留在服务端。
- CloudBase 部署使用单容器和托管 PostgreSQL，见 [CloudBase 部署与验收](docs/cloudbase.md)。

## 验证

```powershell
.venv\Scripts\python -m pytest -q backend/tests
.venv\Scripts\python -m backend.dsl
npm --prefix frontend run build
```

配置真实模型后，`.venv\Scripts\python -m backend.creation_probe --repeat 5` 抽样重跑三个题材的真实创世并覆盖 `docs/evidence/deepseek-creation.json`，`.venv\Scripts\python -m backend.experiment --repeat 3` 重跑 A/B/C 对照实验。浏览器测试与本地演示录制脚本在 `scripts/`。设置 `PLAYWRIGHT_MODULE` 指向已安装的 `playwright-core`，设置 `CHROME_PATH` 指向 Chrome，再运行 `node scripts/browser_smoke.mjs`。录像另外需要 `DEMO_PYTHON` 和 FFmpeg。

- [产品说明](docs/product_plan.md)
- [测试和验收记录](docs/test_results.md)
- [冻结规格](s3_v1_1.md) · [增量补遗](s3_v1_1_patch.md) · [外部接入附录](patch.md)

## 外部接入

### 安装 `zhihu-cli` Skill

可将以下指令直接发给 Codex。

```text
请下载最新版本并安装 zhihu-cli skill ，完成初始化配置，我授予网络连接权限
https://developer-cdn.zhihu.com/zhihu-cli/releases/stable/skill/zhihu-cli-skill.zip
```

### 申请并配置 Access Secret

登录知乎数据开放平台，在「个人中心」新建 `Access Secret`。`Access Secret` 用于数据接口鉴权，`OAuth AppKey` 用于知乎第三方登录。[知乎数据开放平台](https://developer.zhihu.com/) · [知乎 OAuth 接入文档](https://developer.zhihu.com/docs?key=zhihu_oauth_integrated)

更新本地 `zhihu-cli` 配置时使用以下指令模板。

```text
我的zhihu-cli 秘钥(数据开放平台)如下，请更新配置：{填写你的真实秘钥}
```

### 密钥安全

项目后端必须从本地 `.env` 加载的环境变量中读取 `Access Secret`。真实密钥不得硬编码到源代码中。将 `.env` 排除出版本控制，确保 `.env` 和真实密钥都不会提交到公开 GitHub 仓库。

### 项目使用的三个接口能力

| 接口能力 | 项目用途 |
| --- | --- |
| [知乎搜索](https://developer.zhihu.com/docs?key=zhihu_search) | 为「知乎脑洞创世」检索相关问题、回答和文章。 |
| [知乎热榜](https://developer.zhihu.com/docs?key=hot_list) / 问题发现 | 从热榜或问题推荐中获取问题，作为「异界奇遇」的事件源。 |
| [知乎直答](https://developer.zhihu.com/docs?key=zhida) | 将零散回答浓缩为背景摘要，再把摘要传给 DSL 创世编译器。 |

Linux 容器通过官方发布清单安装 CLI。改用本机的 CLI 时可设置 `ZHIHU_CLI_PATH`。后端搜索与直答结果只作为创世资料，热榜标题和链接只作为来信内容。

## 赛事素材

刘看山图像由知乎提供。请从 [赛事官网](https://hackathon-s3.event.zhihu.com/) 获取官方素材包，按活动授权使用。将静态图放入 frontend/public/kanshan/official-still.jpg 后可显示角色形象。
