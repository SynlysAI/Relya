import type { ColumnDef } from '@tanstack/react-table';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useSearchParams } from 'react-router';
import { errorMessage, request, RequestError, stationPath, type Job, type ReturnSource, type Slot, type StationState } from './api';
import { DataTable, label, Notice, PageHeading, Section, Status, time, useWorkspace } from './ui';

const canCancel = ['pending', 'awaiting_confirmation', 'running', 'awaiting_review'];

/** 提取文本字段，去除扫描仪可能输入的首尾空白。 */
function read(form: FormData, name: string): string {
  return String(form.get(name) ?? '').trim();
}

type JobFilter = '' | 'active' | 'completed' | 'closed';
const jobFilters: [JobFilter, string][] = [['', '全部'], ['active', '进行中'], ['completed', '已完成'], ['closed', '已终止']];
const jobFilter = (jobs: Job[], filter: JobFilter) => jobs.filter((job) => {
  if (filter === 'active') return ['pending', 'running', 'awaiting_confirmation', 'awaiting_review'].includes(job.status);
  if (filter === 'completed') return job.status === 'completed';
  if (filter === 'closed') return ['cancelled', 'failed'].includes(job.status);
  return true;
});

function SlotOptions({ slots, placeholder = '请选择库位' }: { slots: Slot[]; placeholder?: string }) {
  return <><option value="">{placeholder}</option>
    {slots.map((slot) => <option key={slot.id} value={slot.id}>
      {slot.code} · {label(slot.status)}{slot.kind === 'buffer' && slot.barcode && ` · ${slot.barcode}`}
    </option>)}
  </>;
}

function CancelJob({ job }: { job: Job }) {
  const { act, busy } = useWorkspace();
  const [confirm, setConfirm] = useState(false);
  if (!canCancel.includes(job.status)) return null;
  if (!confirm) return <button type="button" className="compact" disabled={busy} onClick={() => setConfirm(true)}>取消任务</button>;
  return <div className="actions">
    <button type="button" className="compact" onClick={() => setConfirm(false)}>保留任务</button>
    <button type="button" className="compact danger" disabled={busy} onClick={async () => {
      if (await act('job.cancel', { job_id: job.id })) setConfirm(false);
    }}>确认取消</button>
  </div>;
}

export function Transfer({ mode }: { mode: 'inbound' | 'outbound' }) {
  return mode === 'inbound' ? <Receive /> : <Outbound />;
}

function Receive() {
  const [returning, setReturning] = useState(false);
  const [filter, setFilter] = useState<JobFilter>('');
  const { state, operate, act, busy } = useWorkspace();
  const kind = returning ? 'return' : 'inbound';
  const title = label(kind);
  const scan = useRef<HTMLInputElement>(null);
  const handoff = useRef<HTMLSelectElement>(null);
  const lookup = useRef<AbortController | null>(null);
  const [barcode, setBarcode] = useState('');
  const [source, setSource] = useState<ReturnSource>();
  const [lookingUp, setLookingUp] = useState(false);
  const [submitted, setSubmitted] = useState<Job>();
  const [feedback, setFeedback] = useState('');
  const [failure, setFailure] = useState('');
  const jobs = jobFilter(state.jobs.filter((job) => job.kind === kind), filter);
  const current = submitted?.status === 'completed'
    ? submitted
    : state.jobs.find((job) => job.id === submitted?.id) ?? submitted;
  const active = current?.kind === kind && ['pending', 'awaiting_confirmation'].includes(current.status);

  useEffect(() => {
    scan.current?.focus();
    return () => lookup.current?.abort();
  }, [kind]);

  useEffect(() => {
    if (busy || current?.kind !== kind || current.status !== 'completed') return;
    setSubmitted(undefined);
    setFailure('');
    const confirmedBarcode = current.lines[0]?.barcode;
    if (!barcode || confirmedBarcode === barcode.trim()) {
      setBarcode('');
      setSource(undefined);
      scan.current?.form?.reset();
      scan.current?.focus();
    }
    setFeedback(`${confirmedBarcode} 已完成${title}。`);
  }, [barcode, busy, current, kind, title]);

  async function checkScan() {
    if (!barcode.trim() || active || lookingUp) return;
    setFailure('');
    if (!returning) {
      handoff.current?.focus();
      return;
    }
    const operation = new AbortController();
    lookup.current = operation;
    setLookingUp(true);
    setSource(undefined);
    try {
      const params = new URLSearchParams({ barcode: barcode.trim() });
      const response = await request<ReturnSource>(`${stationPath(state.station.id)}/returns/source?${params}`, {
        signal: operation.signal,
      });
      if (!operation.signal.aborted) {
        setSource(response);
        handoff.current?.focus();
      }
    } catch (error) {
      if (!operation.signal.aborted) setFailure(errorMessage(error));
    } finally {
      if (!operation.signal.aborted) setLookingUp(false);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (active || !barcode.trim()) return;
    if (returning && !source) {
      await checkScan();
      return;
    }
    const data = new FormData(event.currentTarget);
    const payload = {
      barcode: barcode.trim(), slot_id: read(data, 'slot_id'), buffer_id: read(data, 'buffer_id'),
    };
    setFailure('');
    setFeedback('');
    await act<{ job: Job }>(`${kind}.start`, source ? {
      ...payload, reference: source.reference, source_line_id: source.line_id,
    } : payload, { onSuccess: ({ job }) => setSubmitted(job), onError: setFailure });
  }

  function switchMode(next: boolean) {
    if (returning === next) return;
    lookup.current?.abort();
    setLookingUp(false);
    setSource(undefined);
    setFeedback('');
    setFailure('');
    setReturning(next);
  }

  async function confirm(job: Job) {
    setFailure('');
    setFeedback('');
    setSubmitted(job);
    await act<{ job: Job }>(`${job.kind}.confirm`, { job_id: job.id }, {
      onSuccess: ({ job: confirmed }) => setSubmitted(confirmed),
      onError: setFailure,
    });
  }

  return <>
    <PageHeading title="入库与退回">
      <div className="segment">
        <button type="button" disabled={busy || active} aria-pressed={!returning} onClick={() => switchMode(false)}>入库</button>
        <button type="button" disabled={busy || active} aria-pressed={returning} onClick={() => switchMode(true)}>退回</button>
      </div>
    </PageHeading>
    {operate && <Section title={title} actions={<Status value={state.station.status} />}>
      <form className="section-form" onSubmit={submit}>
        <label>物料条码<input ref={scan} name="barcode" required autoComplete="off" maxLength={120}
          value={barcode} readOnly={busy || active} onChange={(event) => {
            lookup.current?.abort();
            setLookingUp(false);
            setSource(undefined);
            setBarcode(event.target.value);
            setFailure('');
          }} onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
              event.preventDefault();
              void checkScan();
            }
          }} /></label>
        {returning && <button type="button" disabled={busy || active || lookingUp || !barcode.trim()}
          onClick={() => void checkScan()}>{lookingUp ? '核对中…' : '核对条码'}</button>}
        <label>交接位<select ref={handoff} name="buffer_id" required defaultValue="" disabled={busy || active}>
          <SlotOptions slots={state.slots.filter((slot) => slot.kind === 'buffer')} placeholder="请选择交接位" />
        </select></label>
        <label>目标库位<select name="slot_id" required defaultValue="" disabled={busy || active}>
          <SlotOptions slots={state.slots.filter((slot) => slot.kind === 'storage')} placeholder="请选择目标库位" />
        </select></label>
        <button type="submit" className="primary" disabled={busy || active || lookingUp || (returning && !source)}>
          开始{title}
        </button>
      </form>
      {source && <p className="receipt-detail" role="status">
        原领用单 <code>{source.reference}</code> · 出库位 <code>{source.slot_code}</code> · 原出库作业 <code>{source.job_id}</code>
      </p>}
      {failure && <div className="receipt-feedback"><Notice error>{failure}</Notice></div>}
      {current?.kind === kind && current.status === 'failed' && !failure && <div className="receipt-feedback">
        <Notice error>搬运未完成。请查看告警并核对交接位与目标库位后重试。</Notice>
      </div>}
      {feedback && <div className="receipt-feedback"><Notice>{feedback}</Notice></div>}
    </Section>}
    <Section title={`${title}任务`} actions={<div className="segment" role="group" aria-label="任务筛选">
      {jobFilters.map(([key, name]) => <button key={key} type="button" aria-pressed={filter === key}
        onClick={() => setFilter(key)}>{name}</button>)}
    </div>}>
      <TransferJobs jobs={jobs} confirmReceipt={confirm} empty={filter ? '没有符合条件的任务。' : '暂无任务。'} />
    </Section>
  </>;
}

const lineLabels: Record<string, string> = {
  pending: '待搬运', running: '搬运中', awaiting_confirmation: '待取板',
  completed: '已取走', cancelled: '已终止', failed: '位置待核对',
};
const deliveryLabels: Record<string, string> = {
  pending: '待投递', retry: '重试中', dead_letter: '待人工补传', delivered: '已接收',
};

/** 出库行的站端状态，按逐件交接语义显示。 */
export function LineStatus({ value }: { value: string }) {
  return <span className={`status status-${value}`}>{lineLabels[value] ?? label(value)}</span>;
}

/** 事实投递到 Plane 的进度，仅在收到成功回执后显示已接收。 */
export function deliveryLabel(status: string | undefined) {
  return status ? deliveryLabels[status] ?? label(status) : '—';
}

function TerminateHandoff({ job, onTerminated }: { job: Job; onTerminated: (message: string) => void }) {
  const { act, busy } = useWorkspace();
  const [confirm, setConfirm] = useState(false);
  const [reason, setReason] = useState('');
  const unfinished = job.lines.filter((line) => line.status !== 'completed');
  const picked = job.lines.length - unfinished.length;
  if (!confirm) {
    return <button type="button" className="compact" disabled={busy} onClick={() => setConfirm(true)}>终止交接</button>;
  }
  const inTransit = unfinished.some((line) => line.status === 'running');
  return <div className="inline-confirmation termination">
    <div className="termination-detail">
      <p>将终止 {unfinished.length} 件未完成物料{picked > 0 && `，已取走的 ${picked} 件记录和出库事实保留`}：</p>
      <ul className="termination-lines">
        {unfinished.map((line) => <li key={line.id}>
          <code>{line.barcode}</code> · {lineLabels[line.status]} · 最后已知 <code>{line.last_known.code}</code>
          {line.last_known.unknown && ' · 待核对'}
        </li>)}
      </ul>
      <p className="muted">
        {inTransit
          ? '在途物料的来源位和交接位将标记为待核对，并生成位置核对待办。'
          : '待取板物料保留在交接位，待搬运物料保留在来源库位。'}
        终止不生成 OUT，滞留板料按现场规程处理。
      </p>
      <label>终止原因<input name="reason" maxLength={120} value={reason} onChange={(event) => setReason(event.target.value)} /></label>
    </div>
    <button type="button" onClick={() => setConfirm(false)}>保留任务</button>
    <button type="button" className="danger" disabled={busy} onClick={async () => {
      const result = await act<{ terminated: unknown[]; picked: number }>('outbound.terminate', {
        job_id: job.id, reason: reason.trim(),
      });
      if (result) {
        setConfirm(false);
        setReason('');
        onTerminated(`已终止交接，${unfinished.length} 件未完成物料保留最后已知位置${picked ? `，已取走 ${picked} 件` : ''}。`);
      }
    }}>确认终止</button>
  </div>;
}

/** 单件候选的站内可出库性预检；最终以服务端校验为准。 */
interface Candidate { barcode: string; slot?: Slot; reason?: string }

/** 按当前领用单及来源库位核对去重后的条码。 */
function evaluate(barcodes: string[], authorized: string[], slots: Slot[]): Candidate[] {
  const byBarcode = new Map(slots.filter((slot) => slot.kind === 'storage' && slot.barcode)
    .map((slot) => [slot.barcode, slot]));
  const intended = new Set(authorized);
  return barcodes.map((barcode) => {
    const slot = byBarcode.get(barcode);
    if (!intended.has(barcode)) return { barcode, slot, reason: '不在已发放领用单' };
    if (!slot) return { barcode, reason: '存储位没有此条码' };
    if (slot.occupancy === 'unknown') return { barcode, slot, reason: '位置待核对' };
    if (!slot.enabled) return { barcode, slot, reason: '库位已停用' };
    if (slot.reserved_by) return { barcode, slot, reason: '库位已预留' };
    return { barcode, slot };
  });
}

function Outbound() {
  const { state, operate, act, busy } = useWorkspace();
  const [reference, setReference] = useState('');
  const [barcodes, setBarcodes] = useState('');
  const [feedback, setFeedback] = useState('');
  const [failure, setFailure] = useState('');
  const [unconfirmed, setUnconfirmed] = useState<{ reference: string; barcodes: string[] }>();
  const [intentFeedback, setIntentFeedback] = useState('');
  const [filter, setFilter] = useState<JobFilter>('');
  const [intentFilter, setIntentFilter] = useState<'' | 'issued' | 'revoked'>('');
  const jobs = jobFilter(state.jobs.filter((job) => job.kind === 'outbound'), filter);
  const issued = state.intents.filter((intent) => intent.status === 'issued');
  const selectedIntent = issued.find((intent) => intent.reference === reference.trim());
  const scanned = [...new Set(barcodes.split(/[\n\r,，]+/).map((value) => value.trim()).filter(Boolean))];
  const candidates = reference.trim() ? evaluate(scanned, selectedIntent?.barcodes ?? [], state.slots) : [];
  const ready = candidates.filter((candidate) => !candidate.reason).map((candidate) => candidate.barcode);
  const intents = intentFilter ? state.intents.filter((intent) => intent.status === intentFilter) : state.intents;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const payload = unconfirmed ?? { reference: reference.trim(), barcodes: ready };
    if (!payload.reference || !payload.barcodes.length) return;
    setFeedback('');
    setFailure('');
    setIntentFeedback('');
    if (await act('outbound.start', payload, {
      onError: (message, error) => {
        setFailure(message);
        const rejected = error instanceof RequestError && error.status >= 400 && error.status < 500;
        // 未收到明确拒绝时用原载荷重试，以复用幂等键并查询首次结果。
        setUnconfirmed(rejected ? undefined : payload);
      },
    })) {
      setUnconfirmed(undefined);
      const sent = new Set(payload.barcodes);
      const blocked = scanned.filter((barcode) => !sent.has(barcode));
      if (!blocked.length) setReference('');
      setBarcodes(blocked.join('\n'));
      setFeedback(`已创建出库任务 · ${sent.size} 件${blocked.length ? `，另有 ${blocked.length} 件未提交` : ''}。`);
    }
  }

  return <>
    <PageHeading title="出库" />
    {operate && <Section title="领用出库">
      {failure && <div className="receipt-feedback"><Notice error>{failure}</Notice></div>}
      <form className="section-form" onSubmit={submit}>
          <label>领用单<input name="reference" list="outbound-intents" value={reference} required maxLength={120}
            autoComplete="off" placeholder="选择或输入已发放领用单" disabled={busy}
            onChange={(event) => {
              const value = event.target.value;
              setReference(value);
              setUnconfirmed(undefined);
              const intent = issued.find((item) => item.reference === value);
              if (intent) setBarcodes(intent.barcodes.join('\n'));
            }} /></label>
          <datalist id="outbound-intents">{issued.map((intent) => <option key={intent.reference} value={intent.reference} />)}</datalist>
          <label className="wide-field">物料条码<textarea name="barcodes" rows={3} value={barcodes} disabled={busy}
            onChange={(event) => { setBarcodes(event.target.value); setUnconfirmed(undefined); }}
            required placeholder="每行一个条码，或选择领用单后自动填入" /></label>
        <button type="submit" className="primary" disabled={busy || (!unconfirmed && !ready.length)}>
          {unconfirmed ? '重试出库提交' : '开始出库'}
        </button>
      </form>
      {candidates.length > 0 && <div className="candidates" aria-label="出库候选核对">
        <div className="candidates-summary">
          <span>可出库 <strong>{ready.length}</strong></span>
          <span>阻断 <strong>{candidates.length - ready.length}</strong></span>
          {!!ready.length && ready.length < candidates.length && <span className="muted">仅提交可出库条码</span>}
        </div>
        <ul>{candidates.map((candidate) => <li key={candidate.barcode}>
          <code>{candidate.barcode}</code>
          <span className="candidate-slot">{candidate.slot ? <>{candidate.slot.code} · {label(candidate.slot.status)}</> : '—'}</span>
          <span className={`candidate-reason${candidate.reason ? ' blocked' : ''}`}>{candidate.reason ?? '可出库'}</span>
        </li>)}</ul>
      </div>}
      {candidates.length > 0 && !ready.length && <p className="muted block-hint" role="status">
        没有可出库的条码：请核对领用单与站内占用后再提交。
      </p>}
      {reference.trim() && !selectedIntent && <p className="muted block-hint" role="status">
        该领用单尚未发放或不在当前站点的有效意图中。
      </p>}
    </Section>}
    {state.intents.length > 0 && <Section title="领用意图" actions={<>
      <div className="segment" role="group" aria-label="领用意图筛选">
        {([['', '全部'], ['issued', '已发放'], ['revoked', '已撤销']] as const).map(([key, name]) =>
          <button key={key} type="button" aria-pressed={intentFilter === key} onClick={() => setIntentFilter(key)}>{name}</button>)}
      </div>
      {operate && state.material_sink === 'plane' &&
      <button type="button" className="compact" disabled={busy} onClick={() => void act<{ synced: number; revoked: number }>('intents.sync', {}, {
        onSuccess: (result) => setIntentFeedback(`已同步 ${result.synced} 张领用单，撤销 ${result.revoked} 张。`),
      })}>刷新领用单</button>}
    </>}>
      {intentFeedback && <div className="receipt-feedback"><Notice>{intentFeedback}</Notice></div>}
      <DataTable name="领用意图" data={intents} columns={intentColumns}
        empty={intentFilter ? '没有符合条件的领用意图。' : '暂无领用意图。'} />
    </Section>}
    <Section title="出库任务" actions={<div className="segment" role="group" aria-label="出库任务筛选">
      {jobFilters.map(([key, name]) => <button key={key} type="button" aria-pressed={filter === key}
        onClick={() => setFilter(key)}>{name}</button>)}
    </div>}>
      {feedback && <div className="receipt-feedback"><Notice>{feedback}</Notice></div>}
      <OutboundJobs jobs={jobs} onTerminated={setFeedback} empty={filter ? '没有符合条件的出库任务。' : '暂无出库任务。'} />
    </Section>
  </>;
}

const intentColumns: ColumnDef<StationState['intents'][number], unknown>[] = [
  { header: '领用单', accessorKey: 'reference', cell: ({ row }) => <code>{row.original.reference}</code> },
  { header: '来源', accessorKey: 'source', cell: ({ row }) => label(row.original.source) },
  { header: '状态', accessorKey: 'status', cell: ({ row }) => <Status value={row.original.status} /> },
  { header: '待出库条码', accessorKey: 'barcodes', cell: ({ row }) => row.original.barcodes.length
    ? <span className="intent-barcodes">{row.original.barcodes.map((barcode) => <code key={barcode}>{barcode}</code>)}</span>
    : <span className="muted">—</span> },
];

function OutboundJobs({ jobs, onTerminated, empty = '暂无出库任务。' }: {
  jobs: Job[]; onTerminated: (message: string) => void; empty?: string;
}) {
  const { state, operate, act, busy } = useWorkspace();
  const slots = new Map(state.slots.map((slot) => [slot.id, slot]));
  const deliveries = new Map(state.outbox.filter((event) => event.kind === 'OUT' && event.line_id)
    .map((event) => [event.line_id!, event.status]));
  const confirmations = jobs.filter((job) => job.status === 'awaiting_confirmation').length;
  const columns: ColumnDef<Job, unknown>[] = [
    { header: '领用单', accessorKey: 'reference', cell: ({ row }) => {
      const job = row.original;
      const picked = job.lines.filter((line) => line.status === 'completed').length;
      return <div className="cell-stack">
        <code>{job.reference || '—'}</code>
        <span className="muted">已取走 {picked} / {job.lines.length}</span>
      </div>;
    } },
    { header: '任务状态', accessorKey: 'status', cell: ({ row }) => <Status value={row.original.status} /> },
    { header: '物料', id: 'lines', cell: ({ row }) => {
      const job = row.original;
      return <ul className="job-lines">
        {job.lines.map((line) => <li key={line.id}>
          <code>{line.barcode || '—'}</code>
          <span>{line.slot_id && slots.get(line.slot_id)?.code} → {line.buffer_id ? slots.get(line.buffer_id)?.code : '—'}</span>
          <LineStatus value={line.status} />
          {['awaiting_confirmation', 'cancelled', 'failed'].includes(line.status) && <span className="muted">
            最后已知 {line.last_known.code}{line.last_known.unknown && ' · 待核对'}
          </span>}
          {line.arrived_at && <span className="muted">搬运完成 {time(line.arrived_at)}</span>}
          <span className="muted">Plane {deliveryLabel(deliveries.get(line.id))}</span>
          {operate && line.status === 'awaiting_confirmation' && <button
            className="compact" type="button" disabled={busy} onClick={() =>
              void act('outbound.confirm', { job_id: job.id, line_id: line.id })}>确认出库</button>}
        </li>)}
      </ul>;
    } },
    { header: '创建时间', accessorKey: 'created_at', cell: ({ row }) => time(row.original.created_at) },
  ];
  if (operate) columns.push({
    id: 'actions', header: '操作', cell: ({ row }) => {
      const job = row.original;
      if (!['pending', 'running', 'awaiting_confirmation'].includes(job.status)) return null;
      if (job.lines.every((line) => line.status === 'pending')) return <CancelJob job={job} />;
      return <TerminateHandoff job={job} onTerminated={onTerminated} />;
    },
  });
  return <>
    {confirmations > 0 && <p className="muted handoff-hint">当前交接 {confirmations} 件待取板，确认取走仅作用于所选物料。</p>}
    <DataTable name="出库任务" data={jobs} columns={columns} empty={empty} />
  </>;
}

function TransferJobs({ jobs, confirmReceipt, empty = '暂无任务。' }: {
  jobs: Job[]; confirmReceipt?: (job: Job) => Promise<void>; empty?: string;
}) {
  const { state, operate, busy } = useWorkspace();
  const slots = new Map(state.slots.map((slot) => [slot.id, slot.code]));
  const columns: ColumnDef<Job, unknown>[] = [
    { header: '单据', accessorKey: 'reference', cell: ({ row }) => {
      const source = row.original.lines[0]?.return_source;
      return <>
        <code>{row.original.reference || '—'}</code>
        {source && <div className="muted" title={source.job_id}>原出库 {source.slot_code} · {source.job_id.slice(0, 8)}</div>}
      </>;
    } },
    { header: '任务状态', accessorKey: 'status', cell: ({ row }) => <Status value={row.original.status} /> },
    { header: '物料', id: 'lines', cell: ({ row }) => {
      const job = row.original;
      return <ul className="job-lines">
        {job.lines.map((line) => <li key={line.id}>
          <code>{line.barcode || '—'}</code>
          <span>{line.buffer_id && slots.get(line.buffer_id)} → {slots.get(line.slot_id ?? '')}</span>
          <span className="muted">
            {line.status === 'pending' ? '等待派发' : line.status === 'running' ? '搬运中'
              : line.status === 'awaiting_confirmation' ? '搬运已到位，等待确认' : label(line.status)}
          </span>
        </li>)}
      </ul>;
    } },
    { header: '创建时间', accessorKey: 'created_at', cell: ({ row }) => time(row.original.created_at) },
  ];
  if (operate) columns.push({
    id: 'actions', header: '操作', cell: ({ row }) => {
      const job = row.original;
      return <div className="actions">
        {confirmReceipt && job.status === 'awaiting_confirmation' && <button className="compact primary"
          type="button" disabled={busy} onClick={() => void confirmReceipt(job)}>
          确认{label(job.kind)}
        </button>}
        {job.status === 'pending' && <CancelJob job={job} />}
      </div>;
    },
  });
  return <DataTable name="任务明细" data={jobs} columns={columns} empty={empty} />;
}

type Schedule = StationState['schedules'][number];
type Difference = NonNullable<Job['differences']>[number];
type Choice = { decision: 'apply' | 'keep'; reason: string };
type ReviewResult = { reviewed: number; failed: { code: string; message: string }[]; remaining: number };

/** 定时计划最近一次到期的结果；可点击定位到对应盘点作业。 */
function ScheduleResult({ schedule, open }: { schedule: Schedule; open: (id: string) => void }) {
  if (!schedule.last_attempt_at || !schedule.last_result) return <span className="muted">—</span>;
  return <span className="cell-stack">
    <span><Status value={schedule.last_result} /> · {time(schedule.last_attempt_at)}</span>
    {schedule.last_result === 'failed' && schedule.last_detail && <span className="muted">{schedule.last_detail}</span>}
    {schedule.last_result === 'started' && schedule.last_job_id
      && <button type="button" className="slot-link" onClick={() => open(schedule.last_job_id!)}>查看作业</button>}
    {schedule.last_result === 'deferred_busy' && <span className="muted">范围内有活动作业，空闲后自动重试</span>}
  </span>;
}

export function Stocktake() {
  const { state, act, busy, review, operate } = useWorkspace();
  const [params, setParams] = useSearchParams();
  const record = useRef<HTMLSelectElement>(null);
  const selected = params.get('job');
  const jobs = state.jobs.filter((job) => job.kind === 'stocktake');
  const current = jobs.find((job) => job.id === selected) ?? jobs[0];
  const zones = [...new Set(state.slots.map((slot) => slot.zone))].sort();
  const scopeOptions = <><option value="all">全站</option>{zones.map((zone) => <option key={zone}>{zone}</option>)}</>;

  async function start(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    await act<{ job: Job }>('stocktake.start', { scope: read(data, 'scope') }, {
      onSuccess: ({ job }) => setParams({ job: job.id }),
    });
  }

  async function createSchedule(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    if (await act('schedule.create', { scope: read(data, 'scope'), interval_minutes: Number(data.get('interval_minutes')) })) form.reset();
  }

  const scheduleColumns: ColumnDef<Schedule, unknown>[] = [
    { header: '盘点范围', accessorKey: 'scope', cell: ({ row }) => label(row.original.scope) },
    { header: '周期（分钟）', accessorKey: 'interval_minutes' },
    { header: '状态', accessorKey: 'enabled', cell: ({ row }) => row.original.enabled ? '启用' : '停用' },
    { header: '下次运行', accessorKey: 'next_run_at', cell: ({ row }) => row.original.enabled ? time(row.original.next_run_at) : '—' },
    { id: 'last', header: '上次触发', cell: ({ row }) => <ScheduleResult schedule={row.original} open={(id) => {
      setParams({ job: id });
      record.current?.focus();
    }} /> },
  ];
  if (review) scheduleColumns.push({
    id: 'actions', header: '操作', cell: ({ row }) => row.original.enabled && <button className="compact" type="button"
      disabled={busy} onClick={() => void act('schedule.disable', { schedule_id: row.original.id })}>停用计划</button>,
  });

  return <>
    <PageHeading title="盘点" />
    {operate && <Section title="即时盘点">
      <form className="section-form" onSubmit={start}>
        <label>盘点范围<select name="scope">{scopeOptions}</select></label>
        <button type="submit" className="primary" disabled={busy}>开始盘点</button>
      </form>
    </Section>}
    <Section title="盘点任务" actions={current && <Status value={current.status} />}>
      {current
        ? <>
            <div className="section-form">
              <label>盘点记录<select ref={record} value={current.id} onChange={(event) => setParams({ job: event.target.value })}>
                {jobs.map((job) => <option key={job.id} value={job.id}>
                  {time(job.created_at)} · {label(job.scope ?? 'all')} · {label(job.status)}
                </option>)}
              </select></label>
            </div>
            <StocktakeDetail key={current.id} job={current} />
          </>
        : <p className="empty-block">暂无盘点任务。</p>}
    </Section>
    <Section title="定时盘点">
      {review && <form className="section-form" onSubmit={createSchedule}>
        <label>计划范围<select name="scope">{scopeOptions}</select></label>
        <label>间隔分钟<input name="interval_minutes" type="number" min={1} max={43200} step={1} required /></label>
        <button type="submit" className="primary" disabled={busy}>创建计划</button>
      </form>}
      <DataTable name="定时盘点" data={state.schedules} columns={scheduleColumns} empty="暂无盘点计划。" />
    </Section>
  </>;
}

function StocktakeDetail({ job }: { job: Job }) {
  const { state, act, busy, operate, review } = useWorkspace();
  const [emptySlot, setEmptySlot] = useState(false);
  const [readFailed, setReadFailed] = useState(false);
  const [rereading, setRereading] = useState('');
  const [filter, setFilter] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  const [choices, setChoices] = useState<Record<string, Choice>>({});
  const [feedback, setFeedback] = useState('');
  const [failure, setFailure] = useState('');
  const slots = job.observations ?? [];
  const completed = slots.filter((slot) => slot.recorded).length;
  const failedReads = slots.filter((slot) => slot.read_failed).length;
  const differences = job.differences ?? [];
  const undecided = differences.filter((row) => !row.decision);
  const reviewing = review && job.status === 'awaiting_review';
  const shown = filter ? differences.filter((row) => row.kind === filter) : differences;
  const counts = ['extra', 'missing', 'mismatch', 'read_failed']
    .map((kind) => [kind, differences.filter((row) => row.kind === kind).length] as const)
    .filter(([, count]) => count > 0);
  const events = state.outbox.filter((event) => event.job_id === job.id);
  const snapshot = events.find((event) => event.kind === 'SNAPSHOT');
  const adjustments = events.filter((event) => event.kind === 'ADJUST');
  const chosen = undecided.filter((row) => selected.includes(row.slot_id));

  function toggle(slotId: string) {
    setSelected((current) => current.includes(slotId)
      ? current.filter((id) => id !== slotId) : [...current, slotId]);
  }

  function choose(slotId: string, patch: Partial<Choice>) {
    setChoices((current) => {
      const base: Choice = current[slotId] ?? { decision: 'apply', reason: '' };
      return { ...current, [slotId]: { ...base, ...patch } };
    });
  }

  async function observe(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const slotId = rereading || read(data, 'slot_id');
    const none = emptySlot || readFailed;
    const recorded = await act('stocktake.observe', {
      job_id: job.id, slot_id: slotId, barcode: none ? null : read(data, 'barcode'), read_failed: readFailed,
    });
    if (recorded) {
      setFeedback(`已记录 ${slots.find((slot) => slot.slot_id === slotId)?.code ?? ''}${readFailed ? '（读取失败）' : ''}。`);
      form.reset();
      setEmptySlot(false);
      setReadFailed(false);
      setRereading('');
      form.querySelector<HTMLSelectElement>('[name="slot_id"]')?.focus();
    }
  }

  async function submitReview() {
    const decisions = chosen.map((row) => ({
      slot_id: row.slot_id,
      decision: row.read_failed ? 'keep' : choices[row.slot_id]?.decision ?? 'apply',
      reason: choices[row.slot_id]?.reason ?? '',
    }));
    if (!decisions.length) return;
    setFeedback('');
    setFailure('');
    await act<ReviewResult>('stocktake.review', { job_id: job.id, decisions }, {
      onSuccess: (result) => {
        setSelected([]);
        setFeedback(`已复核 ${result.reviewed} 项，剩余 ${result.remaining} 项。`);
        if (result.failed.length) setFailure(result.failed.map((item) => item.message).join(' '));
      },
      onError: setFailure,
    });
  }

  const differenceColumns: ColumnDef<Difference, unknown>[] = [];
  if (reviewing) differenceColumns.push({
    id: 'select', header: '复核', cell: ({ row }) => <input type="checkbox"
      aria-label={`选择 ${row.original.code}`}
      checked={selected.includes(row.original.slot_id)} disabled={busy}
      onChange={() => toggle(row.original.slot_id)} />,
  });
  differenceColumns.push(
    { header: '库位', accessorKey: 'code', cell: ({ row }) => <code>{row.original.code}</code> },
    { header: '账面条码', accessorKey: 'expected', cell: ({ row }) => <code>{row.original.expected || '—'}</code> },
    { header: '实盘条码', accessorKey: 'observed', cell: ({ row }) => row.original.read_failed
      ? <Status value="read_failed" /> : <code>{row.original.observed || '空位'}</code> },
    { header: '差异', accessorKey: 'kind', cell: ({ row }) => label(row.original.kind) },
  );
  differenceColumns.push({
    id: 'decision', header: '决策', cell: ({ row }) => {
      const item = row.original;
      if (item.decision) return <span>{label(item.decision)}{item.reason && <span className="muted"> · {item.reason}</span>}</span>;
      if (!reviewing) return <span className="muted">—</span>;
      if (item.read_failed) return <span>{label('keep')}</span>;
      return <select aria-label={`${item.code} 复核决策`} value={choices[item.slot_id]?.decision ?? 'apply'}
        disabled={busy} onChange={(event) => choose(item.slot_id, { decision: event.target.value as Choice['decision'] })}>
        <option value="apply">{label('apply')}</option>
        <option value="keep">{label('keep')}</option>
      </select>;
    },
  });
  differenceColumns.push({
    id: 'reason', header: '原因', cell: ({ row }) => {
      const item = row.original;
      if (item.decision) return <span className="muted">{item.reviewed_by || '系统'} · {time(item.reviewed_at ?? '')}</span>;
      if (!reviewing) return <span className="muted">—</span>;
      return <span className="review-reason">
        <input aria-label={`${item.code} 复核原因`} maxLength={120} value={choices[item.slot_id]?.reason ?? ''}
          disabled={busy} onChange={(event) => choose(item.slot_id, { reason: event.target.value })} />
        {item.read_failed && operate && <button type="button" className="compact" disabled={busy}
          onClick={() => setRereading(item.slot_id)}>重读</button>}
      </span>;
    },
  });

  return <>
    {operate && (job.status === 'running' || rereading) && <form className="section-form" onSubmit={observe}>
      {job.status === 'running'
        ? <label>盘点库位<select name="slot_id" defaultValue="" required>
            <option value="">请选择库位</option>
            {slots.map((slot) => <option key={slot.slot_id} value={slot.slot_id}>
              {slot.code}{slot.recorded && (slot.read_failed ? ' · 读取失败' : slot.barcode ? ` · ${slot.barcode}` : ' · 已记为空')}
            </option>)}
          </select></label>
        : <input type="hidden" name="slot_id" value={rereading} />}
      <label>观测条码<input name="barcode" disabled={emptySlot || readFailed} required={!emptySlot && !readFailed}
        autoComplete="off" maxLength={120} /></label>
      <label className="checkbox"><input type="checkbox" checked={emptySlot} onChange={(event) => setEmptySlot(event.target.checked)} />空库位</label>
      <label className="checkbox"><input type="checkbox" checked={readFailed} onChange={(event) => setReadFailed(event.target.checked)} />读取失败</label>
      <button type="submit" className="primary" disabled={busy}>{rereading ? '记录重读' : '记录观测'}</button>
      {rereading && <button type="button" onClick={() => { setRereading(''); setReadFailed(false); }}>取消重读</button>}
    </form>}
    {job.status === 'running' && <p className="muted stocktake-progress">
      已记录 {completed} / {slots.length} 库位{failedReads > 0 && ` · 读取失败 ${failedReads}`}，读取失败可在复核阶段重读或按账面保留。
    </p>}
    {differences.length > 0 && ['awaiting_review', 'completed'].includes(job.status) && <>
      <div className="action-strip stocktake-filters">
        <div className="segment" role="group" aria-label="差异筛选">
          <button type="button" aria-pressed={!filter} onClick={() => setFilter('')}>全部 {differences.length}</button>
          {counts.map(([kind, count]) => <button key={kind} type="button" aria-pressed={filter === kind}
            onClick={() => setFilter(kind)}>{label(kind)} {count}</button>)}
        </div>
        <span className="muted">已复核 {differences.length - undecided.length} / {differences.length} 项</span>
      </div>
      <DataTable name="盘点差异" data={shown} columns={differenceColumns}
        empty={differences.length ? '该类型没有差异。' : '未发现盘点差异。'} />
      {reviewing && <div className="action-strip">
        <button type="button" className="primary" disabled={busy || !chosen.length} onClick={() => void submitReview()}>提交复核</button>
        <span className="muted">已选 {chosen.length} 项 · 未选 {undecided.length - chosen.length} 项</span>
      </div>}
    </>}
    {feedback && <div className="receipt-feedback"><Notice>{feedback}</Notice></div>}
    {failure && <div className="receipt-feedback"><Notice error>{failure}</Notice></div>}
    <div className="action-strip stocktake-result">
      <span>站端 <Status value={job.status} />{job.status === 'awaiting_review' && <span className="muted"> · 待复核 {undecided.length} 项</span>}</span>
      <span className="muted">{job.scope === 'all'
        ? `全站快照 ${snapshot ? deliveryLabel(snapshot.status) : job.status === 'completed' ? '未生成（含待核对位）' : '待复核完成'}`
        : '选区盘点不生成全站快照'}</span>
      {adjustments.length > 0 && <span className="muted">库存调整 {adjustments.map((event) => deliveryLabel(event.status)).join('、')}</span>}
    </div>
    {(operate || review) && <div className="action-strip">
      {operate && job.status === 'running' && <>
        <button type="button" disabled={busy || completed < slots.length}
          onClick={() => void act('stocktake.submit', { job_id: job.id })}>提交盘点</button>
        <span className="muted">{completed} / {slots.length} 库位已记录</span>
      </>}
      {operate && <CancelJob job={job} />}
    </div>}
  </>;
}

