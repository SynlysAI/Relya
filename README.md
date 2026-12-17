# Relya

Relya 是站端物料管理系统（Station Material Management）。操作员可以查看工站、储位与交接缓存，处理站内出入库、盘点差异、人工确认和异常，并按条码追溯作业。演示环境使用模拟控制器与合成物料数据。

## 容器启动

需要 Docker Engine 和 Docker Compose。复制环境变量模板，为 `POSTGRES_PASSWORD` 和 `DJANGO_SECRET_KEY` 分别填写随机值。可以用 `openssl rand -hex 32` 生成每个值。

```bash
cp .env.example .env
docker compose up -d --build --wait
docker compose ps -a
```

浏览器打开 `http://127.0.0.1:3310`。首次启动会运行数据库迁移，待 API 就绪后 Caddy 才开始提供 Web 入口。执行以下命令创建演示数据和操作员账号。

```bash
read -rsp '演示操作员密码: ' RELYA_DEMO_PASSWORD
printf '\n'
export RELYA_DEMO_PASSWORD
docker compose exec -e RELYA_DEMO_PASSWORD api python manage.py seed_demo --username operator
unset RELYA_DEMO_PASSWORD
```

使用 `operator` 和刚设置的密码登录。需要后台管理时，可执行 `docker compose exec api python manage.py createsuperuser` 后访问 `/admin/`。

## 功能概览

| 页面 | 可办理的工作 |
| --- | --- |
| 站端总览 | 查看库位容量、设备状态、待办和作业进度。按角色执行暂停、恢复、停止派发和初始化。 |
| 库位与库存 | 在库位图和表格中查位置、占用和条码，核对独立交接缓存，按权限停用或解禁库位。 |
| 入库与退回 | 扫码并选择交接位和目标库位，收到搬运结果后确认入库或退回。 |
| 出库 | 筛选领用单与任务，逐件核对条码及来源位，只提交通过预检的条码，随后确认取板或终止交接。 |
| 盘点 | 发起即时盘点、复核逐位差异，以及查看定时计划的上次触发结果和关联作业。 |
| 告警与记录 | 处置待办与告警，查询审计和同步回执，按条码追溯作业。 |

## 界面与交互

连接状态条展示设备连通、运行状态、活动作业、同步模式和最后一次成功刷新的时间。站点状态请求失败或超过 10 秒未成功更新时，工作台显示重试入口并暂停写操作。首次加载保留导航与骨架，成功后的短提示不抢焦点。页面切换、状态脉冲和数值变化遵循系统的减少动效设置。

![Relya 站端总览，展示设备控制、库位指标与开放待办](docs/assets/screens/dashboard.png)

<details>
<summary>库位图与出库候选清单</summary>

![库位图的五类库位状态与所选库位详情](docs/assets/screens/storage.png)

![出库页面按条码显示来源库位、可出库数量和阻断原因](docs/assets/screens/outbound.png)

</details>

## 使用 Plane 账号

正式工作台可使用 Plane 邮箱和密码登录。先在 Relya 的 `.env` 设置以下变量，再执行 `docker compose up -d --build --wait`。同时确认目标 Plane 实例允许密码登录。

| 变量 | 设置 |
| --- | --- |
| `RELYA_AUTH_MODE` | `plane` |
| `PLANE_AUTH_BASE_URL` | Relya 后端可访问的 Plane HTTPS 源地址，填写域名和端口即可 |
| `PLANE_DEPLOYMENT_ID` | 为该 Plane 实例指定的稳定标识，例如 `openeva-production` |

Relya 通过 HTTPS 提供服务时，启用 `DJANGO_SECURE_COOKIES=1`。如果 TLS 在可信反向代理终止，同时设置 `DJANGO_BEHIND_PROXY=1`，并按入口域名配置 `DJANGO_ALLOWED_HOSTS` 和 `DJANGO_CSRF_TRUSTED_ORIGINS`。

1. 操作员先在工作台使用 Plane 邮箱和密码登录，系统会创建身份记录。首次登录后站点列表为空。
2. 管理员从另一个浏览器会话进入 `/admin/`，在 **Plane 身份**里用邮箱或用户 UUID 查找对应的本地用户，再在 **Memberships** 中为该用户分配站点和角色。
3. 操作员刷新工作台即可访问获授权的站点。已有本地操作员切换到 Plane 后需重新分配成员资格，历史作业和审计归属保留。

Relya 会话最长 24 小时，退出只结束 Relya 会话。Plane 停用账号会阻止下次登录。需要立即撤销 Relya 访问时，在后台停用对应的本地用户。更改 Plane 地址时应保留同一实例的部署标识，接入其他实例时应使用新的标识。

本地演示使用默认的 `RELYA_AUTH_MODE=local`。设置 `DJANGO_DEBUG=1` 后，开发环境也可用 HTTP 连接回环地址上的 Plane 实例。

## 对接 Plane 物料接口

站端事实按 `plane-material.v1` 投递到 Plane，默认使用模拟接收端。正式环境在 `.env` 设置以下变量，并在 `/admin/` 为站点填写 Plane 站端与库位标识、为条码登记批次绑定；未绑定的条码不会猜测批次，事件保留待核对。契约取舍见 [M3 契约冻结记录](docs/m3-plane-material-contract.md)。

| 变量 | 设置 |
| --- | --- |
| `RELYA_MATERIAL_SINK` | `plane` |
| `PLANE_MATERIAL_BASE_URL` | Relya 后端可访问的 Plane HTTPS 源地址 |
| `PLANE_MATERIAL_WORKSPACE` | 工作区 slug |
| `PLANE_MATERIAL_TOKEN` | 按工作区签发的站端集成凭据 |

## 容器运维

健康检查和日志查询可以直接在项目目录运行。

```bash
curl --fail http://127.0.0.1:3310/api/v1/health
docker compose logs migrate api worker beat web
```

`RELYA_WEB_PORT` 更改对外端口，`RELYA_LISTEN_ADDR` 更改监听地址。默认 Web 入口只监听本机，PostgreSQL 和 Redis 仅在 Compose 网络可达。`docker compose down` 停止服务并保留数据卷。`docker compose down -v` 会同时删除 PostgreSQL 与 Redis 数据。

## 本地开发

需要 Python 3.12 至 3.14、uv、Node.js 22.22 及以上与 pnpm 11.10.0。后端默认使用本地 SQLite。完整演示推荐使用容器，站端作业推进需要 Redis、Worker 和 Beat。

```bash
cd backend
uv sync --frozen
uv run python manage.py migrate
uv run python manage.py seed_demo
uv run python manage.py createsuperuser
DJANGO_DEBUG=1 uv run python manage.py runserver 127.0.0.1:8000
```

新终端启动 Web 开发服务器。

```bash
cd web
pnpm install --frozen-lockfile
pnpm dev
```

开发和预览默认使用 `http://127.0.0.1:5173`，Vite 启用了 `strictPort`。如需另选端口，可运行 `pnpm dev --port 5175`。Vite 将 API 与后台管理请求代理到 `http://127.0.0.1:8000`，可用 `RELYA_API_TARGET` 指向其他后端。代理改写请求的 `Host` 时，把浏览器实际访问的源地址加入后端的 `DJANGO_CSRF_TRUSTED_ORIGINS`，例如 `http://127.0.0.1:5175`。

准备好本机 Redis 后，从 `backend/` 在独立终端运行 `uv run celery -A relya worker -l info --pool=solo` 与 `uv run celery -A relya beat -l info`。对于不同的 Redis 地址，为两个命令设置相同的 `REDIS_URL`。

分别从 `backend/` 和 `web/` 运行 `uv run pytest` 和 `pnpm build` 进行检查。

浏览器端到端测试使用独立的 Compose 演示数据库。测试会变更其中的合成库存。完成演示账号初始化后，在 `web/` 安装 Chromium，并通过 `RELYA_E2E_URL`、`RELYA_DEMO_USER` 和 `RELYA_DEMO_PASSWORD` 指定测试入口及账号，执行 `pnpm test:e2e`。完整用例所需的查看员、第二站点和库存数据见 [操作台精修验收记录](docs/white-41-ui-polish-acceptance.md#复现方式)。

```bash
pnpm exec playwright install chromium
```

## 项目资料

- [站端模型与系统边界](docs/architecture.md)
- [WHITE-41 站端物料作业 PRD](docs/white-41-station-material-prd.md)
- [站端操作台 UI 与可视化规格](docs/white-41-station-ui-spec.md)
- [WHITE-41 分阶段开发计划](docs/white-41-development-plan.md)
- [0.8.0 操作台精修验收记录](docs/white-41-ui-polish-acceptance.md)
- [MIT 许可证](LICENSE)
