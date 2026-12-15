import type { ColumnDef } from '@tanstack/react-table';
import { useEffect, useState, type FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router';
import {
  errorMessage, fetchRecords, fetchTrace, RequestError, stationPage,
  type Alarm, type RecordPage, type Todo, type Trace, type TraceRecord,
} from './api';
import { deliveryLabel, LineStatus } from './workflows';
import { DataTable, label, Notice, PageHeading, Section, Status, time, todoLabel, useWorkspace } from './ui';

type Tab = 'todos' | 'alarms' | 'history' | 'trace' | 'events' | 'audit';
const tabs: [Tab, string][] = [
  ['todos', '待处理'], ['alarms', '活动告警'], ['history', '历史告警'],
  ['trace', '条码追溯'], ['events', '同步事件'], ['audit', '操作日志'],
];
const windows: Record<string, number> = { '1h': 3_600_000, '24h': 86_400_000, '7d': 604_800_000 };

/** 待办只内联确认取走，终止交接等动作经链接回到作业页确认。 */
export function TodoActions({ todo }: { todo: Todo }) {
  const { act, busy, state } = useWorkspace();
  const role = state.station.role;
  const inline = todo.status === 'open'
    ? todo.actions.filter((action) => action.name === 'outbound.confirm' && action.roles.includes(role))
    : [];
  return <div className="actions">
    {todo.link && <Link to={`${stationPage(state.station.id)}/${todo.link.to}`}>{todo.link.label}</Link>}
    {inline.map((action) => <button key={action.label} type="button" className="compact primary" disabled={busy}
      onClick={() => void act(action.name, action.args)}>{action.label}</button>)}
  </div>;
}

export const todoColumns: ColumnDef<Todo, unknown>[] = [
  { header: '类型', accessorKey: 'kind', cell: ({ row }) => <div className="cell-stack">
    <span>{todoLabel(row.original.kind)}</span><span className="muted">{label(row.original.priority)}</span>
  </div> },
  { header: '事项', accessorKey: 'message', cell: ({ row }) => <div className="cell-stack">
    <span>{row.original.message}</span>
    {row.original.reference && <code>{row.original.reference}</code>}
  </div> },
  { header: '发生时间', accessorKey: 'created_at', cell: ({ row }) => time(row.original.created_at) },
  { id: 'actions', header: '操作', cell: ({ row }) => <TodoActions todo={row.original} /> },
];

const alarmColumns: ColumnDef<Alarm, unknown>[] = [
  { header: '处置指引', accessorKey: 'guidance', cell: ({ row }) => <div className="cell-stack alarm-cell">
    <span>{row.original.guidance}</span>
    <code>{row.original.code}</code>
    <span className="muted">{row.original.message}</span>
  </div> },
  { header: '级别', accessorKey: 'severity', cell: ({ row }) => label(row.original.severity) },
  { header: '状态', accessorKey: 'status', cell: ({ row }) => <Status value={row.original.status} /> },
  { header: '关联作业', id: 'job', cell: ({ row }) => {
    const job = row.original.job_id;
    return job ? <code title={job}>{job.slice(0, 8)}</code> : <span className="muted">—</span>;
  } },
  { header: '发生时间', accessorKey: 'created_at', cell: ({ row }) => time(row.original.created_at) },
];

const traceColumns: ColumnDef<TraceRecord, unknown>[] = [
  { header: '时间', accessorKey: 'at', cell: ({ row }) => time(row.original.at) },
  { header: '环节', accessorKey: 'kind', cell: ({ row }) => label(row.original.kind) },
  { header: '单据 / 作业', id: 'job', cell: ({ row }) => <div className="cell-stack">
    {row.original.reference ? <code>{row.original.reference}</code> : <span className="muted">—</span>}
    {row.original.job_id && <span className="muted" title={row.original.job_id}>作业 {row.original.job_id.slice(0, 8)}</span>}
  </div> },
  { header: '位置', id: 'slots', cell: ({ row }) => <span>
    {row.original.slot && <code>{row.original.slot}</code>}
    {row.original.slot && row.original.buffer && ' → '}
    {row.original.buffer && <code>{row.original.buffer}</code>}
    {!row.original.slot && !row.original.buffer && <span className="muted">—</span>}
  </span> },
  { header: '状态', accessorKey: 'status', cell: ({ row }) => row.original.kind === 'outbound'
    ? <LineStatus value={row.original.status} /> : <Status value={row.original.status} /> },
  { header: '详情', accessorKey: 'detail' },
];

function sinceFor(window: string): string | undefined {
  const span = windows[window];
  return span ? new Date(Date.now() - span).toISOString() : undefined;
}

function WindowSelect({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  return <label>时间窗<select value={value} onChange={(event) => onChange(event.target.value)}>
    <option value="">全部时间</option><option value="1h">最近 1 小时</option>
    <option value="24h">最近 24 小时</option><option value="7d">最近 7 天</option>
  </select></label>;
}

function Pager({ page, pageSize, total, onChange }: {
  page?: number; pageSize?: number; total?: number; onChange: (page: number) => void;
}) {
  if (!total || !page || !pageSize) return null;
  const pages = Math.max(1, Math.ceil(total / pageSize));
  return <div className="action-strip pager">
    <span className="muted">第 {page} / {pages} 页 · 共 {total} 条</span>
    <button type="button" className="compact" disabled={page <= 1} onClick={() => onChange(page - 1)}>上一页</button>
    <button type="button" className="compact" disabled={page >= pages} onClick={() => onChange(page + 1)}>下一页</button>
  </div>;
}

function AlarmsTab({ history }: { history: boolean }) {
  const { state, busy, act } = useWorkspace();
  const role = state.station.role;
  const [severity, setSeverity] = useState('');
  const [window, setWindow] = useState('');
  const [page, setPage] = useState(1);
  const [data, setData] = useState<RecordPage<Alarm>>();
  const [error, setError] = useState('');
  const signature = `${state.alarms.length}|${busy}`;
  useEffect(() => {
    const controller = new AbortController();
    fetchRecords(state.station.id, {
      kind: 'alarms', severity, since: sinceFor(window), status: history ? '' : 'open', page, page_size: 25,
    }).then((result) => {
      if (controller.signal.aborted) return;
      setData(result as RecordPage<Alarm>);
      setError('');
    }).catch((caught) => {
      if (!controller.signal.aborted) setError(errorMessage(caught));
    });
    return () => controller.abort();
  }, [state.station.id, severity, window, page, history, signature]);
  const columns: ColumnDef<Alarm, unknown>[] = [...alarmColumns];
  if (!history) columns.push({
    id: 'actions', header: '操作', cell: ({ row }) => <div className="actions">
      {row.original.actions.filter((action) => action.roles.includes(role)).map((action) => <button
        key={action.label} type="button" className="compact" disabled={busy}
        onClick={() => void act(action.name, action.args)}>{action.label}</button>)}
    </div>,
  });
  return <Section title={history ? '历史告警' : '活动告警'} actions={<div className="filters">
    <label>级别<select value={severity} onChange={(event) => { setSeverity(event.target.value); setPage(1); }}>
      <option value="">全部</option><option value="high">高</option><option value="medium">中</option><option value="low">低</option>
      <option value="critical">严重</option>
    </select></label>
    <WindowSelect value={window} onChange={(value) => { setWindow(value); setPage(1); }} />
  </div>}>
    {error && <Notice error>{error}</Notice>}
    <DataTable name={history ? '历史告警' : '活动告警'} data={data?.items ?? []} columns={columns}
      empty={data && !data.total ? (severity || window ? '没有符合条件的告警。' : '暂无告警。') : '正在加载…'} />
    <Pager page={data?.page} pageSize={data?.page_size} total={data?.total} onChange={setPage} />
  </Section>;
}

type AuditRow = { id: string; action: string; detail: string; actor: string; created_at: string };

function AuditTab() {
  const { state, busy } = useWorkspace();
  const actions = [...new Set(state.audit.map((row) => row.action))].sort();
  const [action, setAction] = useState('');
  const [actor, setActor] = useState('');
  const [window, setWindow] = useState('');
  const [page, setPage] = useState(1);
  const [data, setData] = useState<RecordPage<AuditRow>>();
  const [error, setError] = useState('');
  const signature = `${state.audit.length}|${busy}`;
  useEffect(() => {
    const controller = new AbortController();
    fetchRecords(state.station.id, { kind: 'audit', action, actor, since: sinceFor(window), page, page_size: 25 })
      .then((result) => {
        if (controller.signal.aborted) return;
        setData(result as typeof data);
        setError('');
      }).catch((caught) => {
        if (!controller.signal.aborted) setError(errorMessage(caught));
      });
    return () => controller.abort();
  }, [state.station.id, action, actor, window, page, signature]);
  const columns: ColumnDef<AuditRow, unknown>[] = [
    { header: '操作', accessorKey: 'action', cell: ({ row }) => <code>{row.original.action}</code> },
    { header: '执行人', accessorKey: 'actor', cell: ({ row }) => row.original.actor || '系统' },
    { header: '时间', accessorKey: 'created_at', cell: ({ row }) => time(row.original.created_at) },
    { header: '详情', accessorKey: 'detail' },
  ];
  return <Section title="操作日志" actions={<div className="filters">
    <label>操作<select value={action} onChange={(event) => { setAction(event.target.value); setPage(1); }}>
      <option value="">全部</option>
      {action && !actions.includes(action) && <option value={action}>{action}</option>}
      {actions.map((name) => <option key={name} value={name}>{name}</option>)}
    </select></label>
    <label>执行人<input value={actor} maxLength={150} placeholder="用户名" onChange={(event) => setActor(event.target.value)} /></label>
    <WindowSelect value={window} onChange={(value) => { setWindow(value); setPage(1); }} />
  </div>}>
    {error && <Notice error>{error}</Notice>}
    <DataTable name="操作日志" data={data?.items ?? []} columns={columns}
      empty={data && !data.total ? '没有符合条件的记录。' : '正在加载…'} />
    <Pager page={data?.page} pageSize={data?.page_size} total={data?.total} onChange={setPage} />
  </Section>;
}

function EventsTab() {
  const { state, review, busy, act } = useWorkspace();
  const columns: ColumnDef<StationOutbox, unknown>[] = [
    { header: '事件类型', accessorKey: 'kind', cell: ({ row }) => label(row.original.kind) },
    { header: '单据 / 作业', id: 'job', cell: ({ row }) => <div className="cell-stack">
      {row.original.barcode && <code>{row.original.barcode}</code>}
      {row.original.job_id && <span className="muted" title={row.original.job_id}>作业 {row.original.job_id.slice(0, 8)}</span>}
    </div> },
    { header: '状态', accessorKey: 'status', cell: ({ row }) => <span className="cell-stack">
      <Status value={row.original.status} />
      <span className="muted">
        {row.original.status === 'local'
          ? '盘点差异经快照与 Plane 盘点单处理'
          : deliveryLabel(row.original.status)}
        {row.original.receipt && row.original.status === 'delivered' && ` · ${label(row.original.receipt.mode)}回执${row.original.receipt.replayed ? '（重放）' : ''}`}
      </span>
    </span> },
    { header: '尝试次数', accessorKey: 'attempts' },
    { header: '发生时间', accessorKey: 'occurred_at', cell: ({ row }) => time(row.original.occurred_at) },
  ];
  if (review) columns.push({ id: 'actions', header: '操作', cell: ({ row }) =>
    <button type="button" className="compact" disabled={busy || !['retry', 'dead_letter'].includes(row.original.status)}
      onClick={() => void act('outbox.retry', { event_id: row.original.id })}>补传</button>,
  });
  return <Section title="同步事件">
    <DataTable name="同步事件" data={state.outbox} columns={columns} empty="暂无同步事件。" />
  </Section>;
}

type StationOutbox = ReturnType<typeof useWorkspace>['state']['outbox'][number];

function TraceTab({ initial }: { initial: string }) {
  const { state } = useWorkspace();
  const [barcode, setBarcode] = useState(initial);
  const [trace, setTrace] = useState<Trace>();
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState('');

  async function search(value: string) {
    const query = value.trim();
    if (!query) return;
    setError('');
    try {
      setTrace(await fetchTrace(state.station.id, query));
      setMissing(false);
    } catch (caught) {
      setTrace(undefined);
      if (caught instanceof RequestError && caught.code === 'TRACE_NOT_FOUND') setMissing(true);
      else setError(errorMessage(caught));
    }
  }

  useEffect(() => {
    // 仅在从库位详情带入条码或切换站点时自动检索。
    if (initial) void search(initial);
  }, [initial, state.station.id]);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void search(barcode);
  }

  return <Section title="条码追溯" actions={<form className="filters trace-filter" onSubmit={submit}>
    <label>物料条码<input value={barcode} maxLength={120} autoComplete="off" required
      onChange={(event) => setBarcode(event.target.value)} /></label>
    <button type="submit" className="primary">追溯</button>
  </form>}>
    {error && <Notice error>{error}</Notice>}
    {missing && <p className="empty-block">站内没有该条码的记录。</p>}
    {trace && <>
      <p className="receipt-detail">当前 {trace.current
        ? <><code>{trace.current.code}</code> · <Status value={trace.current.status} /></>
        : '不在站内'}</p>
      <DataTable name="条码时间线" data={trace.records} columns={traceColumns} empty="暂无记录。" />
    </>}
  </Section>;
}

export function Records() {
  const { state } = useWorkspace();
  const [params] = useSearchParams();
  const [tab, setTab] = useState<Tab>(params.get('barcode') ? 'trace' : 'todos');
  const open = state.todos.filter((todo) => todo.status === 'open');
  return <>
    <PageHeading title="告警与记录" />
    <div className="segment record-tabs" aria-label="记录视图">
      {tabs.map(([key, name]) => <button key={key} type="button" aria-pressed={tab === key}
        onClick={() => setTab(key)}>{name}{key === 'todos' && open.length > 0 ? ` ${open.length}` : ''}</button>)}
    </div>
    {tab === 'todos' && <Section title="待处理事项">
      <DataTable name="待处理事项" data={open} columns={todoColumns} empty="当前没有待处理事项。" />
    </Section>}
    {tab === 'alarms' && <AlarmsTab history={false} />}
    {tab === 'history' && <AlarmsTab history />}
    {tab === 'trace' && <TraceTab initial={params.get('barcode') ?? ''} />}
    {tab === 'events' && <EventsTab />}
    {tab === 'audit' && <AuditTab />}
  </>;
}
