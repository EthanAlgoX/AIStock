import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import DeviceInboxPage from '../DeviceInboxPage';

vi.mock('../../utils/constants', async importOriginal => ({
  ...await importOriginal<typeof import('../../utils/constants')>(),
  API_BASE_URL: 'https://host.example/',
}));

beforeEach(() => { vi.spyOn(document, 'hasFocus').mockReturnValue(true); });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); });

const expiry = () => new Date(Date.now() + 600000).toISOString();
const confirmation = (expires_at: string, cursor = 0) =>
  Response.json({ expires_at, cursor, valid_until: cursor ? expires_at : null });

it.each(['granted', 'pending', 'denied', 'revoked', 'changed', 'expired'])(
  'preserves only the pending permission request across blur (%s)', async outcome => {
    const registration = {
      active: { scriptURL: location.origin + '/aistock-sw.js' },
      showNotification: vi.fn().mockResolvedValue(undefined),
      getNotifications: vi.fn().mockResolvedValue([]),
    };
    let resolvePrompt!: (result: NotificationPermission) => void;
    const prompt = new Promise<NotificationPermission>(resolve => { resolvePrompt = resolve; });
    const permission = { permission: 'default', requestPermission: vi.fn(() => prompt) };
    vi.stubGlobal('Notification', permission);
    vi.stubGlobal('isSecureContext', true);
    const descriptor = Object.getOwnPropertyDescriptor(navigator, 'serviceWorker');
    Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: {
      getRegistration: async () => registration,
    } });
    try {
      const expires = expiry();
      const resumed = outcome === 'changed' ? new Date(Date.parse(expires) + 1000).toISOString() : expires;
      const request = vi.fn().mockResolvedValueOnce(reply('DEMO', expires)).mockResolvedValueOnce(confirmation(expires, 1))
        .mockResolvedValueOnce(reply('FRESH', resumed)).mockResolvedValueOnce(
          outcome === 'revoked' ? new Response(null, { status: 401 }) : confirmation(resumed, 1));
      vi.stubGlobal('fetch', request);
      render(<DeviceInboxPage />);
      const start = /开启本页通知|Enable alerts here/;
      fireEvent.click(await screen.findByRole('button', { name: start }));
      expect(permission.requestPermission).toHaveBeenCalledOnce();
      vi.mocked(document.hasFocus).mockReturnValue(false);
      fireEvent(window, new Event('blur'));
      expect(screen.queryByRole('article')).not.toBeInTheDocument();
      permission.permission = outcome === 'denied' ? 'denied' : 'granted';
      if (outcome !== 'pending') await act(async () => { resolvePrompt(permission.permission as NotificationPermission); });
      if (outcome === 'expired') vi.spyOn(Date, 'now').mockReturnValue(Date.now() + 125_000);
      expect(request).toHaveBeenCalledTimes(2);
      expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
      vi.mocked(document.hasFocus).mockReturnValue(true);
      fireEvent(window, new Event('focus'));
      if (outcome === 'revoked') {
        await screen.findByRole('textbox');
        expect(screen.queryByRole('article')).not.toBeInTheDocument();
      } else {
        expect(await screen.findByText(/FRESH/)).toBeVisible();
        if (outcome === 'granted' || outcome === 'pending') {
          const check = await screen.findByRole('checkbox');
          expect(check).not.toBeChecked();
          if (outcome === 'pending') {
            fireEvent.click(screen.getByRole('button', { name: /关闭本页通知|Disable alerts here/ }));
            await act(async () => { resolvePrompt('granted'); });
            expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
          }
        } else {
          await waitFor(() => expect(screen.getByRole('button', { name: start })).toBeEnabled());
          expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
        }
      }
      expect(request).toHaveBeenCalledTimes(4);
      expect(registration.showNotification).not.toHaveBeenCalled();
    } finally {
      if (descriptor) Object.defineProperty(navigator, 'serviceWorker', descriptor);
      else Reflect.deleteProperty(navigator, 'serviceWorker');
    }
  },
);

it('does not queue consent behind another tab and releases the lock on opt-out and unmount', async () => {
  const sw = Object.getOwnPropertyDescriptor(navigator, 'serviceWorker');
  const locks = Object.getOwnPropertyDescriptor(navigator, 'locks');
  let held = true;
  const request = vi.fn(async (_key, _options, callback) => {
    if (held) return callback(null);
    held = true;
    try { await callback({}); } finally { held = false; }
  });
  const registration = {
    active: { scriptURL: location.origin + '/aistock-sw.js' },
    showNotification: vi.fn(),
    getNotifications: vi.fn().mockResolvedValue([]),
  };
  Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: { getRegistration: async () => registration } });
  Object.defineProperty(navigator, 'locks', { configurable: true, value: { request } });
  vi.stubGlobal('Notification', { permission: 'granted' });
  vi.stubGlobal('isSecureContext', true);
  const expires = expiry();
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(reply('DEMO', expires)).mockResolvedValueOnce(confirmation(expires, 1)));
  try {
    const view = render(<DeviceInboxPage />);
    const start = /开启本页通知|Enable alerts here/;
    const stop = /关闭本页通知|Disable alerts here/;
    fireEvent.click(await screen.findByRole('button', { name: start }));
    await screen.findByText(/另一标签页|another tab/i);
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    expect(request).toHaveBeenCalledWith('aistock-inbox-notices', { ifAvailable: true }, expect.any(Function));
    held = false;
    fireEvent.click(screen.getByRole('button', { name: start }));
    const off = await screen.findByRole('button', { name: stop });
    expect(held).toBe(true);
    fireEvent.click(off);
    await waitFor(() => expect(held).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: start }));
    await screen.findByRole('button', { name: stop });
    view.unmount();
    await waitFor(() => expect(held).toBe(false));
    expect(registration.showNotification).not.toHaveBeenCalled();
  } finally {
    if (sw) Object.defineProperty(navigator, 'serviceWorker', sw);
    else Reflect.deleteProperty(navigator, 'serviceWorker');
    if (locks) Object.defineProperty(navigator, 'locks', locks);
    else Reflect.deleteProperty(navigator, 'locks');
  }
});

it('only announces new, unexpired alerts after opt-in, and closes the generic notice on revocation', async () => {
  const close = vi.fn();
  const registration = {
    active: { scriptURL: location.origin + '/aistock-sw.js' },
    showNotification: vi.fn().mockResolvedValue(undefined),
    getNotifications: vi.fn().mockResolvedValue([{ close }]),
  };
  vi.stubGlobal('isSecureContext', true);
  vi.stubGlobal('Notification', { permission: 'granted' });
  const descriptor = Object.getOwnPropertyDescriptor(navigator, 'serviceWorker');
  Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: {
    getRegistration: async () => registration,
  } });
  try {
    const expires_at = expiry();
    const page = (cursor: number, expired = false) => Response.json({
      expires_at, has_more: false,
      items: [{ cursor, created_at: new Date().toISOString(), expires_at: expired ? '2000-01-01' : expires_at,
        symbol: 'PRIVATE' + cursor }],
    });
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(page(1)).mockResolvedValueOnce(confirmation(expires_at, 1))
      .mockResolvedValueOnce(page(2, true)).mockResolvedValueOnce(confirmation(expires_at))
      .mockResolvedValueOnce(page(3)).mockResolvedValueOnce(confirmation(expires_at, 3))
      .mockResolvedValueOnce(page(3)).mockResolvedValueOnce(confirmation(expires_at, 3))
      .mockResolvedValueOnce(new Response(null, { status: 401 })));
    render(<DeviceInboxPage />);
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: /开启本页通知|Enable alerts here/ }));
    await screen.findByRole('button', { name: /关闭本页通知|Disable alerts here/ });
    const background = screen.getByRole('checkbox', { name: /标签页在后台时也提醒|Also notify/ });
    expect(background).not.toBeChecked();
    fireEvent.click(background);
    expect(background).toBeChecked();
    expect(screen.getByText(/浏览器休眠可能延迟提醒|Sleeping tabs/)).toBeVisible();
    const refresh = () => fireEvent.click(screen.getByRole('button', { name: /刷新|Refresh/ }));
    refresh();
    await screen.findByText(/PRIVATE2/);
    expect(registration.showNotification).not.toHaveBeenCalled();
    refresh();
    await screen.findByText(/PRIVATE3/);
    await waitFor(() => expect(registration.showNotification).toHaveBeenCalledOnce());
    expect(JSON.stringify(registration.showNotification.mock.calls)).not.toContain('PRIVATE');
    refresh();
    await waitFor(() => expect(screen.getByRole('button', { name: /刷新|Refresh/ })).toBeEnabled());
    refresh();
    await screen.findByRole('textbox');
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    await waitFor(() => expect(close).toHaveBeenCalledOnce());
    expect(registration.showNotification).toHaveBeenCalledOnce();
  } finally {
    if (descriptor) Object.defineProperty(navigator, 'serviceWorker', descriptor);
    else Reflect.deleteProperty(navigator, 'serviceWorker');
  }
});

it('discards background notice consent on page exit and reauthorizes before showing data', async () => {
  const registration = {
    active: { scriptURL: location.origin + '/aistock-sw.js' },
    showNotification: vi.fn().mockResolvedValue(undefined),
    getNotifications: vi.fn().mockResolvedValue([]),
  };
  vi.stubGlobal('isSecureContext', true);
  vi.stubGlobal('Notification', { permission: 'granted' });
  const descriptor = Object.getOwnPropertyDescriptor(navigator, 'serviceWorker');
  Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: {
    getRegistration: async () => registration,
  } });
  try {
    const expires = expiry();
    const fetch = vi.fn()
      .mockResolvedValueOnce(reply('OLD', expires)).mockResolvedValueOnce(confirmation(expires, 1))
      .mockResolvedValueOnce(reply('NEW', expires)).mockResolvedValueOnce(confirmation(expires, 1));
    vi.stubGlobal('fetch', fetch);
    render(<DeviceInboxPage />);
    const enable = () => screen.findByRole('button', { name: /开启本页通知|Enable alerts here/ });
    fireEvent.click(await enable());
    fireEvent.click(await screen.findByRole('checkbox'));
    fireEvent(window, new Event('pagehide'));
    expect(screen.queryByText(/OLD/)).not.toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    fireEvent(window, new PageTransitionEvent('pageshow', { persisted: true }));
    expect(await screen.findByText(/NEW/)).toBeVisible();
    fireEvent.click(await enable());
    expect(await screen.findByRole('checkbox')).not.toBeChecked();
    expect(registration.showNotification).not.toHaveBeenCalled();
    expect(fetch.mock.calls.map(([path]) => path.split('/devices/')[1])).toEqual([
      'inbox', 'inbox?notice=true', 'inbox', 'inbox?notice=true',
    ]);
  } finally {
    if (descriptor) Object.defineProperty(navigator, 'serviceWorker', { ...descriptor });
    else Reflect.deleteProperty(navigator, 'serviceWorker');
  }
});

it('leaves an incomplete code and focus intact during polling and resumes after erasure', async () => {
  vi.useFakeTimers();
  const request = vi.fn(async () => new Response(null, { status: 401 }));
  vi.stubGlobal('fetch', request);
  await act(async () => { render(<DeviceInboxPage />); });
  const input = screen.getByRole('textbox');
  input.focus();
  fireEvent.change(input, { target: { value: '12345678' } });
  await act(async () => { await vi.advanceTimersByTimeAsync(120_001); });
  expect(request).toHaveBeenCalledOnce();
  expect(input).toHaveFocus();
  expect(input).toHaveValue('12345678');
  fireEvent.change(input, { target: { value: '' } });
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(request).toHaveBeenCalledTimes(2);
  expect(screen.getByRole('textbox')).toHaveValue('');
});

it.each(['blur', 'offline', 'refresh', 'revoked', 'paired'])(
  'does not retain an incomplete pairing code across %s', async reason => {
    let receive!: (event: { data: string }) => void;
    vi.stubGlobal('BroadcastChannel', class {
      set onmessage(callback: typeof receive) { receive = callback; }
      close() {}
    });
    const request = vi.fn().mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(reason === 'paired' ? Response.json({ items: [], has_more: false, expires_at: expiry() })
        : new Response(null, { status: 401 }));
    vi.stubGlobal('fetch', request);
    render(<DeviceInboxPage />);
    fireEvent.change(await screen.findByRole('textbox'), { target: { value: '12345678' } });
    if (reason === 'refresh') fireEvent.click(screen.getByRole('button', { name: /刷新|Refresh/ }));
    else if (reason === 'paired' || reason === 'revoked') act(() => receive({ data: reason }));
    else {
      if (reason === 'blur') vi.mocked(document.hasFocus).mockReturnValue(false);
      fireEvent(window, new Event(reason));
    }
    if (reason === 'paired') {
      expect(await screen.findByText(/配对后还没有|No new alerts/)).toBeVisible();
      expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    } else {
      expect(await screen.findByRole('textbox')).toHaveValue('');
    }
    expect(request).toHaveBeenCalledTimes(['paired', 'refresh'].includes(reason) ? 2 : 1);
  },
);

it('redeems only through an authorization header and clears summaries on revocation', async () => {
  const expires_at = expiry();
  const request = vi.fn()
    .mockResolvedValueOnce(new Response(null, { status: 401 }))
    .mockResolvedValueOnce(new Response(null, { status: 401 }))
    .mockResolvedValueOnce(new Response(null, { status: 200 }))
    .mockResolvedValueOnce(Response.json({
      expires_at,
      items: [{ cursor: 1, created_at: '2026-01-01T12:00:00Z', expires_at: '2026-01-01T13:00:00Z', symbol: 'DEMO',
        content: 'PRIVATE' }],
    }))
    .mockResolvedValueOnce(confirmation(expires_at)).mockResolvedValueOnce(new Response(null, { status: 401 }));
  vi.stubGlobal('fetch', request);
  render(<DeviceInboxPage />);
  const input = await screen.findByRole('textbox');
  await waitFor(() => expect(request).toHaveBeenCalledOnce());
  fireEvent.change(input, { target: { value: '1234567890ABCDEF' } });
  const submit = screen.getByRole('button', { name: /配对设备|Pair device/ });
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(submit);
  expect(await screen.findByText(/DEMO/)).toBeInTheDocument();
  expect(request.mock.calls[2][0]).toBe('https://host.example/api/v1/devices/redeem');
  expect(request.mock.calls[2][1].headers.Authorization).toBe('Pair 1234567890ABCDEF');
  for (const index of [1, 4]) {
    expect(request.mock.calls[index][0]).toMatch(/inbox\?notice=true$/);
    expect(request.mock.calls[index][1].headers).toBeUndefined();
  }
  expect(screen.queryByText(/PRIVATE/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /刷新|Refresh/ }));
  expect(await screen.findByRole('textbox')).toHaveValue('');
  expect(screen.queryByText(/DEMO/)).not.toBeInTheDocument();
});

it.each(['busy', 'paired', 'forbidden', 'unavailable', 'blur', 'lock-error'])(
  'never spends a second code while checking the shared pairing (%s)', async scenario => {
    const descriptor = Object.getOwnPropertyDescriptor(navigator, 'locks');
    const lock = vi.fn(async (_key, _options, callback) => {
      if (scenario === 'lock-error') throw Error('Unavailable');
      return callback(scenario === 'busy' ? null : {});
    });
    Object.defineProperty(navigator, 'locks', { configurable: true, value: { request: lock } });
    try {
      const expires = expiry();
      let resolve!: (response: Response) => void;
      const check = new Promise<Response>(done => { resolve = done; });
      const request = vi.fn().mockResolvedValueOnce(new Response(null, { status: 401 }))
        .mockReturnValueOnce(check).mockResolvedValueOnce(reply('CURRENT', expires))
        .mockResolvedValueOnce(confirmation(expires, 1));
      vi.stubGlobal('fetch', request);
      render(<DeviceInboxPage />);
      const input = await screen.findByRole('textbox');
      fireEvent.change(input, { target: { value: '1234567890ABCDEF' } });
      fireEvent.click(screen.getByRole('button', { name: /配对设备|Pair device/ }));
      expect(lock).toHaveBeenCalledWith('aistock-inbox-pairing', { ifAvailable: true }, expect.any(Function));
      if (scenario === 'busy' || scenario === 'lock-error') {
        expect(await screen.findByRole('alert')).toHaveTextContent(scenario === 'busy'
          ? /另一标签页正在配对|Another tab is pairing/ : /连接中断|Connection interrupted/);
        expect(request).toHaveBeenCalledOnce();
        expect(screen.getByRole('textbox')).toHaveValue('');
        return;
      }
      expect(request.mock.calls[1][0]).toMatch(/inbox\?notice=true$/);
      if (scenario === 'blur') {
        vi.mocked(document.hasFocus).mockReturnValue(false);
        fireEvent(window, new Event('blur'));
        expect(request.mock.calls[1][1].signal.aborted).toBe(true);
      }
      await act(async () => resolve(scenario === 'paired' ? confirmation(expires)
        : new Response(null, { status: scenario === 'forbidden' ? 403 : scenario === 'blur' ? 401 : 503 })));
      if (scenario === 'paired') {
        expect(await screen.findByText(/CURRENT/)).toBeVisible();
        expect(request).toHaveBeenCalledTimes(4);
      } else {
        expect(request).toHaveBeenCalledTimes(2);
        if (scenario !== 'blur') expect(screen.getByRole('alert')).toHaveTextContent(
          scenario === 'forbidden' ? /HTTPS/ : /连接中断|Connection interrupted/);
      }
      for (const [path, options] of request.mock.calls) {
        expect(path).not.toContain('redeem');
        expect(options.headers).toBeUndefined();
      }
    } finally {
      if (descriptor) Object.defineProperty(navigator, 'locks', descriptor);
      else Reflect.deleteProperty(navigator, 'locks');
    }
  },
);

it('holds the pairing lock across blur until the shared cookie update is announced', async () => {
  const descriptor = Object.getOwnPropertyDescriptor(navigator, 'locks');
  const events: string[] = [];
  const lock = vi.fn(async (_key, _options, callback) => {
    events.push('acquired');
    try { return await callback({}); } finally { events.push('released'); }
  });
  Object.defineProperty(navigator, 'locks', { configurable: true, value: { request: lock } });
  try {
    vi.stubGlobal('BroadcastChannel', class {
      postMessage(data: string) { events.push(data); }
      close() {}
    });
    let resolve!: (response: Response) => void;
    const pending = new Promise<Response>(done => { resolve = done; });
    const request = vi.fn().mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockImplementationOnce(async () => { events.push('checked'); return new Response(null, { status: 401 }); })
      .mockImplementationOnce(() => { events.push('submitted'); return pending; });
    vi.stubGlobal('fetch', request);
    render(<DeviceInboxPage />);
    fireEvent.change(await screen.findByRole('textbox'), { target: { value: '1234567890ABCDEF' } });
    fireEvent.click(screen.getByRole('button', { name: /配对设备|Pair device/ }));
    await waitFor(() => expect(request).toHaveBeenCalledTimes(3));
    vi.mocked(document.hasFocus).mockReturnValue(false);
    fireEvent(window, new Event('blur'));
    expect(events).toEqual(['acquired', 'checked', 'submitted']);
    await act(async () => resolve(new Response(null, { status: 200 })));
    expect(events).toEqual(['acquired', 'checked', 'submitted', 'paired', 'released']);
    expect(request).toHaveBeenCalledTimes(3);
  } finally {
    if (descriptor) Object.defineProperty(navigator, 'locks', descriptor);
    else Reflect.deleteProperty(navigator, 'locks');
  }
});

it.each(['away', 'quick-return', 'revoked', 'sign-out', 'pagehide', 'offline', 'timeout'])(
  'protects only the submitted pairing POST on blur (%s)', async scenario => {
    let receive!: (event: { data: string }) => void;
    const postMessage = vi.fn();
    vi.stubGlobal('BroadcastChannel', class {
      set onmessage(callback: typeof receive) { receive = callback; }
      postMessage = postMessage;
      close() {}
    });
    let release!: (response: Response) => void;
    const request = vi.fn().mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockImplementationOnce((_url: string, options: RequestInit) => new Promise<Response>((resolve, reject) => {
        release = resolve;
        // Also exercise late successful resolutions after explicit invalidation.
        if (scenario === 'timeout') options.signal?.addEventListener('abort', () => reject(Error('timeout')));
      }))
      .mockResolvedValueOnce(scenario === 'revoked' ? new Response(null, { status: 401 })
        : Response.json({ items: [], has_more: false, expires_at: expiry() }));
    vi.stubGlobal('fetch', request);
    render(<DeviceInboxPage />);
    const input = await screen.findByRole('textbox');
    await waitFor(() => expect(screen.getByRole('button', { name: /刷新|Refresh/ })).toBeEnabled());
    fireEvent.change(input, { target: { value: '1234567890ABCDEF' } });
    if (scenario === 'timeout') vi.useFakeTimers();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /配对设备|Pair device/ })); });
    expect(request.mock.calls[2][1].method).toBe('POST');
    const signal = request.mock.calls[2][1].signal;
    vi.mocked(document.hasFocus).mockReturnValue(false);
    fireEvent(window, new Event('blur'));
    expect(signal.aborted).toBe(false);
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.queryByRole('article')).not.toBeInTheDocument();
    const refocus = () => {
      vi.mocked(document.hasFocus).mockReturnValue(true);
      fireEvent(window, new Event('focus'));
    };
    if (scenario === 'quick-return') refocus();
    if (scenario === 'sign-out') act(() => receive({ data: 'revoked' }));
    if (scenario === 'pagehide' || scenario === 'offline') fireEvent(window, new Event(scenario));
    if (scenario === 'timeout') {
      await act(async () => { await vi.advanceTimersByTimeAsync(15_001); });
      vi.useRealTimers();
    }
    expect(request).toHaveBeenCalledTimes(3);
    await act(async () => release(new Response(null, { status: 200 })));
    if (['sign-out', 'pagehide', 'offline', 'timeout'].includes(scenario)) {
      expect(signal.aborted).toBe(true);
      expect(request).toHaveBeenCalledTimes(3);
      expect(postMessage).not.toHaveBeenCalled();
      if (scenario === 'offline' || scenario === 'timeout') {
        expect(screen.getByRole('alert')).toHaveTextContent(/配对结果未确认|Pairing unconfirmed/);
        expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
      }
      return;
    }
    if (scenario !== 'quick-return') {
      expect(request).toHaveBeenCalledTimes(3);
      refocus();
    }
    if (scenario === 'revoked') expect(await screen.findByRole('textbox')).toHaveValue('');
    else expect(await screen.findByText(/配对后还没有|No new alerts/)).toBeVisible();
    expect(postMessage).toHaveBeenCalledWith('paired');
    expect(request.mock.calls.map(([url]) => url.split('/devices/')[1])).toEqual(['inbox', 'inbox?notice=true', 'redeem', 'inbox']);
    expect(request.mock.calls[3][1].headers).toBeUndefined();
  },
);

it('paginates from the oldest cursor and merges an overlapping refresh once', async () => {
  const row = (cursor: number) => ({ cursor, created_at: '2026-01-01T12:00:00Z',
    expires_at: '2026-01-01T13:00:00Z', symbol: 'ALERT' + cursor });
  const expires_at = expiry();
  const page = (items: number[], has_more: boolean) => Response.json({
    expires_at, has_more, items: items.map(row),
  });
  const request = vi.fn().mockResolvedValueOnce(page([3, 2], true)).mockResolvedValueOnce(confirmation(expires_at))
    .mockResolvedValueOnce(page([1], false)).mockResolvedValueOnce(confirmation(expires_at))
    .mockResolvedValueOnce(page([4, 3], true)).mockResolvedValueOnce(confirmation(expires_at));
  vi.stubGlobal('fetch', request);
  render(<DeviceInboxPage />);
  fireEvent.click(await screen.findByRole('button', { name: /更早|Older/ }));
  expect(await screen.findByText(/ALERT1/)).toBeVisible();
  expect(request.mock.calls[2][0]).toMatch(/inbox\?before=2$/);
  fireEvent.click(screen.getByRole('button', { name: /刷新|Refresh/ }));
  expect(await screen.findByText(/ALERT4/)).toBeVisible();
  expect(screen.getAllByText(/ALERT/)).toHaveLength(4);
});

function reply(symbol: string, expires_at = expiry()) {
  return Response.json({ expires_at, has_more: false, items: [{
    cursor: 1, created_at: new Date().toISOString(), expires_at, symbol,
  }] });
}

it('does not fetch full alerts until a visible page gains focus', async () => {
  vi.mocked(document.hasFocus).mockReturnValue(false);
  const expires = expiry();
  const request = vi.fn().mockResolvedValueOnce(reply('NEW', expires)).mockResolvedValueOnce(confirmation(expires, 1));
  vi.stubGlobal('fetch', request);
  render(<DeviceInboxPage />);
  fireEvent(window, new Event('online'));
  expect(request).not.toHaveBeenCalled();
  vi.mocked(document.hasFocus).mockReturnValue(true);
  fireEvent(window, new Event('focus'));
  expect(await screen.findByText(/NEW/)).toBeVisible();
  expect(request).toHaveBeenCalledTimes(2);
  expect(request.mock.calls[1][0]).toMatch(/inbox\?notice=true$/);
});

it.each(['revoked', 'replaced', 'invalid'])('withholds the list until the same grant is confirmed (%s)', async mode => {
  let release!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { release = resolve; });
  const expires = expiry();
  const request = vi.fn().mockResolvedValueOnce(reply('DELAYED', expires)).mockReturnValueOnce(pending);
  vi.stubGlobal('fetch', request);
  render(<DeviceInboxPage />);
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  expect(request.mock.calls[1][0]).toMatch(/inbox\?notice=true$/);
  expect(request.mock.calls[1][1]).toMatchObject({
    signal: request.mock.calls[0][1].signal, cache: 'no-store', credentials: 'include', redirect: 'error',
  });
  expect(screen.queryByRole('article')).not.toBeInTheDocument();
  await act(async () => {
    release(mode === 'revoked' ? new Response(null, { status: 401 })
      : mode === 'replaced' ? confirmation(new Date(Date.parse(expires) + 1000).toISOString(), 1)
        : confirmation(expires, -1));
  });
  expect(await screen.findByRole('textbox')).toBeEnabled();
  expect(screen.queryByText(/DELAYED/)).not.toBeInTheDocument();
  expect(request).toHaveBeenCalledTimes(2);
});

it('cancels a pending grant check on blur and ignores it after immediate refocus', async () => {
  let release!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { release = resolve; });
  const expires = expiry();
  const request = vi.fn().mockResolvedValueOnce(reply('STALE', expires)).mockReturnValueOnce(pending)
    .mockResolvedValueOnce(reply('FRESH', expires)).mockResolvedValueOnce(confirmation(expires, 1));
  vi.stubGlobal('fetch', request);
  render(<DeviceInboxPage />);
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  vi.mocked(document.hasFocus).mockReturnValue(false);
  fireEvent(window, new Event('blur'));
  expect(request.mock.calls[1][1].signal.aborted).toBe(true);
  expect(screen.queryByRole('article')).not.toBeInTheDocument();
  expect(request).toHaveBeenCalledTimes(2);
  vi.mocked(document.hasFocus).mockReturnValue(true);
  fireEvent(window, new Event('focus'));
  expect(await screen.findByText(/FRESH/)).toBeVisible();
  await act(async () => { release(confirmation(expires, 1)); });
  expect(screen.queryByText(/STALE/)).not.toBeInTheDocument();
  expect(screen.getByText(/FRESH/)).toBeVisible();
  expect(request).toHaveBeenCalledTimes(4);
});

it('redacts on blur even while visible, aborts stale reads, and reauthorizes once on return', async () => {
  let release!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { release = resolve; });
  const expires = expiry();
  const request = vi.fn().mockResolvedValueOnce(reply('DEMO', expires)).mockResolvedValueOnce(confirmation(expires, 1))
    .mockReturnValueOnce(pending)
    .mockResolvedValueOnce(new Response(null, { status: 401 }));
  vi.stubGlobal('fetch', request);
  render(<DeviceInboxPage />);
  expect(await screen.findByText(/DEMO/)).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: /刷新|Refresh/ }));
  vi.mocked(document.hasFocus).mockReturnValue(false);
  fireEvent(window, new Event('blur'));
  expect(document.hidden).toBe(false);
  expect(screen.queryByText(/DEMO/)).not.toBeInTheDocument();
  expect(request.mock.calls[2][1].signal.aborted).toBe(true);
  fireEvent(window, new Event('online'));
  expect(request).toHaveBeenCalledTimes(3);
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
  fireEvent(document, new Event('visibilitychange'));
  vi.mocked(document.hasFocus).mockReturnValue(true);
  fireEvent(window, new Event('focus'));
  expect(request).toHaveBeenCalledTimes(3);
  hidden.mockReturnValue(false);
  fireEvent(document, new Event('visibilitychange'));
  await waitFor(() => expect(screen.getByRole('textbox')).toBeEnabled());
  fireEvent(window, new Event('focus'));
  await act(async () => { release(reply('STALE')); });
  expect(screen.queryByText(/STALE/)).not.toBeInTheDocument();
  expect(request).toHaveBeenCalledTimes(4);
  expect(request.mock.calls[3][0]).toMatch(/devices\/inbox$/);
});

it('invalidates a delayed response across disconnection and rechecks on resume', async () => {
  let release!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { release = resolve; });
  const expires = expiry();
  const request = vi.fn().mockResolvedValueOnce(reply('AAPL', expires)).mockResolvedValueOnce(confirmation(expires, 1))
    .mockReturnValueOnce(pending)
    .mockResolvedValueOnce(new Response(null, { status: 401 }));
  vi.stubGlobal('fetch', request);
  render(<DeviceInboxPage />);
  expect(await screen.findByText(/AAPL/)).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: /刷新|Refresh/ }));
  fireEvent(window, new Event('offline'));
  expect(screen.queryByText(/AAPL/)).not.toBeInTheDocument();
  expect(request.mock.calls[2][1].signal.aborted).toBe(true);
  fireEvent(window, new Event('online'));
  expect(await screen.findByRole('textbox')).toBeVisible();
  await act(async () => { release(reply('STALE')); });
  expect(screen.queryByText(/STALE/)).not.toBeInTheDocument();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

it('clears the active view at expiry without waiting for the next poll', async () => {
  vi.useFakeTimers();
  const expires = new Date(Date.now() + 5000).toISOString();
  const request = vi.fn().mockResolvedValueOnce(reply('HIDE', expires)).mockResolvedValueOnce(confirmation(expires, 1));
  vi.stubGlobal('fetch', request);
  await act(async () => { render(<DeviceInboxPage />); });
  expect(screen.getByText(/HIDE/)).toBeVisible();
  await act(async () => { await vi.advanceTimersByTimeAsync(5001); });
  expect(screen.queryByText(/HIDE/)).not.toBeInTheDocument();
  expect(screen.getByRole('textbox')).toBeVisible();
  expect(request).toHaveBeenCalledTimes(2);
});

it('keeps a second tab from spending a new code until the old cookie deletion has arrived', async () => {
  const descriptor = Object.getOwnPropertyDescriptor(navigator, 'locks');
  const held = new Set<string>();
  const lock = vi.fn(async (key, options, callback) => {
    if (held.has(key) && options.ifAvailable) return callback(null);
    held.add(key);
    try { return await callback({}); } finally { held.delete(key); }
  });
  Object.defineProperty(navigator, 'locks', { configurable: true, value: { request: lock } });
  try {
    const events: string[] = [];
    vi.stubGlobal('BroadcastChannel', class {
      postMessage(value: string) { events.push(value + ':' + held.size); }
      close() {}
    });
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>(resolve => { finish = resolve; });
    let paired = true;
    const request = vi.fn(async (_path: string, options: RequestInit) => {
      if (options.method === 'DELETE') {
        paired = false; // Server-side revocation precedes Set-Cookie in the response.
        return pending;
      }
      if (options.method === 'POST') paired = true;
      return paired ? Response.json({ items: [], has_more: false, expires_at: expiry() })
        : new Response(null, { status: 401 });
    });
    vi.stubGlobal('fetch', request);
    render(<DeviceInboxPage />);
    fireEvent.click(await screen.findByRole('button', { name: /退出此设备|Sign out this device/ }));
    expect(paired).toBe(false);
    const other = render(<DeviceInboxPage />);
    fireEvent.change(await other.findByRole('textbox'), { target: { value: '1234567890ABCDEF' } });
    await act(async () => { fireEvent.click(other.getByRole('button', { name: /配对设备|Pair device/ })); });
    expect(request.mock.calls.map(([, options]) => options.method || 'GET')).toEqual(['GET', 'DELETE', 'GET']);
    expect(other.getByRole('alert')).toHaveTextContent(/另一标签页正在配对或退出|Another tab is pairing or signing out/);
    expect(other.getByRole('textbox')).toHaveValue('');
    await act(async () => finish(new Response(null, { status: 200 })));
    expect(events).toEqual(['revoked:1']);
    expect(held.size).toBe(0);
  } finally {
    if (descriptor) Object.defineProperty(navigator, 'locks', descriptor);
    else Reflect.deleteProperty(navigator, 'locks');
  }
});

it('does not queue a stale DELETE when another tab is changing the shared cookie', async () => {
  const descriptor = Object.getOwnPropertyDescriptor(navigator, 'locks');
  const lock = vi.fn(async (_key, _options, callback) => callback(null));
  Object.defineProperty(navigator, 'locks', { configurable: true, value: { request: lock } });
  try {
    const expires = expiry();
    const request = vi.fn().mockResolvedValueOnce(reply('DEVICE', expires)).mockResolvedValueOnce(confirmation(expires, 1));
    vi.stubGlobal('fetch', request);
    render(<DeviceInboxPage />);
    fireEvent.click(await screen.findByRole('button', { name: /退出此设备|Sign out this device/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/退出未确认|Sign-out unconfirmed/);
    expect(lock).toHaveBeenCalledWith('aistock-inbox-pairing', { ifAvailable: true }, expect.any(Function));
    expect(screen.queryByText(/DEVICE/)).not.toBeInTheDocument();
    expect(request).toHaveBeenCalledTimes(2);
  } finally {
    if (descriptor) Object.defineProperty(navigator, 'locks', descriptor);
    else Reflect.deleteProperty(navigator, 'locks');
  }
});

it('never restores data while sign-out is unconfirmed, and allows a safe retry', async () => {
  const expires = expiry();
  const request = vi.fn().mockResolvedValueOnce(reply('DEVICE', expires)).mockResolvedValueOnce(confirmation(expires, 1))
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(new Response(null, { status: 401 }));
  vi.stubGlobal('fetch', request);
  render(<DeviceInboxPage />);
  fireEvent.click(await screen.findByRole('button', { name: /退出此设备|Sign out this device/ }));
  expect(await screen.findByRole('alert')).toHaveTextContent(/退出未确认|Sign-out unconfirmed/);
  expect(screen.queryByText(/DEVICE/)).not.toBeInTheDocument();
  fireEvent(window, new Event('online'));
  expect(request).toHaveBeenCalledTimes(3);
  fireEvent.click(screen.getByRole('button', { name: /重试退出|Retry sign-out/ }));
  expect(await screen.findByRole('textbox')).toBeVisible();
  for (const [path, options] of request.mock.calls.slice(2)) {
    expect(path).toBe('https://host.example/api/v1/devices/inbox/session');
    expect(options).toMatchObject({ method: 'DELETE', credentials: 'include', cache: 'no-store', redirect: 'error' });
  }
});

it('hides the code form when pairing is forbidden and restores it when pairing is permitted', async () => {
  const request = vi.fn().mockResolvedValueOnce(new Response(null, { status: 403 }))
    .mockResolvedValueOnce(new Response(null, { status: 401 }));
  vi.stubGlobal('fetch', request);
  render(<DeviceInboxPage />);
  expect(await screen.findByRole('alert')).toHaveTextContent(/HTTPS/);
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /配对设备|Pair device/ })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /刷新|Refresh/ }));
  expect(await screen.findByRole('textbox')).toHaveValue('');
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(request.mock.calls.every(([path]) => path.endsWith('/devices/inbox'))).toBe(true);
});
