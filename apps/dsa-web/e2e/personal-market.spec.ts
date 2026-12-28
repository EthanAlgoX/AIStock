import { spawn } from 'node:child_process';
import { readFileSync, realpathSync } from 'node:fs';
import { createHash, randomUUID } from 'node:crypto';
import { isAbsolute, join } from 'node:path';
import { createInterface } from 'node:readline';
import { expect, test } from '@playwright/test';

const root = process.env.DSA_PERSONAL_E2E_ROOT;
test.skip(!root, 'Requires a temporary AIStock acceptance copy');
test.use({ serviceWorkers: 'block', trace: 'off', video: 'off' });
test.describe.configure({ retries: 0 });

test('行情与账本 · 可信报价、日线顺序和换仓后的告警', async ({ page, browser }, info) => {
  test.setTimeout(120_000);
  page.setDefaultTimeout(12_000);
  const base = realpathSync(root!);
  expect(base).toMatch(/^\/(?:private\/)?tmp\/aistock-agent-e2e\.[\w-]+$/);
  expect(realpathSync(info.file)).toBe(join(base, 'web/e2e/personal-market.spec.ts'));
  const python = process.env.DSA_E2E_PYTHON;
  if (!python || !isAbsolute(python)) throw Error('Missing Python');
  const project = join(base, 'project');
  const script = join(project, 'scripts/personal_device_fixture.py');
  expect(realpathSync(script)).toBe(script);
  const child = spawn(python, ['-I', '-B', '-u', script, '--market'], {
    cwd: project, env: { HOME: base, TMPDIR: base, PATH: '/usr/bin:/bin:/usr/sbin:/sbin',
      LANG: 'en_US.UTF-8', DSA_PERSONAL_E2E_ROOT: base, DSA_E2E_DEPS: join(base, 'deps') },
    stdio: ['pipe', 'pipe', 'inherit'],
  });
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  const exit = new Promise<void>(resolve => child.once('close', () => resolve()));
  const control = async (command: string) => {
    child.stdin.write(command + '\n');
    const line = await lines.next();
    if (line.done) throw Error('Market fixture closed');
    return JSON.parse(line.value);
  };
  try {
    const port = Number((await lines.next()).value);
    expect(Number.isInteger(port) && port > 0 && port <= 65535).toBe(true);
    const origin = 'http://127.0.0.1:' + port;
    await page.context().route('**/*', route => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort('blockedbyclient'));
    await page.context().addInitScript(() => localStorage.setItem('dsa.uiLanguage', 'zh'));
    const api = origin + '/api/v1';
    type Webhook = { path: string; status: number | null; payload: Record<string, unknown> };
    const received = (path: string) => readFileSync(join(base, 'webhook-receipts.ndjson'), 'utf8')
      .trim().split('\n').map((line): Webhook => JSON.parse(line)).filter(item => item.path === path);
    const envelope = (text: string) => ({ text, content: text, message: text, body: text });
    const post = async (path: string, data = {}) => {
      const r = await page.request.post(api + path, { data, maxRedirects: 0 });
      expect(r.ok(), await r.text()).toBe(true);
      return r.json();
    };
    const name = 'E2E-Market';
    const { id } = await post('/portfolio/accounts', { name, market: 'cn', base_currency: 'CNY' });
    const trade = (side: string, price: number, day: number) => post('/portfolio/trades', {
      account_id: id, symbol: '600519', market: 'cn', currency: 'CNY', trade_date: '2026-01-0' + day,
      side, price, quantity: 10,
    });
    await trade('buy', 100, 5);
    await page.goto(origin + '/portfolio');
    const holding = page.getByRole('article', { name: /600519 E2E-Market/ });
    await expect(holding).toContainText('10 股');
    const refreshPrice = async (mode: string) => {
      expect(await control(mode)).toBe(true);
      const response = page.waitForResponse(r => r.url() === api + '/workspace/portfolio-research/refresh');
      await page.getByRole('button', { name: '刷新行情' }).click();
      const { items } = await (await response).json();
      expect(items).toHaveLength(1);
      return items[0];
    };
    await test.step('收盘后仍拦截盘中入库的日线，仅更新后使用当日收盘价', async () => {
      const partial = await refreshPrice('price-partial');
      expect(partial.position).toMatchObject({ price_available: false, price_source: 'missing' });
      expect(partial.alerts).toEqual(['price_unverified']);
      await expect(holding).toContainText('行情待更新');
      await expect(holding).toContainText('无行情日期');
      const older = await refreshPrice('price-older');
      expect(older.position).toMatchObject({ price_available: true, price_source: 'history_close',
        price_date: '2026-05-15', price_stale: true, last_price: 110 });
      expect(older.alerts).toEqual(['price_unverified']);
      await expect(holding).toContainText('2026-05-15 · 历史价格');
      await expect(holding).toContainText('行情待更新');
      const closed = await refreshPrice('price-final');
      expect(closed.position).toMatchObject({ price_available: true, price_source: 'history_close',
        price_date: '2026-05-18', price_stale: false, last_price: 150 });
      expect(closed.alerts).toEqual(['profit_review']);
      await expect(holding).toContainText('盈利触线');
      await expect(holding).not.toContainText('历史价格');
      expect(await control('price-clear')).toBe(true);
      console.log('19:00 valuation: 14:59 bar excluded, previous close stale, 15:00 update accepted.');
    });
    await test.step('刚开盘与午休后首选报价来自休市时切换到有效备选源', async () => {
      for (const mode of ['price-open', 'price-resume']) {
        const item = await refreshPrice(mode);
        expect(await control('price-sources')).toEqual(['tencent', 'sina']);
        expect(item.position).toMatchObject({ price_source: 'realtime_quote', price_provider: 'sina',
          last_price: 140, price_stale: false, price_date: '2026-05-18' });
        expect(item.alerts).toEqual(['profit_review']);
        await expect(holding).toContainText('盈利触线');
        await expect(holding).toContainText('140');
      }
      expect(await control('fresh')).toBe(true);
      console.log('09:31 and 13:01: rejected 62-second-old off-session ticks, used the alternate source.');
    });
    await test.step('仅可信报价可进入持仓风险复核', async () => {
      for (const mode of ['fresh', 'stale', 'missing', 'future', 'pre-open', 'lunch', 'pre-resume',
        'late-session', 'after-close']) {
        const item = await refreshPrice(mode);
        const valid = mode === 'fresh' || mode === 'late-session';
        expect(item.position).toMatchObject({ avg_cost: 100, price_available: valid,
          price_source: valid ? 'realtime_quote' : 'missing', price_stale: !valid });
        expect(item.alerts).toEqual([valid ? 'profit_review' : 'price_unverified']);
        await expect(holding).toContainText(valid ? '盈利触线' : '行情待更新');
        if (!valid) await expect(holding).not.toContainText('历史价格');
      }
      console.log('Session checks passed: pre-open, lunch, pre-resume, closing auction and after-close.');
      const snapshot = await page.request.get(api + '/portfolio/snapshot?account_id=' + id);
      expect(snapshot.status()).toBe(200);
      expect(await snapshot.json()).toMatchObject({
        data_quality: 'partial', limitations: expect.arrayContaining(['price_missing']),
        accounts: [{ data_quality: 'partial', positions: [{ price_available: false }] }],
      });
      const risk = await page.request.get(api + '/portfolio/risk?account_id=' + id);
      expect(risk.status()).toBe(200);
      const unavailable = { available: false, alert: false, reason: 'price_unverified' };
      expect(await risk.json()).toMatchObject({
        data_quality: 'partial', concentration: unavailable, sector_concentration: unavailable,
        drawdown: unavailable, stop_loss: { available: false, unverified_count: 1, items: [] },
      });
      // Same account as the browser, via the production agent tool with no inference.
      const tool = await control('agent-portfolio');
      expect(tool.snapshot).toMatchObject({
        data_quality: 'partial', unverified_count: 1, total_equity: null, total_market_value: null,
        accounts: [{ unrealized_pnl: null, positions: [{ last_price: null, market_value_base: null }] }],
      });
      expect(tool.risk).toMatchObject({
        status: 'ok', concentration: { available: false, top_weight_pct: null },
        drawdown: { available: false, current_drawdown_pct: null },
        stop_loss: { available: false, triggered_count: null, items: [] },
      });
      console.log('Missing prices: portfolio and risk HTTP responses plus the agent snapshot suppress invalid risk signals.');
    });
    const rules = '/alerts/rules';
    await test.step('盘中日线不参与计算，倒序重复结果一致，冲突时停止判断', async () => {
      const ma = await post(rules, { target: '600519', alert_type: 'ma_price_cross',
        parameters: { window: 2 }, enabled: true });
      for (const mode of ['bars', 'reverse', 'conflict']) {
        expect(await control(mode)).toBe(true);
        const result = await post(rules + '/' + ma.id + '/test');
        if (mode === 'conflict') expect(result).toMatchObject({ triggered: false, degraded_count: 1 });
        else expect(result).toMatchObject({ triggered: true, observed_value: 12 });
      }
      await post(rules + '/' + ma.id + '/disable');
    });
    await test.step('换仓不沿用原批次的穿越基线，之后真实穿越产生一条消息', async () => {
      await post(rules, { target: '600519', alert_type: 'price_cross', enabled: true,
        parameters: { direction: 'above', price: 135, trigger_mode: 'cross' },
        notification_policy: { holding_account_id: id }, cooldown_policy: { cooldown_seconds: 0 } });
      expect(await control('below')).toMatchObject({ evaluated: 1, triggered: 0, failed: 0 });
      await trade('sell', 105, 6);
      await trade('buy', 120, 7);
      await page.reload();
      await expect(holding).toContainText('120');
      expect(await control('fresh')).toBe(true);
      const current = await page.request.get(api + '/portfolio/risk?account_id=' + id);
      expect(current.status()).toBe(200);
      expect(await current.json()).toMatchObject({
        concentration: { available: true, top_weight_pct: 100 },
        stop_loss: { available: true, unverified_count: 0, triggered_count: 0 },
      });
      const valued = await control('agent-portfolio');
      expect(valued.snapshot).toMatchObject({
        unverified_count: 0, total_market_value: 1500,
        accounts: [{ positions: [{ last_price: 150, avg_cost: 120, price_available: true }] }],
      });
      expect(valued.risk.concentration).toMatchObject({ available: true, top_weight_pct: 100 });
      const rows = [['600519', 10, 120]];
      expect(await control('position-cache')).toEqual({ positions: rows, lots: rows });
      const previous = await page.request.get(api + '/portfolio/snapshot?account_id=' + id + '&as_of=2026-01-05');
      expect(previous.status()).toBe(200);
      expect(await previous.json()).toMatchObject({ accounts: [{ positions: [{ avg_cost: 100 }] }] });
      const future = await page.request.get(api + '/portfolio/snapshot?account_id=' + id + '&as_of=2099-01-05');
      expect(future.status()).toBe(200);
      expect(await control('future-cache-count')).toBe(0);
      expect(await control('position-cache')).toEqual({ positions: rows, lots: rows });
      console.log('Historical read: old cost 100, current position and open FIFO lot remain at cost 120, no future cache.');
      expect(await control('above')).toMatchObject({ evaluated: 1, triggered: 0, failed: 0 });
      expect(await control('below')).toMatchObject({ evaluated: 1, triggered: 0, failed: 0 });
      expect(await control('above')).toMatchObject({ evaluated: 1, triggered: 1, failed: 0 });
      await page.goto(origin + '/alerts');
      const inbox = page.getByRole('region', { name: '告警收件箱' });
      await inbox.getByRole('button', { name: '刷新消息' }).click();
      await expect(inbox.locator('summary')).toHaveCount(1);
      await expect(inbox.locator('summary')).toContainText('600519');
    });
    await test.step('真实 HTTP 投递仅重试缺回执的渠道，读取消息与投递彼此独立', async () => {
      const inbox = page.getByRole('region', { name: '告警收件箱' });
      const refresh = inbox.getByRole('button', { name: '刷新消息' });
      const trigger = async () => {
        expect(await control('below')).toMatchObject({ triggered: 0, failed: 0 });
        expect(await control('above')).toMatchObject({ triggered: 1, failed: 0 });
        await refresh.click();
      };
      await control('outbound');
      await trigger();
      expect((await control('receipts')).sort()).toEqual(['/custom', '/feishu']);
      await expect(inbox.locator('summary')).toHaveCount(2);
      const latest = inbox.locator('details').first();
      await latest.locator('summary').click();
      await expect(latest).toContainText('feishu · 渠道已受理');
      await expect(latest).toContainText('custom · 可能已发送');
      const alert = (await (await page.request.get(api + '/alerts/inbox')).json()).items[0];
      expect(alert.content).toContain('600519');
      const original = { path: '/custom', status: 503, payload: envelope(alert.content.trim()) };
      expect(received('/custom')).toEqual([original]);
      await latest.getByRole('button', { name: '标为已读' }).click();
      await expect(latest.locator('summary')).not.toContainText('未读');
      await latest.getByRole('button', { name: '仅重发此渠道' }).click();
      const dialog = page.getByRole('dialog');
      await expect(dialog).toContainText('重复通知');
      const pending = page.waitForResponse(r => r.url().includes('/retry?'));
      await dialog.getByRole('button', { name: '确认重发' }).click();
      const response = await pending;
      expect(response.status()).toBe(202);
      expect((await page.request.post(response.url(), { maxRedirects: 0 })).status()).toBe(409);
      await expect(latest).toContainText('custom · 待发送');
      expect((await control('recover')).sort()).toEqual(['/custom', '/custom', '/feishu']);
      expect(received('/custom')).toEqual([original, { ...original, status: 200 }]);
      await refresh.click();
      await expect(latest).toContainText('custom · 渠道已受理');
      await expect(latest).toContainText('已尝试 2 次');
      await expect(latest.getByRole('button', { name: '仅重发此渠道' })).toHaveCount(0);
      await expect(inbox.locator('summary')).toHaveCount(2);
      await expect(latest.locator('summary')).not.toContainText('未读');
      await control('reject');
      await trigger();
      await expect(inbox.locator('summary')).toHaveCount(3);
      await latest.locator('summary').click();
      await expect(latest.getByRole('button', { name: '仅重发此渠道' })).toBeVisible();
      await control('expire');
      await refresh.click();
      await expect(latest).toContainText('已过重发期限');
      await expect(latest.getByRole('button', { name: '仅重发此渠道' })).toHaveCount(0);
      expect((await control('recover')).sort()).toEqual(['/custom', '/custom', '/custom', '/feishu', '/feishu']);
      expect(await control('multiple-targets')).toBe(true);
      await trigger();
      await expect(inbox.locator('summary')).toHaveCount(4);
      await latest.locator('summary').click();
      await expect(latest).toContainText('自定义 Webhook 第 1 个地址 · 渠道已受理');
      await expect(latest).toContainText('自定义 Webhook 第 2 个地址 · 发送失败');
      const message = (await (await page.request.get(api + '/alerts/inbox')).json()).items[0];
      expect(JSON.stringify(message)).not.toMatch(/127\.0\.0\.1|\/first|\/second/);
      const payload = envelope(message.content.trim());
      expect(received('/first')).toEqual([{ path: '/first', status: 200, payload }]);
      expect(received('/second')).toEqual([{ path: '/second', status: 503, payload }]);
      await latest.getByRole('button', { name: '仅重发此渠道' }).click();
      await expect(dialog).toContainText('第 2 个地址');
      const queued = page.waitForResponse(r => r.url().includes('/retry?'));
      await dialog.getByRole('button', { name: '确认重发' }).click();
      expect((await queued).status()).toBe(202);
      const deliveries: string[] = await control('recover');
      expect(deliveries.filter(item => item === '/feishu')).toHaveLength(3);
      await refresh.click();
      await expect(latest).toContainText('第 2 个地址 · 渠道已受理');
      await expect(latest.getByRole('button', { name: '仅重发此渠道' })).toHaveCount(0);
      expect(received('/first')).toHaveLength(1);
      expect(received('/second').map(item => item.status)).toEqual([503, 200]);
      console.log('Multi-webhook alert: first [200], second [503,200], no URL exposed or successful target repeated.');
      expect(await control('uncertain-webhooks')).toBe(true);
      const prior: string[] = await control('receipts');
      await trigger();
      await expect(inbox.locator('summary')).toHaveCount(5);
      await latest.locator('summary').click();
      await expect(latest).toContainText('feishu · 可能已发送');
      await expect(latest).toContainText('custom · 可能已发送');
      const uncertain = (await (await page.request.get(api + '/alerts/inbox')).json()).items[0];
      expect(uncertain.deliveries).toHaveLength(2);
      expect(uncertain.deliveries).toEqual(expect.arrayContaining(['feishu', 'custom'].map(channel =>
        expect.objectContaining({ channel, attempts: 1, state: 'unknown' }))));
      for (const delivery of uncertain.deliveries) {
        const unconfirmed = await page.request.post(api + '/alerts/deliveries/' + delivery.id + '/retry?attempt=1');
        expect(unconfirmed.status()).toBe(409);
      }
      expect(JSON.stringify(uncertain)).not.toMatch(/127\.0\.0\.1|missing-ack|redirect|unconfigured/);
      const card = received('/missing-ack');
      expect(card).toEqual([{ path: '/missing-ack', status: null,
        payload: expect.objectContaining({ msg_type: 'interactive' }) }]);
      expect(received('/redirect')).toEqual([{ path: '/redirect', status: 307, payload: envelope(uncertain.content.trim()) }]);
      const attempts: string[] = await control('recover');
      expect(attempts.slice(prior.length).sort()).toEqual(['/missing-ack', '/redirect']);
      const feishu = latest.locator('div').filter({ hasText: 'feishu · 可能已发送' });
      await feishu.getByRole('button', { name: '仅重发此渠道' }).click();
      await expect(dialog).toContainText('重复通知');
      const [accepted] = await Promise.all([page.waitForResponse(r => r.url().includes('/retry?')),
        dialog.getByRole('button', { name: '确认重发' }).click()]);
      expect(accepted.status()).toBe(202);
      expect(await control('recover')).toEqual([...attempts, '/missing-ack']);
      await refresh.click();
      await expect(latest).toContainText('feishu · 渠道已受理');
      await expect(latest).toContainText('custom · 可能已发送');
      expect(received('/missing-ack')).toEqual([...card, { ...card[0], status: 200 }]);
      expect(received('/redirect')).toHaveLength(1);
      console.log('Stored card, lost ACK: one POST until manual retry. HTTP 307: no request to the unconfigured origin.');
      expect(await control('native-redirects')).toBe(true);
      const nativeStart: string[] = await control('receipts');
      await trigger();
      await expect(inbox.locator('summary')).toHaveCount(6);
      await latest.locator('summary').click();
      const native = (await (await page.request.get(api + '/alerts/inbox')).json()).items[0];
      const nativePaths: string[] = (await control('recover')).slice(nativeStart.length).sort();
      console.log('WeCom and DingTalk alert receipts', JSON.stringify({
        extraRequests: nativePaths.filter(path => path.startsWith('unconfigured')).length,
        states: native.deliveries.map(({ state }: { state: string }) => state),
      }));
      expect(nativePaths).toEqual(['/dingtalk-redirect', '/wechat-redirect']);
      expect(native.deliveries).toEqual(expect.arrayContaining(['wechat', 'dingtalk'].map(channel =>
        expect.objectContaining({ channel, attempts: 1, state: 'unknown' }))));
      await expect(latest).toContainText('wechat · 可能已发送');
      await expect(latest).toContainText('dingtalk · 可能已发送');
      expect(JSON.stringify(native)).not.toMatch(/127\.0\.0\.1|redirect|unconfigured/);
      expect(received('/wechat-redirect').map(row => row.status)).toEqual([307]);
      expect(received('/dingtalk-redirect').map(row => row.status)).toEqual([308]);
      expect(await control('lost-bot-acks')).toBe(true);
      await trigger();
      await expect(inbox.locator('summary')).toHaveCount(7);
      await latest.locator('summary').click();
      const bots = (await (await page.request.get(api + '/alerts/inbox')).json()).items[0];
      const afterLoss = await control('receipts');
      expect(await control('recover')).toEqual(afterLoss);
      for (const channel of ['discord', 'telegram']) {
        const replies = received('/' + channel + '-lost').map(row => row.status);
        const result = bots.deliveries.find((item: { channel: string }) => item.channel === channel);
        console.log('Lost alert ACK', JSON.stringify({ channel, posts: replies.length, state: result.state }));
        expect(replies).toEqual([null]);
        expect(result).toMatchObject({ attempts: 1, state: 'unknown' });
        await expect(latest).toContainText(channel + ' · 可能已发送');
        const retry = await page.request.post(api + '/alerts/deliveries/' + result.id + '/retry?attempt=1');
        expect(retry.status()).toBe(409);
      }
      expect(await control('push-redirects')).toBe(true);
      const pushStart: string[] = await control('receipts');
      await trigger();
      await expect(inbox.locator('summary')).toHaveCount(8);
      await latest.locator('summary').click();
      const pushed = (await (await page.request.get(api + '/alerts/inbox')).json()).items[0];
      const pushRequests: string[] = (await control('recover')).slice(pushStart.length);
      console.log('Push redirect receipts', JSON.stringify({
        extraRequests: pushRequests.filter(path => path.startsWith('unconfigured')).length,
        channels: pushed.deliveries.map(({ channel, state }: { channel: string; state: string }) => ({ channel, state })),
      }));
      expect(pushRequests.sort()).toEqual(['/gotify-redirect/message', '/ntfy-redirect']);
      for (const channel of ['gotify', 'ntfy']) {
        const row = pushed.deliveries.find((item: { channel: string }) => item.channel === channel);
        expect(row).toMatchObject({ state: 'unknown', attempts: 1 });
        await expect(latest).toContainText(channel + ' · 可能已发送');
        expect((await page.request.post(api + '/alerts/deliveries/' + row.id + '/retry?attempt=1')).status()).toBe(409);
      }
      const gotify = latest.locator('div').filter({ hasText: 'gotify · 可能已发送' });
      await gotify.getByRole('button', { name: '仅重发此渠道' }).click();
      await expect(dialog).toContainText('重复通知');
      const [retryPush] = await Promise.all([page.waitForResponse(r => r.url().includes('/retry?')),
        dialog.getByRole('button', { name: '确认重发' }).click()]);
      expect(retryPush.status()).toBe(202);
      await control('recover');
      await refresh.click();
      await expect(latest).toContainText('gotify · 渠道已受理');
      await expect(latest).toContainText('ntfy · 可能已发送');
      expect(received('/ntfy-redirect').map(row => row.status)).toEqual([302]);
      expect(received('/gotify-redirect/message').map(row => row.status)).toEqual([307, 200]);
      await test.step('监控关闭时只排队，截止前无发送，过期后恢复检查也不补发', async () => {
        const priorReceipts = await control('receipts');
        const current = async () => (await page.request.get(api + '/alerts/inbox')).json();
        const initial = await current();
        expect(initial.monitorEnabled).toBe(false);
        const target = latest.locator('div').filter({ hasText: 'ntfy · 可能已发送' });
        await target.getByRole('button', { name: '仅重发此渠道' }).click();
        await expect(dialog).toContainText('重复通知');
        await expect(dialog).toContainText('确认后仅加入队列');
        await expect(dialog).toContainText('后台告警已关闭，队列暂停');
        await expect(dialog).toContainText('截止时间（服务器）');
        const [paused] = await Promise.all([page.waitForResponse(r => r.url().includes('/retry?')),
          dialog.getByRole('button', { name: '确认重发' }).click()]);
        expect(paused.status()).toBe(202);
        expect(await paused.json()).toMatchObject({ state: 'queued', monitorEnabled: false });
        await expect(latest.locator('summary')).toContainText('队列暂停');
        await expect(latest).toContainText('ntfy · 待发送');
        await expect(latest).toContainText('后台告警已关闭，队列暂停');
        expect((await current()).monitorEnabled).toBe(false);
        expect(await control('receipts')).toEqual(priorReceipts);
        await control('expire');
        await refresh.click();
        await expect(latest).toContainText('ntfy · 已过重发期限');
        await expect(latest).not.toContainText('队列暂停');
        await expect(latest).not.toContainText('待发送');
        await expect(latest).toContainText('gotify · 渠道已受理');
        await expect(latest.getByRole('button', { name: '仅重发此渠道' })).toHaveCount(0);
        const expired = (await current()).items[0];
        expect(expired.expired).toBe(true);
        expect(expired.deliveries).toEqual(expect.arrayContaining([
          expect.objectContaining({ channel: 'ntfy', state: 'skipped', error: 'expired', attempts: 1 }),
          expect.objectContaining({ channel: 'gotify', state: 'accepted', attempts: 2 }),
        ]));
        expect((await page.request.post(paused.url(), { maxRedirects: 0 })).status()).toBe(409);
        expect(await control('recover')).toEqual(priorReceipts);
        expect((await current()).items[0].deliveries).toEqual(expired.deliveries);
        expect(received('/ntfy-redirect').map(row => row.status)).toEqual([302]);
        console.log('Monitor paused, ntfy retry expired, original attempts 1, new deliveries 0.');
      });
      await test.step('企业微信回执前撤销或更换钉钉渠道，原址和新址均不接收本次消息', async () => {
        for (const [index, mode] of ['alert-revoke', 'alert-replace'].entries()) {
          const previous: string[] = await control('receipts');
          expect(await control(mode)).toBe(true);
          await trigger();
          await expect(inbox.locator('summary')).toHaveCount(9 + index);
          await latest.locator('summary').click();
          await expect(latest).toContainText('wechat · 渠道已受理');
          await expect(latest).toContainText('dingtalk · 已过期或授权失效');
          await expect(latest.getByRole('button', { name: '仅重发此渠道' })).toHaveCount(0);
          const item = (await (await page.request.get(api + '/alerts/inbox')).json()).items[0];
          expect(item.deliveries).toMatchObject([
            { channel: 'wechat', state: 'accepted', attempts: 1 },
            { channel: 'dingtalk', state: 'skipped', attempts: 0, error: 'channel_changed' },
          ]);
          expect(JSON.stringify(item)).not.toMatch(/127\.0\.0\.1|alert-(old|new|revoke|replace)/);
          expect(await control('recover')).toEqual([...previous, '/' + mode]);
          expect(received('/' + mode).map(row => row.status)).toEqual([200]);
        }
        expect(received('/alert-old')).toEqual([]);
        expect(received('/alert-new')).toEqual([]);
        console.log('Alert route revoked or replaced before WeCom ACK: two accepted, zero old or new DingTalk requests.');
      });
      // An ambiguous legacy "custom" receipt must still cool down the same
      // level rule when the route becomes "custom:1" plus "custom:2".
      await post(rules, { target: '600519', alert_type: 'price_cross', enabled: true,
        parameters: { direction: 'above', price: 137, trigger_mode: 'level' },
        notification_policy: { channels: ['custom'] }, cooldown_policy: { cooldown_seconds: 600 } });
      expect(await control('single-first')).toBe(true);
      expect(await control('above')).toMatchObject({ triggered: 1, failed: 0 });
      await refresh.click();
      await expect(inbox.getByRole('button', { name: '更早', exact: true })).toBeVisible();
      await expect(inbox.locator('summary')).toHaveCount(10);
      await latest.locator('summary').click();
      await expect(latest).toContainText('custom · 可能已发送');
      const before = await control('receipts');
      expect(received('/first').map(item => item.status)).toEqual([200, 503]);
      expect(await control('multiple-targets')).toBe(true);
      expect(await control('above')).toMatchObject({ triggered: 1, notified: 0, failed: 0 });
      expect(await control('receipts')).toEqual(before);
      const after = await page.request.get(api + '/alerts/inbox');
      expect((await after.json()).items).toHaveLength(11);
      console.log('Webhook cooldown: legacy unknown, next level trigger, no duplicate inbox row or POST after adding a target.');
    });
    await test.step('含手续费和税费的自然语言成交只在确认后改变均价，另一窗口可复核', async () => {
      await page.goto(origin + '/portfolio');
      await page.getByRole('button', { name: '账户日报与一句话记账' }).click();
      const panel = page.getByRole('region', { name: '账户日报', exact: true });
      const input = panel.getByLabel('成交描述');
      await input.fill('我在2026年1月8日以每股 130 元买入了 600519 10 股，手续费 2 元，税费 1 元。');
      await panel.getByRole('button', { name: '预览草稿' }).click();
      await expect(panel).toContainText('手续费 2 CNY · 税费 1 CNY');
      await expect(holding).toContainText('10 股');
      const committed = page.waitForResponse(r => r.url().endsWith('/confirm'));
      await panel.getByRole('button', { name: '确认记入账本' }).click();
      expect((await committed).ok()).toBe(true);
      await expect(holding).toContainText('20 股');
      await expect(holding).toContainText('125.15');
      const other = await page.context().newPage();
      try {
        await other.goto(origin + '/portfolio#reconcile');
        const compare = other.getByRole('region', { name: '账户日报', exact: true });
        await compare.getByLabel('成交描述').fill('我持有 600519 20 股 成本 125.15 元');
        await compare.getByRole('button', { name: '预览草稿' }).click();
        await expect(compare).toContainText('持仓与账本一致');
        await expect(compare.getByRole('button', { name: '确认记入账本' })).toHaveCount(0);
      } finally {
        await other.close();
      }
    });
    await test.step('两端并发确认同一笔草稿，断线后仍能取回同一回执', async () => {
      const account = '/portfolio/accounts/' + id;
      const draft = await post(account + '/trade-drafts', { text: '2026-01-09 买入 600519 1 股 成交价 130 元' });
      const url = api + account + '/trade-drafts/' + encodeURIComponent(draft.id) + '/confirm';
      const other = await browser.newContext({ viewport: { width: 390, height: 844 }, serviceWorkers: 'block' });
      try {
        const second = await other.newPage();
        await second.goto(origin + '/health');
        const confirm = async (endpoint: string) => {
          const response = await fetch(endpoint, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{"confirmed":true}',
          });
          if (!response.ok) throw new Error('Confirmation returned ' + response.status);
          return response.json();
        };
        const [a, b] = await Promise.all([page.evaluate(confirm, url), second.evaluate(confirm, url)]);
        expect(a.id).toBe(b.id);
        expect([a.replayed, b.replayed].sort()).toEqual([false, true]);
        await other.setOffline(true);
        await expect(second.evaluate(confirm, url)).rejects.toThrow();
        await other.setOffline(false);
        expect(await second.evaluate(confirm, url)).toEqual({ id: a.id, replayed: true });
      } finally {
        await other.close();
      }
      const panel = page.getByRole('region', { name: '账户日报', exact: true });
      await panel.getByRole('button', { name: '重读账本与缓存' }).click();
      await expect(panel).toContainText('21 股');
      expect(await control('coverage')).toBe(true);
      await panel.getByRole('button', { name: '重读账本与缓存' }).click();
      await expect(panel).toContainText('当日收盘价 0/20');
      await expect(panel).toContainText('缺行情 20');
      expect(await control('daily-closed')).toBe(true);
      await panel.getByRole('button', { name: '重读账本与缓存' }).click();
      await expect(panel).toContainText('当日收盘价 18/20');
      await expect(panel).toContainText('缺行情 2');
      await expect(panel).toContainText('估算市值 —');
    });
    await test.step('日报按原币区分出入金与成交费用，之后补记的流水不改写已保存日报', async () => {
      const { id: account } = await post('/portfolio/accounts', {
        name: 'E2E-Daily', market: 'cn', base_currency: 'CNY',
      });
      const brief = api + '/portfolio/accounts/' + account + '/daily-brief';
      const { current } = await (await page.request.get(brief)).json();
      expect(current.activity).toEqual({});
      const transfer = (currency: string, direction: string, amount: number) => post('/portfolio/cash-ledger', {
        account_id: account, event_date: current.as_of, currency, direction, amount,
      });
      await transfer('CNY', 'in', 500);
      await transfer('CNY', 'out', 40);
      await transfer('USD', 'out', 8.5);
      const buy = { account_id: account, symbol: '600000', trade_date: current.as_of,
        side: 'buy', price: 10, quantity: 10, fee: 2, tax: 1 };
      await post('/portfolio/trades', buy);
      await post('/portfolio/trades', { ...buy, side: 'sell', price: 12, quantity: 4, fee: 0.5, tax: 0.7 });
      const panel = page.getByRole('region', { name: '账户日报', exact: true });
      // Incorporate the new account without a full reload or changing the active account.
      await panel.getByRole('button', { name: '重读账本与缓存' }).click();
      await expect(panel.getByRole('combobox', { name: '账户' })).toHaveValue(String(id));
      await panel.getByRole('combobox', { name: '账户' }).selectOption(String(account));
      const activity = panel.getByRole('region', { name: '当日资金与成交' });
      const yuan = activity.getByRole('group', { name: 'CNY' });
      await expect(activity).toContainText(current.as_of + ' · Asia/Shanghai');
      await expect(panel).toContainText('持仓成本 61.8');
      for (const fact of ['入金 500', '出金 40', '净入金 460', '买入成交额 100', '卖出成交额 48', '手续费 2.5', '税费 1.7']) {
        await expect(yuan.getByText(fact, { exact: true })).toBeVisible();
      }
      await expect(activity.getByRole('group', { name: 'USD' })).toContainText('净入金 -8.5');
      await panel.getByRole('checkbox', { name: '每天保存日报' }).check();
      await panel.locator('input[type=time]').fill('00:00');
      await panel.getByRole('button', { name: '保存日报计划' }).click();
      await expect(panel.getByRole('status')).toContainText('日报计划已保存');
      expect(await control('daily-brief')).toBe(true);
      await transfer('CNY', 'out', 20);
      await panel.getByRole('button', { name: '重读账本与缓存' }).click();
      await expect(yuan).toContainText('净入金 440');
      const saved = panel.locator('details').filter({ hasText: '最近保存' });
      await saved.locator('summary').click();
      await expect(saved).toContainText('仅站内保存');
      await expect(saved.getByRole('group', { name: 'CNY' })).toContainText('净入金 460');
      await expect(saved.getByRole('group', { name: 'USD' })).toContainText('净入金 -8.5');
    });
    await test.step('日报只推送覆盖统计，本机 Webhook 持久化受理与失败记录，同日不重发', async () => {
      expect(received('/daily')).toEqual([]);
      expect(await control('daily-webhook')).toEqual(['custom']);
      const panel = page.getByRole('region', { name: '账户日报', exact: true });
      const reload = panel.getByRole('button', { name: '重读账本与缓存' });
      const select = panel.getByRole('combobox', { name: '账户' });
      const rejected = await post('/portfolio/accounts', {
        name: 'E2E-私密账本', market: 'cn', base_currency: 'CNY',
      });
      const mixed = await post('/portfolio/accounts', {
        name: 'E2E-双端账本', market: 'cn', base_currency: 'CNY',
      });
      const queued = await post('/portfolio/accounts', {
        name: 'E2E-排队时改址', market: 'cn', base_currency: 'CNY',
      });
      const rotating = await post('/portfolio/accounts', {
        name: 'E2E-投递中改址', market: 'cn', base_currency: 'CNY',
      });
      const cancelled = await post('/portfolio/accounts', {
        name: 'E2E-投递中关闭推送', market: 'cn', base_currency: 'CNY',
      });
      await post('/portfolio/trades', { account_id: rejected.id, symbol: '688001', market: 'cn',
        currency: 'CNY', trade_date: '2026-01-05', side: 'buy', quantity: 77, price: 987.65 });
      await reload.click();
      const expected: Webhook[] = [];
      for (const [account, positions, fresh, missing, status] of [
        [id, 20, 18, 2, 200], [rejected.id, 1, 0, 1, 503], [mixed.id, 0, 0, 0, 200],
        [queued.id, 0, 0, 0, 0], [rotating.id, 0, 0, 0, 200], [cancelled.id, 0, 0, 0, 200],
      ] as const) {
        const both = account === mixed.id;
        if (both) expect(await control('daily-mixed')).toEqual(['custom']);
        if (account === rotating.id) expect(await control('daily-rotate')).toBe(true);
        if (account === cancelled.id) expect(await control('daily-hold')).toBe(true);
        await select.selectOption(String(account));
        await panel.getByRole('checkbox', { name: '每天保存日报' }).check();
        await panel.getByRole('checkbox', { name: '通过报告渠道推送覆盖统计' }).check();
        await panel.locator('input[type=time]').fill('00:00');
        const endpoint = api + '/portfolio/accounts/' + account;
        const save = page.waitForResponse(r => r.url() === endpoint + '/daily-plan' && r.request().method() === 'PUT');
        await panel.getByRole('button', { name: '保存日报计划' }).click();
        expect(await (await save).json()).toMatchObject({ enabled: true, notify: true, run_at: '00:00' });
        await expect(panel.getByRole('status')).toContainText('日报计划已保存');
        const read = async () => (await (await page.request.get(endpoint + '/daily-brief')).json()).latest;
        expect(await read()).toBeNull();
        if (account === cancelled.id) {
          await test.step('首个接收方已收到日报时关闭推送，保留回执并跳过后续地址', async () => {
            expect(await control('daily-brief')).toBe(true);
            try {
              await expect.poll(() => control('receipts')).toContain('/daily-hold');
              expect((await read()).delivery).toBe('sending');
              await panel.getByRole('checkbox', { name: '通过报告渠道推送覆盖统计' }).uncheck();
              const [updated] = await Promise.all([
                page.waitForResponse(r => r.url() === endpoint + '/daily-plan' && r.request().method() === 'PUT'),
                panel.getByRole('button', { name: '保存日报计划' }).click(),
              ]);
              expect(await updated.json()).toMatchObject({ enabled: true, notify: false, revision: 2 });
            } finally {
              expect(await control('daily-ack')).toBe(true);
            }
            await expect.poll(async () => (await read())?.delivery).toBe('partial');
            await reload.click();
            await expect(panel.locator('summary').filter({ hasText: '最近保存' })).toContainText('部分渠道失败');
            await expect(panel.getByRole('checkbox', { name: '通过报告渠道推送覆盖统计' })).not.toBeChecked();
            expect(await control('daily-brief')).toBe(true);
            expect((await read()).delivery).toBe('partial');
            expect(received('/daily-hold').map(item => item.status)).toEqual([200]);
            expect(received('/daily-cancelled')).toHaveLength(0);
            console.log('Daily push disabled before first ACK: accepted once, second destination skipped, no replay.');
          });
          continue;
        }
        if (account === queued.id || account === rotating.id) {
          const held = account === queued.id;
          expect(await control(held ? 'daily-queue-change' : 'daily-brief')).toBe(true);
          await expect.poll(async () => (await read())?.delivery)
            .toBe(held ? 'superseded' : 'partial');
          await reload.click();
          await expect(panel.locator('summary').filter({ hasText: '最近保存' }))
            .toContainText(held ? '输入或授权变更，未发送' : '部分渠道失败');
          expect(await control('daily-brief')).toBe(true);
          expect(received('/daily')).toEqual(expected);
          expect(received('/daily-alt')).toHaveLength(1);
          expect(received('/daily-rotate').map(item => item.status)).toEqual(held ? [] : [200]);
          expect(received('/daily-revoked')).toHaveLength(0);
          expect(received('/daily-new')).toHaveLength(0);
          continue;
        }
        if (status === 503) expect(await control('daily-reject')).toBe(true);
        expect(await control('daily-brief')).toBe(true);
        await expect.poll(async () => (await read())?.delivery, { timeout: 12_000 })
          .toBe(both ? 'partial' : status === 200 ? 'accepted' : 'failed');
        const snapshot = await read();
        expect(snapshot.report.positions).toHaveLength(positions);
        expect(snapshot.report.coverage).toMatchObject({ current: fresh, stale: 0, missing });
        const text = '持仓日报 · ' + snapshot.report.as_of + '\n已生成 ' + positions + ' 项持仓摘要。' +
          '当日收盘价 ' + fresh + '，历史价 0，缺少行情 ' + missing + '。请在持仓管理查看完整账本与变动。';
        // Exact envelope equality excludes ledger names, symbols, amounts, costs and metadata.
        expected.push({ path: '/daily', status, payload: envelope(text) });
        expect(received('/daily')).toEqual(expected);
        expect(await control('daily-brief')).toBe(true);
        expect(await read()).toEqual(snapshot);
        await reload.click();
        await expect(panel.locator('summary').filter({ hasText: '最近保存' }))
          .toContainText(both ? '部分渠道失败' : status === 200 ? '渠道已受理' : '发送失败');
        expect(received('/daily')).toEqual(expected);
        if (both) expect(received('/daily-alt')).toEqual([{ path: '/daily-alt', status: 503, payload: envelope(text) }]);
      }
      expect(received('/custom').map(item => item.status)).toEqual([503, 200, 503]);
      console.log('Report destinations: queued change superseded, live reload before first ACK, revoked and new targets received nothing.');
      console.log('Loopback webhook receipts', JSON.stringify({
        alert: [503, 200, 503], daily: expected.map(entry => entry.status), dailyMixed: 'partial', summaryOnly: true, replayed: 0,
      }));
      for (const mode of ['daily-lost', 'daily-feishu-lost', 'daily-partial-lost', 'daily-redirect', 'daily-native', 'daily-bots']) {
        const account = await post('/portfolio/accounts', { name: 'E2E-' + mode, market: 'cn', base_currency: 'CNY' });
        await reload.click();
        await select.selectOption(String(account.id));
        expect(await control(mode)).toBe(true);
        const recorded: string[] = await control('receipts');
        await panel.getByRole('checkbox', { name: '每天保存日报' }).check();
        await panel.getByRole('checkbox', { name: '通过报告渠道推送覆盖统计' }).check();
        await panel.locator('input[type=time]').fill('00:00');
        const endpoint = api + '/portfolio/accounts/' + account.id;
        const [saved] = await Promise.all([
          page.waitForResponse(r => r.url() === endpoint + '/daily-plan' && r.request().method() === 'PUT'),
          panel.getByRole('button', { name: '保存日报计划' }).click(),
        ]);
        expect(saved.status()).toBe(200);
        expect(await control('daily-brief')).toBe(true);
        const mixedReceipt = mode === 'daily-partial-lost';
        const latest = async () => (await (await page.request.get(endpoint + '/daily-brief')).json()).latest;
        await expect.poll(async () => (await latest())?.delivery, { timeout: 12_000 })
          .toBe(mixedReceipt ? 'partial_unknown' : 'unknown');
        await reload.click();
        await expect(panel.locator('summary').filter({ hasText: '最近保存' }))
          .toContainText(mixedReceipt ? '部分渠道已受理，另有回执待核实' : '投递结果待核实');
        const known = await latest();
        expect(await control('daily-brief')).toBe(true);
        expect(await latest()).toEqual(known);
        const paths: string[] = await control('receipts');
        if (mode === 'daily-native' || mode === 'daily-bots') {
          const native = mode === 'daily-native';
          const endpoints = native ? ['/daily-dingtalk', '/daily-wechat'] : ['/daily-discord-lost', '/daily-telegram-lost'];
          expect(paths.slice(recorded.length).sort()).toEqual(endpoints);
          for (const path of endpoints) {
            expect(received(path).map(row => row.status)).toEqual([native ? 200 : null]);
            expect(JSON.stringify(received(path))).not.toMatch(/E2E-|600519|987\.65/);
          }
          console.log('Daily receipt', JSON.stringify({
            channels: native ? ['dingtalk', 'wechat'] : ['discord', 'telegram'],
            state: known.delivery, posts: paths.length - recorded.length,
          }));
          continue;
        }
        expect(paths.slice(recorded.length).sort()).toEqual(mixedReceipt
          ? ['/daily-partial-lost', '/daily-partial-ok'] : ['/' + mode]);
        const [delivery] = received('/' + mode);
        expect(delivery.status).toBe(mode === 'daily-redirect' ? 308 : null);
        expect(JSON.stringify(delivery.payload)).not.toMatch(/E2E-|600519|987\.65/);
        if (mixedReceipt) expect(received('/daily-partial-ok').map(row => row.status)).toEqual([200]);
      }
      console.log('Daily brief: lost custom and Feishu ACKs unknown, mixed receipt partial_unknown, 308 blocked, no replay.');
    });
    await test.step('仅导出选中原文，核对回执指纹，撤回后拒收迟到的外部意见', async () => {
      const session = await control('review');
      await page.goto(origin + '/overview?mode=direct');
      await page.getByRole('button', { name: '历史对话', exact: true }).click();
      await page.getByRole('button', { name: /切换到对话 模拟复核问题/ }).click();
      await page.getByRole('button', { name: '第二意见', exact: true }).click();
      const dialog = page.getByRole('dialog', { name: '独立复核' });
      const evidence = '虚构假设需要核实。';
      const fingerprint = createHash('sha256').update(evidence).digest('hex');
      for (const target of ['claude_code_export', 'workbuddy_export']) {
        await dialog.getByLabel('复核方式', { exact: true }).selectOption(target);
        await dialog.getByLabel('复核重点', { exact: true }).selectOption('risk');
        await dialog.getByLabel(/待复核的连续原文/).fill(evidence);
        const ready = page.waitForEvent('download');
        await dialog.getByRole('button', { name: '导出证据包', exact: true }).click();
        const file = await ready;
        const raw = readFileSync(await file.path(), 'utf8');
        expect(raw).not.toContain('私密');
        expect(raw).not.toContain('模拟复核问题');
        expect(raw).not.toContain(session);
        const pack = JSON.parse(raw);
        expect(pack).toMatchObject({ target, evidence, focus: 'risk', receipt: { fingerprint, opinion: '' } });
        const item = dialog.getByRole('article').filter({ hasText: pack.receipt.request_id.slice(0, 8) });
        const receipt = { ...pack.receipt, opinion: '仅核验合成样例' };
        const path = api + '/agent/reviews/' + receipt.request_id + '/receipt';
        if (target === 'claude_code_export') {
          const input = item.locator('input[type=file]');
          const upload = (hash: string) => input.setInputFiles({
            name: 'receipt.json', mimeType: 'application/json',
            buffer: Buffer.from(JSON.stringify({ ...receipt, fingerprint: hash })),
          });
          await upload('0'.repeat(64));
          await expect(dialog.getByRole('alert')).toContainText('回执无效');
          await upload(fingerprint);
          await expect(item).toContainText('无法核验复核方身份');
          await expect(item).toContainText(receipt.opinion);
        } else {
          await item.getByRole('button', { name: '撤回复核' }).click();
          await expect(item).toContainText('已撤回');
        }
        expect((await page.request.post(path, { data: receipt, maxRedirects: 0 })).status()).toBe(409);
      }
      const original = await page.request.get(api + '/agent/chat/sessions/' + session);
      expect((await original.json()).messages[1].content).toBe('私密前文。虚构假设需要核实。私密尾注。');
    });
    await test.step('注入额度不足与迟到回执，验证不重试、撤回后不采纳', async () => {
      expect(await control('attempts')).toEqual([]);
      const dialog = page.getByRole('dialog', { name: '独立复核' });
      await dialog.getByLabel('复核方式', { exact: true }).selectOption('codex');
      const review = async (model: string) => {
        await dialog.getByLabel('复核模型', { exact: true }).selectOption(model);
        await dialog.getByLabel(/待复核的连续原文/).fill('虚构假设需要核实。');
        await dialog.getByRole('button', { name: '确认调用 Codex' }).click();
      };
      await review('fixture-quota');
      await expect(dialog).toContainText('订阅额度不足，已停止复核，未切换到 API。');
      await review('fixture-late');
      await expect.poll(() => control('attempts')).toEqual(['fixture-quota', 'fixture-late']);
      const finished = page.waitForResponse(r => r.url() === api + '/agent/reviews' && r.request().method() === 'POST');
      await dialog.getByRole('button', { name: /撤回复核，不采纳迟到/ }).click();
      const response = await (await finished).json();
      expect(response.state).toBe('cancelled');
      expect(response.receipt.opinion).toBeUndefined();
      await dialog.getByRole('button', { name: '刷新记录' }).click();
      await expect(dialog.getByRole('article').filter({ hasText: '已撤回' })).toHaveCount(2);
      await expect(dialog).not.toContainText('迟到的模拟意见');
      expect(await control('attempts')).toEqual(['fixture-quota', 'fixture-late', 'cancelled']);
    });
    await test.step('自动复核防重 · 首轮并发、跨会话重放和撤销后的迟到结果', async () => {
      const primary = 'gpt-fixture-primary';
      const reviewer = 'gpt-fixture-review';
      const answer = '并发演示主答仅保留一次。';
      const late = '取消后返回的自动复核样本';
      const body = {
        session_id: randomUUID(), request_id: randomUUID(), message: '模拟并发首轮复核', model: primary,
        capabilities: { skillIds: [], toolIds: [], mcpIds: [], dataSourceIds: [], expertIds: [], expertTeamIds: [] },
        automatic_review: { focus: 'counterexample', codex_model: reviewer },
      };
      const send = (payload: typeof body) => page.evaluate(async input => {
        const response = await fetch('/api/v1/agent/chat/stream', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(input),
          redirect: 'error', signal: AbortSignal.timeout(35_000),
        });
        return { status: response.status, text: await response.text() };
      }, payload);
      const history = (id: string) => page.evaluate(async session => {
        const response = await fetch('/api/v1/agent/chat/sessions/' + session, { cache: 'no-store', redirect: 'error' });
        if (!response.ok) throw Error('Unable to load fixture history');
        return (await response.json()).messages;
      }, id);
      const pending = send(body);
      const other = { ...body, session_id: randomUUID() };
      try {
        // Stop the first request after the unique claim and before the first
        // history write, so a history-only duplicate check cannot pass.
        await expect.poll(() => control('guard'), { timeout: 10_000 }).toMatchObject({
          preparing: true, calls: [], checks: [],
        });
        expect(await history(body.session_id)).toEqual([]);
        const rejected = await Promise.all([send({ ...body, request_id: randomUUID() }), send(other)]);
        expect(rejected.map(result => result.status)).toEqual([409, 409]);
        expect(await history(other.session_id)).toEqual([]);
        expect(await control('guard')).toMatchObject({ calls: [], checks: [] });
      } finally {
        expect(await control('release')).toBe(true);
      }
      const guard = {
        checks: ['claude_code', 'workbuddy'],
        calls: [primary, reviewer].map(model => ({ model, empty_history: true, empty_grant: true, tool_count: 0 })),
      };
      await expect.poll(() => control('guard'), { timeout: 10_000 }).toMatchObject({ ...guard, late_returned: false });
      const cancelled = await page.evaluate(async id => {
        const response = await fetch('/api/v1/agent/chat/stream/' + id + '/cancel', { method: 'POST', redirect: 'error' });
        return response.json();
      }, body.request_id);
      expect(cancelled).toEqual({ accepted: true, request_id: body.request_id });
      const stream = await pending;
      expect(stream.status).toBe(200);
      expect(stream.text).not.toContain(late);
      const events = stream.text.split(/\r?\n/).filter(line => line.startsWith('data: ')).map(line => JSON.parse(line.slice(6)));
      expect(events.filter(event => event.type === 'accepted')).toHaveLength(1);
      expect(events.filter(event => event.type === 'done')).toHaveLength(1);
      const done = events.at(-1);
      expect(done).toMatchObject({
        type: 'done', success: true, request_id: body.request_id, session_id: body.session_id,
        content: answer, model: primary, automatic_reviews: [
          { target: 'claude_code', state: 'blocked', error_code: 'subscription_unverified' },
          { target: 'workbuddy', state: 'blocked', error_code: 'billing_status_unavailable' },
          { target: 'codex_auto', state: 'cancelled' },
        ],
      });
      // The active-stream map is gone. The durable claim must still reject a
      // replay under a completely new session ID.
      expect((await send({ ...body, session_id: randomUUID() })).status).toBe(409);
      expect(await control('guard')).toMatchObject({ ...guard, late_returned: true });
      expect(await control('attempts')).toEqual(['fixture-quota', 'fixture-late', 'cancelled']);
      const messages = await history(body.session_id);
      expect(messages).toMatchObject([
        { role: 'user', content: body.message },
        { role: 'assistant', content: answer, automatic_reviews: done.automatic_reviews },
      ]);
      expect(JSON.stringify(messages)).not.toContain(late);
      await page.goto(origin + '/overview?mode=direct');
      await page.getByRole('button', { name: '历史对话', exact: true }).click();
      await page.getByRole('button', { name: '切换到对话 ' + body.message }).click();
      const summary = page.getByTestId('automatic-reviews');
      for (const label of ['Claude Code · 未发送', 'WorkBuddy · 未发送', 'Codex · 已撤回']) {
        await expect(summary).toContainText(label);
      }
      const reviewList = page.waitForResponse(response => {
        const url = new URL(response.url());
        return url.origin + url.pathname === api + '/agent/reviews' && url.searchParams.get('session_id') === body.session_id
          && url.searchParams.get('message_id') === done.assistant_message_id;
      });
      await page.getByRole('button', { name: '第二意见', exact: true }).click();
      const records = await (await reviewList).json();
      expect(records).toHaveLength(3);
      expect(JSON.stringify(records)).not.toContain(late);
      for (const record of records) {
        expect(record.receipt.opinion).toBeUndefined();
        if (record.target === 'codex_auto') {
          expect(record).toMatchObject({ state: 'cancelled', evidence: answer });
        } else {
          expect(record).toMatchObject({ state: 'blocked', evidence: '', receipt: { submitted: false } });
        }
      }
      const dialog = page.getByRole('dialog', { name: '独立复核' });
      await expect(dialog.getByRole('article')).toHaveCount(3);
      await expect(dialog.getByRole('article').filter({ hasText: '本轮自动复核 · Codex' })).toContainText('已撤回');
      await expect(dialog).not.toContainText(late);
      console.log('Review guard verified: duplicate 409s, one primary, one cancelled fixture review, no history or tools.');

      await test.step('合成跨厂商复核 · 双目标拒绝，单选 Claude Code 后只转发完整主答', async () => {
        const message = '模拟跨厂商复核，问题不转发';
        const reply = '虚构演示主答，仍需反例检验。';
        const opinion = '合成反例意见，仅供演示。';
        const plan = { focus: 'counterexample', claude_code: true };
        const streamUrl = api + '/agent/chat/stream';
        const reviewsUrl = api + '/agent/reviews';
        expect(await control('cross-provider')).toBe(true);
        const dual = {
          ...body, message, session_id: randomUUID(), request_id: randomUUID(), skills: [],
          automatic_review: { ...plan, workbuddy: true },
        };
        const rejection = await page.request.post(streamUrl, { data: dual, maxRedirects: 0 });
        expect(rejection.status()).toBe(409);
        expect(await rejection.json()).toMatchObject({
          error: 'workbuddy_subscription_unavailable',
          checks: { claude_code: 'metering_unverified', workbuddy: 'billing_status_unavailable' },
        });
        expect(await history(dual.session_id)).toEqual([]);
        const both = ['claude_code', 'workbuddy'];
        expect(await control('cross-state')).toEqual({ enabled: true, events: [], checks: both });
        const overage = await page.request.post(streamUrl, {
          data: { ...dual, automatic_review: plan }, maxRedirects: 0,
        });
        expect(overage.status()).toBe(409);
        expect(await overage.json()).toMatchObject({
          error: 'claude_subscription_unavailable', message: 'Claude Code 已开启额外用量，未调用主模型。',
        });
        expect(await history(dual.session_id)).toEqual([]);
        expect(await control('cross-state')).toMatchObject({ events: ['initialize', 'usage-denied'] });
        expect(await control('disable-extra')).toBe(true);

        const posts: string[] = [];
        page.on('request', request => {
          if (request.method() === 'POST' && request.url().startsWith(api + '/agent/')) posts.push(request.url());
        });
        await page.goto(origin + '/overview?mode=direct', { waitUntil: 'networkidle' });
        await page.getByRole('button', { name: '历史对话', exact: true }).click();
        await page.getByRole('button', { name: '开启新对话', exact: true }).click();
        await page.getByLabel('选择 Codex 模型', { exact: true }).selectOption(primary);
        const selector = page.getByLabel('本轮协作', { exact: true });
        await expect(selector).toHaveValue('off');
        const choice = selector.locator('option[value="claude_code"]');
        await expect(choice).toBeDisabled();
        const probes = page.waitForResponse(r => r.url() === reviewsUrl + '/connections' && r.request().method() === 'GET');
        await selector.selectOption('check');
        expect(await (await probes).json()).toMatchObject([
          { target: 'claude_code', may_check_usage: true, available: false, error_code: 'metering_unverified' },
          { target: 'workbuddy', available: false, error_code: 'billing_status_unavailable' },
        ]);
        await expect(page.getByTestId('review-connections')).toContainText('发送前仍需核实套餐额度和额外用量');
        await expect(page.getByTestId('review-connections')).toContainText('已排除常规配置中的令牌');
        await expect(choice).toBeEnabled();
        const checkUrl = reviewsUrl + '/subscriptions/check';
        const editor = page.getByLabel('向投研助理描述任务');
        await editor.fill(message);
        const checked = page.waitForResponse(r => r.url() === checkUrl);
        await page.getByRole('button', { name: '重新核验订阅', exact: true }).click();
        const diagnostic = await checked;
        expect(diagnostic.request().postDataJSON()).toEqual({});
        expect(await diagnostic.json()).toMatchObject([
          { target: 'claude_code', usage_verified: true, available: false },
          { target: 'workbuddy', available: false, error_code: 'billing_status_unavailable' },
        ]);
        await expect(page.getByTestId('review-connections')).toContainText('发送前会重新核验');
        await expect(editor).toHaveValue(message);
        await selector.selectOption('claude_code');
        await expect(selector).toHaveValue('claude_code');
        await expect(page.getByText(/WorkBuddy 不接收正文/)).toBeVisible();
        expect(posts).toEqual([checkUrl]);
        const beforePrimary = [...both, 'claude_code', ...both, ...both, 'claude_code'];
        const priorEvents = ['initialize', 'usage-denied', 'initialize', 'usage'];
        expect(await control('cross-state')).toMatchObject({
          events: priorEvents, checks: beforePrimary,
        });
        const started = page.waitForResponse(r => r.url() === streamUrl && r.request().method() === 'POST');
        await page.getByRole('button', { name: '发送', exact: true }).click();
        const response = await started;
        expect(response.status()).toBe(200);
        const sent = response.request().postDataJSON();
        expect(sent).toMatchObject({ model: primary, message, skills: [] });
        expect(sent.capabilities).toEqual(body.capabilities);
        expect(sent.context).toBeUndefined();
        expect(sent.automatic_review).toEqual(plan);
        const results = (await response.text()).split(/\r?\n/).filter(line => line.startsWith('data: '))
          .map(line => JSON.parse(line.slice(6))).filter(event => event.type === 'done');
        const outcomes = [
          { target: 'claude_code', state: 'completed', error_code: null },
          { target: 'workbuddy', state: 'blocked', error_code: 'billing_status_unavailable' },
        ];
        expect(results).toMatchObject([{
          success: true, request_id: sent.request_id, session_id: sent.session_id,
          content: reply, model: primary, automatic_reviews: outcomes,
        }]);
        const saved = await history(sent.session_id);
        expect(saved).toMatchObject([
          { role: 'user', content: message },
          { role: 'assistant', content: reply, automatic_reviews: outcomes,
            receipt: { model: primary, route: 'chatgpt_subscription', tool_count: 0 } },
        ]);
        expect(results[0].assistant_message_id).toBe(String(saved[1].id));
        expect(JSON.stringify(saved)).not.toContain(opinion);
        await expect(summary).toContainText('Claude Code · 已复核');
        await page.reload({ waitUntil: 'networkidle' });
        await page.getByRole('button', { name: '历史对话', exact: true }).click();
        await page.getByRole('button', { name: /^切换到对话 模拟跨厂商复核/ }).click();
        await expect(page.locator('.chat-bubble-ai .chat-prose')).toHaveText(reply);
        await expect(summary).toContainText('Claude Code · 已复核');
        await expect(summary).toContainText('WorkBuddy · 未发送');
        await expect(summary).not.toContainText('Codex');
        const persisted = page.waitForResponse(r => {
          const url = new URL(r.url());
          return r.request().method() === 'GET' && url.origin + url.pathname === reviewsUrl &&
            url.searchParams.get('session_id') === sent.session_id && url.searchParams.get('message_id') === String(saved[1].id);
        });
        await page.getByRole('button', { name: '第二意见', exact: true }).click();
        const rows = await (await persisted).json();
        const fingerprint = createHash('sha256').update(reply).digest('hex');
        const receipt = { focus: plan.focus, primary_model: primary };
        expect(rows).toHaveLength(2);
        expect(rows).toEqual(expect.arrayContaining([
          expect.objectContaining({ target: 'claude_code', state: 'completed', evidence: reply, fingerprint,
            receipt: expect.objectContaining({ ...receipt, origin: 'claude_code', submitted: true, opinion,
              route: 'claude_subscription', model: 'claude-sonnet-0-0', tool_count: 0,
              extra_usage_disabled: true, isolation_verified: true }) }),
          expect.objectContaining({ target: 'workbuddy', state: 'blocked', evidence: '', fingerprint,
            receipt: expect.objectContaining({ ...receipt, origin: 'workbuddy', submitted: false,
              error_code: 'billing_status_unavailable' }) }),
        ]));
        expect(JSON.stringify(rows)).not.toContain(message);
        await expect(dialog.getByRole('article')).toHaveCount(2);
        const claude = dialog.getByRole('article').filter({ hasText: '本轮自动复核 · Claude Code' });
        await expect(claude).toContainText('Claude Code · claude-sonnet-0-0');
        await expect(claude).toContainText('订阅通道 · 无工具调用 · 额外用量已关闭');
        await expect(claude).toContainText(opinion);
        await expect(claude).not.toContainText('Codex');
        const blocked = dialog.getByRole('article').filter({ hasText: 'WorkBuddy' });
        await expect(blocked).toContainText('未发送正文');
        await expect(blocked).not.toContainText(reply);
        expect(posts).toEqual([checkUrl, streamUrl]);
        // A retry, a reused request ID and a reused session ID must all
        // stop before another usage check. The original receipt is immutable.
        for (const data of [sent, { ...sent, session_id: randomUUID() }, { ...sent, request_id: randomUUID() }]) {
          const replay = await page.request.post(streamUrl, { data, maxRedirects: 0 });
          expect(replay.status()).toBe(409);
          expect(await history(data.session_id)).toEqual(data.session_id === sent.session_id ? saved : []);
        }
        expect(await control('cross-state')).toEqual({
          enabled: true,
          events: [...priorEvents, 'initialize', 'usage', primary, 'initialize', 'usage', 'excerpt'],
          checks: [...beforePrimary, 'claude_code', ...both],
        });
        console.log('Synthetic Claude protocol: paired checks, overage warning 409, empty-body check, two fresh quota checks, distinct command IDs, one excerpt and receipt. Three replays rejected.');
        await test.step('撤掉计费凭据与错署厂商后，历史和明细都不得显示已复核', async () => {
          const before = await control('cross-state');
          expect(await control('invalidate-cross-receipts')).toBe(true);
          const invalid = ['claude_code', 'workbuddy'].map(target => ({
            target, state: 'failed', error_code: 'unverified_review',
          }));
          const reopened = await history(sent.session_id);
          expect(reopened[1]).toMatchObject({ content: reply, automatic_reviews: invalid });
          await page.reload({ waitUntil: 'networkidle' });
          await page.getByRole('button', { name: '历史对话', exact: true }).click();
          await page.getByRole('button', { name: /^切换到对话 模拟跨厂商复核/ }).click();
          await expect(page.locator('.chat-bubble-ai .chat-prose')).toHaveText(reply);
          await expect(summary).toContainText('Claude Code · 回执未核验');
          await expect(summary).toContainText('WorkBuddy · 回执未核验');
          await expect(summary).not.toContainText('已复核');
          const reading = page.waitForResponse(r => {
            const url = new URL(r.url());
            return r.request().method() === 'GET' && url.origin + url.pathname === reviewsUrl &&
              url.searchParams.get('session_id') === sent.session_id && url.searchParams.get('message_id') === String(saved[1].id);
          });
          await page.getByRole('button', { name: '第二意见', exact: true }).click();
          const all = await (await reading).json();
          expect(all).toHaveLength(2);
          for (const { target, state, error_code } of invalid) {
            expect(all).toContainEqual(expect.objectContaining({ target, state, evidence: '', receipt: { error_code } }));
          }
          await expect(dialog.getByText('复核回执未通过核验，结果未采用', { exact: true })).toHaveCount(2);
          for (const text of [opinion, '错误归属的测试意见', '订阅通道 · 无工具调用']) {
            expect(JSON.stringify(all)).not.toContain(text);
            await expect(dialog).not.toContainText(text);
          }
          expect(posts).toEqual([checkUrl, streamUrl]);
          expect(await control('cross-state')).toEqual(before);
          console.log('Receipt integrity: two mismatched records rejected after reload, no opinion published, no additional turns.');
        });
      });
      await test.step('订阅预检被拒后新问题不沿用授权，预检期间停止不会保留首轮登记', async () => {
        const message = '模拟跨厂商复核，问题不转发';
        const plain = '新的普通问题，不需要复核';
        const streamUrl = api + '/agent/chat/stream';
        const picker = page.getByLabel('本轮协作', { exact: true });
        const editor = page.getByLabel('向投研助理描述任务');
        const submit = page.getByRole('button', { name: '发送', exact: true });
        const newChat = async () => {
          await page.getByRole('button', { name: '历史对话', exact: true }).click();
          await page.getByRole('button', { name: '开启新对话', exact: true }).click();
          await page.getByLabel('选择 Codex 模型', { exact: true }).selectOption(primary);
          await expect(picker).toHaveValue('off');
          await picker.selectOption('check');
          await expect(picker.locator('option[value="claude_code"]')).toBeEnabled();
          await editor.fill(message);
        };
        await page.goto(origin + '/overview?mode=direct', { waitUntil: 'networkidle' });
        await newChat();
        await page.getByRole('button', { name: '重新核验订阅', exact: true }).click();
        await expect(page.getByTestId('review-connections')).toContainText('发送前会重新核验');
        await picker.selectOption('claude_code');
        const baseline = await control('usage-state');
        expect(await control('enable-extra')).toBe(true);
        const rejected = page.waitForResponse(r => r.url() === streamUrl);
        await submit.click();
        const denial = await rejected;
        expect(denial.status()).toBe(409);
        const denied = denial.request().postDataJSON();
        expect(denied.automatic_review.claude_code).toBe(true);
        await expect(page.getByRole('alert').filter({ hasText: '已开启额外用量，未调用主模型' })).toBeVisible();
        await expect(editor).toHaveValue(message);
        await expect(picker).toHaveValue('off');
        await expect(picker.locator('option[value="claude_code"]')).toBeDisabled();
        expect(await history(denied.session_id)).toEqual([]);
        await editor.fill(plain);
        const ordinary = page.waitForResponse(r => r.url() === streamUrl);
        await submit.click();
        const accepted = await ordinary;
        expect(accepted.status()).toBe(200);
        const fresh = accepted.request().postDataJSON();
        expect(fresh).toMatchObject({ message: plain, session_id: denied.session_id });
        expect(fresh).not.toHaveProperty('automatic_review');
        await expect(page.locator('.chat-bubble-ai .chat-prose')).toHaveText('新的普通主答。');
        const events = [...baseline.events, 'initialize', 'usage-denied', primary];
        expect(await control('usage-state')).toMatchObject({ claims: baseline.claims, events });

        await newChat();
        for (const fault of ['usage-expired', 'usage-conflict']) {
          expect(await control(fault)).toBe(true);
          await picker.selectOption('claude_code');
          const response = page.waitForResponse(r => r.url() === streamUrl);
          await submit.click();
          const blocked = await response;
          expect(blocked.status()).toBe(409);
          await expect(page.getByRole('alert').filter({ hasText: '无法核实 Claude Code 订阅额度和额外用量，未调用主模型' })).toBeVisible();
          await expect(editor).toHaveValue(message);
          await expect(picker).toHaveValue('off');
          await expect(picker.locator('option[value="claude_code"]')).toBeDisabled();
          expect(await history(blocked.request().postDataJSON().session_id)).toEqual([]);
          events.push('initialize', fault);
          await expect.poll(() => control('usage-state')).toMatchObject({ active: 0, claims: baseline.claims, events });
          await picker.selectOption('check');
          await expect(picker.locator('option[value="claude_code"]')).toBeEnabled();
        }
        console.log('Expired usage window and conflicting usage ledger each blocked before primary or excerpt.');
        for (const stop of ['button', 'reload']) {
          expect(await control('pause-usage')).toBe(true);
          await picker.selectOption('claude_code');
          const started = page.waitForRequest(r => r.url() === streamUrl);
          await submit.click();
          const pending = (await started).postDataJSON();
          expect(pending.automatic_review.claude_code).toBe(true);
          events.push('initialize', 'usage');
          try {
            await expect.poll(() => control('usage-state')).toMatchObject({
              paused: true, active: 1, claims: baseline.claims, events,
            });
            if (stop === 'button') {
              const cancel = page.waitForResponse(r => r.url() === streamUrl + '/' + pending.request_id + '/cancel');
              await page.getByRole('button', { name: '停止分析', exact: true }).click();
              expect((await cancel).status()).toBe(200);
              await expect(picker).toHaveValue('off');
              await expect(editor).toHaveValue(message);
              await picker.selectOption('check');
              await expect(picker.locator('option[value="claude_code"]')).toBeEnabled();
            } else {
              // A closed page cannot be relied on to send a cancellation POST.
              await page.reload({ waitUntil: 'networkidle' });
            }
          } finally {
            expect(await control('release-usage')).toBe(true);
          }
          await expect.poll(() => control('usage-state')).toMatchObject({
            active: 0, claims: baseline.claims, events,
          });
          expect(await history(pending.session_id)).toEqual([]);
        }
        console.log('One-use review: denied after fresh usage check, ordinary next turn with no review, Chrome stop and reload during preflight left no claim, message or model call.');
      });
    });
    await test.step('缺少汇率时保留原币报价，暂停依赖换算的风险判断', async () => {
      expect(await control('fresh')).toBe(true);
      const { id: account } = await post('/portfolio/accounts', {
        name: 'E2E-Unverified-FX', market: 'cn', base_currency: 'USD',
      });
      try {
        await post('/portfolio/trades', { account_id: account, symbol: '600519', market: 'cn',
          currency: 'CNY', trade_date: '2026-01-05', side: 'buy', price: 100, quantity: 10 });
        const snapshot = await page.request.get(api + '/portfolio/snapshot?account_id=' + account);
        expect(snapshot.status()).toBe(200);
        const partial = { fx_stale: true, data_quality: 'partial',
          limitations: expect.arrayContaining(['fx_unverified']) };
        const price = { price_available: true, last_price: 150, currency: 'CNY', quantity: 10,
          valuation_currency: 'USD', unrealized_pnl_pct: 50 };
        expect(await snapshot.json()).toMatchObject({ ...partial,
          accounts: [{ ...partial, base_currency: 'USD', positions: [price] }] });
        const risk = await page.request.get(api + '/portfolio/risk?account_id=' + account);
        expect(risk.status()).toBe(200);
        const blocked = { available: false, reason: 'fx_unverified' };
        expect(await risk.json()).toMatchObject({ data_quality: 'partial', concentration: blocked,
          sector_concentration: blocked, drawdown: blocked, stop_loss: { available: true } });
        const tool = await control('agent-fx-' + account);
        const units = { currency: 'CNY', valuation_currency: 'USD', unrealized_pnl_pct: 50 };
        expect(tool.analysis).toMatchObject({ ...units, unrealized_pnl_base: null,
          limitations: expect.arrayContaining(['fx_unverified']) });
        const research = await post('/workspace/portfolio-research/refresh');
        expect(research.items).toContainEqual(expect.objectContaining({ accountId: account,
          position: expect.objectContaining({ ...price, market_value_base: null, unrealized_pnl_base: null }) }));
        const hidden = { ...partial, unverified_count: 0, total_cash: null, total_equity: null,
          total_market_value: null, realized_pnl: null, unrealized_pnl: null };
        expect(tool.snapshot).toMatchObject({ ...hidden, accounts: [{ ...hidden, positions: [
          { ...price, market_value_base: null, unrealized_pnl_base: null },
        ] }] });
        expect(tool.risk).toMatchObject({ status: 'ok', concentration: { ...blocked, top_weight_pct: null },
          drawdown: { ...blocked, current_drawdown_pct: null }, stop_loss: { available: true } });
        for (const kind of ['portfolio_concentration', 'portfolio_drawdown']) {
          const rule = await post(rules, { alert_type: kind, target_scope: 'portfolio_account',
            target: String(account), parameters: {}, enabled: true });
          const result = await post(rules + '/' + rule.id + '/test');
          expect(result).toMatchObject({ triggered: false, observed_value: null, skipped_count: 1,
            target_results: [{ record_status: 'skipped', observed_value: null, threshold: null,
              message: expect.stringContaining('FX rates') }] });
          await post(rules + '/' + rule.id + '/disable');
        }
        console.log('Unverified FX: local quote retained, converted totals and dependent risk signals suppressed.');
        expect(await control('verified-fx')).toBe(true);
        const restored = await control('agent-fx-' + account);
        expect(restored.analysis).toMatchObject({ ...units, unrealized_pnl_base: 70, limitations: [] });
        expect(restored.snapshot).toMatchObject({ fx_stale: false, currency: 'CNY', total_equity: 500,
          accounts: [{ base_currency: 'USD', total_equity: 70, total_market_value: 210,
            positions: [{ ...price, market_value_base: 210, unrealized_pnl_base: 70 }] }] });
        expect(restored.risk.concentration).toMatchObject({ available: true, top_weight_pct: 100 });
        console.log('Verified FX: same position, 50% return, 70 USD profit, 500 CNY aggregate equity.');
      } finally {
        expect((await page.request.delete(api + '/portfolio/accounts/' + account)).ok()).toBe(true);
      }
    });
    await test.step('报价币种与成交币种冲突时保留原始成本，停用估值、止损和日报盈亏', async () => {
      expect(await control('fresh')).toBe(true);
      const { id: account } = await post('/portfolio/accounts', {
        name: 'E2E-Quote-Units', market: 'cn', base_currency: 'USD',
      });
      try {
        await post('/portfolio/trades', { account_id: account, symbol: '600519', market: 'cn',
          currency: 'USD', trade_date: '2026-01-05', side: 'buy', price: 200, quantity: 10 });
        const partial = { data_quality: 'partial',
          limitations: expect.arrayContaining(['price_missing', 'quote_currency_mismatch']) };
        const unavailable = { ...partial, currency: 'USD', quantity: 10, avg_cost: 200, total_cost: 2000,
          price_available: false, price_source: 'missing', unrealized_pnl_pct: null };
        const snapshot = await page.request.get(api + '/portfolio/snapshot?account_id=' + account);
        expect(await snapshot.json()).toMatchObject({ ...partial, accounts: [{ ...partial, positions: [unavailable] }] });
        const tool = await control('agent-fx-' + account);
        expect(tool.snapshot).toMatchObject({ unverified_count: 1, total_equity: null, accounts: [{
          positions: [{ ...unavailable, last_price: null, market_value_base: null, unrealized_pnl_base: null }],
        }] });
        expect(tool.analysis).toMatchObject({ currency: 'USD', avg_cost: 200, price_available: false,
          unrealized_pnl_pct: null, unrealized_pnl_base: null });
        expect(tool.risk.stop_loss).toMatchObject({ available: false, triggered_count: null, items: [] });
        await page.goto(origin + '/portfolio');
        const holding = page.getByRole('article', { name: /600519 E2E-Quote-Units/ });
        const refreshed = page.waitForResponse(r => r.url() === api + '/workspace/portfolio-research/refresh');
        await page.getByRole('button', { name: '刷新行情' }).click();
        const research = await (await refreshed).json();
        expect(research.items.find((item: { accountId: number }) => item.accountId === account))
          .toMatchObject({ position: unavailable, alerts: ['price_unverified'] });
        await expect(holding).toContainText('行情待更新');
        await expect(holding).not.toContainText('-25%');
        expect(await control('price-partial')).toBe(true);
        expect(await control('price-final')).toBe(true);
        const daily = await page.request.get(api + '/portfolio/accounts/' + account + '/daily-brief');
        expect((await daily.json()).current).toMatchObject({ coverage: { missing: 1 },
          positions: [{ symbol: '600519', currency: 'USD', price: null, state: 'missing' }],
          totals: { USD: { cost: 2000, market_value: null, unrealized: null } } });
        console.log('CNY quote withheld for USD trade in snapshot, research, agent, stop loss and daily brief.');
      } finally {
        expect(await control('price-clear')).toBe(true);
        expect((await page.request.delete(api + '/portfolio/accounts/' + account)).ok()).toBe(true);
      }
    });
  } finally {
    child.stdin.end();
    const timer = setTimeout(() => child.kill('SIGTERM'), 6000);
    await exit;
    clearTimeout(timer);
  }
});
