import { ArchiveX, Search, SearchX, X } from 'lucide-react';
import { useEffect, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent, type RefObject } from 'react';
import { Link, useSearchParams } from 'react-router';
import { stationPage, type Slot } from './api';
import { EmptyState, label, Notice, PageHeading, Section, Status, time, useWorkspace } from './ui';

const marks: Record<Slot['status'], string> = {
  empty: '空', occupied: '●', reserved: '≋', disabled: '×', unknown: '?',
};
const statuses = Object.keys(marks) as Slot['status'][];
const slotStatus = (status: Slot['status']) => status === 'unknown' ? '待核对' : label(status);
const position = (value: number) => String(value).padStart(2, '0');

function coordinate(slot: Slot) {
  return slot.display_column === null || slot.display_row === null ? null : {
    column: slot.display_column,
    row: slot.display_row,
  };
}

function useStoragePosition(station: string) {
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const key = `relya:storage:${station}`;
    const scrollers = () => root.current?.querySelectorAll<HTMLElement>('.table-scroll, .slot-map-scroll') ?? [];
    function save() {
      const focus = document.activeElement instanceof HTMLElement && root.current?.contains(document.activeElement)
        ? document.activeElement.dataset.slotFocus : undefined;
      try {
        sessionStorage.setItem(key, JSON.stringify({
          search: location.search, top: window.scrollY, focus,
          scroll: Array.from(scrollers(), ({ scrollTop, scrollLeft }) => [scrollTop, scrollLeft]),
        }));
      } catch {
        // The URL still preserves selection and filters when session storage is unavailable.
      }
    }
    if (performance.getEntriesByType('navigation').some((entry) =>
      (entry as PerformanceNavigationTiming).type === 'reload')) {
      try {
        const saved = sessionStorage.getItem(key);
        if (saved) {
          sessionStorage.removeItem(key);
          const { search, top, focus, scroll } = JSON.parse(saved);
          if (search === location.search) {
            scrollers().forEach((element, index) => {
              const [y, x] = scroll[index] ?? [0, 0];
              element.scrollTo(x, y);
            });
            window.scrollTo(0, top);
            if (focus) root.current?.querySelector<HTMLElement>(`[data-slot-focus="${CSS.escape(focus)}"]`)?.focus({ preventScroll: true });
          }
        }
      } catch {
        // A prior session may have stored an incompatible position.
      }
    }
    window.addEventListener('pagehide', save);
    return () => window.removeEventListener('pagehide', save);
  }, [station]);
  return root;
}

export function Storage() {
  const { state, review } = useWorkspace();
  const [params, setParams] = useSearchParams();
  const root = useStoragePosition(state.station.id);
  const detail = useRef<HTMLHeadingElement>(null);
  const focusDetail = useRef(false);
  const returnFocus = useRef<string>(null);
  const query = params.get('q') ?? '';
  const zone = params.get('zone') ?? '';
  const device = params.get('device') ?? '';
  const kind = params.get('kind') ?? '';
  const status = params.get('status') ?? '';
  const selected = state.slots.find((slot) => slot.id === params.get('slot'));
  const zones = [...new Set(state.slots.map((slot) => slot.zone))].sort();
  const devices = [...new Set(state.slots.flatMap((slot) => slot.device_id ? [slot.device_id] : []))].sort();
  const mapped = state.slots.filter((slot) => slot.kind === 'storage' && slot.device_id && coordinate(slot));
  const preferredView = params.get('view') ?? (window.matchMedia('(max-width: 670px)').matches ? 'table' : 'map');
  const showMap = mapped.length > 0 && preferredView === 'map' && kind !== 'buffer';
  const normalized = query.trim().toLowerCase();
  const matches = state.slots.filter((slot) => (!zone || slot.zone === zone)
    && (!device || slot.device_id === device) && (!kind || slot.kind === kind)
    && (!status || (status === 'allocatable' ? slot.allocatable : slot.status === status))
    && (!normalized || [
      slot.code, slot.barcode, slot.cabinet, slot.display_coordinate,
      slot.column === null || slot.row === null ? null : `C${position(slot.column)}-R${position(slot.row)}`,
    ].some((value) => value?.toLowerCase().includes(normalized))));
  const visible = new Set(matches.map((slot) => slot.id));
  const storage = matches.filter((slot) => slot.kind === 'storage');
  const buffers = matches.filter((slot) => slot.kind === 'buffer');
  const unmapped = storage.filter((slot) => !slot.device_id || !coordinate(slot));

  function update(values: Record<string, string>) {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    setParams(next, { replace: true, preventScrollReset: true });
  }

  function select(slot: Slot) {
    if (window.matchMedia('(max-width: 1080px)').matches) {
      if (selected?.id === slot.id) {
        detail.current?.focus();
        return;
      }
      focusDetail.current = true;
    }
    update({ slot: slot.id });
  }

  function close() {
    returnFocus.current = selected?.id ?? null;
    update({ slot: '' });
  }

  useLayoutEffect(() => {
    if (selected && focusDetail.current) {
      detail.current?.focus();
      focusDetail.current = false;
    }
    if (selected || !returnFocus.current) return;
    const target = root.current?.querySelector<HTMLButtonElement>(
      `[data-slot-focus="${CSS.escape(returnFocus.current)}"]:enabled`,
    );
    (target ?? root.current?.querySelector<HTMLInputElement>('input[type="search"]'))?.focus();
    returnFocus.current = null;
  }, [root, selected]);

  return <div ref={root}>
    <PageHeading title="库位与库存">
      <div className="segment" role="group" aria-label="库位视图">
        <button type="button" aria-pressed={showMap} disabled={!mapped.length || kind === 'buffer'}
          data-slot-focus="map" onClick={() => update({ view: 'map' })}>库位图</button>
        <button type="button" aria-pressed={!showMap} data-slot-focus="table" onClick={() => update({ view: 'table' })}>表格</button>
      </div>
    </PageHeading>
    <div className="storage-filters filters">
      <label className="search-field"><span className="sr-only">搜索库位、坐标或条码</span><Search size={16} aria-hidden="true" />
        <input type="search" data-slot-focus="search" value={query} onChange={(event) => update({ q: event.target.value })}
          placeholder="搜索库位、坐标或条码" />
      </label>
      <label>分区<select data-slot-focus="zone" value={zone} onChange={(event) => update({ zone: event.target.value })}>
        <option value="">全部</option>{zones.map((item) => <option key={item}>{item}</option>)}
      </select></label>
      <label>设备<select data-slot-focus="device" value={device} onChange={(event) => update({ device: event.target.value })}>
        <option value="">全部</option>{devices.map((item) => <option key={item}>{item}</option>)}
      </select></label>
      <label>类型<select data-slot-focus="kind" value={kind} onChange={(event) => update({ kind: event.target.value })}>
        <option value="">全部</option><option value="storage">正式位</option><option value="buffer">交接位</option>
      </select></label>
      <label>状态<select data-slot-focus="status" value={status} onChange={(event) => update({ status: event.target.value })}>
        <option value="">全部</option><option value="allocatable">可分配</option>
        {statuses.map((item) => <option key={item} value={item}>{slotStatus(item)}</option>)}
      </select></label>
      <button type="button" data-slot-focus="clear" onClick={() => update({ q: '', zone: '', device: '', kind: '', status: '' })}>清除筛选</button>
    </div>
    <div className={selected ? 'storage-layout has-slot-detail' : 'storage-layout'}>
      <div className="storage-views">
        {kind !== 'buffer' && <Section title="正式库位" actions={<span className="muted">{storage.length} 个库位</span>}>
          {showMap ? <>
            <ul className="slot-legend">{statuses.map((item) => <li key={item}>
              <span className={`slot-tile slot-${item}`} aria-hidden="true">{marks[item]}</span>{slotStatus(item)}
            </li>)}</ul>
            {devices.filter((item) => !device || item === device).map((item) => {
              const slots = mapped.filter((slot) => slot.device_id === item);
              return slots.length > 0 && <SlotMap key={item} device={item} slots={slots} visible={visible}
                selected={selected?.id} select={select} />;
            })}
            {unmapped.length > 0 && <>
              <h3 className="slot-view-heading">坐标未配置</h3>
              <SlotTable name="坐标未配置" slots={unmapped} selected={selected?.id} select={select} />
            </>}
            {!storage.length && (query || zone || device || status
              ? <EmptyState icon={SearchX} title="没有符合条件的库位" hint="调整或清除筛选后再试。"
                  action={<button type="button" onClick={() => update({ q: '', zone: '', device: '', status: '' })}>清除筛选</button>} />
              : <EmptyState icon={ArchiveX} title="暂无库位" hint="站点尚未配置正式库位。" />)}
          </> : <SlotTable name="正式库位" slots={storage} selected={selected?.id} select={select}
            empty={storage.length === 0 && (query || zone || device || status) ? '没有符合条件的库位。' : '暂无库位。'} />}
        </Section>}
        {kind !== 'storage' && <Section title="交接缓存" actions={<span className="muted">{buffers.length} 个交接位</span>}>
          {review && buffers.length > 0 && <BufferActions slots={buffers} />}
          <SlotTable name="交接缓存" slots={buffers} selected={selected?.id} select={select}
            empty={(query || zone || device || status) ? '没有符合条件的交接位。' : '暂无交接位。'} />
        </Section>}
      </div>
      {selected && <SlotDetail key={selected.id} slot={selected} close={close} headingRef={detail} />}
    </div>
  </div>;
}

function SlotTable({ name, slots, selected, select, empty = '没有符合当前条件的库位。' }: {
  name: string; slots: Slot[]; selected?: string; select: (slot: Slot) => void; empty?: string;
}) {
  const headings = ['库位', '分区', '柜体', '设备', '显示坐标', '状态', '物料条码'];
  return <div className="table-scroll" role="region" tabIndex={0} aria-label={name}>
    <table>
      <thead><tr>{headings.map((heading) => <th key={heading} scope="col">{heading}</th>)}</tr></thead>
      <tbody>{slots.length === 0
        ? <tr><td colSpan={headings.length} className="table-empty">{empty}</td></tr>
        : slots.map((slot) => <tr key={slot.id}>
          <td><button type="button" className="slot-link" data-slot-focus={slot.id} aria-pressed={selected === slot.id}
            onClick={() => select(slot)}><code>{slot.code}</code></button></td>
          <td>{slot.zone}</td><td>{slot.cabinet}</td><td>{slot.device_id ?? '—'}</td>
          <td><code>{slot.display_coordinate ?? '—'}</code></td>
          <td><Status value={slot.status} /></td><td><code>{slot.barcode ?? '—'}</code></td>
        </tr>)}</tbody>
    </table>
  </div>;
}

function SlotMap({ device, slots, visible, selected, select }: {
  device: string; slots: Slot[]; visible: Set<string>; selected?: string; select: (slot: Slot) => void;
}) {
  const [focused, setFocused] = useState<string>();
  const cells = slots.map((slot) => ({ slot, ...coordinate(slot)! }));
  const columns = [...new Set(cells.map(({ column }) => column))].sort((a, b) => a - b);
  const rows = [...new Set(cells.map(({ row }) => row))].sort((a, b) => a - b);
  const at = new Map(cells.map(({ slot, column, row }) => [`${column}/${row}`, slot]));
  const available = cells.filter(({ slot }) => visible.has(slot.id));
  const first = available.find(({ slot }) => slot.id === focused)?.slot.id
    ?? available.find(({ slot }) => slot.id === selected)?.slot.id
    ?? available[0]?.slot.id;
  const groups: { height: number | null; columns: number[] }[] = [];
  for (const column of columns) {
    const height = cells.find((cell) => cell.column === column)?.slot.max_height_mm ?? null;
    const group = groups.at(-1);
    if (group?.height === height) group.columns.push(column);
    else groups.push({ height, columns: [column] });
  }
  const grid = useRef<HTMLTableElement>(null);

  function move(event: KeyboardEvent, column: number, row: number) {
    const direction = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -1, ArrowDown: 1 }[event.key];
    if (!direction) return;
    event.preventDefault();
    const vertical = event.key === 'ArrowUp' || event.key === 'ArrowDown';
    const axis = vertical ? rows : columns;
    for (let i = axis.indexOf(vertical ? row : column) + direction; i >= 0 && i < axis.length; i += direction) {
      const slot = at.get(vertical ? `${column}/${axis[i]}` : `${axis[i]}/${row}`);
      if (slot && visible.has(slot.id)) {
        grid.current?.querySelector<HTMLButtonElement>(`[data-slot-focus="${CSS.escape(slot.id)}"]`)?.focus();
        break;
      }
    }
  }

  return <div className="slot-map-scroll">
    <table ref={grid} className="slot-map" aria-label={`${device} 库位图`}>
      <caption>{device}</caption>
      <thead>
        <tr><th rowSpan={2} scope="col">行 / 列</th>
          {groups.map(({ height, columns }) => <th key={columns[0]} colSpan={columns.length} scope="colgroup">
            {height === null ? '高度未配置' : `≤${height} mm`}
          </th>)}
        </tr>
        <tr>{columns.map((column) => <th key={column} scope="col">{position(column)}</th>)}</tr>
      </thead>
      <tbody>{rows.map((row) => <tr key={row}><th scope="row">{position(row)}</th>
        {columns.map((column) => {
          const slot = at.get(`${column}/${row}`);
          return <td key={column}>{slot && <button type="button" className={`slot-tile slot-${slot.status}`}
            disabled={!visible.has(slot.id)} tabIndex={slot.id === first ? 0 : -1} data-slot-focus={slot.id}
            title={`${slot.code} · ${slotStatus(slot.status)}${slot.barcode ? ` · ${slot.barcode}` : ''}`}
            aria-label={`${slot.code} ${slotStatus(slot.status)}`} aria-pressed={selected === slot.id}
            onFocus={() => setFocused(slot.id)} onKeyDown={(event) => move(event, column, row)}
            onClick={() => select(slot)}>{marks[slot.status]}</button>}</td>;
        })}
      </tr>)}</tbody>
    </table>
  </div>;
}

function SlotDetail({ slot, close, headingRef }: {
  slot: Slot; close: () => void; headingRef: RefObject<HTMLHeadingElement | null>;
}) {
  const { state, review, busy, act } = useWorkspace();
  const [confirm, setConfirm] = useState<boolean>();
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [result, setResult] = useState('');
  const job = state.jobs.find((job) => job.id === slot.reserved_by);
  const blocked = slot.enabled && !slot.allocatable;
  const action = confirm ? '解除停用' : '停用';

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError('');
    if (await act('slot.toggle', { slot_id: slot.id, enabled: confirm, reason: reason.trim() }, { onError: setError })) {
      setConfirm(undefined);
      setReason('');
      setResult(`${slot.code} 已${action}。`);
      headingRef.current?.focus({ preventScroll: true });
    }
  }

  return <aside className="section slot-detail" aria-labelledby="slot-detail-title">
    <div className="section-heading">
      <h2 id="slot-detail-title" ref={headingRef} tabIndex={-1} data-slot-focus="detail">库位详情</h2>
      <button className="icon-button" type="button" onClick={close} aria-label="关闭库位详情" data-slot-focus="close"><X size={16} /></button>
    </div>
    <div className="slot-detail-title"><code>{slot.code}</code><Status value={slot.status} /></div>
    <dl>
      <dt>类型</dt><dd>{slot.kind === 'buffer' ? '交接位' : '正式位'}</dd>
      <dt>设备 / 柜体</dt><dd>{slot.device_id ?? '—'} / {slot.cabinet}</dd>
      <dt>分区</dt><dd>{slot.zone}</dd>
      <dt>内部坐标</dt><dd>{slot.column === null ? '坐标未配置' : `列 ${slot.column} · 行 ${slot.row}`}</dd>
      <dt>显示坐标</dt><dd><code>{slot.display_coordinate ?? '—'}</code></dd>
      <dt>限高</dt><dd>{slot.max_height_mm === null ? '—' : `${slot.max_height_mm} mm`}</dd>
      <dt>物理占用</dt><dd>{{ empty: '无料', occupied: '有料', unknown: '待核对' }[slot.occupancy]}</dd>
      <dt>分配状态</dt><dd>{slot.allocatable ? '可分配' : '不可分配'}{!slot.enabled && ' · 已停用'}{slot.reserved_by && ' · 已预留'}</dd>
      <dt>物料条码</dt><dd><code>{slot.barcode ?? '—'}</code></dd>
      <dt>关联任务</dt><dd>{job && <>{label(job.kind)} {job.reference} </>}<code>{slot.reserved_by ?? '—'}</code></dd>
      <dt>最近盘点采集</dt><dd>{slot.observed_at ? time(slot.observed_at) : '暂无观测'}</dd>
    </dl>
    {slot.barcode && <div className="slot-detail-actions slot-trace">
      <Link to={`${stationPage(state.station.id)}/records?barcode=${encodeURIComponent(slot.barcode)}`}>查条码记录</Link>
      <code>{slot.barcode}</code>
    </div>}
    {review && <div className="slot-detail-actions">
      {result && <Notice>{result}</Notice>}
      {confirm === undefined ? <>
        <button type="button" disabled={busy || blocked} data-slot-focus="toggle" onClick={() => {
          setConfirm(!slot.enabled); setResult(''); setError('');
        }}>{slot.enabled ? '停用' : '解除停用'}</button>
        {blocked && <p className="muted">仅可停用已确认空闲且无预留的库位。</p>}
      </> : <form className="slot-action-form" onSubmit={submit}>
        <p>{action} · {state.station.name} · <code>{slot.code}</code></p>
        <label>操作原因<input required autoFocus maxLength={120} value={reason} onChange={(event) => setReason(event.target.value)} /></label>
        {error && <Notice error>{error}</Notice>}
        <div className="actions">
          <button type="button" disabled={busy} onClick={() => {
            setConfirm(undefined); setError('');
            headingRef.current?.focus({ preventScroll: true });
          }}>取消</button>
          <button type="submit" className="primary" disabled={busy || !reason.trim()}>确认{action}</button>
        </div>
      </form>}
    </div>}
  </aside>;
}

interface BufferResult {
  succeeded: string[];
  failed: { id: string; message: string }[];
}

function BufferActions({ slots }: { slots: Slot[] }) {
  const { state, act, busy } = useWorkspace();
  const [checked, setChecked] = useState<string[]>([]);
  const [enabled, setEnabled] = useState(false);
  const [reason, setReason] = useState('');
  const [result, setResult] = useState<BufferResult>();
  const [error, setError] = useState('');
  const targets = slots.filter((slot) => checked.includes(slot.id));

  async function submit(ids: string[]) {
    setError('');
    await act<BufferResult>('buffer.toggle', { slot_ids: ids, enabled, reason: reason.trim() }, {
      onSuccess: (value) => {
        setResult(value);
        setChecked(value.failed.map((item) => item.id));
      },
      onError: setError,
    });
  }

  return <details className="buffer-actions">
    <summary>批量调整交接位</summary>
    <form className="slot-action-form" onSubmit={(event) => {
      event.preventDefault(); void submit(targets.map((slot) => slot.id));
    }}>
      <p>{state.station.name} · 已选 {targets.length} 个交接位</p>
      <div className="checkbox-group">
        {slots.map((slot) => <label key={slot.id}>
          <input type="checkbox" checked={checked.includes(slot.id)} disabled={busy} onChange={(event) => {
            setChecked(event.target.checked ? [...checked, slot.id] : checked.filter((id) => id !== slot.id));
            setResult(undefined);
          }} /><code>{slot.code}</code><Status value={slot.status} />
        </label>)}
      </div>
      <div className="actions">
        <label>操作<select disabled={busy} value={String(enabled)} onChange={(event) => {
          setEnabled(event.target.value === 'true'); setResult(undefined);
        }}><option value="false">停用</option><option value="true">解除停用</option></select></label>
        <label>操作原因<input required maxLength={120} value={reason} onChange={(event) => setReason(event.target.value)} /></label>
        <button type="submit" disabled={busy || !targets.length || targets.length > 100 || !reason.trim() || !!result}>
          确认{enabled ? '解除停用' : '停用'}
        </button>
      </div>
      {error && <Notice error>{error}</Notice>}
      {result && <Notice>
        <p>成功 {result.succeeded.length} 位，失败 {result.failed.length} 位。</p>
        {result.failed.length > 0 && <>
          <ul>{result.failed.map(({ id, message }) => <li key={id}>{message}</li>)}</ul>
          <button type="button" disabled={busy || !reason.trim()} onClick={() => void submit(result.failed.map(({ id }) => id))}>重试失败项</button>
        </>}
      </Notice>}
    </form>
  </details>;
}
