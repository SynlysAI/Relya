# WHITE-41 操作台精修验收

Relya 0.8.0 在独立的 `relya-ui-polish` Compose 项目验收。入口为 `http://127.0.0.1:3315`，使用本地登录、模拟控制器、模拟同步接收端和合成物料。

## 功能与验证

| 范围 | 验收结果 |
| --- | --- |
| 视觉与动效 | Chromium 在 1920×1080、1440×900、1366×768 和 390×860 核对六个工作台页面。三个桌面尺寸按 125% 与 150% 缩放后的等效 CSS 视口检查宽度。灰度库位图依靠五种符号区分空闲、占用、预留、停用与待核对。 |
| 状态条与过期保护 | 可见时每 2.5 秒轮询，切回标签页时主动刷新。请求失败或距上次成功达到 10 秒后暂停写入，成功重试后恢复。首屏挂起有骨架，首屏错误有重试。 |
| 控制与反馈 | 停止确认显示当前站点和三类受影响件数，取消后仍可继续操作。控制成功提供可关闭的状态提示。浏览器检查减少动效偏好和登录 CSRF 错误文案。 |
| 待办与作业 | 沿用服务端按优先级和创建时间排序的待办，进行中作业展示进度和最近变更。 |
| 出库预检 | 逐件按当前领用单和来源位预检，显示受阻原因。混合清单仅提交可出库项，失败时保留输入。响应丢失可重试同一载荷与幂等键。出库任务和领用意图分别筛选。 |
| 定时盘点 | 记录已启动、遇忙延期与失败。延期保留原到期时间并在后续轮询重试，每次连续延期写一条审计。启动结果可定位关联作业，重载保留选择。 |

## 接口与迁移

- `GET /api/v1/health` 增加 `version` 与 `checks.database.status`。数据库成功时返回 HTTP 200，失败时返回 HTTP 503，沿用原有 `status` 字段。
- `GET /api/v1/stations/{slug}/state` 增加 `jobs[].updated_at` 和 `schedules[].last_attempt_at`、`last_result`、`last_detail`、`last_job_id`。作业时间取创建、设备到达、盘点观测和复核中最晚的已有时间。关联计划的作业超出最近历史窗口后仍可定位。
- `station.0010_schedule_run_result` 为既有计划添加最近触发时间、结果、原因和可空作业关联。升级后未触发过的计划显示空结果，现有范围与下次运行时间保留。

## 复现方式

在独立数据库上运行后端验证。设置 `DATABASE_URL` 和 `DJANGO_SECRET_KEY` 后，从 `backend/` 执行以下命令。

~~~bash
uv run --frozen ruff check .
uv run --frozen python manage.py makemigrations --check --dry-run
uv run --frozen python manage.py spectacular --validate --fail-on-warn --file /tmp/relya-openapi.yaml
uv run --frozen pytest
~~~

浏览器测试从空的 Compose 演示数据库开始。按照 README 的 [容器启动](../README.md#容器启动) 配置环境变量，将 Compose 项目设为 `relya-ui-polish`，并设置 `RELYA_WEB_PORT=3315`、`RELYA_LISTEN_ADDR=127.0.0.1`、`RELYA_AUTH_MODE=local` 和 `RELYA_MATERIAL_SINK=simulated`。沿用 [M2 出库与盘点验收](white-41-m2-outbound-stocktake-acceptance.md#复现) 的账号与数据，并补充 [记录页验收](white-41-m2-records-todos-acceptance.md#复现) 中的领用意图和库存。执行这些命令时使用本次 Compose 项目名。

从 `web/` 执行以下命令，沿用初始化账号时的 `RELYA_DEMO_PASSWORD`。

~~~bash
pnpm build
pnpm exec playwright install chromium
RELYA_E2E_URL=http://127.0.0.1:3315 RELYA_DEMO_USER=operator \
  RELYA_E2E_VIEWER=m2-viewer RELYA_E2E_SECOND_STATION=legacy pnpm test:e2e
~~~

PostgreSQL 64 项与 Playwright Chromium 26 项通过。Ruff、迁移一致性、OpenAPI 校验、前端生产构建及容器健康检查均通过。三张 1440×900 截图见 [README](../README.md#界面与交互)。

Plane 正式环境记账、SpecLabOS 裁决、DeviceGateway 命令链和物理设备验收继续由 M3 跨系统联调及 M4 覆盖。
