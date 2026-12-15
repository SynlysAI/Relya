# WHITE-41 M2 入库与退回验收记录

验收日期为 2026 年 12 月 14 日，基线为 `develop` 上的 Relya 0.3.0（`b1b22b1`）。使用独立 PostgreSQL 16 和 Compose 演示站，设备搬运和上游回执使用仓库现有的 Celery 业务模拟器。对应 RLY-04、RLY-08、TC-05 与 UI-03，另回归 TC-01、M1 和软暂停取板。

| 场景 | 验收结果 |
| --- | --- |
| 扫码入库 | 管理员在总览的「模拟器设置」放板。扫码回车后焦点转到交接位，选择交接位和目标位后开始作业。模拟回报把条码从交接位移到目标位，两个位置仍显示预留。人工确认释放预留，焦点回扫码框。站内作业与占用已保存，无 `IN` 或其他同步事件。 |
| 扫码退回 | 扫码显示原领用单、出库位和原作业。退回行保存原出库行的外键。模拟搬运回报后，同步队列仍无 `RETURN`。人工确认后产生一条 `RETURN`，模拟接收端返回已送达。 |
| 重放与响应丢失 | 丢弃已提交的入库响应，浏览器保留条码及选择并复用原幂等键。重试只有一个入库作业。丢弃已提交的退回确认响应，浏览器从状态刷新恢复完成。并发重放原确认键和新键，始终只有一条 `RETURN`。 |
| 无料、目标冲突与设备不可用 | 空交接位、目标占用、目标已预留和设备离线分别返回具体原因。输入可保留并在条件恢复后重试。PostgreSQL 独立连接竞争同一目标位，以及停用与预留竞争，均只允许一个动作成功。 |
| 权限 | 查看员能读取本站工作台，页面隐藏入站写入口。直接请求入库、退回、确认、查询退回来源和模拟放板返回 403。M1 延迟刷新与无权限站点深链接用例通过。 |
| 回归与升级 | 原 M1 库位图、缓存批量调整、品牌与分辨率用例通过。软暂停仍可确认已到交接位的出库，下一件恢复后才搬运。0.3.0 的待确认退回保留作业、板料和预留，迁移关联原出库行后重新接收模拟回报并可确认。 |

## 接口与迁移

- 保留 `inbound.start`、`return.start` 和两种确认动作。开始作业时检查交接位条码、目标位和设备就绪条件。退回继续接受已有的 `reference` 参数，页面还提交核对过的 `source_line_id`，服务端在站点锁内重新校验。
- `GET /api/v1/stations/{slug}/returns/source?barcode=...` 提供本站可退回的原出库行、作业、领用单和出库位。管理员动作 `simulator.buffer` 模拟交接位放板，`barcode: null` 表示取走。
- `0005_intake_return_source` 添加原出库行关联和已完成退回的唯一约束。`0006_resume_legacy_intake` 让旧版尚未搬运的待确认作业重新等待回报，并补齐可核实的活动退回关联。既有已完成退回保留原记录。升级前停止旧版 Worker 和 Beat。若需回退到 0.3.0，先完成或核对已回报的入站作业。
- 模拟搬运回报登记位置后保留预留，直到操作员确认。软暂停期间仍可确认已收到回报的作业。新派发等待设备恢复就绪。

## 复现

后端在 `backend/` 设置独立 PostgreSQL 的 `DATABASE_URL` 与 `DJANGO_SECRET_KEY`，执行 `uv run pytest`、`uv run ruff check .`、`uv run python manage.py makemigrations --check --dry-run` 和 `uv run python manage.py spectacular --validate --fail-on-warn`。

浏览器验收使用空的独立 Compose 项目和本地登录模式。按照 [本地开发](../README.md#本地开发) 构建并迁移，设置 `RELYA_DEMO_PASSWORD`，执行以下命令初始化测试数据。

```bash
docker compose -p relya-white41-m2 exec -T -e RELYA_DEMO_PASSWORD api python manage.py seed_demo --username operator
docker compose -p relya-white41-m2 exec -T -e RELYA_DEMO_PASSWORD api python manage.py seed_demo --username m2-viewer --role viewer
docker compose -p relya-white41-m2 exec -T api python manage.py shell <<'PY'
from django.contrib.auth import get_user_model
from station.models import Membership, Station

demo = Station.objects.get(slug="demo")
demo.slots.filter(code="BUFFER-02").update(barcode="M1-BUFFER-FIXTURE")
legacy = Station.objects.create(slug="legacy", name="旧库位验收站")
legacy.slots.create(code="LEGACY-01", zone="A", cabinet="A", kind="storage")
operator = get_user_model().objects.get(username="operator")
Membership.objects.create(station=legacy, user=operator, role="viewer")
Station.objects.create(slug="restricted", name="无访问权限站")
PY
```

在 `web/` 执行 `pnpm build` 和 `pnpm test:e2e`，测试入口由 `RELYA_E2E_URL` 指定，设置 `RELYA_E2E_SECOND_STATION=legacy` 和 `RELYA_E2E_VIEWER=m2-viewer`。浏览器测试会修改合成库存，再次整套运行时使用新的演示数据库。

PostgreSQL 34 项与 Playwright Chromium 12 项通过，静态检查、迁移一致性检查、OpenAPI 校验及前端生产构建通过。真实设备回报及跨系统记账仍由后续契约和实机验收覆盖。
