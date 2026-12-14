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

默认开发地址为 `http://127.0.0.1:5173`。Vite 将 API 与后台管理请求代理到 `http://127.0.0.1:8000`，可用 `RELYA_API_TARGET` 指向其他后端。准备好本机 Redis 后，从 `backend/` 在独立终端运行 `uv run celery -A relya worker -l info --pool=solo` 与 `uv run celery -A relya beat -l info`。对于不同的 Redis 地址，为两个命令设置相同的 `REDIS_URL`。

分别从 `backend/` 和 `web/` 运行 `uv run pytest` 和 `pnpm build` 进行检查。

浏览器端到端测试使用独立的 Compose 演示数据库。测试会变更其中的合成库存。完成演示账号初始化后，在 `web/` 安装 Chromium，并通过 `RELYA_E2E_URL`、`RELYA_DEMO_USER` 和 `RELYA_DEMO_PASSWORD` 指定测试入口及账号，执行 `pnpm test:e2e`。

```bash
pnpm exec playwright install chromium
```

## 项目资料

- [站端模型与系统边界](docs/architecture.md)
- [MIT 许可证](LICENSE)
