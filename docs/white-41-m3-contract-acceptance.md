# WHITE-41 M3 契约层验收记录

验收日期为 2026 年 12 月 15 日，基线为 `develop` 上的 Relya 0.6.0（`1f33a79`）。Plane 侧 `plane-material.v1` 仍为未实现的草案，本轮用按契约行事的 `FakePlane`（`httpx.MockTransport`）验证 Relya 适配层，用 Compose 演示站验证模拟接收端与页面。契约取舍见 [M3 契约冻结记录](m3-plane-material-contract.md)。对应 RLY-05、RLY-08，TC-08/09/10/12，以及开发计划 M3 的「重放保留原 ID、同键异载荷冲突、Plane 拒绝阻断派发、模拟与正式回执可辨、同一差异只走一条调整路径、未知批次保留待核对」。

| 场景 | 验收结果 |
| --- | --- |
| 契约载荷与正式回执 | 出库取板后投递 `OUT`：路径、Bearer 凭据、`Idempotency-Key` 与契约一致，载荷含 `event_id`、`station_id`、`occurred_at`、`event_type`、`source.withdrawal_id` 和按批次绑定的 `lines`。回执 `mode=plane`、`replayed=false`，保存 Plane 返回的流水 ID；站内投影显示 `material_sink=plane`。 |
| 丢失响应与重放 | 首次请求已被 Plane 记账但响应丢失：站端按退避进入重试，不换 ID；下次投递收到 `replayed=true`，站内只有一条回执，Plane 余额只扣一次。 |
| 同键异载荷 | Plane 已持有同一 `event_id` 的不同载荷时返回 409：事件进入待补传，告警 `reagent_event_conflict`，不写回执，不自动重发。 |
| 未绑定批次 | 条码没有批次绑定时不发起请求，事件待补传并告警 `reagent_lot_not_found`；在后台登记绑定后补传成功，回执为正式回执。 |
| 时偏与领用单状态 | 领用单非 `ISSUED` 返回 409、时间偏差超过 5 分钟返回 422：都不重试，直接待补传并告警原始码。 |
| 快照与调整路径 | 整站盘点完成后投递快照，同批次条码汇总为一行，Plane 返回差异与盘点单号并保存在回执中；同场盘点的 `ADJUST` 事件标记为本地记录，Plane 替身未收到任何 `ADJUST`。 |
| 出库意图与撤销 | 从 Plane 拉取 `ISSUED` 领用单，按批次绑定展开为条码生成站内意图（来源 `plane`）；含未绑定批次的领用单不生成意图并告警。Plane 改为撤销后同步，意图标记撤销：新的出库被拒绝 `INTENT_REVOKED`，已派发的作业在下一次派发前失败并告警，已取走的一件仍投递 `OUT`。 |
| 模拟与正式回执可辨 | 演示站使用模拟接收端：同样按契约校验载荷，未绑定条码使用 `sim:` 批次，未绑定站点使用 `sim:` 标识；回执 `mode=simulated`，页面在同步事件中显示「模拟回执」，正式投递缺少绑定时拒绝投递。 |
| 权限与回归 | 查看员调用意图同步返回 403。原入库退回、出库在途终止、盘点复核、待办告警与追溯用例通过。 |

## 接口与迁移

- 新增 `Station.plane_station_id`、`Station.plane_location_id`、`MaterialBinding`、`Intent.source` / `external_id` / `status` / `synced_at`、`DeliveryReceipt.mode` / `digest` / `replayed` / `response`，`Outbox.Status` 增加 `local`；`0009_plane_material_contract` 只新增字段、表和约束。
- 新模块 `station/material.py`：载荷构建、契约校验、`SimulatedSink` 与 `PlaneSink`，`current_sink()` 按配置选择。
- `station_state` 的 `outbox` 增加 `receipt`，`intents` 增加 `source`、`external_id`、`status`，新增 `material_sink`。
- 新动作 `intents.sync`（操作员）与 Beat 任务 `station.sync_intents`（30 秒）。出库开始与派发前检查意图状态。
- 新配置 `RELYA_MATERIAL_SINK`、`PLANE_MATERIAL_BASE_URL`、`PLANE_MATERIAL_WORKSPACE`、`PLANE_MATERIAL_TOKEN`；`.env.example` 与 Compose 已补齐。后台可维护站端绑定与条码批次绑定。

## 复现

后端在 `backend/` 设置独立 PostgreSQL 的 `DATABASE_URL` 与 `DJANGO_SECRET_KEY`，执行 `uv run pytest`、`uv run ruff check .`、`uv run python manage.py makemigrations --check --dry-run` 和 `uv run python manage.py spectacular --validate --fail-on-warn`。契约用例通过 `settings` 覆盖投递端配置并注入 `httpx.MockTransport`，不访问网络。

浏览器验收沿用 [M2 待办告警与追溯验收记录](white-41-m2-records-todos-acceptance.md) 的 Compose 项目与数据初始化，在 `web/` 执行 `pnpm build` 和 `pnpm test:e2e`。

PostgreSQL 57 项与 Playwright Chromium 15 项通过，静态检查、迁移一致性检查、OpenAPI 校验及前端生产构建通过。Plane、SpecLabOS 与 DeviceGateway 的真实联调，以及出库意图响应形状、`ADJUST` 约定和站端心跳，待对方实现后按契约冻结记录复核。
