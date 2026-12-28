import { useCallback, useEffect, useRef, useState } from 'react';
import { Bell, ShieldCheck } from 'lucide-react';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import { Button } from '../components/common';
import { InstallApp } from '../components/layout/WebAppControls';
import { API_BASE_URL } from '../utils/constants';
import { generateUUID } from '../utils/uuid';

type Summary = { cursor: number; created_at: string; expires_at: string; symbol: string | null };
type Inbox = { has_more: boolean; expires_at: string; items: Summary[]; redacted?: true };
type Notice = { cursor: number; expires_at: string; valid_until: string | null };
type Failure = 'invalid' | 'signed-in' | 'network' | 'leave' | 'pair' | 'pair-busy' | null;
const base = (API_BASE_URL || '').replace(/\/+$/, '') + '/api/v1/devices/';
const options = { credentials: 'include', cache: 'no-store', redirect: 'error' } as const;
// Chrome can keep reporting "visible" after a real tab switch. A visible
// but unfocused inbox must not fetch or keep the full reminder list.
const inForeground = () => !document.hidden && document.hasFocus();

// Both redeem and sign-out write the same cookie. A delayed sign-out can
// erase a new grant even after the old one already returns 401 on the host.
// Do not queue a stale mutation behind another tab's session change.
async function changePairing<T>(operation: () => Promise<T>): Promise<T | null> {
  if (!navigator.locks) return operation();
  return await navigator.locks.request('aistock-inbox-pairing', { ifAvailable: true }, lock =>
    lock ? operation() : null);
}

// The pairing cookie is shared by tabs in the same origin. Share only a
// browser lock, never the grant, reminder contents or per-device cursor.
function claimNotifications(): Promise<(() => void) | null> {
  if (!navigator.locks) return Promise.resolve(() => {}); // Existing per-tab behaviour on older browsers.
  return new Promise((resolve, reject) => {
    void navigator.locks.request('aistock-inbox-notices', { ifAvailable: true }, lock => {
      if (!lock) return resolve(null);
      // The browser also releases the lock when this document is destroyed.
      return new Promise<void>(release => resolve(release));
    }).catch(reject);
  });
}

// Opt-in is scoped to this document. Never send rows, symbols, device IDs or
// credentials to the notification API, local storage or another tab.
function DeviceNotice({ inbox, allowBackground, holdPermission, clear }: {
  inbox: Inbox; allowBackground: (enabled: boolean) => AbortSignal | undefined; clear: (reason?: Failure) => void;
  holdPermission: (until: number) => void;
}) {
  const { localize: l } = useUiLanguage();
  const [active, setActive] = useState<{ registration: ServiceWorkerRegistration; tag: string }>();
  const [waiting, setWaiting] = useState<{ until: number; settled: boolean }>();
  const [failed, setFailed] = useState(false);
  const [elsewhere, setElsewhere] = useState(false);
  const release = useRef<(() => void) | null>(null);
  const [background, setBackground] = useState<AbortSignal>();
  const cursor = useRef(0);
  const newest = inbox.items[0]?.cursor ?? 0;
  const title = l('AI Stock · 新提醒', 'AI Stock · New alert');
  const body = l('打开只读收件箱查看。', 'Open the read-only inbox.');

  useEffect(() => {
    if (!active) return;
    const { registration, tag } = active;
    const close = () => registration.getNotifications({ tag })
      .then(rows => rows.forEach(notification => notification.close())).catch(() => {});
    let disposed = false;
    const show = () => {
      void registration.showNotification(title, { body, silent: true, tag }).then(() => {
        if (disposed) void close();
      }).catch(() => { if (!disposed) setFailed(true); });
    };
    if (!inbox.redacted) {
      const previous = cursor.current;
      cursor.current = Math.max(newest, previous);
      if (inForeground() && Notification.permission === 'granted' && Date.parse(inbox.expires_at) > Date.now()
          && inbox.items.some(row => row.cursor > previous && Date.parse(row.expires_at) > Date.now())) show();
      return () => { disposed = true; };
    }
    if (!background || background.aborted || inForeground()) return;
    let pending: AbortController | undefined;
    const poll = async () => {
      if (disposed || pending || inForeground()) return;
      const controller = new AbortController();
      pending = controller;
      const started = Date.now();
      const timeout = setTimeout(() => controller.abort(), 15_000);
      const read = async () => {
        const response = await fetch(base + 'inbox?notice=true', { ...options, signal: controller.signal });
        if (disposed || inForeground()) return;
        if (!response.ok) {
          clear(response.status === 403 ? 'signed-in' : response.status === 401 ? null : 'network');
          return;
        }
        const result: Notice = await response.json();
        if (disposed || inForeground()) return;
        if (controller.signal.aborted || Date.now() - started > 15_000 || result.expires_at !== inbox.expires_at ||
          !(Date.parse(result.expires_at) > Date.now()) || !Number.isSafeInteger(result.cursor) ||
          Notification.permission !== 'granted' || !navigator.onLine) {
          clear();
          return;
        }
        if (result.cursor > cursor.current && result.valid_until && Date.parse(result.valid_until) > Date.now()) {
          return result.cursor;
        }
      };
      try {
        // Reauthorize a positive result immediately before displaying it. A
        // delayed first response alone cannot announce a revoked device's alert.
        const candidate = await read();
        if (!candidate || disposed || inForeground()) return;
        const confirmed = await read();
        if (!confirmed || confirmed < candidate || disposed || inForeground()) return;
        cursor.current = confirmed;
        show();
      } catch {
        if (!disposed && !inForeground()) clear('network');
      } finally {
        clearTimeout(timeout);
        pending = undefined;
      }
    };
    void poll();
    const timer = setInterval(poll, 60_000);
    const stop = () => {
      disposed = true;
      clearInterval(timer);
      pending?.abort();
    };
    const onReturn = () => { if (inForeground()) stop(); };
    window.addEventListener('focus', onReturn);
    document.addEventListener('visibilitychange', onReturn);
    background.addEventListener('abort', stop);
    return () => {
      stop();
      window.removeEventListener('focus', onReturn);
      document.removeEventListener('visibilitychange', onReturn);
      background.removeEventListener('abort', stop);
    };
  }, [active, background, inbox, newest, title, body, clear]);

  useEffect(() => () => {
    allowBackground(false);
    if (active) void active.registration.getNotifications({ tag: active.tag })
      .then(rows => rows.forEach(notification => notification.close())).catch(() => {});
  }, [active, allowBackground]);

  // A native permission prompt can blur this page. Keep only the short-lived
  // intent, then require a fresh foreground inbox for the same pairing. Chrome
  // may expose the grant before the original permission promise resolves.
  useEffect(() => {
    if (!waiting) return;
    let disposed = false;
    const finish = (registration?: ServiceWorkerRegistration, unlock?: (() => void) | null, expired = false) => {
      if (disposed || (!expired && (inbox.redacted || !inForeground()))) {
        unlock?.();
        return;
      }
      disposed = true;
      holdPermission(0);
      setWaiting(undefined);
      if (expired || Date.now() >= waiting.until || Notification.permission !== 'granted' ||
          !registration?.active || registration.active.scriptURL !== location.origin + '/aistock-sw.js') {
        unlock?.();
        setFailed(true);
        return;
      }
      if (!unlock) {
        setElsewhere(true);
        return;
      }
      release.current = unlock;
      cursor.current = newest;
      setActive({ registration, tag: 'aistock-inbox-' + generateUUID() });
    };
    const timer = setTimeout(() => finish(undefined, undefined, true), Math.max(0, waiting.until - Date.now()));
    if (!inbox.redacted && inForeground() && (waiting.settled || Notification.permission !== 'default')) {
      void navigator.serviceWorker.getRegistration().then(async registration => {
        if (!disposed) finish(registration, await claimNotifications());
      }).catch(() => finish());
    }
    return () => { disposed = true; clearTimeout(timer); };
  }, [waiting, inbox, newest, holdPermission]);
  useEffect(() => () => {
    holdPermission(0);
    release.current?.();
    release.current = null;
  }, [holdPermission]);

  if (inbox.redacted || !window.isSecureContext || !('Notification' in window) || !('serviceWorker' in navigator)) return null;
  async function toggle() {
    setFailed(false);
    setElsewhere(false);
    if (active) {
      allowBackground(false);
      setBackground(undefined);
      setActive(undefined);
      release.current?.();
      release.current = null;
      return;
    }
    const request = { until: Date.now() + 120_000, settled: Notification.permission !== 'default' };
    holdPermission(request.until);
    setWaiting(request);
    if (!request.settled) {
      try { await Notification.requestPermission(); } catch { /* Check the browser's current grant below. */ }
      setWaiting(current => current === request ? { ...request, settled: true } : current);
    }
  }
  return <div className="space-y-1">
    <Button variant="secondary" aria-pressed={!!active} disabled={!!waiting} onClick={() => void toggle()}>
      {active ? l('关闭本页通知', 'Disable alerts here') : l('开启本页通知', 'Enable alerts here')}
    </Button>
    {active && <label className="flex items-center gap-2 py-2">
      <input type="checkbox" checked={!!background}
        onChange={event => setBackground(allowBackground(event.target.checked))} />
      {l('标签页在后台时也提醒', 'Also notify when this tab is in the background')}
    </label>}
    <p className="text-xs text-muted-text">{waiting
      ? l('请在浏览器中确认通知权限，返回本页后生效。', 'Confirm notification permission in the browser, then return to this page.')
      : elsewhere
      ? l('另一标签页已开启通知。请先在那一页关闭通知，再在本页开启。', 'Notifications are on in another tab. Turn them off there before enabling them here.')
      : failed
      ? l('浏览器通知不可用，仍可在收件箱查看。', 'Browser notifications unavailable. Check the inbox instead.')
      : background ? l('本页打开时约每分钟检查一次。后台仅检查新提醒状态，不含证券代码或正文。浏览器休眠可能延迟提醒，关闭本页或离线后停止。',
        'Checks about once a minute while open. Background checks omit symbols and message text. Sleeping tabs may delay alerts. Closing this page or going offline stops them.')
      : l('本页可见且有焦点时每分钟检查新提醒。通知不含证券代码或正文，离开本页后关闭。',
        'Checks every minute while visible and focused. No symbols or message text. Turns off when you leave.')}</p>
  </div>;
}

export default function DeviceInboxPage() {
  const { localize: l } = useUiLanguage();
  const [inbox, setInbox] = useState<Inbox | null>(null);
  const [code, setCode] = useState('');
  const pairingInput = useRef<HTMLInputElement>(null);
  const [failure, setFailure] = useState<Failure>(null);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef<AbortController | null>(null);
  const redeeming = useRef<AbortController | null>(null);
  const leaving = useRef(false);
  const tabs = useRef<BroadcastChannel | null>(null);
  const background = useRef<AbortController | null>(null);
  const permissionUntil = useRef(0);
  const holdPermission = useCallback((until: number) => { permissionUntil.current = until; }, []);
  const allowBackground = useCallback((enabled: boolean) => {
    // Cancel a pending authorization immediately, even if React has not yet
    // unmounted the notice component when the page freezes or signs out.
    background.current?.abort();
    background.current = enabled ? new AbortController() : null;
    return background.current?.signal;
  }, []);
  const clear = useCallback((reason: Failure = null, hide = false) => {
    const retain = hide && (!!background.current || permissionUntil.current > Date.now());
    if (!retain) {
      permissionUntil.current = 0;
      allowBackground(false);
    }
    // A single-use code may already have been consumed before the response
    // sets the HttpOnly cookie. On blur only, let this POST finish without
    // starting any hidden reads. Navigation and revocation still cancel it.
    if (!hide || !redeeming.current || redeeming.current !== inFlight.current) {
      inFlight.current?.abort();
      inFlight.current = null;
      redeeming.current = null;
      setBusy(false);
    }
    setCode('');
    setInbox(previous => retain && previous
      ? { redacted: true, expires_at: previous.expires_at, items: [], has_more: false } : null);
    setFailure(reason);
  }, [allowBackground]);

  const leave = useCallback(async () => {
    if (leaving.current && inFlight.current) return;
    leaving.current = true;
    clear();
    const controller = new AbortController();
    inFlight.current = controller;
    setBusy(true);
    const timeout = setTimeout(() => controller.abort(), 15000);
    const revoke = async () => {
      if (inFlight.current !== controller || controller.signal.aborted) throw Error('Stale sign-out');
      const response = await fetch(base + 'inbox/session', { ...options, signal: controller.signal, method: 'DELETE' });
      if (inFlight.current !== controller) return;
      if (!response.ok && response.status !== 401) throw Error('Unconfirmed sign-out');
      leaving.current = false;
      clear();
      tabs.current?.postMessage('revoked');
    };
    try {
      if (await changePairing(revoke) === null) throw Error('Concurrent session change');
    } catch {
      if (inFlight.current === controller) clear('leave');
    } finally {
      clearTimeout(timeout);
    }
  }, [clear]);

  const refresh = useCallback(async (invite?: string, before?: number) => {
    if (!inForeground() || inFlight.current || leaving.current) return;
    const controller = new AbortController();
    inFlight.current = controller;
    setBusy(true);
    const started = Date.now();
    const timeout = setTimeout(() => controller.abort(), 15000);
    const request = { ...options, signal: controller.signal };
    const current = () => {
      if (inFlight.current !== controller || !inForeground()) return false;
      if (controller.signal.aborted || Date.now() - started > 15_000) throw Error('Expired inbox read');
      return true;
    };
    const authorized = (response: Response) => {
      if (!current()) return false;
      if (response.ok) return true;
      clear(response.status === 403 ? 'signed-in' : response.status === 401 ? null : 'network');
      return false;
    };
    const pair = async () => {
      if (!current()) return false;
      // A previous tab may already have set the shared cookie while its
      // BroadcastChannel message is still queued. Only a 401 permits exchange.
      const session = await fetch(base + 'inbox?notice=true', request);
      if (!current()) return false;
      if (session.status !== 401) return authorized(session);
      redeeming.current = controller;
      const paired = await fetch(base + 'redeem', { ...request, method: 'POST',
        headers: { Authorization: 'Pair ' + invite } });
      if (inFlight.current !== controller) return false;
      if (controller.signal.aborted || Date.now() - started > 15_000) {
        clear('pair');
        return false;
      }
      redeeming.current = null;
      if (!paired.ok) {
        setFailure(paired.status === 403 ? 'signed-in' : paired.status === 401 ? 'invalid' : 'pair');
        return false;
      }
      tabs.current?.postMessage('paired');
      return true;
    };
    try {
      if (invite) {
        setCode('');
        // Never queue an invite behind another tab. Keep the lock through
        // response headers (Set-Cookie) and broadcast, including across blur.
        const ready = await changePairing(pair);
        if (ready === null && current()) setFailure('pair-busy');
        if (!ready || !current()) return;
      }
      const response = await fetch(base + 'inbox' + (before ? '?before=' + before : ''), request);
      if (!authorized(response)) return;
      const page: Inbox = await response.json();
      if (!current()) return;
      if (!(Date.parse(page.expires_at) > Date.now())) return clear();
      // The host may revoke the grant while an authorized response is in
      // transit. Verify the same grant before committing any summaries to
      // the DOM or notifying. Both reads share the foreground cancellation.
      if (page.items.length || before || permissionUntil.current > Date.now()) {
        const check = await fetch(base + 'inbox?notice=true', request);
        if (!authorized(check)) return;
        const proof: Notice = await check.json();
        if (!current()) return;
        if (proof.expires_at !== page.expires_at || !(Date.parse(proof.expires_at) > Date.now()) ||
            !Number.isSafeInteger(proof.cursor) || proof.cursor < 0) return clear();
      }
      setFailure(null);
      setInbox(previous => {
        if (!previous || previous.expires_at !== page.expires_at || invite) return page;
        const entries = new Map(previous.items.map(row => [row.cursor, row]));
        // Do not join non-overlapping pages on resume: the gap is reachable
        // from "older" on the fresh page, even after a long disconnection.
        if (!before && !page.items.some(row => entries.has(row.cursor))) return page;
        page.items.forEach(row => entries.set(row.cursor, row));
        return { ...page, has_more: before ? page.has_more : previous.has_more,
          items: [...entries.values()].sort((a, b) => b.cursor - a.cursor) };
      });
    } catch {
      if (inFlight.current === controller) clear(redeeming.current === controller ? 'pair' : 'network');
    } finally {
      clearTimeout(timeout);
      if (inFlight.current === controller) {
        inFlight.current = null;
        setBusy(false);
      }
    }
  }, [clear]);
  const expiry = inbox?.expires_at;
  useEffect(() => {
    if (!expiry) return;
    const timer = setTimeout(() => clear(), Math.max(0, Date.parse(expiry) - Date.now()));
    return () => clearTimeout(timer);
  }, [clear, expiry]);

  useEffect(() => {
    void refresh();
    let foreground = inForeground();
    const onResume = () => { if (inForeground()) void refresh(); };
    const onHide = () => { if (!leaving.current) clear(); };
    const onOffline = () => { if (!leaving.current) clear(redeeming.current ? 'pair' : 'network'); };
    const onActivity = () => {
      const next = inForeground();
      // A switch often delivers both blur and visibilitychange. Invalidate
      // the old request once and start at most one new read on return.
      if (foreground === next) return;
      foreground = next;
      if (foreground) onResume();
      else if (!leaving.current) clear(null, true);
    };
    const onShow = (event: PageTransitionEvent) => { if (event.persisted) onResume(); };
    // Only send invalidations. Each tab must obtain its own authorized response.
    if (typeof BroadcastChannel !== 'undefined') {
      tabs.current = new BroadcastChannel('aistock-device-inbox');
      tabs.current.onmessage = ({ data }) => {
        if (data !== 'revoked' && data !== 'paired') return;
        leaving.current = false;
        clear();
        if (data === 'paired') onResume();
      };
    }
    // An unpaired poll returns 401 and unmounts the editor. Defer only
    // periodic reads while typing. Explicit refresh and invalidations still run.
    const timer = setInterval(() => {
      if (!pairingInput.current?.value) onResume();
    }, 60000);
    window.addEventListener('online', onResume);
    window.addEventListener('offline', onOffline);
    window.addEventListener('pagehide', onHide);
    window.addEventListener('pageshow', onShow);
    window.addEventListener('blur', onActivity);
    window.addEventListener('focus', onActivity);
    document.addEventListener('visibilitychange', onActivity);
    return () => {
      clearInterval(timer);
      window.removeEventListener('online', onResume);
      window.removeEventListener('offline', onOffline);
      window.removeEventListener('pagehide', onHide);
      window.removeEventListener('pageshow', onShow);
      window.removeEventListener('blur', onActivity);
      window.removeEventListener('focus', onActivity);
      document.removeEventListener('visibilitychange', onActivity);
      tabs.current?.close();
      inFlight.current?.abort();
      inFlight.current = null;
      redeeming.current = null;
    };
  }, [refresh, clear]);

  return <main className="min-h-screen bg-background px-4 py-10 text-foreground">
    <section className="mx-auto max-w-md space-y-5">
      <div className="flex items-center gap-3"><Bell className="text-primary" />
        <h1 className="text-xl font-semibold">{l('提醒收件箱', 'Alert inbox')}</h1>
      </div>
      <p className="flex items-center gap-2 text-sm text-muted-text"><ShieldCheck size={16} />
        {l('只读设备 · 不显示持仓成本和消息原文', 'Read-only device · No costs or message bodies')}</p>
      {failure && <p role="alert" className="text-sm text-danger">{failure === 'invalid'
        ? l('配对码已失效或已使用，请重新获取。', 'Code invalid or already used. Request a new one.')
        : failure === 'pair-busy' ? l('另一标签页正在配对或退出，本页未提交配对码。请稍后刷新。',
          'Another tab is pairing or signing out. Your code was not submitted. Refresh when it finishes.')
        : failure === 'pair' ? l('配对结果未确认。请刷新检查，若仍未配对，请在主机撤销此次授权后重新生成配对码。',
          'Pairing unconfirmed. Refresh to check. If still unpaired, revoke this grant on the host and request a new code.')
        : failure === 'signed-in' ? l('需要 HTTPS 服务模式。请使用未登录管理员的独立浏览器或无痕窗口配对。', 'Use HTTPS server mode in a separate signed-out browser or private window.')
          : failure === 'leave' ? l('退出未确认。请重试或在主机撤销此设备。', 'Sign-out unconfirmed. Retry or revoke this device on the host.')
            : l('连接中断，请重新检查。', 'Connection interrupted. Refresh to retry.')}</p>}
      {inbox ? <>
        {!inbox.redacted && <p className="text-xs text-muted-text">{l('配对到期', 'Paired until')} {new Date(inbox.expires_at).toLocaleString()}</p>}
        {!inbox.redacted && <InstallApp device />}
        <DeviceNotice key={inbox.expires_at} inbox={inbox} allowBackground={allowBackground}
          holdPermission={holdPermission} clear={clear} />
        {!inbox.redacted && !inbox.items.length && <p>{l('配对后还没有新提醒。', 'No new alerts since pairing.')}</p>}
        {inbox.items.map(row => <article key={row.cursor} className="rounded-xl border border-border bg-card p-4">
          <strong>{row.symbol} {l('策略提醒', 'Strategy alert')}</strong>
          <p className="text-sm text-muted-text">{new Date(row.created_at).toLocaleString()}</p>
          {Date.parse(row.expires_at) < Date.now() && <span className="text-xs text-muted-text">{l('已过时', 'Expired')}</span>}
        </article>)}
        {inbox.has_more && <Button variant="secondary" disabled={busy}
          onClick={() => void refresh(undefined, inbox.items.at(-1)?.cursor)}>
          {l('查看更早的提醒', 'Older alerts')}
        </Button>}
        <p className="text-xs text-muted-text">{l('退出仅解除此浏览器的配对，其他设备不受影响。', 'Signing out unpairs only this browser.')}</p>
        <Button variant="secondary" onClick={() => void leave()}>{l('退出此设备', 'Sign out this device')}</Button>
      </> : failure === 'leave' ? <Button variant="secondary" onClick={() => void leave()}>{l('重试退出', 'Retry sign-out')}</Button>
        : failure === 'signed-in' || failure === 'pair' || busy ? null : <form className="space-y-4 rounded-xl border border-border bg-card p-4" onSubmit={e => {
        e.preventDefault();
        void refresh(code.trim());
      }}>
        <label className="block text-sm">{l('在主机的系统设置中生成一次性配对码', 'Create a one-time code in host settings')}
          <input ref={pairingInput} className="mt-3 w-full rounded-lg border border-border bg-background p-3 font-mono text-base"
            autoComplete="off" autoCapitalize="off" spellCheck={false} value={code} maxLength={16} required
            onChange={e => setCode(e.target.value)} />
        </label>
        <Button variant="primary" type="submit" disabled={busy || code.trim().length !== 16}>{l('配对设备', 'Pair device')}</Button>
      </form>}
      {failure !== 'leave' && <Button variant="secondary" disabled={busy} onClick={() => void refresh()}>{l('刷新', 'Refresh')}</Button>}
    </section>
  </main>;
}
