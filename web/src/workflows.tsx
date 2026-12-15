import type { ColumnDef } from '@tanstack/react-table';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { errorMessage, request, stationPath, type Job, type ReturnSource, type Slot, type StationState } from './api';
import { DataTable, label, Notice, PageHeading, Section, Status, time, useWorkspace } from './ui';

const canCancel = ['pending', 'awaiting_confirmation', 'running', 'awaiting_review'];

/** 提取文本字段，去除扫描仪可能输入的首尾空白。 */
function read(form: FormData, name: string): string {
  return String(form.get(name) ?? '').trim();
}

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
    <button type="button" className="compact" disabled={busy} onClick={async () => {
      if (await act('job.cancel', { job_id: job.id })) setConfirm(false);
    }}>确认取消</button>
  </div>;
}

export function Transfer({ mode }: { mode: 'inbound' | 'outbound' }) {
  return mode === 'inbound' ? <Receive /> : <Outbound />;
}

function Receive() {
  const [returning, setReturning] = useState(false);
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
  const jobs = state.jobs.filter((job) => job.kind === kind);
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
    <Section title={`${title}任务`}>
      <TransferJobs jobs={jobs} confirmReceipt={confirm} />
    </Section>
  </>;
}

function Outbound() {
  const { state, operate, act, busy } = useWorkspace();
  const [reference, setReference] = useState('');
  const [barcodes, setBarcodes] = useState('');
  const jobs = state.jobs.filter((job) => job.kind === 'outbound');

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const scanned = [...new Set(barcodes.split(/[\n\r,，]+/).map((value) => value.trim()).filter(Boolean))];
    if (!scanned.length || !reference.trim()) return;
    if (await act('outbound.start', { reference: reference.trim(), barcodes: scanned })) {
      setReference('');
      setBarcodes('');
    }
  }

  return <>
    <PageHeading title="出库" />
    {operate && <Section title="领用出库">
      <form className="section-form" onSubmit={submit}>
          <label>领用单<input name="reference" list="outbound-intents" value={reference} required maxLength={120}
            onChange={(event) => {
              const value = event.target.value;
              setReference(value);
              const intent = state.intents.find((item) => item.reference === value);
              if (intent) setBarcodes(intent.barcodes.join('\n'));
            }} /></label>
          <datalist id="outbound-intents">{state.intents.map((intent) => <option key={intent.reference} value={intent.reference} />)}</datalist>
          <label className="wide-field">物料条码<textarea name="barcodes" rows={3} value={barcodes}
            onChange={(event) => setBarcodes(event.target.value)} required placeholder="每行一个条码" /></label>
        <button type="submit" className="primary" disabled={busy}>开始出库</button>
      </form>
    </Section>}
    <Section title="出库任务">
      <TransferJobs jobs={jobs} />
    </Section>
  </>;
}

function TransferJobs({ jobs, confirmReceipt }: { jobs: Job[]; confirmReceipt?: (job: Job) => Promise<void> }) {
  const { state, operate, act, busy } = useWorkspace();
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
          {job.kind !== 'outbound' && line.buffer_id && <span>{slots.get(line.buffer_id)} →</span>}
          <span>{line.slot_id && slots.get(line.slot_id)}</span>
          {job.kind === 'outbound' ? <Status value={line.status} /> : <span className="muted">
            {line.status === 'pending' ? '等待模拟搬运回报' : line.status === 'awaiting_confirmation' ? '模拟搬运已到位' : label(line.status)}
          </span>}
          {operate && job.kind === 'outbound' && line.status === 'awaiting_confirmation' && <button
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
      return <div className="actions">
        {confirmReceipt && job.status === 'awaiting_confirmation' && <button className="compact primary"
          type="button" disabled={busy} onClick={() => void confirmReceipt(job)}>
          确认{label(job.kind)}
        </button>}
        {(job.kind === 'outbound' || job.status === 'pending') && <CancelJob job={job} />}
      </div>;
    },
  });
  return <DataTable name="任务明细" data={jobs} columns={columns} empty="暂无任务。" />;
}

type Schedule = StationState['schedules'][number];
type Difference = NonNullable<Job['differences']>[number];

const differenceColumns: ColumnDef<Difference, unknown>[] = [
  { header: '库位', accessorKey: 'code', cell: ({ row }) => <code>{row.original.code}</code> },
  { header: '账面条码', accessorKey: 'expected', cell: ({ row }) => <code>{row.original.expected || '—'}</code> },
  { header: '实盘条码', accessorKey: 'observed', cell: ({ row }) => <code>{row.original.observed || '—'}</code> },
  { header: '差异', accessorKey: 'kind', cell: ({ row }) => label(row.original.kind) },
];

export function Stocktake() {
  const { state, act, busy, review, operate } = useWorkspace();
  const [selected, setSelected] = useState('');
  const jobs = state.jobs.filter((job) => job.kind === 'stocktake');
  const current = jobs.find((job) => job.id === selected) ?? jobs[0];
  const zones = [...new Set(state.slots.map((slot) => slot.zone))].sort();
  const scopeOptions = <><option value="all">全站</option>{zones.map((zone) => <option key={zone}>{zone}</option>)}</>;

  async function start(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    if (await act('stocktake.start', { scope: read(data, 'scope') })) setSelected('');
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
              <label>盘点记录<select value={current.id} onChange={(event) => setSelected(event.target.value)}>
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
  const { act, busy, operate, review } = useWorkspace();
  const [emptySlot, setEmptySlot] = useState(false);
  const slots = job.observations ?? [];
  const completed = slots.filter((slot) => slot.recorded).length;
  const [observed, setObserved] = useState('');

  async function observe(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const barcode = read(data, 'barcode');
    if (!emptySlot && !barcode) return;
    if (await act('stocktake.observe', { job_id: job.id, slot_id: read(data, 'slot_id'), barcode: emptySlot ? null : barcode })) {
      setObserved(slots.find((slot) => slot.slot_id === read(data, 'slot_id'))?.code ?? '');
      form.reset();
      setEmptySlot(false);
      form.querySelector<HTMLSelectElement>('[name="slot_id"]')?.focus();
    }
  }

  return <>
    {operate && job.status === 'running' && <>
      <form className="section-form" onSubmit={observe}>
        <label>盘点库位<select name="slot_id" defaultValue="" required>
          <option value="">请选择库位</option>
          {slots.map((slot) => <option key={slot.slot_id} value={slot.slot_id}>
            {slot.code}{slot.recorded && (slot.barcode ? ` · ${slot.barcode}` : ' · 已记为空')}
          </option>)}
        </select></label>
        <label>观测条码<input name="barcode" disabled={emptySlot} required={!emptySlot} autoComplete="off" maxLength={120} /></label>
        <label className="checkbox"><input type="checkbox" checked={emptySlot} onChange={(event) => setEmptySlot(event.target.checked)} />空库位</label>
        <button type="submit" className="primary" disabled={busy}>记录观测</button>
        {observed && <span role="status" className="muted">已记录 {observed}</span>}
      </form>
    </>}
    {job.differences && ['awaiting_review', 'completed'].includes(job.status) && <DataTable name="盘点差异"
      data={job.differences} columns={differenceColumns} empty="未发现盘点差异。" />}
    {(operate || review) && <div className="action-strip">
      {operate && job.status === 'running' && <>
        <button type="button" disabled={busy || completed < slots.length}
          onClick={() => void act('stocktake.submit', { job_id: job.id })}>提交盘点</button>
        <span className="muted">{completed} / {slots.length} 库位已记录</span>
      </>}
      {review && job.status === 'awaiting_review' && <button type="button" disabled={busy} className="primary"
        onClick={() => void act('stocktake.approve', { job_id: job.id })}>复核通过</button>}
      {operate && <CancelJob job={job} />}
    </div>}
  </>;
}
