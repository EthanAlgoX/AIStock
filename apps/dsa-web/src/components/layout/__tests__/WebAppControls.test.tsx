import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { setupPwa } from '../../../utils/pwa';
import { ConnectionNotice, InstallApp } from '../WebAppControls';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it('explains HTTPS without capturing an install prompt on an insecure device', async () => {
  vi.stubGlobal('isSecureContext', false);
  const listen = vi.spyOn(window, 'addEventListener');
  setupPwa();
  expect(listen).not.toHaveBeenCalledWith('beforeinstallprompt', expect.any(Function));
  render(<InstallApp device />);
  fireEvent.click(screen.getByRole('button', { name: '安装提醒收件箱' }));
  expect(await screen.findByText(/HTTPS/)).toBeVisible();
});

it('keeps the install entry available after dismissal and exposes phone instructions', async () => {
  vi.stubGlobal('isSecureContext', true);
  vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue('iPhone');
  setupPwa();
  const request = Object.assign(new Event('beforeinstallprompt', { cancelable: true }), {
    prompt: vi.fn().mockResolvedValue(undefined),
    userChoice: Promise.resolve({ outcome: 'dismissed' }),
  });
  window.dispatchEvent(request);
  expect(request.defaultPrevented).toBe(true);
  expect(request.prompt).not.toHaveBeenCalled();
  render(<InstallApp />);
  const button = screen.getByRole('button', { name: '安装 AI Stock' });
  fireEvent.click(button);
  expect(await screen.findByText(/Safari/)).toBeVisible();
  expect(request.prompt).toHaveBeenCalledTimes(1);
  fireEvent.click(button);
  expect(button).toHaveAttribute('aria-expanded', 'false');
  fireEvent.click(button);
  expect(await screen.findByText(/Safari/)).toBeVisible();
  expect(request.prompt).toHaveBeenCalledTimes(1);
});

it('hides app installation in standalone and desktop windows', () => {
  vi.stubGlobal('dsaDesktop', {});
  const desktop = render(<InstallApp />);
  expect(desktop.container).toBeEmptyDOMElement();
  desktop.unmount();
  vi.unstubAllGlobals();
  vi.stubGlobal('matchMedia', () => ({ matches: true }));
  expect(render(<InstallApp />).container).toBeEmptyDOMElement();
});

it('does not claim recovery until the host responds and never auto-reloads', async () => {
  const fetcher = vi.fn().mockRejectedValueOnce(new Error('host unavailable'))
    .mockResolvedValue({ ok: true, json: async () => ({ status: 'ok' }) });
  vi.stubGlobal('fetch', fetcher);
  render(<ConnectionNotice />);
  act(() => { window.dispatchEvent(new Event('offline')); });
  expect(screen.getByRole('status')).toHaveTextContent('连接中断');
  await act(async () => { window.dispatchEvent(new Event('online')); });
  expect(screen.getByRole('status')).toHaveTextContent('连接中断');
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(await screen.findByRole('button', { name: '刷新' })).toBeVisible();
  expect(fetcher).toHaveBeenLastCalledWith('/api/health', expect.objectContaining({
    cache: 'no-store', credentials: 'omit', referrerPolicy: 'no-referrer',
  }));
});
