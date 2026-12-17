export type Role = 'viewer' | 'operator' | 'reviewer' | 'admin';

/** 服务端给出的可用决策及其所需站点角色，前端只呈现不推断。 */
export interface ServerAction {
  name: string;
  label: string;
  args: Record<string, unknown>;
  roles: Role[];
}

export interface Session {
  authenticated: boolean;
  login_mode?: 'plane';
  username?: string;
  display_name?: string;
  is_staff?: boolean;
}

export interface Station {
  id: string;
  name: string;
  online: boolean;
  status: string;
  role: Role;
  light_on?: boolean;
}

export interface Slot {
  id: string;
  code: string;
  zone: string;
  cabinet: string;
  kind: 'storage' | 'buffer';
  status: 'empty' | 'occupied' | 'reserved' | 'disabled' | 'unknown';
  barcode: string | null;
  device_id: string | null;
  column: number | null;
  row: number | null;
  max_height_mm: number | null;
  display_column: number | null;
  display_row: number | null;
  display_coordinate: string | null;
  occupancy: 'empty' | 'occupied' | 'unknown';
  enabled: boolean;
  reserved_by: string | null;
  allocatable: boolean;
  observed_at: string | null;
}

export type JobKind = 'inbound' | 'outbound' | 'stocktake' | 'return';

export interface ReturnSource {
  job_id: string;
  line_id: string;
  reference: string;
  slot_code: string;
}

export interface LastKnown {
  slot_id: string;
  code: string;
  unknown: boolean;
}

export interface Job {
  id: string;
  kind: JobKind;
  status: string;
  reference: string;
  created_at: string;
  /** 创建、设备到达、观测与复核中最晚的时间。 */
  updated_at?: string;
  scope?: string;
  observations?: { slot_id: string; code: string; recorded: boolean; barcode: string | null; read_failed: boolean }[];
  lines: {
    id: string;
    barcode: string | null;
    status: string;
    slot_id: string | null;
    buffer_id: string | null;
    arrived_at: string | null;
    last_known: LastKnown;
    return_source: ReturnSource | null;
  }[];
  differences?: {
    slot_id: string;
    code: string;
    expected: string | null;
    observed: string | null;
    kind: string;
    read_failed: boolean;
    decision: string;
    reason: string;
    reviewed_at: string | null;
    reviewed_by: string;
  }[];
}

export interface Todo {
  id: string;
  kind: string;
  status: string;
  priority: string;
  message: string;
  job_id: string;
  line_id: string | null;
  barcode: string | null;
  reference: string;
  scope: string | null;
  remaining: number | null;
  link: { label: string; to: string } | null;
  actions: ServerAction[];
  decision: string;
  resolved_by: string;
  resolved_at: string | null;
  created_at: string;
}

export interface Alarm {
  id: string;
  code: string;
  message: string;
  severity: string;
  status: string;
  guidance: string;
  job_id: string | null;
  actions: ServerAction[];
  created_at: string;
}

export interface RecordPage<T> {
  kind: string;
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface TraceRecord {
  at: string;
  kind: string;
  job_id: string | null;
  line_id: string | null;
  reference: string | null;
  slot: string | null;
  buffer: string | null;
  status: string;
  detail: string;
}

export interface Trace {
  barcode: string;
  current: Slot | null;
  records: TraceRecord[];
}

export interface StationState {
  station: Station;
  slots: Slot[];
  jobs: Job[];
  alarms: Alarm[];
  audit: { id: string; action: string; detail: string; actor: string; created_at: string }[];
  outbox: {
    id: string;
    kind: string;
    status: string;
    attempts: number;
    occurred_at: string;
    job_id: string;
    line_id: string | null;
    barcode: string | null;
    receipt: { mode: string; replayed: boolean; received_at: string } | null;
  }[];
  schedules: {
    id: string; scope: string; interval_minutes: number; enabled: boolean; next_run_at: string;
    last_attempt_at?: string | null; last_result?: string; last_detail?: string; last_job_id?: string | null;
  }[];
  intents: { reference: string; barcodes: string[]; source: string; external_id: string; status: string }[];
  todos: Todo[];
  material_sink: string;
  simulator?: { online: boolean; sink_online: boolean; authorize: boolean } | null;
}

export class RequestError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) {
    super(message);
  }
}

export function errorMessage(error: unknown): string {
  return error instanceof RequestError
    ? error.message
    : '无法连接服务，请检查网络后重试。';
}

/** 区别过期会话和已登录用户的权限错误。 */
export function isSessionExpired(error: unknown): boolean {
  return error instanceof RequestError && (error.status === 401 || error.code === 'not_authenticated');
}

/** 使用安全随机源生成可在站端 HTTP 网络上使用的幂等键。 */
export function idempotencyKey(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (value) => value.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/** 通过同源会话发送请求，写入操作携带 Django 的 CSRF 令牌。 */
export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set('Accept', 'application/json');
  if (options.body) headers.set('Content-Type', 'application/json');
  if (options.method && options.method !== 'GET') {
    const cookie = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (cookie) headers.set('X-CSRFToken', decodeURIComponent(cookie[1]));
  }
  const response = await fetch(path, { ...options, headers, credentials: 'same-origin' });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const localMessage: Record<number, string> = {
      400: '请求内容无效。',
      401: '身份验证失败，请检查账号或重新登录。',
      403: '当前账户无法执行此操作。',
      404: '请求的记录不存在。',
      409: '记录状态已变化，请刷新后重试。',
    };
    throw new RequestError(
      response.status,
      typeof data?.code === 'string' ? data.code : '',
      typeof data?.message === 'string' && (response.status < 500 || data.code === 'plane_unavailable')
        ? data.message
        : localMessage[response.status] ?? '站端服务暂时无法处理请求。',
    );
  }
  if (data === null && response.status !== 204) {
    throw new RequestError(response.status, 'invalid_response', '站端服务返回了无效响应。');
  }
  return data as T;
}

export const api = '/api/v1';

export type RecordsParams = {
  kind: 'alarms' | 'audit' | 'jobs';
  page?: number;
  page_size?: number;
  since?: string;
  until?: string;
  severity?: string;
  status?: string;
  action?: string;
  actor?: string;
  job_kind?: string;
  reference?: string;
  barcode?: string;
};

/** 分页读取告警、审计或作业历史，参数为空时不下发。 */
export function fetchRecords(stationId: string, params: RecordsParams): Promise<RecordPage<unknown>> {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') query.set(key, String(value));
  }
  return request(`${stationPath(stationId)}/records?${query}`);
}

/** 按条码读取站内时间线。 */
export function fetchTrace(stationId: string, barcode: string): Promise<Trace> {
  return request<Trace>(`${stationPath(stationId)}/trace?${new URLSearchParams({ barcode })}`);
}

/** 根据站点标识生成 API 路径。 */
export function stationPath(id: string): string {
  return `${api}/stations/${encodeURIComponent(id)}`;
}

/** 工作台页面路径，与 API 路径区分。 */
export function stationPage(id: string): string {
  return `/stations/${encodeURIComponent(id)}`;
}

export interface ActionFeedback<T> {
  onSuccess?: (result: T) => void;
  onError?: (message: string, error: unknown) => void;
}

export type Action = <T = unknown>(
  name: string, payload: Record<string, unknown>, feedback?: ActionFeedback<T>,
) => Promise<boolean>;
