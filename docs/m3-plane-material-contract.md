# M3 契约冻结记录：Relya × `plane-material.v1`

| 项目 | 内容 |
| --- | --- |
 日期 | 2026-12-15 |
 对方版本 | plane 仓库 `docs/contracts/research-workspace/plane-material.v1.md`，草案 v1.1（2026-12-14，标注未实现）；配套设计见开发 PRD §3–5 与 `docs/architecture/material-station-architecture.md` |
 Relya 基线 | 0.6.0（`1f33a79`），本次交付 0.7.0 |
 性质 | Relya 侧先行实现契约适配层与契约测试替身；Plane、SpecLabOS、DeviceGateway 的实现与联调不在本记录内 |

## 1. 冻结范围

Relya 按 `plane-material.v1` 实现以下内容，契约原文为准，本文只记录 Relya 的取舍与假设。

| 方向 | 接口 | Relya 实现 |
 | --- | --- | --- |
 | 站端 → Plane | `POST events/` | `OUT`、`RETURN` 事实投递；`ADJUST` 在试点中保留为本地记录，不投递 |
 | 站端 → Plane | `POST snapshots/` | 整站盘点完成且库存可解释时投递快照，按批次汇总 |
 | Plane → 站端 | `GET outbound-intents/` | 只读拉取交付到本站且 `ISSUED` 的领用单，撤销后阻断未派发的出库 |
 | 鉴权 | 站端集成凭据 | `Authorization: Bearer <token>`，凭据按工作区签发，不复用用户会话 |
 | 幂等 | `event_id` / `snapshot_id` | 使用 Relya `Outbox.id`；重试保留原 ID；`Idempotency-Key` 头与 ID 一致 |
 | 时间 | `occurred_at` / `captured_at` | 使用 Relya 事实时间（带时区 ISO 8601）；超过 ±5 分钟的 422 不重试，转人工核对 |

`precheck/` 由 SpecLabOS 调用，Relya 不调用；DeviceGateway 的 `station.*` 命令与事件契约仍是协作 PRD §13 的未决项，本次不实现设备命令对接。

## 2. 字段映射

| 契约字段 | Relya 来源 | 说明 |
 | --- | --- | --- |
 | `event_id` / `snapshot_id` | `Outbox.id` | 重试不换 ID，Plane 重放返回首次结果 |
 | `station_id` | `Station.plane_station_id` | 对应 Plane 站端绑定；为空时不投递并告警 `reagent_station_unbound` |
 | `occurred_at` / `captured_at` | `Outbox.occurred_at` | 取板、退回确认或盘点完成的事实时间 |
 | `event_type` | `Outbox.kind` | 仅 `OUT` / `RETURN`；Relya 不产生 `IN` |
 | `source.withdrawal_id` | `Intent.external_id`（Plane 来源）或 `Intent.reference`（演示） | `OUT` / `RETURN` 必填 |
 | `lines[].lot_id` | `MaterialBinding.lot_id` | 条码未绑定时整条事件保留待核对（`reagent_lot_not_found`），不猜测批次 |
 | `lines[].quantity` / `unit` | `MaterialBinding.quantity` / `unit` | 试点按板计 `1.000000 EA` |
 | `lines[].location_id` | `Station.plane_location_id` | 试点以整个站点对应一个 Plane 库位 |
 | 快照 `lines[]` | 站内条码按批次汇总 | 任一条码未绑定则整份快照暂停投递 |

回执保存在 `DeliveryReceipt`：`mode` 区分 `simulated` 与 `plane`，`replayed` 标记重放，`response` 保留去敏后的 Plane 响应（流水 ID、余额或差异摘要与盘点单号）。

## 3. 错误处理

| 上游结果 | Relya 处理 |
 | --- | --- |
| 网络错误、5xx、429 | 按退避重试，连续失败进入待补传并告警 `plane_unavailable` / `DELIVERY_FAILED` |
| 409 `reagent_event_conflict` / `reagent_snapshot_conflict` | 待补传并告警，人工与 Plane 管理员核对，不自动重发 |
| 404 `reagent_lot_not_found`、409 `reagent_station_unbound` / `reagent_withdrawal_state` / `reagent_stock_insufficient`、422 `reagent_event_time_skew`、400 `reagent_invalid` | 待补传并告警，记录原始码；修正绑定或配置后用补传动作重发 |
| 条码未绑定（本地判断） | 不发起请求，待补传并告警 `reagent_lot_not_found` |

告警携带上游原始码，处置指引按原始码映射，未登记的码独立提示。

## 4. 试点规则与待确认项

| 事项 | 本次取舍 | 待确认 |
 | --- | --- | --- |
| 盘点差异记账路径 | 差异统一经快照与 Plane 盘点单，`ADJUST` 事件只保留本地记录 | `ADJUST` 的备注字段名与数量符号约定，在双方需要独立更正场景时确认 |
| 出库意图响应形状 | 契约未给示例，Relya 假设 `{"results": [{"withdrawal_id", "status", "lines": [{"lot_id", "quantity", "unit", "location_id"}]}]}` | Plane 实现后按真实响应调整，字段名以 `plane-material.v1` 为准 |
| 条码与批次绑定 | 站端管理员在后台维护 `MaterialBinding`；演示站未绑定的条码由模拟接收端按 `sim:` 批次走通契约，正式投递不猜测 | 绑定归属、批次复用与跨站唯一性 |
| 库位粒度 | 一个站点对应一个 Plane 库位 | 柜内分层是否需要映射为多个库位 |
| 单位与数量 | 每板 `1 EA` | 是否有非按板计量的物料 |
| 站端心跳 | 未实现 | `precheck/` 中的「站端在线」判定依据 |

## 5. 配置

| 变量 | 说明 |
 | --- | --- |
 | `RELYA_MATERIAL_SINK` | `simulated`（默认）或 `plane` |
 | `PLANE_MATERIAL_BASE_URL` | Plane 源地址，正式环境要求 HTTPS；`DJANGO_DEBUG=1` 时允许 HTTP |
 | `PLANE_MATERIAL_WORKSPACE` | 工作区 slug，用于拼接 `/api/research/workspaces/{slug}/reagent-integrations/` |
 | `PLANE_MATERIAL_TOKEN` | 站端集成凭据 |

站端绑定（`plane_station_id`、`plane_location_id`）与条码批次绑定由管理员在 `/admin/` 维护。Beat 每 30 秒同步一次出库意图，操作员也可在出库页手动同步。

## 6. 契约测试替身

`backend/station/test_plane_contract.py` 的 `FakePlane` 按契约行事：校验必填字段与事件类型、拒绝 `IN`、校验站端绑定、按 `event_id` 去重并对同键异载荷返回 409、对超过 5 分钟的时偏返回 422、校验领用单 `ISSUED` 与余额、为快照计算差异并生成盘点单号。覆盖用例：契约载荷与正式回执、丢失响应后的重放、同键异载荷冲突、未绑定批次待核对后补传、时偏与领用单状态拒绝、快照汇总与 `ADJUST` 本地记录、意图同步与撤销阻断、模拟回执标识、同步动作权限。
