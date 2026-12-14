import type { ColumnDef } from '@tanstack/react-table';
import { useState, type FormEvent } from 'react';
import type { Job, Slot, StationState } from './api';
import { DataTable, label, PageHeading, Section, Status, time, useWorkspace } from './ui';

const canCancel = ['pending', 'awaiting_confirmation', 'running', 'awaiting_review'];

/** 提取文本字段，去除扫描仪可能输入的首尾空白。 */
function read(form: FormData, name: string): string {
  return String(form.get(name) ?? '').trim();
}

function SlotOptions({ slots, placeholder = '请选择库位' }: { slots: Slot[]; placeholder?: string }) {
  return <><option value="">{placeholder}</option>
    {slots.map((slot) => <option key={slot.id} value={slot.id}>{slot.code} · {slot.zone}</option>)}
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
  const [returning, setReturning] = useState(false);
  const { state, operate, act, busy } = useWorkspace();
  const kind = mode === 'outbound' ? mode : returning ? 'return' : 'inbound';
  const title = label(kind);
  const slots = state.slots.filter((slot) => slot.status === 'empty');
  const [reference, setReference] = useState('');
  const [barcodes, setBarcodes] = useState('');
  const jobs = state.jobs.filter((job) => job.kind === kind);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    if (kind === 'outbound') {
      const scanned = [...new Set(barcodes.split(/[\n\r,，]+/).map((value) => value.trim()).filter(Boolean))];
      if (!scanned.length || !reference.trim()) return;
      if (await act('outbound.start', { reference: reference.trim(), barcodes: scanned })) {
        setReference('');
        setBarcodes('');
      }
      return;
    }
    const barcode = read(data, 'barcode');
    if (!barcode) return;
    const payload = { barcode, slot_id: read(data, 'slot_id'), buffer_id: read(data, 'buffer_id') };
    if (await act(`${kind}.start`, kind === 'return' ? { ...payload, reference: read(data, 'reference') } : payload)) {
      form.reset();
      form.querySelector<HTMLInputElement>('[name="barcode"]')?.focus();
    }
  }

  return <>
    <PageHeading title={mode === 'inbound' ? '入库与退回' : '出库'}>
      {mode === 'inbound' && <div className="segment">
        <button type="button" aria-pressed={!returning} onClick={() => setReturning(false)}>入库</button>
        <button type="button" aria-pressed={returning} onClick={() => setReturning(true)}>退回</button>
      </div>}
    </PageHeading>
    {operate && <Section title={kind === 'outbound' ? '领用出库' : title}>
      <form key={kind} className="section-form" onSubmit={submit}>
        {kind === 'outbound' ? <>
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
        </> : <>
          <label>物料条码<input name="barcode" required autoComplete="off" maxLength={120} /></label>
          {kind === 'return' && <label>领用单<input name="reference" required maxLength={120} /></label>}
          <label>存储位<select name="slot_id" required defaultValue="">
            <SlotOptions slots={slots.filter((slot) => slot.kind === 'storage')} placeholder="请选择存储位" />
          </select></label>
          <label>缓冲位<select name="buffer_id" required defaultValue="">
            <SlotOptions slots={slots.filter((slot) => slot.kind === 'buffer')} placeholder="请选择缓冲位" />
          </select></label>
        </>}
        <button type="submit" className="primary" disabled={busy}>开始{title}</button>
      </form>
    </Section>}
    <Section title={`${title}任务`}>
      <TransferJobs jobs={jobs} />
    </Section>
  </>;
}

function TransferJobs({ jobs }: { jobs: Job[] }) {
  const { state, operate, act, busy } = useWorkspace();
  const slots = new Map(state.slots.map((slot) => [slot.id, slot.code]));
  const columns: ColumnDef<Job, unknown>[] = [
    { header: '单据', accessorKey: 'reference', cell: ({ row }) => <code>{row.original.reference || '—'}</code> },
    { header: '任务状态', accessorKey: 'status', cell: ({ row }) => <Status value={row.original.status} /> },
    { header: '物料', id: 'lines', cell: ({ row }) => {
      const job = row.original;
      return <ul className="job-lines">
        {job.lines.map((line) => <li key={line.id}>
          <code>{line.barcode || '—'}</code><span>{line.slot_id && slots.get(line.slot_id)}</span><Status value={line.status} />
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
        {job.kind !== 'outbound' && job.status === 'awaiting_confirmation' && <button className="compact primary"
          type="button" disabled={busy} onClick={() => void act(`${job.kind}.confirm`, { job_id: job.id })}>
          确认{label(job.kind)}
        </button>}
        <CancelJob job={job} />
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
