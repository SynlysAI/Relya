import type { ColumnDef } from '@tanstack/react-table';
import { ArrowUpRight, Lightbulb, LightbulbOff, Pause, Play, Power, Square } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router';
import type { Job, Slot, StationState } from './api';
import { todoColumns } from './records';
import { AnimatedNumber, DataTable, label, PageHeading, Section, Status, time, useWorkspace } from './ui';

/** 作业进度：出入库按行、盘点按已记录观测。 */
function progress(job: Job): { done: number; total: number } {
  if (job.kind === 'stocktake' && job.observations) {
    return { done: job.observations.filter((row) => row.recorded).length, total: job.observations.length };
  }
  const lines = job.lines ?? [];
  return { done: lines.filter((line) => line.status === 'completed').length, total: lines.length };
}

const jobColumns: ColumnDef<Job, unknown>[] = [
  { header: '操作', accessorKey: 'kind', cell: ({ row }) => label(row.original.kind) },
  { header: '单据', accessorKey: 'reference', cell: ({ row }) => <code>{row.original.reference || '—'}</code> },
  { id: 'progress', header: '进度', cell: ({ row }) => {
    const { done, total } = progress(row.original);
    return <span className="job-progress"><span className="job-progress-bar" aria-hidden="true">
      <span style={{ transform: `scaleX(${total ? done / total : 0})` }} /></span>{done} / {total}</span>;
  } },
  { header: '状态', accessorKey: 'status', cell: ({ row }) => <Status value={row.original.status} /> },
  { header: '最近变更', accessorKey: 'updated_at', cell: ({ row }) => time(row.original.updated_at ?? row.original.created_at) },
];

export function Dashboard() {
  const { state, admin, operate, review, busy, act } = useWorkspace();
  const { station, slots, jobs, alarms, todos, simulator } = state;
  const storage = slots.filter((slot) => slot.kind === 'storage');
  const buffers = slots.filter((slot) => slot.kind === 'buffer');
  const activeJobs = jobs.filter((job) => ['pending', 'running', 'awaiting_confirmation', 'awaiting_review'].includes(job.status));
  const openAlarms = alarms.filter((alarm) => alarm.status === 'open');
  // 服务端已按优先级和最早未处理时间排序，前端不再重排。
  const openTodos = todos.filter((todo) => todo.status === 'open');
  const controls = [
    { name: '初始化', command: 'initialize', icon: Power },
    { name: '暂停', command: 'pause', icon: Pause },
    { name: '继续', command: 'resume', icon: Play },
    { name: '停止', command: 'stop', icon: Square },
    { name: '开灯', command: 'light_on', icon: Lightbulb },
    { name: '关灯', command: 'light_off', icon: LightbulbOff },
  ];
  const [stopConfirmation, setStopConfirmation] = useState(false);
  const allLines = activeJobs.flatMap((job) => job.lines);
  const undispatched = allLines.filter((line) => line.status === 'pending').length;
  const inTransitLines = allLines.filter((line) => line.status === 'running').length;
  const awaitingPickup = activeJobs.filter((job) => job.kind === 'outbound')
    .flatMap((job) => job.lines).filter((line) => line.status === 'awaiting_confirmation').length;

  return <>
    <PageHeading title="站端总览">
      {operate && <Link className="button primary" to="inbound">办理入库<ArrowUpRight size={15} aria-hidden="true" /></Link>}
    </PageHeading>
    <div className="inventory-summaries">
      <SlotSummary slots={storage} kind="storage" title="正式库位" />
      <SlotSummary slots={buffers} kind="buffer" title="交接缓存" />
    </div>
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
        {stopConfirmation && <div className="confirm-panel" role="group" aria-label="确认停止派发">
          <h3>停止 {station.name} 的设备派发？</h3>
          <div className="confirm-stats">
            <div className="confirm-stat"><span>未派发</span><strong>{undispatched} 件</strong></div>
            <div className="confirm-stat"><span>在途搬运</span><strong>{inTransitLines} 件</strong></div>
            <div className="confirm-stat"><span>已到交接位</span><strong>{awaitingPickup} 件</strong></div>
          </div>
          <p className="muted">
            未派发的搬运会取消。在途出库转位置核对，待取物料留在原交接位并关闭待办。
            尚未到达目标位的入库与退回会取消，已到达的保留待确认。停止后需重新初始化才能恢复派发。
          </p>
          <div className="actions">
            <button type="button" onClick={() => setStopConfirmation(false)}>取消</button>
            <button type="button" disabled={busy} className="danger" onClick={async () => {
              if (await act('control', { command: 'stop' })) setStopConfirmation(false);
            }}>确认停止</button>
          </div>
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
        <form className="section-form simulator-buffer" onSubmit={async (event) => {
          event.preventDefault();
          const form = event.currentTarget;
          const fields = new FormData(form, (event.nativeEvent as SubmitEvent).submitter);
          const barcode = String(fields.get('barcode') ?? '').trim();
          const loading = fields.get('operation') === 'load';
          const buffer = form.querySelector('select')!;
          if (!buffer.reportValidity() || (loading && !barcode)) return;
          if (await act('simulator.buffer', { buffer_id: buffer.value, barcode: loading ? barcode : null })) {
            form.reset();
          }
        }}>
          <label>模拟交接位<select name="buffer_id" required defaultValue="">
            <option value="">请选择交接位</option>
            {buffers.map((slot) => <option key={slot.id} value={slot.id}>{slot.code} · {label(slot.status)}</option>)}
          </select></label>
          <label>模拟条码<input name="barcode" maxLength={120} required autoComplete="off" /></label>
          <button type="submit" name="operation" value="load" disabled={busy}>模拟放板</button>
          <button type="submit" name="operation" value="unload" formNoValidate disabled={busy}>模拟取走</button>
        </form>
      </details>}
    </Section>
    <Section title="待处理事项">
      <DataTable name="待处理事项" data={openTodos} columns={todoColumns} empty="当前没有待处理事项。" />
    </Section>
    <Section title="进行中任务">
      <DataTable name="进行中任务" data={activeJobs} columns={jobColumns} empty="暂无进行中的任务。" />
    </Section>
    <Section title="待处理告警" actions={<Link to="records">查看告警<ArrowUpRight size={15} aria-hidden="true" /></Link>}>
      <DataTable name="待处理告警" data={openAlarms} columns={alarmColumns} empty="当前没有待处理的告警。" />
    </Section>
  </>;
}

function SlotSummary({ slots, kind, title }: { slots: Slot[]; kind: Slot['kind']; title: string }) {
  const counts = [
    { key: '', name: '总位数', count: slots.length },
    { key: 'allocatable', name: '可分配', count: slots.filter((slot) => slot.allocatable).length },
    ...(['occupied', 'reserved', 'disabled', 'unknown'] as const).map((key) => ({
      key, name: key === 'unknown' ? '待核对' : label(key), count: slots.filter((slot) => slot.status === key).length,
    })),
  ];
  return <Section title={title}>
    <dl className="slot-metrics" aria-label={title}>
      {counts.map(({ key, name, count }) => <div key={key}>
        <dt>{name}</dt>
        <dd><Link aria-label={`${title}${name} ${count}`} to={`storage?kind=${kind}${key ? `&status=${key}` : ''}`}>
          <AnimatedNumber value={count} /></Link></dd>
      </div>)}
    </dl>
  </Section>;
}

type Alarm = StationState['alarms'][number];

const alarmColumns: ColumnDef<Alarm, unknown>[] = [
  { header: '告警', accessorKey: 'message', cell: ({ row }) => <div className="cell-stack"><span>{row.original.message}</span><code>{row.original.code}</code></div> },
  { header: '级别', accessorKey: 'severity', cell: ({ row }) => label(row.original.severity) },
  { header: '状态', accessorKey: 'status', cell: ({ row }) => <Status value={row.original.status} /> },
  { header: '发生时间', accessorKey: 'created_at', cell: ({ row }) => time(row.original.created_at) },
];
