import {
  Archive, ArrowDownToLine, ArrowUpFromLine, Bell, ClipboardList, Cloud, CloudOff, Cpu, LayoutDashboard,
  LogOut, Menu, PanelLeftClose, PanelLeftOpen, RefreshCw, Settings, Warehouse, X,
} from 'lucide-react';
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { Link, NavLink, Navigate, Outlet, Route, Routes, useLocation, useNavigate, useOutletContext, useParams } from 'react-router';
import {
  api, errorMessage, idempotencyKey, isSessionExpired, request, RequestError, stationPath,
  type ActionFeedback, type Session, type Station, type StationState,
} from './api';
import { Dashboard } from './inventory';
import { Records } from './records';
import { Storage } from './storage';
import { ToastProvider, useToast } from './toast';
import { Stocktake, Transfer } from './workflows';
import { label, Loading, Notice, PageSkeleton, Status, WorkspaceContext } from './ui';

/** 站点状态轮询间隔与判定数据过期的阈值。 */
const POLL_MS = 2500;
const STALE_AFTER_MS = 10_000;
const clock = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });

const navigation = [
  { url: '', name: '站端总览', icon: LayoutDashboard },
  { url: 'storage', name: '库位与库存', icon: Archive },
  { url: 'inbound', name: '入库与退回', icon: ArrowDownToLine },
  { url: 'outbound', name: '出库', icon: ArrowUpFromLine },
  { url: 'stocktake', name: '盘点', icon: ClipboardList },
  { url: 'records', name: '告警与记录', icon: Bell },
];

export function App() {
  return <ToastProvider><Workbench /></ToastProvider>;
}

function Workbench() {
  const [session, setSession] = useState<Session | null>(null);
  const [sessionError, setSessionError] = useState('');
  const [loginError, setLoginError] = useState('');
  const [loading, setLoading] = useState(false);
  const [version, setVersion] = useState('');
  const navigate = useNavigate();
  const planeLogin = session?.login_mode === 'plane';
  const identityField = planeLogin ? 'email' : 'username';

  useEffect(() => {
    request<{ version?: string }>(`${api}/health`).then((health) => setVersion(health.version ?? '')).catch(() => undefined);
  }, []);

  const loadSession = useCallback(async () => {
    setSessionError('');
    try {
      setSession(await request<Session>(`${api}/session`));
    } catch (error) {
      setSessionError(errorMessage(error));
    }
  }, []);
  useEffect(() => { void loadSession(); }, [loadSession]);

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setLoading(true);
    setLoginError('');
    try {
      const result = await request<Session>(`${api}/session`, {
        method: 'POST',
        body: JSON.stringify({ [identityField]: form.get(identityField), password: form.get('password') }),
      });
      if (result.authenticated) setSession(result);
      else setLoginError('登录失败，请检查账号和密码。');
    } catch (error) {
      // Django 的 CSRF 校验失败返回 HTML 而非 JSON，不应提示为权限不足。
      setLoginError(error instanceof RequestError && error.status === 403 && !error.code
        ? '安全校验失败，请刷新页面后重试。'
        : errorMessage(error));
    } finally {
      setLoading(false);
    }
  }

  function sessionEnded() {
    setSession((current) => ({ authenticated: false, login_mode: current?.login_mode }));
    void loadSession();
  }

  async function signOut() {
    await request(`${api}/session`, { method: 'DELETE' });
    sessionEnded();
    navigate('/');
  }

  if (sessionError || !session?.authenticated) {
    return <main className="sign-in" id="main">
      <div className="sign-in-inner">
        <Brand />
        {sessionError
          ? <><Notice error>{sessionError}</Notice><button onClick={() => void loadSession()}>重试</button></>
          : !session
            ? <Loading />
            : <form className="login-form" onSubmit={signIn}>
                <h1>{planeLogin ? '使用 Plane 账号登录' : '登录站端工作台'}</h1>
                <label>{planeLogin ? 'Plane 邮箱' : '用户名'}<input key={identityField} name={identityField}
                  type={planeLogin ? 'email' : 'text'} autoComplete="username" autoFocus required /></label>
                <label>{planeLogin ? 'Plane 密码' : '密码'}<input name="password" type="password"
                  autoComplete="current-password" required /></label>
                {loginError && <Notice error>{loginError}</Notice>}
                <button className="primary" disabled={loading}>{loading
                  ? <span className="loading inline" role="status"><RefreshCw size={15} aria-hidden="true" />正在登录…</span>
                  : '登录'}</button>
              </form>}
        <div className="sign-in-footer"><span>Relya 站端物料管理</span><span>{version ? `v${version}` : ''}</span></div>
      </div>
    </main>;
  }

  return <StationApp session={session} signOut={signOut} sessionEnded={sessionEnded} version={version} />;
}

function Brand({ mark = false, decorative = false }: { mark?: boolean; decorative?: boolean }) {
  return <img className={`brand${mark ? ' brand-mark' : ''}`} alt={decorative ? '' : 'Relya'}
    src={mark ? '/brand/relya-mark.png' : '/brand/relya.png'}
    width={mark ? 361 : 1322} height={275} />;
}

function StationApp({ session, signOut, sessionEnded, version }: {
  session: Session; signOut: () => Promise<void>; sessionEnded: () => void; version: string;
}) {
  const [stations, setStations] = useState<Station[]>();
  const [error, setError] = useState('');
  const sessionEndedRef = useRef(sessionEnded);
  sessionEndedRef.current = sessionEnded;

  const loadStations = useCallback(async () => {
    setError('');
    try {
      setStations((await request<{ stations: Station[] }>(`${api}/stations`)).stations);
    } catch (caught) {
      if (isSessionExpired(caught)) sessionEndedRef.current();
      else setError(errorMessage(caught));
    }
  }, []);
  useEffect(() => { void loadStations(); }, [loadStations]);

  return <Routes>
    <Route element={<Shell stations={stations} session={session} signOut={signOut} version={version} />}>
      <Route index element={error
        ? <><Notice error>{error}</Notice><button onClick={() => void loadStations()}>重试</button></>
        : !stations ? <Loading />
          : stations.length === 0 ? <Notice>当前账户没有可用站点。{session.is_staff && <a href="/admin/">前往管理后台</a>}</Notice>
            : <Navigate to={`/stations/${encodeURIComponent(stations[0].id)}`} replace />} />
      <Route path="stations/:stationId" element={stations
        ? <StationBoundary stations={stations} sessionEnded={sessionEnded} />
        : error ? <><Notice error>{error}</Notice><button onClick={() => void loadStations()}>重试</button></> : <Loading />}>
        <Route index element={<Dashboard />} />
        <Route path="storage" element={<Storage />} />
        <Route path="inbound" element={<Transfer mode="inbound" />} />
        <Route path="outbound" element={<Transfer mode="outbound" />} />
        <Route path="stocktake" element={<Stocktake />} />
        <Route path="records" element={<Records />} />
      </Route>
      <Route path="*" element={<><Notice>页面不存在。</Notice><Link to="/">返回工作台</Link></>} />
    </Route>
  </Routes>;
}

function Shell({ stations, session, signOut, version }: {
  stations?: Station[]; session: Session; signOut: () => Promise<void>; version: string;
}) {
  const location = useLocation();
  const navigate = useNavigate();
  const active = stations?.find((station) => location.pathname.split('/')[2] === encodeURIComponent(station.id));
  const activePath = active && `/stations/${encodeURIComponent(active.id)}`;
  const [menuOpen, setMenuOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [pending, setPending] = useState(0);
  const [error, setError] = useState('');

  async function logout() {
    setMenuOpen(false);
    try {
      await signOut();
    } catch (caught) {
      setError(errorMessage(caught));
    }
  }

  function switchStation(id: string) {
    const suffix = activePath ? location.pathname.slice(activePath.length) : '';
    navigate(`/stations/${encodeURIComponent(id)}${suffix}`);
  }

  return <div className={`shell${collapsed ? ' shell-collapsed' : ''}`}>
    <a className="skip-link" href="#main">跳到内容</a>
    <button type="button" className="mobile-menu icon-button" aria-label={menuOpen ? '关闭导航' : '打开导航'}
      aria-expanded={menuOpen} aria-controls="sidebar" onClick={() => setMenuOpen(!menuOpen)}>
      {menuOpen ? <X size={19} /> : <Menu size={19} />}
    </button>
    <aside className={`sidebar${menuOpen ? ' sidebar-open' : ''}`} id="sidebar">
      <Link to={activePath ?? '/'} className="brand-link" aria-label="Relya 首页" onClick={() => setMenuOpen(false)}>
        <Brand decorative />
        <Brand mark decorative />
      </Link>
      {activePath && <nav className="navigation" aria-label="站端功能">
        {navigation.map(({ url, name, icon: Icon }) =>
          <NavLink key={url} to={url ? `${activePath}/${url}` : activePath} end aria-label={name} title={name} onClick={() => setMenuOpen(false)}>
            <Icon size={17} aria-hidden="true" /><span>{name}</span>
          </NavLink>)}
      </nav>}
      {session.is_staff && <a className="admin-link" href="/admin/" aria-label="管理后台" title="管理后台">
        <Settings size={17} aria-hidden="true" /><span>管理后台</span>
      </a>}
      {version && <div className="sidebar-footer" title={`Relya ${version}`}>Relya {version}</div>}
    </aside>
    <div className="work-area">
      <header className="topbar">
        <div className="station-context">
          <button type="button" className="desktop-collapse icon-button" aria-label={collapsed ? '展开侧栏' : '折叠侧栏'}
            title={collapsed ? '展开侧栏' : '折叠侧栏'} aria-expanded={!collapsed} aria-controls="sidebar"
            onClick={() => setCollapsed(!collapsed)}>
            {collapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}
          </button>
          <Link to={activePath ?? '/'} className="mobile-brand brand-link" aria-label="Relya 首页"><Brand mark decorative /></Link>
          {active && <><label className="sr-only" htmlFor="station">站点</label>
            <select id="station" value={active.id} onChange={(event) => switchStation(event.target.value)}>
              {stations?.map((station) => <option key={station.id} value={station.id}>{station.name}</option>)}
            </select>
          </>}
        </div>
        <div className="account">
          {activePath && <Link className="pending-link" to={`${activePath}/records`} aria-label={`待办 ${pending}`}
            data-pending={pending > 0 ? 'true' : 'false'}>待办 {pending}</Link>}
          <span className="account-name">{session.display_name || session.username}</span>
          <span className="avatar" aria-hidden="true">{(session.display_name || session.username || '?').slice(0, 1).toUpperCase()}</span>
          <button type="button" className="icon-button" onClick={() => void logout()} aria-label="退出登录" title="退出登录"><LogOut size={17} /></button>
        </div>
      </header>
      <main className="content" id="main">
        {error && <Notice error>{error}</Notice>}
        <Outlet context={{ setPending }} />
      </main>
    </div>
  </div>;
}

function StationBoundary({ stations, sessionEnded }: { stations: Station[]; sessionEnded: () => void }) {
  const { stationId } = useParams();
  if (stationId && stations.some((station) => station.id === stationId)) {
    return <StationWorkspace key={stationId} id={stationId} sessionEnded={sessionEnded} />;
  }
  return <><Notice>此站点不存在或当前账户无访问权限。</Notice><Link to="/">返回工作台</Link></>;
}

function StationWorkspace({ id, sessionEnded }: { id: string; sessionEnded: () => void }) {
  const { setPending } = useOutletContext<{ setPending: (count: number) => void }>();
  const { pathname } = useLocation();
  const toast = useToast();
  const [state, setState] = useState<StationState>();
  const [loadError, setLoadError] = useState('');
  const [actionError, setActionError] = useState('');
  const [busy, setBusy] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<number>();
  const [now, setNow] = useState(Date.now);
  const [visible, setVisible] = useState(() => document.visibilityState !== 'hidden');
  const openTodos = state?.todos.filter((todo) => todo.status === 'open').length ?? 0;
  const inFlight = useRef(false);
  const retryKeys = useRef(new Map<string, string>());
  const refreshRequest = useRef<AbortController>(undefined);
  const active = useRef(false);
  const sessionEndedRef = useRef(sessionEnded);
  sessionEndedRef.current = sessionEnded;
  const path = stationPath(id);

  const refresh = useCallback(async () => {
    refreshRequest.current?.abort();
    const controller = new AbortController();
    refreshRequest.current = controller;
    const timeout = window.setTimeout(() => controller.abort(), STALE_AFTER_MS);
    try {
      const updated = await request<StationState>(`${path}/state`, { signal: controller.signal });
      if (refreshRequest.current === controller) {
        setState(updated);
        setLoadError('');
        setUpdatedAt(Date.now());
      }
    } catch (error) {
      if (refreshRequest.current === controller) {
        if (isSessionExpired(error)) sessionEndedRef.current();
        else setLoadError(errorMessage(error));
      }
    } finally {
      window.clearTimeout(timeout);
      if (refreshRequest.current === controller) refreshRequest.current = undefined;
    }
  }, [path]);

  useEffect(() => {
    setPending(openTodos);
  }, [openTodos, setPending]);

  useEffect(() => {
    active.current = true;
    void refresh();
    const timer = window.setInterval(() => {
      if (!refreshRequest.current && !inFlight.current && !document.hidden) void refresh();
    }, POLL_MS);
    // 切回页面时用实际时间判断旧数据是否过期，成功回包后再记录更新时间。
    const onVisibility = () => {
      const shown = document.visibilityState !== 'hidden';
      setVisible(shown);
      if (shown) {
        setNow(Date.now());
        void refresh();
      }
    };
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      active.current = false;
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisibility);
      refreshRequest.current?.abort();
      refreshRequest.current = undefined;
    };
  }, [refresh]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (!document.hidden) setNow(Date.now());
    }, 1000);
    return () => window.clearInterval(timer);
  }, []);
  const stale = visible && (!!loadError || updatedAt === undefined || now - updatedAt >= STALE_AFTER_MS);

  async function act<T>(name: string, payload: Record<string, unknown>, feedback?: ActionFeedback<T>) {
    if (inFlight.current || loadError || updatedAt === undefined || Date.now() - updatedAt >= STALE_AFTER_MS) return false;
    inFlight.current = true;
    setActionError('');
    setBusy(true);
    const body = JSON.stringify(payload);
    const signature = `${name}:${body}`;
    try {
      // A lost response can still represent a committed action.
      const key = retryKeys.current.get(signature) ?? idempotencyKey();
      retryKeys.current.set(signature, key);
      const result = await request<T>(`${path}/actions/${name}`, {
        method: 'POST',
        body,
        headers: { 'Idempotency-Key': key },
      });
      retryKeys.current.delete(signature);
      if (!active.current) return false;
      await refresh();
      if (!active.current) return false;
      feedback?.onSuccess?.(result);
      const note = ACTION_NOTES[name];
      if (note && !feedback?.onSuccess) {
        toast(typeof note === 'function' ? note(payload) : note);
      }
      return true;
    } catch (error) {
      if (!active.current) return false;
      if (error instanceof RequestError && error.status >= 400 && error.status < 500) {
        retryKeys.current.delete(signature);
      }
      if (isSessionExpired(error)) sessionEndedRef.current();
      else {
        if (feedback?.onError) feedback.onError(errorMessage(error), error);
        else setActionError(errorMessage(error));
        void refresh();
      }
      return false;
    } finally {
      inFlight.current = false;
      if (active.current) setBusy(false);
    }
  }

  if (!state) return loadError
    ? <Notice error>{loadError}<button type="button" onClick={() => void refresh()}>重试</button></Notice>
    : <PageSkeleton />;
  const role = state.station.role;
  return <>
    <ConnectionStrip state={state} updatedAt={updatedAt} stale={stale} loadError={loadError} refresh={refresh} />
    <WorkspaceContext.Provider value={{
      state, act, busy: busy || stale,
      operate: role === 'operator' || role === 'reviewer' || role === 'admin',
      review: role === 'reviewer' || role === 'admin',
      admin: role === 'admin',
    }}>
      {actionError && <Notice error>{actionError}</Notice>}
      <div className="page" key={pathname}><Outlet /></div>
    </WorkspaceContext.Provider>
  </>;
}

/** 没有内联反馈的动作在成功后给出一条简短提示。 */
const ACTION_NOTES: Record<string, string | ((payload: Record<string, unknown>) => string)> = {
  control: (payload) => {
    const command = typeof payload.command === 'string' ? payload.command : '';
    const names: Record<string, string> = {
      initialize: '设备已初始化', pause: '已暂停派发', resume: '已恢复派发', stop: '已停止派发',
      light_on: '照明已开启', light_off: '照明已关闭',
    };
    return names[command] ?? '控制指令已下发';
  },
  'alarm.resolve': '告警已处置。', 'schedule.create': '盘点计划已创建。', 'schedule.disable': '盘点计划已停用。',
  'outbox.retry': '已重新排队补传。', 'job.cancel': '任务已取消。', 'stocktake.approve': '盘点已确认。',
};

function ConnectionStrip({ state, updatedAt, stale, loadError, refresh }: {
  state: StationState; updatedAt?: number; stale: boolean; loadError: string; refresh: () => Promise<void>;
}) {
  const station = state.station;
  const activeJobs = state.jobs.filter((job) => ['pending', 'running', 'awaiting_confirmation', 'awaiting_review'].includes(job.status));
  const inTransit = activeJobs.some((job) => job.lines.some((line) => line.status === 'running'));
  const upstream = state.material_sink === 'plane' ? 'Plane' : '模拟';
  const sinkOffline = state.simulator ? !state.simulator.sink_online : false;
  const role = station.role;
  const updated = updatedAt ? clock.format(new Date(updatedAt)) : '—';
  const seconds = updatedAt ? Math.max(0, Math.round((Date.now() - updatedAt) / 1000)) : 0;
  if (stale) {
    return <div className="stale-banner" data-level={loadError ? 'error' : 'warning'} role={loadError ? 'alert' : 'status'}>
      <span>{loadError ? `无法更新站点数据：${loadError}` : '站点数据可能已过期。'}
        {updatedAt && <> 最后更新 <time>{updated}</time>。写操作已暂停。</>}
      </span>
      <button type="button" onClick={() => void refresh()}><RefreshCw size={14} aria-hidden="true" />重试</button>
    </div>;
  }
  return <div className="scope-line">
    <span className="scope-chips">
      <Status value={station.online ? 'online' : 'offline'} />
      <span className={`scope-chip${station.status === 'paused' || station.status === 'stopped' ? ' scope-chip-warn' : ''}`}>
        <Cpu size={13} aria-hidden="true" /><strong>{statusText(station.status)}</strong>
        {station.status === 'paused' && inTransit && <span className="muted">等待当前任务结果</span>}
      </span>
      {activeJobs.length > 0 && <span className="scope-chip"><Warehouse size={13} aria-hidden="true" />
        <strong>{label(activeJobs[0].kind)}</strong>{activeJobs.length > 1 ? ` 等 ${activeJobs.length} 项` : ''}进行中</span>}
      <span className={`scope-chip${sinkOffline ? ' scope-chip-warn' : ''}`}>
        {sinkOffline ? <CloudOff size={13} aria-hidden="true" /> : <Cloud size={13} aria-hidden="true" />}
        同步 <strong>{upstream}</strong>{sinkOffline && ' · 离线'}
      </span>
      {role && <span className="scope-chip">{label(role)}</span>}
    </span>
    <span className="scope-updated">
      最近更新 <time>{updated}</time>
      <span className="muted">{updatedAt ? `${seconds} 秒前` : ''}</span>
      <button type="button" className="icon-button compact" title="刷新站点" aria-label="刷新站点"
        onMouseDown={(event) => { if (event.button === 0) event.preventDefault(); }} onClick={() => void refresh()}>
        <RefreshCw size={15} />
      </button>
    </span>
  </div>;
}

function statusText(status: string): string {
  if (status === 'paused') return '已暂停派发';
  if (status === 'stopped') return '已停止';
  return label(status);
}
