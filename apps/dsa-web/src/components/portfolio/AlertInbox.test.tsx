import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import { SYSTEM_CONFIG_CHANGED_EVENT } from '../../api/screening';
import AlertInbox from './AlertInbox';

const http = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('../../api', () => ({ default: http }));
const item = { id: 5, triggerId: 12, target: '600519', createdAt: '2026-12-25T09:45:00',
  expiresAt: '2026-12-25T10:00:00', expired: false, read: false, content: 'Verified price', deliveries: [
    { id: 71, channel: 'email', state: 'accepted', attempts: 1 },
    { id: 72, channel: 'feishu', state: 'unknown', attempts: 2 },
  ] };

describe('alert receipts', () => {
  beforeEach(() => {
    localStorage.setItem('dsa.uiLanguage', 'en');
    vi.resetAllMocks();
    http.get.mockResolvedValue({ data: { items: [item], monitorEnabled: true, webWorkerRunning: true } });
    http.post.mockResolvedValue({});
  });
  it('only allows explicit retry of a single uncertain channel', async () => {
    render(<UiLanguageProvider><AlertInbox /></UiLanguageProvider>);
    fireEvent.click(await screen.findByText('600519'));
    expect(screen.getByText(/Channel accepted/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('Retry this channel'));
    expect(http.post).not.toHaveBeenCalled();
    expect(screen.getByText(/duplicate/)).toBeInTheDocument();
    expect(screen.getByText(/next cycle/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm retry' }));
    await waitFor(() => expect(http.post).toHaveBeenCalledWith('/api/v1/alerts/deliveries/72/retry?attempt=2&confirm_unknown=true'));
  });
  it('warns before queueing on a paused monitor and refreshes immediately when the setting changes', async () => {
    const paused = { items: [item], monitorEnabled: false, webWorkerRunning: true };
    http.get.mockResolvedValue({ data: paused });
    render(<UiLanguageProvider><AlertInbox /></UiLanguageProvider>);
    fireEvent.click(await screen.findByText('600519'));
    fireEvent.click(screen.getByText('Retry this channel'));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent('duplicate');
    expect(dialog).toHaveTextContent('Monitoring is off');
    expect(dialog).toHaveTextContent('only queues the retry');
    expect(dialog).toHaveTextContent('Deadline (server time) 2026-12-25 10:00:00');
    const queued = { ...item, deliveries: [item.deliveries[0], { ...item.deliveries[1], state: 'queued' }] };
    http.get.mockResolvedValue({ data: { ...paused, items: [queued] } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm retry' }));
    expect(await screen.findByText('Queue paused')).toBeVisible();
    expect(screen.getByRole('status')).toHaveTextContent('Enable monitoring before the deadline');
    expect(screen.getByText('feishu · Queued')).toBeVisible();
    expect(screen.queryByText('Retry this channel')).not.toBeInTheDocument();
    http.get.mockResolvedValue({ data: { items: [queued], monitorEnabled: true, webWorkerRunning: false } });
    fireEvent(window, new Event(SYSTEM_CONFIG_CHANGED_EVENT));
    expect(await screen.findByText(/Monitor status unconfirmed/)).toBeVisible();
    expect(screen.queryByText('Queue paused')).not.toBeInTheDocument();
    http.get.mockResolvedValue({ data: { items: [queued], monitorEnabled: true, webWorkerRunning: true } });
    fireEvent(window, new Event(SYSTEM_CONFIG_CHANGED_EVENT));
    expect(await screen.findByText(/next cycle/)).toBeVisible();
    expect(http.post).toHaveBeenCalledTimes(1);
  });
  it('shows an expired queued attempt without claiming a pending send or hiding successful channels', async () => {
    const expired = { ...item, expired: true,
      deliveries: [item.deliveries[0], { ...item.deliveries[1], state: 'skipped', error: 'expired' }] };
    http.get.mockResolvedValue({ data: { items: [expired], monitorEnabled: false, webWorkerRunning: true } });
    render(<UiLanguageProvider><AlertInbox /></UiLanguageProvider>);
    fireEvent.click(await screen.findByText('600519'));
    expect(screen.getByText('feishu · Retry window closed')).toBeVisible();
    expect(screen.getByText('email · Channel accepted')).toBeVisible();
    expect(screen.queryByText(/Queued|Queue paused|Retry this channel/)).not.toBeInTheDocument();
    expect(http.post).not.toHaveBeenCalled();
  });
  it('disables an open confirmation when a later server check reports expiry', async () => {
    render(<UiLanguageProvider><AlertInbox /></UiLanguageProvider>);
    fireEvent.click(await screen.findByText('600519'));
    fireEvent.click(screen.getByText('Retry this channel'));
    http.get.mockResolvedValue({ data: { items: [{ ...item, expired: true }], monitorEnabled: false } });
    fireEvent(window, new Event(SYSTEM_CONFIG_CHANGED_EVENT));
    const dialog = within(screen.getByRole('dialog'));
    expect(await dialog.findByText(/Retry window closed/)).toBeVisible();
    expect(dialog.getByRole('button', { name: 'Confirm retry' })).toBeDisabled();
    expect(http.post).not.toHaveBeenCalled();
  });
  it('keeps a receipt visible after the server closes the retry window', async () => {
    http.get.mockResolvedValue({ data: { items: [{ ...item, expired: true }] } });
    render(<UiLanguageProvider><AlertInbox /></UiLanguageProvider>);
    fireEvent.click(await screen.findByText('600519'));
    expect(screen.getByText('Retry window closed')).toBeVisible();
    expect(screen.getByText('Attempts: 2')).toBeVisible();
    expect(screen.queryByText('Retry this channel')).not.toBeInTheDocument();
    expect(http.post).not.toHaveBeenCalled();
  });
  it('read status is independent of delivery', async () => {
    render(<UiLanguageProvider><AlertInbox /></UiLanguageProvider>);
    fireEvent.click(await screen.findByText('600519'));
    http.get.mockResolvedValue({ data: { items: [{ ...item, read: true }] } });
    fireEvent.click(screen.getByText('Mark as read'));
    await waitFor(() => expect(screen.queryByText('Unread')).not.toBeInTheDocument());
    expect(http.post).toHaveBeenCalledWith('/api/v1/alerts/inbox/5/read');
  });
  it('allows explicit refresh while background polling is paused', async () => {
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    try {
      render(<UiLanguageProvider><AlertInbox /></UiLanguageProvider>);
      expect(http.get).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole('button', { name: 'Refresh inbox' }));
      expect(await screen.findByText('600519')).toBeInTheDocument();
      expect(http.get).toHaveBeenCalledTimes(1);
    } finally {
      hidden.mockRestore();
    }
  });
});
