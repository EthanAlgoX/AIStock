import { useCallback, useEffect, useRef, useState } from 'react';
import apiClient from '../../api';
import { SYSTEM_CONFIG_CHANGED_EVENT } from '../../api/screening';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { pollWhileVisible } from '../../utils/visiblePolling';
import { ConfirmDialog } from '../common/ConfirmDialog';

type Delivery = {
  id: number; attempts: number; channel: string;
  state: 'queued' | 'sending' | 'accepted' | 'unknown' | 'failed' | 'skipped';
  error?: string;
};
type Message = {
  id: number; target: string; triggerId: number; read: boolean;
  createdAt: string; expiresAt: string; expired: boolean; content: string; deliveries: Delivery[];
};
type Inbox = { items: Message[]; monitorEnabled: boolean; webWorkerRunning: boolean };

export default function AlertInbox() {
  const { localize: l } = useUiLanguage();
  const [inbox, setInbox] = useState<Inbox>();
  const items = inbox?.items ?? [];
  const [cursors, setCursors] = useState<number[]>([]);
  const [confirm, setConfirm] = useState<Delivery>();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const request = useRef(0);
  const before = cursors.at(-1);
  const load = useCallback(async () => {
    const id = ++request.current;
    try {
      const { data } = await apiClient.get<Inbox>('/api/v1/alerts/inbox', { params: { before, limit: 11 } });
      if (request.current === id) {
        setInbox(data);
        setFailed(false);
      }
    } catch {
      if (request.current === id) setFailed(true);
    }
  }, [before]);

  useEffect(() => {
    const pending = request;
    const stop = pollWhileVisible(load, 15000);
    window.addEventListener(SYSTEM_CONFIG_CHANGED_EVENT, load);
    return () => {
      window.removeEventListener(SYSTEM_CONFIG_CHANGED_EVENT, load);
      stop();
      pending.current++;
    };
  }, [load]);
  async function apply(url: string) {
    if (busy) return;
    setBusy(true);
    try {
      await apiClient.post(url);
      setConfirm(undefined);
      await load();
    } catch {
      setConfirm(undefined);
      // The retry may have expired or been accepted elsewhere since the dialog opened.
      if (confirm) await load();
      setFailed(true);
    } finally { setBusy(false); }
  }
  const confirming = confirm && items.find(message =>
    message.deliveries.some(d => d.id === confirm.id && d.attempts === confirm.attempts && d.state === confirm.state));
  const paused = !failed && inbox?.monitorEnabled === false;
  const queueNote = paused
    ? l('后台告警已关闭，队列暂停。请在截止前开启后台告警，逾期不再发送。', 'Monitoring is off. The queue is paused. Enable monitoring before the deadline or this attempt will expire.')
    : !failed && inbox?.monitorEnabled && inbox.webWorkerRunning
      ? l('后台将在下一轮检查时处理，逾期不再发送。', 'The monitor will check the queue on its next cycle. Expired attempts are skipped.')
      : l('无法确认告警后台是否运行。请在截止前检查服务，逾期不再发送。', 'Monitor status unconfirmed. Check the service before the deadline. Expired attempts are skipped.');
  const deadline = (message: Message) => l('截止时间（服务器）', 'Deadline (server time)') + ' ' +
    message.expiresAt.replace('T', ' ').slice(0, 19);
  const labels = {
    queued: l('待发送', 'Queued'), sending: l('发送中', 'Sending'),
    accepted: l('渠道已受理', 'Channel accepted'), unknown: l('可能已发送，待核实', 'Receipt unknown'),
    failed: l('发送失败', 'Failed'), skipped: l('已过期或授权失效', 'Expired or revoked'),
  };
  const destination = (channel: string) => {
    const match = /^custom:([1-9]\d*)$/.exec(channel);
    return match ? l(`自定义 Webhook 第 ${match[1]} 个地址`, `Custom webhook #${match[1]}`) : channel;
  };
  return <section aria-label={l('告警收件箱', 'Alert inbox')} className="my-5 rounded-xl border border-border p-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="text-lg font-semibold">{l('告警收件箱', 'Alert inbox')}</h2>
      <button className="btn-secondary" disabled={busy} onClick={() => void load()}>{l('刷新消息', 'Refresh inbox')}</button>
    </div>
    <p className="my-2 text-sm text-secondary-text">{l('站内保存命中依据。外部渠道受理后，仍可在这里查看和标记已读。', 'Read the evidence here. Channel acceptance is tracked separately from your read status.')}</p>
    {failed && <p role="alert" className="text-sm text-warning">{l('状态未确认，请刷新后核对是否已过期或被其他设备处理。', 'Status unconfirmed. Refresh to check for expiry or another device’s changes.')}</p>}
    {inbox && !items.length && <p className="text-sm text-secondary-text">{l('本页暂无提醒。', 'No alerts on this page.')}</p>}
    {items.slice(0, 10).map(message => <details className="border-t border-border py-3" key={message.id}>
      <summary className="cursor-pointer text-sm">
        <strong>{message.target}</strong> · {message.createdAt.replace('T', ' ').slice(0, 19)} · #{message.triggerId}
        {!message.read && <span className="ml-2 text-primary">{l('未读', 'Unread')}</span>}
        {paused && message.deliveries.some(d => d.state === 'queued') &&
          <span className="ml-2 text-warning">{l('队列暂停', 'Queue paused')}</span>}
      </summary>
      <p className="my-3 whitespace-pre-wrap break-words text-sm leading-6">{message.content}</p>
      {!message.deliveries.length && <p className="text-sm text-secondary-text">{l('仅站内保存，未配置可用渠道。', 'Saved in the inbox only. No matching channel.')}</p>}
      {message.deliveries.map(delivery => <div key={delivery.id} className="flex flex-wrap items-center gap-3 py-1 text-sm">
        <span>{destination(delivery.channel)} · {delivery.state === 'skipped' && delivery.error === 'expired'
          ? l('已过重发期限', 'Retry window closed') : labels[delivery.state]}</span>
        <span className="text-xs text-secondary-text">{l(`已尝试 ${delivery.attempts} 次`, `Attempts: ${delivery.attempts}`)}</span>
        {(delivery.state === 'failed' || delivery.state === 'unknown') && (message.expired
          ? <span className="text-xs text-secondary-text">{l('已过重发期限', 'Retry window closed')}</span>
          : <button disabled={busy || failed}
          className="btn-secondary" onClick={() => setConfirm(delivery)}>{l('仅重发此渠道', 'Retry this channel')}</button>)}
      </div>)}
      {message.deliveries.some(d => d.state === 'queued') && <p role="status" className="mt-1 text-sm text-secondary-text">
        {queueNote} {deadline(message)}
      </p>}
      {!message.read && <button className="mt-3 min-h-11 text-sm text-primary" disabled={busy}
        onClick={() => void apply(`/api/v1/alerts/inbox/${message.id}/read`)}>{l('标为已读', 'Mark as read')}</button>}
    </details>)}
    <div className="flex gap-3">
      {before && <button className="btn-secondary" onClick={() => setCursors(c => c.slice(0, -1))}>{l('较新', 'Newer')}</button>}
      {items.length > 10 && <button className="btn-secondary" onClick={() => setCursors(c => [...c, items[9].id])}>{l('更早', 'Older')}</button>}
    </div>
    {confirm && <ConfirmDialog isOpen title={l('确认重发', 'Confirm retry')}
      message={<>{destination(confirm.channel)} · {confirm.state === 'unknown'
        ? l('上次可能已送达，再次发送可能产生重复通知。', 'The last message may have arrived. Retrying can send a duplicate.')
        : l('仅重发本条提醒，不重新执行策略。', 'Retry only this notification without re-running the strategy.')}
        <br />{!confirming ? l('投递状态已变化，请关闭后核对。', 'Delivery status changed. Close and check the receipt.')
          : confirming.expired ? l('已过重发期限', 'Retry window closed')
          : <>{l('确认后仅加入队列，有效期为提醒生成后 15 分钟。', 'Confirmation only queues the retry. It expires 15 minutes after the alert was created.')}
            <br />{queueNote}<br />{deadline(confirming)}</>}</>}
      confirmText={l('确认重发', 'Confirm retry')} confirmDisabled={busy || failed || !confirming || confirming.expired} onCancel={() => setConfirm(undefined)}
      onConfirm={() => void apply(`/api/v1/alerts/deliveries/${confirm.id}/retry?attempt=${confirm.attempts}&confirm_unknown=${confirm.state === 'unknown'}`)} />}
  </section>;
}
