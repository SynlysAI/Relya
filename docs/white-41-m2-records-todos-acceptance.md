# WHITE-41 M2 统一待办、告警与条码追溯验收记录

验收日期为 2026 年 12 月 15 日，基线为 `develop` 上的 Relya 0.5.0（`fbbd35e`）。使用独立 PostgreSQL 16 和 Compose 演示站，设备与上游回执沿用仓库的 Celery 业务模拟器。对应 RLY-07，FR-OUT-09/10/11，FR-IN-09，FR-ALM-01/02/03/04/05，FR-REC-01/02/03，FR-SYS-02，TC-13、TC-15 与 UI-06，另回归 TC-01、TC-04、TC-05、TC-10、TC-11、TC-12、M1 和入库退回。

| 场景 | 验收结果 |
| --- | --- |
| 待办去重与决策 | 取板待办到达时只生成一条。跨页、刷新和返回后仍按同一待办 ID 只显示一条，顶栏计数为 1。记录页内联「确认取走」后待办关闭为已取走、计数归零，`OUT` 只有一条。终止交接需回到出库页确认，不在待办列表直接执行。 |
| 作业级待办 | 盘点提交后生成「盘点复核」待办，显示范围、差异数和剩余数；复核完成关闭为已复核，取消盘点关闭为已取消。开放待办按优先级排序：位置核对高于取板和盘点复核，同级按最早未处理时间。 |
| 服务端决策 | 待办和告警的可用决策、参数与所需角色由服务端下发，前端只呈现不推断。查看员看不到入口，直接请求返回 403。未登记的原始码给出独立指引，已处置告警不再附带决策。 |
| 告警筛选与分页 | 记录页在同一入口切换待处理、活动告警、历史告警、条码追溯、同步事件和操作日志。活动告警按级别和时间窗筛选，分页显示页码与总数；确认后从活动列表移除并出现在历史中，状态为已确认。 |
| 条码追溯 | 按条码展示时间线：入库、设备到达、出库、退回、盘点变化、`OUT`/`RETURN`/`ADJUST` 投递事件、告警、待办与审计，按时间排序并显示当前所在库位。库位详情可直接进入该条码的追溯；无记录条码明确提示。 |
| 回归 | M1 库位图、缓存批量调整、品牌与分辨率，入库退回、软暂停取板、出库终止和盘点逐行复核用例通过。 |

## 接口与迁移

- `Todo` 增加 `priority` 和 `stocktake` 类型，`line` 可空并增加作业级唯一约束 `(job, kind)`；`0008_unified_todos` 只新增字段和约束。
- 站点投影的 `todos` 增加 `priority`、`reference`、`scope`、`remaining`、`link` 和 `actions`；`alarms` 增加 `guidance`、`job_id` 和 `actions`。`actions` 为 `{name, label, args, roles}`，由服务端按当前状态生成。
- 新增 `GET /api/v1/stations/{slug}/records`，按 `kind=alarms|audit|jobs` 分页返回 `{kind, items, total, page, page_size}`，支持 `severity`、`status`、`action`、`actor`、`job_kind`、`reference`、`barcode`、`since`、`until`、`page` 和 `page_size`；无效参数返回 400，非本站成员返回 404。
- 新增 `GET /api/v1/stations/{slug}/trace?barcode=`，返回 `{barcode, current, records}`；站内无记录返回 404 `TRACE_NOT_FOUND`，空条码返回 400。
- 前端顶栏显示当前站点的开放待办数并链接到记录页；记录页按标签切换；库位详情增加「查条码记录」。

## 复现

后端在 `backend/` 设置独立 PostgreSQL 的 `DATABASE_URL` 与 `DJANGO_SECRET_KEY`，执行 `uv run pytest`、`uv run ruff check .`、`uv run python manage.py makemigrations --check --dry-run` 和 `uv run python manage.py spectacular --validate --fail-on-warn`。

浏览器验收沿用 [M2 出库与盘点验收记录](white-41-m2-outbound-stocktake-acceptance.md) 的 Compose 项目 `relya-white41-m2b`（`RELYA_WEB_PORT=3314`）和账号初始化，另在同一个 `manage.py shell` 中补一条领用意图和一处库存：

```python
Intent.objects.create(reference="OUT-E2E-REC", station=demo, barcodes=["E2E-REC-1"])
demo.slots.filter(code="C-05").update(barcode="E2E-REC-1")
```

在 `web/` 执行 `pnpm build` 和 `pnpm test:e2e`，设置 `RELYA_E2E_URL`、`RELYA_E2E_SECOND_STATION=legacy` 和 `RELYA_E2E_VIEWER=m2-viewer`。记录页用例排在最后，会占用交接位并确认取走 `E2E-REC-1`，再次整套运行时使用新的演示数据库。

PostgreSQL 49 项与 Playwright Chromium 15 项通过，静态检查、迁移一致性检查、OpenAPI 校验及前端生产构建通过。告警原始码映射、待办超时升级和 Plane 回执字段仍由 M3 契约和实机验收补齐。
