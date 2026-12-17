import { CheckCircle2, X } from 'lucide-react';
import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react';

interface ToastItem { id: number; message: string }

const ToastContext = createContext<(message: string) => void>(() => undefined);

const TIMEOUT_MS = 4000;

/** 右下角完成提示堆叠；仅承载礼貌级反馈，错误仍由表单附近的 alert 呈现。 */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const [leaving, setLeaving] = useState<number[]>([]);
  const next = useRef(1);

  const dismiss = useCallback((id: number) => {
    setLeaving((current) => [...current, id]);
    window.setTimeout(() => {
      setItems((current) => current.filter((item) => item.id !== id));
      setLeaving((current) => current.filter((value) => value !== id));
    }, 200);
  }, []);

  const notify = useCallback((message: string) => {
    if (!message.trim()) return;
    const id = next.current++;
    setItems((current) => [...current.slice(-3), { id, message }]);
    window.setTimeout(() => dismiss(id), TIMEOUT_MS);
  }, [dismiss]);

  const value = useMemo(() => notify, [notify]);
  return <ToastContext.Provider value={value}>
    {children}
    <div className="toast-region" aria-live="polite">
      {items.map((item) => <div key={item.id} className={`toast${leaving.includes(item.id) ? ' toast-leaving' : ''}`} role="status">
        <CheckCircle2 size={16} aria-hidden="true" />
        <span>{item.message}</span>
        <button type="button" className="icon-button compact" aria-label="关闭提示" onClick={() => dismiss(item.id)}>
          <X size={14} aria-hidden="true" />
        </button>
      </div>)}
    </div>
  </ToastContext.Provider>;
}

/** 读取提示函数；在 Provider 之外调用时安全地不做任何事。 */
export function useToast(): (message: string) => void {
  return useContext(ToastContext);
}
