// @vitest-environment node
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { expect, it, vi } from 'vitest';

it('ships install icons at the advertised dimensions with a public launch route', () => {
  const manifest = JSON.parse(readFileSync('public/manifest.webmanifest', 'utf8'));
  expect(manifest).toMatchObject({ id: '/', start_url: '/', scope: '/', display: 'standalone' });
  const device = JSON.parse(readFileSync('public/device.webmanifest', 'utf8'));
  expect(device).toMatchObject({ id: '/device', start_url: '/device', scope: '/device', display: 'standalone' });
  expect(device.icons).toEqual(manifest.icons);
  for (const size of [180, 192, 512]) {
    const png = readFileSync('public/aistock-' + size + '.png');
    expect([png.readUInt32BE(16), png.readUInt32BE(20)]).toEqual([size, size]);
    if (size !== 180) expect(manifest.icons).toContainEqual(expect.objectContaining({ sizes: size + 'x' + size }));
  }
});

it('never intercepts API, cross-origin or write requests and keeps offline navigation anonymous', async () => {
  const source = readFileSync('public/aistock-sw.js', 'utf8');
  const origin = 'https://stock.test';
  const addEventListener = vi.fn();
  const fetch = vi.fn().mockRejectedValue(new Error('offline'));
  runInNewContext(source, { self: { addEventListener, location: { origin } }, URL, Response, fetch });
  const listener = addEventListener.mock.calls.find(([type]) => type === 'fetch')![1];
  const respondWith = vi.fn();
  for (const [path, method, mode] of [
    ['/api/v1/portfolio', 'GET', 'navigate'], ['/api', 'GET', 'navigate'],
    ['/%61pi/v1/devices/inbox', 'GET', 'navigate'], ['/api/v1/devices/redeem', 'POST', 'cors'],
    ['/device.webmanifest', 'GET', 'navigate'], ['/assets/bundle.js', 'GET', 'navigate'],
    ['/settings', 'POST', 'navigate'], ['/alerts', 'GET', 'cors'], ['https://other.test', 'GET', 'navigate'],
  ]) {
    listener({ request: { url: new URL(path, origin).href, method, mode }, respondWith });
  }
  expect(respondWith).not.toHaveBeenCalled();
  const request = { url: origin + '/portfolio?secret=private-value', method: 'GET', mode: 'navigate' };
  listener({ request, respondWith });
  const response: Response = await respondWith.mock.calls[0][0];
  expect(response.status).toBe(503);
  expect(response.headers.get('Cache-Control')).toBe('no-store');
  const page = await response.text();
  expect(page).not.toContain('private-value');
  expect(page).toContain('href="/"');
  expect(fetch).toHaveBeenCalledWith(request, { cache: 'no-store' });
  listener({ request: { ...request, url: origin + '/device?code=PRIVATE#PRIVATE' }, respondWith });
  const device: Response = await respondWith.mock.calls[1][0];
  expect(device.status).toBe(503);
  expect(device.headers.get('Referrer-Policy')).toBe('no-referrer');
  expect(device.headers.get('Content-Security-Policy')).toContain("default-src 'none'");
  const html = await device.text();
  expect(html).toContain('href="/device"');
  expect(html).not.toMatch(/PRIVATE|<script|<form/);
  const unauthorized = new Response('unauthorized', { status: 401 });
  fetch.mockResolvedValueOnce(unauthorized);
  listener({ request, respondWith });
  expect(await respondWith.mock.calls[2][0]).toBe(unauthorized);
});

it('only focuses or opens the public device route for a local inbox notification', async () => {
  const origin = 'https://stock.test';
  const addEventListener = vi.fn();
  const focus = vi.fn();
  const openWindow = vi.fn();
  const matchAll = vi.fn().mockResolvedValueOnce([{ url: origin + '/device', focus }])
    .mockResolvedValueOnce([{ url: origin + '/device?invite=PRIVATE', focus }]);
  runInNewContext(readFileSync('public/aistock-sw.js', 'utf8'), {
    self: { addEventListener, location: { origin }, clients: { matchAll, openWindow } }, URL,
  });
  const click = addEventListener.mock.calls.find(([type]) => type === 'notificationclick')![1];
  const notification = { tag: 'another-app', close: vi.fn(), data: { url: 'https://other.test' } };
  const waitUntil = vi.fn();
  click({ notification, waitUntil });
  expect(waitUntil).not.toHaveBeenCalled();
  notification.tag = 'aistock-inbox-local';
  click({ notification, waitUntil });
  await waitUntil.mock.calls[0][0];
  expect(focus).toHaveBeenCalledOnce();
  expect(openWindow).not.toHaveBeenCalled();
  click({ notification, waitUntil });
  await waitUntil.mock.calls[1][0];
  expect(openWindow).toHaveBeenCalledWith(origin + '/device');
  expect(focus).toHaveBeenCalledOnce();
  expect(notification.close).toHaveBeenCalledTimes(2);
});
