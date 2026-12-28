// Network only. Never persist HTML, identity, holdings, API results or user actions.
// The only destinations are fixed public entry points. Never reflect a query,
// fragment, deep link, or private data into the offline document.
const offlinePage = (device) => `<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI Stock · 连接中断</title>
<style>
  body{background:#191d24;color:#f6f1e7;font:1rem/1.6 system-ui;margin:0;padding:12vh 8vw}
  main{max-width:26rem;margin:auto}h1{font-size:1.5rem}p{color:#dedcd8}
  a{display:inline-block;background:#f6f1e7;color:#191d24;padding:.75rem 1.25rem;border-radius:.5rem}
</style>
<main><strong>AI Stock</strong><h1>暂时无法连接服务</h1>
<p>请检查网络和主机运行状态。离线时不显示账户数据，重新连接后将核验访问权限。</p>
<p lang="en">Check the network and host. Reconnect to verify access and load your data.</p>
<a href="${device ? '/device' : '/'}">重新连接 / Retry</a></main></html>`;

self.addEventListener('notificationclick', event => {
  if (!event.notification.tag.startsWith('aistock-inbox-')) return;
  event.notification.close();
  const inbox = new URL('/device', self.location.origin).href;
  event.waitUntil(self.clients.matchAll({ type: 'window' }).then(windows => {
    const existing = windows.find(client => client.url === inbox);
    return existing ? existing.focus() : self.clients.openWindow(inbox);
  }));
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET' || request.mode !== 'navigate') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin || /^\/(api|assets|health|docs|redoc|openapi\.json)(\/|$)/.test(url.pathname)
      || /[%\.]/.test(url.pathname)) return;
  event.respondWith(fetch(request, { cache: 'no-store' }).catch(() => new Response(offlinePage(url.pathname === '/device'), {
    status: 503,
    headers: {
      'Content-Type': 'text/html; charset=utf-8',
      'Cache-Control': 'no-store',
      'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
      'Referrer-Policy': 'no-referrer',
    },
  })));
});
