import { useCallback, useEffect, useRef, useState } from 'react';
import apiClient from '../../api';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { Button } from '../common';
import { pollWhileVisible } from '../../utils/visiblePolling';

type Device = {
  id: string;
  name: string;
  include_symbol: boolean;
  expires_at: string;
  paired: boolean;
};

export default function InboxDevices() {
  const { localize: l } = useUiLanguage();
  const [devices, setDevices] = useState<Device[]>([]);
  const [invite, setInvite] = useState<(Device & { code: string }) | null>(null);
  const [name, setName] = useState('');
  const [symbol, setSymbol] = useState(false);
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState(false);
  const revision = useRef(0);
  const writing = useRef(false);
  const reload = useCallback(async () => {
    if (writing.current) return;
    const request = ++revision.current;
    try {
      const { data } = await apiClient.get<Device[]>('/api/v1/devices');
      if (request !== revision.current) return;
      setDevices(data);
      setInvite((prev) => prev && data.some(d => d.id === prev.id && !d.paired) ? prev : null);
      setError(false);
    } catch {
      if (request === revision.current) setError(true);
    }
  }, []);
  useEffect(() => {
    const requests = revision;
    const stop = pollWhileVisible(reload, 10000);
    const resume = () => { if (!document.hidden) void reload(); };
    window.addEventListener('online', resume);
    return () => {
      requests.current++;
      stop();
      window.removeEventListener('online', resume);
    };
  }, [reload]);
  useEffect(() => {
    if (!invite) return;
    const timer = setTimeout(() => {
      setInvite(null);
      void reload();
    }, Math.max(0, Date.parse(invite.expires_at) - Date.now()));
    return () => clearTimeout(timer);
  }, [invite, reload]);
  async function update(id?: string) {
    if (writing.current) return;
    writing.current = true;
    revision.current++;
    setBusy(true);
    try {
      if (id) {
        await apiClient.delete('/api/v1/devices/' + id);
        setDevices(previous => previous.filter(device => device.id !== id));
        setInvite(previous => previous?.id === id ? null : previous);
      } else {
        const response = await apiClient.post<Device & { code: string }>('/api/v1/devices', {
          name: name.trim(), include_symbol: symbol,
        });
        setInvite(response.data);
        setName('');
        setSymbol(false);
      }
      writing.current = false;
      await reload();
    } catch { setError(true); } finally { writing.current = false; setBusy(false); }
  }
  return <section className="space-y-3 rounded-xl border border-border bg-card p-4 text-sm">
    <h3 className="font-semibold">{l('配对只读设备', 'Pair a read-only device')}</h3>
    <p className="text-secondary-text">{l('设备可以查看配对后 7 天内的新提醒时间。默认隐藏证券代码，不提供持仓、成本、消息原文或管理权限。',
      'Devices can see new alert timestamps for 7 days. Symbols are hidden by default. No holdings, costs, message bodies or admin access.')}</p>
    <p className="text-secondary-text">{l('管理员退出登录、修改密码或更换邮箱后，配对码和已配对设备都会失效。请在另一台设备或独立浏览器中配对。',
      'Signing out as administrator, changing the password or changing the email revokes all codes and paired devices. Pair from a separate browser or device.')}</p>
    <div className="flex flex-wrap items-center gap-2">
      <input className="min-w-0 flex-1 rounded-lg border border-border bg-background px-3 py-2"
        placeholder={l('设备名，例如我的手机', 'Device name')} aria-label={l('设备名称', 'Device name')}
        value={name} maxLength={48} onChange={e => setName(e.target.value)} />
      <label><input type="checkbox" checked={symbol} onChange={e => setSymbol(e.target.checked)} /> {l('允许显示证券代码', 'Allow symbols')}</label>
      <Button disabled={busy || !name.trim()} onClick={() => void update()}>{l('生成配对码', 'Create code')}</Button>
    </div>
    {invite && <div role="status" className="space-y-2 rounded-lg border border-border p-3">
      <p>{l('请在未登录的手机浏览器打开此地址，5 分钟内输入一次性配对码。请勿转发。', 'Open this URL in a signed-out mobile browser. Enter the one-time code within 5 minutes. Do not forward it.')}</p>
      <p className="select-all break-all font-mono">{window.location.origin}/device</p>
      <code className="select-all break-all text-lg font-semibold">{invite.code}</code>
    </div>}
    {error && <p role="alert" className="text-danger">{l('设备操作未确认，请刷新列表。', 'Device update unconfirmed. Refresh the list.')}</p>}
    <button type="button" className="text-primary" disabled={busy} onClick={() => void reload()}>{l('刷新设备', 'Refresh devices')}</button>
    {devices.map(device => <div key={device.id} className="flex items-center justify-between gap-2 border-t border-border pt-2">
      <div className="min-w-0 break-words">
        <strong>{device.name}</strong> · {device.paired ? l('已配对', 'Paired') : l('待兑换', 'Pending')}
        <p className="text-xs text-muted-text">{device.include_symbol ? l('显示代码', 'Symbols shared') : l('仅时间', 'Time only')} · {l('到期', 'Expires')} {new Date(device.expires_at).toLocaleString()}</p>
      </div>
      <Button size="sm" variant="secondary" disabled={busy} onClick={() => void update(device.id)}>{l('撤销', 'Revoke')}</Button>
    </div>)}
  </section>;
}
