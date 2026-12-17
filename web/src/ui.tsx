import { flexRender, getCoreRowModel, useReactTable, type ColumnDef } from '@tanstack/react-table';
import { AlertCircle, LoaderCircle } from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { createContext, useContext } from 'react';
import type { Action, StationState } from './api';

const labels: Record<string, string> = {
  viewer: '查看员', operator: '操作员', reviewer: '复核员', admin: '管理员',
  empty: '空闲', occupied: '已占用', reserved: '已预留', disabled: '已停用', unknown: '未知',
  storage: '存储位', buffer: '缓冲位',
  inbound: '入库', outbound: '出库', stocktake: '盘点', return: '退回',
  pending: '待执行', awaiting_confirmation: '待确认', running: '进行中', awaiting_review: '待复核',
  completed: '已完成', cancelled: '已取消', failed: '失败',
  healthy: '正常', ready: '就绪', idle: '待机', initialized: '已初始化', uninitialized: '未初始化',
  paused: '已暂停', stopped: '已停止', offline: '离线', online: '在线',
  open: '待处理', acknowledged: '已确认', terminated: '已终止', resolved: '已解除',
  info: '提示', warning: '警告', error: '错误', critical: '严重', low: '低', medium: '中', high: '高',
  sent: '已送达', delivered: '已送达', retry: '待重试', dead_letter: '待补传',
  OUT: '出库', RETURN: '退回', ADJUST: '库存调整', SNAPSHOT: '库存快照',
  missing: '缺失', extra: '多出', mismatch: '不一致', all: '全站',
  pickup: '取板', review: '位置核对', done: '已处理', read_failed: '读取失败',
  apply: '按实盘调整', keep: '保留账面', picked: '已取走', interrupted: '已中断', observed: '已核对',
  move: '到达', event: '投递事件', alarm: '告警', todo: '待办', audit: '审计',
  local: '本地记录', simulated: '模拟', plane: 'Plane', issued: '已发放', revoked: '已撤销',
  arrived: '已到达', recorded: '已记录', reviewed: '已复核',
  started: '已启动', deferred_busy: '遇忙延期',
};

const todoKindLabels: Record<string, string> = { pickup: '取板', review: '位置核对', stocktake: '盘点复核' };

/** 待办类型与作业类型同名时按待办语义显示。 */
export function todoLabel(kind: string): string {
  return todoKindLabels[kind] ?? label(kind);
}

/** 将业务状态显示为中文，保留后端新增状态。 */
export function label(value: string): string {
  return labels[value] ?? value;
}

const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short', hour12: false });

/** 使用操作员浏览器时区展示事件时间。 */
export function time(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '—' : dateFormat.format(date);
}

export function Status({ value }: { value: string }) {
  return <span className={`status status-${value}`}>{label(value)}</span>;
}

export function PageHeading({ title, children }: { title: string; children?: ReactNode }) {
  return <header className="page-heading"><h1>{title}</h1>{children && <div className="actions">{children}</div>}</header>;
}

export function Section({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  return <section className="section">
    <div className="section-heading"><h2>{title}</h2>{actions && <div className="actions">{actions}</div>}</div>
    {children}
  </section>;
}

/** 数值变化时在短时间内滚动到目标值，减少动效偏好下直接显示。 */
export function AnimatedNumber({ value, className }: { value: number; className?: string }) {
  const [shown, setShown] = useState(value);
  const from = useRef(value);
  useEffect(() => {
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches || from.current === value) {
      from.current = value;
      setShown(value);
      return;
    }
    const start = performance.now();
    const source = from.current;
    const delta = value - source;
    let frame = 0;
    const step = (now: number) => {
      const progress = Math.min(1, (now - start) / 450);
      const eased = 1 - Math.pow(1 - progress, 3);
      from.current = Math.round(source + delta * eased);
      setShown(from.current);
      if (progress < 1) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [value]);
  return <span className={className}>{shown}</span>;
}

/** 空结果提示，区分暂无数据与没有匹配项。 */
export function EmptyState({ icon: Icon, title, hint, action }: {
  icon: typeof AlertCircle; title: string; hint?: string; action?: ReactNode;
}) {
  return <div className="empty-state">
    <Icon size={28} strokeWidth={1.6} aria-hidden="true" />
    <h3>{title}</h3>
    {hint && <p>{hint}</p>}
    {action}
  </div>;
}

/** 首次加载时保留页面框架的骨架。 */
export function PageSkeleton() {
  return <div className="page-skeleton" role="status" aria-label="正在加载站点数据">
    <span className="skeleton skeleton-heading" />
    <span className="skeleton skeleton-metrics" />
    <span className="skeleton skeleton-section" />
    <span className="skeleton skeleton-section" />
    <span className="skeleton skeleton-section" />
  </div>;
}

export function Notice({ children, error = false }: { children: ReactNode; error?: boolean }) {
  return <div className={`notice${error ? ' notice-error' : ''}`} role={error ? 'alert' : 'status'}>
    {error && <AlertCircle size={16} aria-hidden="true" />}{children}
  </div>;
}

export function Loading() {
  return <div className="loading" role="status"><LoaderCircle size={16} aria-hidden="true" />正在加载…</div>;
}

export function DataTable<T>({ data, columns, empty, name }: {
  data: T[];
  columns: ColumnDef<T, unknown>[];
  empty: string;
  name: string;
}) {
  const table = useReactTable({ data, columns, getCoreRowModel: getCoreRowModel(), getRowId: (row, index) => {
    if (typeof row === 'object' && row && 'id' in row && typeof row.id === 'string') return row.id;
    return String(index);
  } });
  return <div className="table-scroll" role="region" tabIndex={0} aria-label={name}>
    <table>
      <thead>{table.getHeaderGroups().map((group) => <tr key={group.id}>
        {group.headers.map((header) => <th key={header.id} scope="col">
          {flexRender(header.column.columnDef.header, header.getContext())}
        </th>)}
      </tr>)}</thead>
      <tbody>{data.length === 0
        ? <tr><td colSpan={columns.length} className="table-empty">{empty}</td></tr>
        : table.getRowModel().rows.map((row) => <tr key={row.id}>
            {row.getVisibleCells().map((cell) => <td key={cell.id}>
              {flexRender(cell.column.columnDef.cell, cell.getContext())}
            </td>)}
          </tr>)}
      </tbody>
    </table>
  </div>;
}

export interface Workspace {
  state: StationState;
  act: Action;
  busy: boolean;
  operate: boolean;
  review: boolean;
  admin: boolean;
}

export const WorkspaceContext = createContext<Workspace | null>(null);

/** 读取已加载站点及权限。 */
export function useWorkspace(): Workspace {
  const workspace = useContext(WorkspaceContext);
  if (!workspace) throw new Error('Workspace context missing');
  return workspace;
}
