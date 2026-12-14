import type { ColumnDef } from '@tanstack/react-table';
import { ArrowUpRight, Lightbulb, LightbulbOff, Pause, Play, Power, Search, Square } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router';
import type { Job, Slot, StationState } from './api';
import { DataTable, label, PageHeading, Section, Status, time, useWorkspace } from './ui';

const slotColumns: ColumnDef<Slot, unknown>[] = [
  { header: '库位', accessorKey: 'code', cell: ({ row }) => <code>{row.original.code}</code> },
  { header: '分区', accessorKey: 'zone' },
  { header: '柜体', accessorKey: 'cabinet' },
  { header: '类型', accessorKey: 'kind', cell: ({ row }) => label(row.original.kind) },
  { header: '状态', accessorKey: 'status', cell: ({ row }) => <Status value={row.original.status} /> },
  { header: '物料条码', accessorKey: 'barcode', cell: ({ row }) => <code>{row.original.barcode || '—'}</code> },
];

const jobColumns: ColumnDef<Job, unknown>[] = [
  { header: '操作', accessorKey: 'kind', cell: ({ row }) => label(row.original.kind) },
  { header: '单据', accessorKey: 'reference', cell: ({ row }) => <code>{row.original.reference || '—'}</code> },
  { header: '状态', accessorKey: 'status', cell: ({ row }) => <Status value={row.original.status} /> },
  { header: '创建时间', accessorKey: 'created_at', cell: ({ row }) => time(row.original.created_at) },
];

export function Dashboard() {
  const { state, admin, operate, review, busy, act } = useWorkspace();
  const { station, slots, jobs, alarms, simulator } = state;
  const storage = slots.filter((slot) => slot.kind === 'storage');
  const occupied = storage.filter((slot) => slot.status === 'occupied').length;
  const available = storage.filter((slot) => slot.status === 'empty').length;
  const activeJobs = jobs.filter((job) => ['pending', 'running', 'awaiting_confirmation', 'awaiting_review'].includes(job.status));
  const openAlarms = alarms.filter((alarm) => alarm.status === 'open');
  const controls = [
    { name: '初始化', command: 'initialize', icon: Power },
    { name: '暂停', command: 'pause', icon: Pause },
    { name: '继续', command: 'resume', icon: Play },
    { name: '停止', command: 'stop', icon: Square },
    { name: '开灯', command: 'light_on', icon: Lightbulb },
    { name: '关灯', command: 'light_off', icon: LightbulbOff },
  ];
  const [stopConfirmation, setStopConfirmation] = useState(false);

  return <>
    <PageHeading title="站端总览">
      {operate && <Link className="button primary" to="inbound">办理入库<ArrowUpRight size={15} aria-hidden="true" /></Link>}
    </PageHeading>
    <dl className="metrics" aria-label="当前站点汇总">
      <div><dt>存储位占用</dt><dd>{occupied}<small> / {storage.length}</small></dd></div>
      <div><dt>空闲存储位</dt><dd>{available}</dd></div>
      <div><dt>进行中任务</dt><dd>{activeJobs.length}</dd></div>
      <div><dt>待处理告警</dt><dd>{openAlarms.length}</dd></div>
    </dl>
    <Section title="设备状态" actions={<>
      {station.light_on !== undefined && <span className="muted">{station.light_on ? '照明已开启' : '照明已关闭'}</span>}
      <Status value={station.status} />
    </>}>
      {review && <div className="action-strip">
        {controls.map(({ name, command, icon: Icon }) => <button key={command} type="button"
          disabled={busy || !station.online || (station.status === 'stopped' && ['pause', 'resume'].includes(command))}
          onClick={() => {
            if (command === 'stop') setStopConfirmation(true);
            else void act('control', { command });
          }}><Icon size={15} aria-hidden="true" />{name}</button>)}
        {stopConfirmation && <div className="inline-confirmation">
          <span>停止当前站端设备？</span>
          <button type="button" onClick={() => setStopConfirmation(false)}>取消</button>
          <button type="button" disabled={busy} className="primary" onClick={async () => {
            if (await act('control', { command: 'stop' })) setStopConfirmation(false);
          }}>确认停止</button>
        </div>}
      </div>}
      {admin && simulator && <details className="simulator">
        <summary>模拟器设置</summary>
        <div className="checkbox-group">
          <label><input type="checkbox" checked={simulator.online} disabled={busy}
            onChange={(event) => void act('simulator.configure', { online: event.target.checked })} />设备在线</label>
          <label><input type="checkbox" checked={simulator.sink_online} disabled={busy}
            onChange={(event) => void act('simulator.configure', { sink_online: event.target.checked })} />同步服务在线</label>
          <label><input type="checkbox" checked={simulator.authorize} disabled={busy}
            onChange={(event) => void act('simulator.configure', { authorize: event.target.checked })} />模拟出库授权</label>
        </div>
      </details>}
    </Section>
    <Section title="进行中任务">
      <DataTable name="进行中任务" data={activeJobs} columns={jobColumns} empty="暂无进行中的任务。" />
    </Section>
    <Section title="待处理告警" actions={<Link to="records">查看告警<ArrowUpRight size={15} aria-hidden="true" /></Link>}>
      <DataTable name="待处理告警" data={openAlarms} columns={alarmColumns} empty="当前没有待处理的告警。" />
    </Section>
  </>;
}

export function Storage() {
  const { state, review, busy, act } = useWorkspace();
  const [query, setQuery] = useState('');
  const [zone, setZone] = useState('');
  const [kind, setKind] = useState('');
  const [status, setStatus] = useState('');
  const zones = [...new Set(state.slots.map((slot) => slot.zone))].sort();
  const normalized = query.trim().toLowerCase();
  const slots = state.slots.filter((slot) => (!zone || slot.zone === zone) && (!kind || slot.kind === kind)
    && (!status || slot.status === status)
    && (!normalized || [slot.code, slot.barcode, slot.cabinet].some((value) => value?.toLowerCase().includes(normalized))));
  const columns: ColumnDef<Slot, unknown>[] = review ? [...slotColumns, {
    id: 'actions', header: '操作', cell: ({ row }) => {
      const slot = row.original;
      const enabled = slot.status !== 'reserved';
      return <button type="button" className="compact" disabled={busy || !enabled} onClick={() => void act('slot.toggle', { slot_id: slot.id })}>
        {slot.status === 'disabled' ? '启用' : '停用'}
      </button>;
    },
  }] : slotColumns;

  return <>
    <PageHeading title="库位与库存" />
    <Section title="库位明细" actions={<span className="muted">{slots.length} 个库位</span>}>
      <div className="filters">
        <label className="search-field"><span className="sr-only">搜索库位或条码</span><Search size={16} aria-hidden="true" />
          <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索库位、柜体或条码" />
        </label>
        <label>分区<select value={zone} onChange={(event) => setZone(event.target.value)}>
          <option value="">全部</option>{zones.map((item) => <option key={item}>{item}</option>)}
        </select></label>
        <label>类型<select value={kind} onChange={(event) => setKind(event.target.value)}>
          <option value="">全部</option><option value="storage">存储位</option><option value="buffer">缓冲位</option>
        </select></label>
        <label>状态<select value={status} onChange={(event) => setStatus(event.target.value)}>
          <option value="">全部</option>
          {['empty', 'occupied', 'reserved', 'disabled', 'unknown'].map((item) => <option key={item} value={item}>{label(item)}</option>)}
        </select></label>
      </div>
      <DataTable name="库位明细" data={slots} columns={columns} empty="没有符合当前条件的库位。" />
    </Section>
  </>;
}

type Alarm = StationState['alarms'][number];
type Audit = StationState['audit'][number];
type Outbox = StationState['outbox'][number];

const alarmColumns: ColumnDef<Alarm, unknown>[] = [
  { header: '告警', accessorKey: 'message', cell: ({ row }) => <div className="cell-stack"><span>{row.original.message}</span><code>{row.original.code}</code></div> },
  { header: '级别', accessorKey: 'severity', cell: ({ row }) => label(row.original.severity) },
  { header: '状态', accessorKey: 'status', cell: ({ row }) => <Status value={row.original.status} /> },
  { header: '发生时间', accessorKey: 'created_at', cell: ({ row }) => time(row.original.created_at) },
];

const auditColumns: ColumnDef<Audit, unknown>[] = [
  { header: '操作', accessorKey: 'action', cell: ({ row }) => <code>{row.original.action}</code> },
  { header: '执行人', accessorKey: 'actor', cell: ({ row }) => row.original.actor || '系统' },
  { header: '时间', accessorKey: 'created_at', cell: ({ row }) => time(row.original.created_at) },
  { id: 'detail', header: '详情', cell: ({ row }) => <details className="audit-detail"><summary>展开</summary>
    <pre>{JSON.stringify(row.original.detail, null, 2)}</pre>
  </details> },
];

export function Records() {
  const { state, operate, review, busy, act } = useWorkspace();
  const [showHistory, setShowHistory] = useState(false);
  const open = state.alarms.filter((alarm) => alarm.status === 'open');
  const columns: ColumnDef<Alarm, unknown>[] = operate && !showHistory ? [...alarmColumns, {
    id: 'actions', header: '操作', cell: ({ row }) => <div className="actions">
      <button type="button" className="compact" disabled={busy} onClick={() =>
        void act('alarm.resolve', { alarm_id: row.original.id, decision: 'acknowledge' })}>确认告警</button>
      <button type="button" className="compact" disabled={busy} onClick={() =>
        void act('alarm.resolve', { alarm_id: row.original.id, decision: 'terminate' })}>终止告警</button>
    </div>,
  }] : alarmColumns;
  const outboxColumns: ColumnDef<Outbox, unknown>[] = [
    { header: '事件类型', accessorKey: 'kind', cell: ({ row }) => label(row.original.kind) },
    { header: '状态', accessorKey: 'status', cell: ({ row }) => <Status value={row.original.status} /> },
    { header: '尝试次数', accessorKey: 'attempts' },
    { header: '发生时间', accessorKey: 'occurred_at', cell: ({ row }) => time(row.original.occurred_at) },
  ];
  if (review) outboxColumns.push({ id: 'actions', header: '操作', cell: ({ row }) =>
    <button type="button" className="compact" disabled={busy || !['retry', 'dead_letter'].includes(row.original.status)}
      onClick={() => void act('outbox.retry', { event_id: row.original.id })}>补传</button>,
  });

  return <>
    <PageHeading title="告警与记录" />
    <Section title={showHistory ? '告警历史' : '活动告警'} actions={<div className="segment">
      <button type="button" aria-pressed={!showHistory} onClick={() => setShowHistory(false)}>活动</button>
      <button type="button" aria-pressed={showHistory} onClick={() => setShowHistory(true)}>历史</button>
    </div>}>
      <DataTable name="告警记录" data={showHistory ? state.alarms : open} columns={columns} empty="暂无告警。" />
    </Section>
    <Section title="同步事件"><DataTable name="同步事件" data={state.outbox} columns={outboxColumns} empty="暂无同步事件。" /></Section>
    <Section title="操作日志"><DataTable name="操作日志" data={state.audit} columns={auditColumns} empty="暂无操作记录。" /></Section>
  </>;
}
