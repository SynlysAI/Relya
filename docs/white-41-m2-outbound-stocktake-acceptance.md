# WHITE-41 M2 出库在途终止与盘点逐行复核验收记录

验收日期为 2026 年 12 月 15 日，基线为 `develop` 上的 Relya 0.4.0（`e51752a`）。使用独立 PostgreSQL 16 和 Compose 演示站，设备搬运、断线和上游回执使用仓库现有的 Celery 业务模拟器，Beat 每 2 秒推进一次。对应 RLY-05、RLY-06，FR-OUT-09/12，FR-INV-03/04/05/08，TC-09/10/11/12 与 UI-04、UI-05，另回归 TC-01、TC-04、TC-05、M1 和入库退回。

| 场景 | 验收结果 |
| --- | --- |
| 逐件在途 | 开始出库后首次推进只派发第一件：预留交接位，该行进入「搬运中」，来源位仍有料。下一次推进登记到达时间，行进入「待取板」并生成一条取板待办。多次推进仍只有一条待办。 |
| 软暂停 | 派发后暂停站点，在途件仍登记到达并可确认取走，生成唯一 `OUT`；待搬运件在恢复前不派发，恢复后才搬运。 |
| 终止待取板 | 两件出库，第一件到达交接位后终止交接：第一件已终止，最后已知位置为交接位，板料留在交接位；第二件待搬运被终止，板料留在来源位。已取走的行和 `OUT` 保留，取板待办关闭为「已终止」，未取件没有 `OUT`。 |
| 终止在途 | 派发后、到达前终止：来源位和交接位都标为待核对，行记录最后已知来源位并显示「位置待核对」，生成位置核对待办。盘点核实两处后才关闭待办。 |
| 设备断线与超时 | 在途或待取板时模拟离线：作业失败，相关位置待核对，告警 `HANDOFF_UNCERTAIN`，取板待办关闭为「已中断」并打开位置核对待办。恢复在线后不重复搬运。作业超时走同一中断路径。 |
| 控制与告警 | 停止派发和告警终止都走终止交接路径。已派发的出库作业不能用「取消任务」，服务端要求终止交接并核对位置。 |
| 盘点逐行复核 | 注入缺失、多出和读取失败三类差异。先只选缺失行按实盘调整：该位清空并解除待核对，范围预留和其余差异保留。相同决策重复提交只有一条审计和一条 `ADJUST`；更改已复核行返回 `ALREADY_REVIEWED`。读取失败行不能按实盘调整，可重读为空位后离开差异表。最后一批提交后作业完成并释放预留，选区盘点不生成全站快照。 |
| 条码唯一 | 先把 A1 改为仍记录在 A2 的条码，整批被拒绝 `DUPLICATE_BARCODE` 且不写入；把 A2 清空与 A1 调整一并提交则成功。互换条码先清空再写入，不触发站内唯一约束。 |
| 权限 | 操作员可终止交接但不能复核差异，复核员可复核但不能终止，查看员两者均返回 403 且页面不显示入口。终止交接按幂等键重放返回首次结果。 |
| 回归 | 原 M1 库位图、缓存批量调整、品牌与分辨率用例，入库退回、软暂停取板和退回来源用例通过。 |

## 接口与迁移

- 作业行增加 `arrived_at`。投影里的 `last_known` 由服务端按到达事实给出：设备回报到达后是交接位，否则是来源位；`unknown` 表示该位置待核对。出库行状态依次为 `pending`、`running`、`awaiting_confirmation`、`completed`，终止或中断后为 `cancelled` 或 `failed`。
- 新增 `outbound.terminate`（操作员）：逐件保留最后已知位置，在途件标为待核对并生成位置核对待办，关闭取板待办，记录原因。`job.cancel` 对出库只允许尚未派发的作业。
- 新增 `stocktake.review`（复核员）：`decisions` 为逐行的 `apply` 或 `keep` 及原因，返回 `reviewed`、`failed` 和 `remaining`。同批调整先整体校验站内条码唯一再写入；全部差异决定后才释放预留并形成快照。`stocktake.approve` 保留为「全部未决差异按实盘调整」的兼容入口。
- `stocktake.observe` 增加 `read_failed`，复核阶段允许对读取失败且未决策的行重读。
- 新增 `Todo` 模型，按 `(line, kind)` 唯一：`pickup` 在到达时创建、确认取走或终止时关闭；`review` 在位置不明时创建、盘点核实来源位和交接位后关闭。站点投影增加 `todos`，同步事件增加 `job_id` 和 `line_id`，`OUT` 事实携带 `job_id` 与 `line_id`。
- `0007_outbound_handoff_review` 只新增字段和表，不改写既有记录。

## 复现

后端在 `backend/` 设置独立 PostgreSQL 的 `DATABASE_URL` 与 `DJANGO_SECRET_KEY`，执行 `uv run pytest`、`uv run ruff check .`、`uv run python manage.py makemigrations --check --dry-run` 和 `uv run python manage.py spectacular --validate --fail-on-warn`。

浏览器验收使用空的独立 Compose 项目 `relya-white41-m2b`（`RELYA_WEB_PORT=3314`）和本地登录模式。按照 [本地开发](../README.md#本地开发) 构建并启动，设置 `RELYA_DEMO_PASSWORD`，执行以下命令初始化测试数据。

```bash
docker compose -p relya-white41-m2b exec -T -e RELYA_DEMO_PASSWORD api python manage.py seed_demo --username operator
docker compose -p relya-white41-m2b exec -T -e RELYA_DEMO_PASSWORD api python manage.py seed_demo --username m2-viewer --role viewer
docker compose -p relya-white41-m2b exec -T api python manage.py shell <<'PY'
from django.contrib.auth import get_user_model
from station.models import Intent, Membership, Station

demo = Station.objects.get(slug="demo")
demo.slots.filter(code="BUFFER-02").update(barcode="M1-BUFFER-FIXTURE")
legacy = Station.objects.create(slug="legacy", name="旧库位验收站")
legacy.slots.create(code="LEGACY-01", zone="A", cabinet="A", kind="storage")
operator = get_user_model().objects.get(username="operator")
Membership.objects.create(station=legacy, user=operator, role="viewer")
Station.objects.create(slug="restricted", name="无访问权限站")
Intent.objects.create(reference="OUT-E2E-TERM", station=demo, barcodes=["E2E-TERM-1", "E2E-TERM-2"])
for code, barcode in (("C-01", "E2E-TERM-1"), ("C-02", "E2E-TERM-2"), ("J-02", "E2E-INV-A")):
    demo.slots.filter(code=code).update(barcode=barcode)
PY
```

在 `web/` 执行 `pnpm build` 和 `pnpm test:e2e`，测试入口由 `RELYA_E2E_URL` 指定，设置 `RELYA_E2E_SECOND_STATION=legacy` 和 `RELYA_E2E_VIEWER=m2-viewer`。出库终止与盘点复核用例排在 M1 用例之后，会占用交接位并改写 C、J 分区的合成库存，再次整套运行时使用新的演示数据库。

PostgreSQL 42 项与 Playwright Chromium 14 项通过，静态检查、迁移一致性检查、OpenAPI 校验及前端生产构建通过。真实设备回报、Plane 出库记账与快照对账仍由后续契约和实机验收覆盖。
