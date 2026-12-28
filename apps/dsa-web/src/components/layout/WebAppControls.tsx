import { Download, Wifi, WifiOff } from 'lucide-react';
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { hasInstalledShell, requestInstall } from '../../utils/pwa';
import { pwaCopy } from './pwaCopy';
import './webAppControls.css';

export function InstallApp({ device = false }: { device?: boolean }) {
  const { language } = useUiLanguage();
  const copy = pwaCopy[language];
  const [installed, setInstalled] = useState(hasInstalledShell);
  const [guide, setGuide] = useState(false);
  const [busy, setBusy] = useState(false);
  const guideId = useId();
  const ios = /iPad|iPhone|iPod/.test(navigator.userAgent)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  useEffect(() => {
    const finish = () => setInstalled(true);
    window.addEventListener('appinstalled', finish);
    return () => window.removeEventListener('appinstalled', finish);
  }, []);

  if (installed) return null;
  async function install() {
    if (guide) {
      setGuide(false);
      return;
    }
    setBusy(true);
    setGuide(!(await requestInstall()));
    setBusy(false);
  }
  return (
    <div className={device ? undefined : 'workspace-navigation-footer'}>
      <button type="button" disabled={busy} onClick={install}
        aria-controls={guideId} aria-expanded={guide}
        className={device ? 'flex min-h-11 items-center gap-2 text-sm text-primary' : 'workspace-nav-link w-full'}>
        <Download className="h-[18px] w-[18px]" aria-hidden="true" />
        {device ? copy.installInbox : copy.install}
      </button>
      <p role="status" id={guideId} hidden={!guide} className="px-2 pb-2 text-sm text-secondary-text">
        {window.isSecureContext === false ? copy.insecure : ios ? copy.ios : copy.manual}
      </p>
    </div>
  );
}

export function ConnectionNotice() {
  const { language } = useUiLanguage();
  const copy = pwaCopy[language];
  const [state, setState] = useState<'online' | 'offline' | 'restored'>(navigator.onLine ? 'online' : 'offline');
  const active = useRef<AbortController | null>(null);
  const check = useCallback(async () => {
    if (document.hidden || active.current) return;
    const controller = new AbortController();
    active.current = controller;
    const timeout = window.setTimeout(() => controller.abort(), 5000);
    try {
      const response = await fetch('/api/health', {
        signal: controller.signal, cache: 'no-store', credentials: 'omit', referrerPolicy: 'no-referrer',
      });
      const ok = response.ok && (await response.json()).status === 'ok';
      if (active.current === controller) {
        setState((last) => ok ? (last === 'offline' ? 'restored' : last) : 'offline');
      }
    } catch {
      if (active.current === controller) setState('offline');
    } finally {
      clearTimeout(timeout);
      if (active.current === controller) active.current = null;
    }
  }, []);
  useEffect(() => {
    const stop = () => {
      active.current?.abort();
      active.current = null;
    };
    const lost = () => {
      stop();
      setState('offline');
    };
    const timer = window.setInterval(check, 60000);
    window.addEventListener('offline', lost);
    window.addEventListener('online', check);
    document.addEventListener('visibilitychange', check);
    return () => {
      stop();
      clearInterval(timer);
      window.removeEventListener('offline', lost);
      window.removeEventListener('online', check);
      document.removeEventListener('visibilitychange', check);
    };
  }, [check]);

  if (state === 'online') return null;
  const restored = state === 'restored';
  const Icon = restored ? Wifi : WifiOff;
  return (
    <div className="app-connection-notice" role="status">
      <Icon size={18} aria-hidden="true" />
      <span>{restored ? copy.restored : copy.offline}</span>
      <button type="button" onClick={restored ? () => window.location.reload() : check}>
        {restored ? copy.reload : copy.retry}
      </button>
    </div>
  );
}
