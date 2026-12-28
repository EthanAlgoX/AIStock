import { randomUUID } from 'node:crypto';
import { existsSync, readFileSync, realpathSync, unlinkSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test } from '@playwright/test';

const directory = process.env.DSA_PERSONAL_E2E_ROOT;
const mode = process.env.DSA_QUOTES_MODE;
const token = process.env.DSA_QUOTES_TOKEN;
const port = Number(process.env.WEBUI_PORT);
const origin = 'http://127.0.0.1:' + port;
const refresh = '/api/v1/workspace/portfolio-research/refresh';
const accounts = '/api/v1/portfolio/accounts';
const trades = '/api/v1/portfolio/trades';
const cnLive = mode === 'cn-live';
const examples = [
  { id: 1, name: 'DEMO-沪市', market: 'cn', currency: 'CNY', symbol: '600519', fresh: cnLive },
  ...cnLive ? [] : [{ id: 2, name: 'DEMO-全天现货', market: 'crypto', currency: 'USDT', symbol: 'BTCUSDT', fresh: true }],
];

test.skip(!directory || !mode || !token, 'Opt in through scripts/accept_personal_quotes.py.');
test.use({ locale: 'zh-CN', serviceWorkers: 'block', trace: 'off', video: 'off', viewport: { width: 1440, height: 960 } });
test.describe.configure({ retries: 0 });

test('公开行情 · ' + (mode || 'opt-in'), async ({ browser, page, request }, info) => {
  test.setTimeout(110_000);
  expect(['cn-live', 'cn-preopen', 'cn-lunch', 'off-hours']).toContain(mode);
  expect(info.project.use.channel).toBe('chrome');
  expect(Number.isInteger(port) && port > 1024 && port < 65536 && ![18082, 18084].includes(port)).toBe(true);
  const root = realpathSync(directory!);
  expect(root).toMatch(/^\/private\/tmp\/aistock-quotes\.[\w-]+$/);
  expect(realpathSync(info.file)).toBe(join(root, 'web/e2e/personal-quotes.spec.ts'));
  expect(JSON.parse(readFileSync(join(root, 'status.json'), 'utf8'))).toMatchObject({ mode, port, browser: 'running' });
  expect(existsSync(join(root, 'project/.env'))).toBe(false);
  const database = join(root, 'project/data/e2e.sqlite');
  expect(realpathSync(database)).toBe(database);
  const headers = { 'x-dsa-test': token! };
  const get = (path: string) => request.get(origin + path, { headers, maxRedirects: 0 });
  const proof = randomUUID();
  const name = randomUUID() + '.txt';
  const file = join(root, 'project/static', name);
  writeFileSync(file, proof, { flag: 'wx', mode: 0o600 });
  try {
    expect(await (await get('/' + name)).text()).toBe(proof);
    expect((await request.get(origin + '/' + name, { maxRedirects: 0 })).status()).toBe(403);
  } finally {
    unlinkSync(file);
  }
  expect(await (await get('/api/v1/auth/status')).json()).toMatchObject({ deploymentMode: 'local', authEnabled: false });
  expect(await (await get('/api/v1/alerts/status')).json()).toMatchObject({
    enabled: false, configured_channels: [], channels: [],
  });
  expect((await (await get(accounts)).json()).accounts).toEqual([]);

  // Only local synthetic opening balances and the explicit dashboard refresh may write.
  const expected = examples.flatMap(ex => [
    'POST ' + accounts, 'POST ' + trades,
    'PUT /api/v1/workspace/portfolio-research/' + ex.id + '/' + ex.symbol + '/backend',
  ]).concat('POST ' + refresh);
  const writes: string[] = [];
  const blocked: string[] = [];
  await page.context().route('**/*', async route => {
    const req = route.request();
    const url = new URL(req.url());
    const key = req.method() + ' ' + url.pathname;
    if (url.origin !== origin) return route.abort('blockedbyclient');
    if (!['GET', 'HEAD'].includes(req.method())) {
      if (key !== expected[writes.length] || url.search) {
        blocked.push(key);
        return route.abort('blockedbyclient');
      }
      const ex = examples[Math.floor(writes.length / 3)];
      if (url.pathname === accounts) {
        expect(req.postDataJSON()).toMatchObject({ name: ex.name, market: ex.market, base_currency: ex.currency });
      } else if (url.pathname === trades) {
        expect(req.postDataJSON()).toMatchObject({
          account_id: ex.id, symbol: ex.symbol, market: ex.market, currency: ex.currency,
          side: 'buy', quantity: 10, price: 100, fee: 0, tax: 0,
        });
      }
      writes.push(key);
    }
    return route.continue({ headers: { ...req.headers(), ...headers } });
  });
  await page.addInitScript(() => localStorage.setItem('dsa.uiLanguage', 'zh'));
  await page.goto(origin + '/portfolio');
  const row = (symbol: string) => page.getByRole('article', { name: new RegExp(symbol + ' DEMO-') });
  for (const ex of examples) {
    await page.getByRole('button', { name: '录入持仓', exact: true }).click();
    await page.getByRole('combobox', { name: '账户', exact: true }).selectOption('new');
    await page.getByLabel('账户名称').fill(ex.name);
    await page.getByLabel('股票市场').selectOption(ex.market);
    const spot = ex.market === 'crypto';
    await page.getByLabel(spot ? '现货交易对' : '股票代码或名称').fill(ex.symbol);
    await page.getByLabel(spot ? '数量 · BTC' : '股数', { exact: true }).fill('10');
    await page.getByLabel(spot ? '单价 / 初始成本 · USDT/BTC' : '每股价格 / 初始成本 · CNY', { exact: true }).fill('100');
    await page.getByLabel('记账日期').fill('2026-01-05');
    await page.getByRole('button', { name: '保存记录' }).click();
    await expect(row(ex.symbol)).toContainText(ex.name + (spot ? ' · 10 BTC' : ' · 10 股'), { timeout: 12_000 });
    if (spot) await expect(row(ex.symbol).getByRole('heading', { name: 'BTC/USDT' })).toBeVisible();
    await expect(row(ex.symbol)).toContainText('无行情日期');
  }
  expect(existsSync(join(root, 'providers.ndjson'))).toBe(false);
  const start = Date.now();
  const pending = page.waitForResponse(response =>
    response.url() === origin + refresh && response.request().method() === 'POST', { timeout: 40_000 });
  const button = page.getByRole('button', { name: '刷新行情', exact: true });
  await button.click();
  const response = await pending;
  expect(response.status()).toBe(200);
  const { items } = await response.json();
  const end = Date.now();
  await expect(button).toBeEnabled();
  await page.screenshot({ path: join(root, 'quotes.png'), fullPage: true, scale: 'css' });
  expect(items).toHaveLength(examples.length);
  const positions = Object.fromEntries(items.map(({ position, alerts }: { position: { symbol: string }, alerts: string[] }) =>
    [position.symbol, { ...position, alerts }]));
  const receipt = { chrome: browser.version(), start, end, http: response.status(), positions, writes, blocked };
  writeFileSync(join(root, 'quote.json'), JSON.stringify(receipt, null, 2) + '\n', { flag: 'wx' });
  expect(writes).toEqual(expected);
  expect(blocked).toEqual([]);
  for (const ex of examples) {
    const position = positions[ex.symbol];
    const article = row(ex.symbol);
    const numbers = article.locator('dl:visible');
    const reference = numbers.locator('div').filter({ hasText: '参考价' }).locator('dd');
    expect(position).toMatchObject({
      symbol: ex.symbol, market: ex.market, currency: ex.currency, quantity: 10, avg_cost: 100,
      price_available: ex.fresh, price_stale: !ex.fresh, price_source: ex.fresh ? 'realtime_quote' : 'missing',
    });
    await expect(article).toContainText(ex.symbol + ' · ' + ex.market.toUpperCase() + ' · ' + ex.currency);
    if (ex.market === 'crypto') {
      await expect(article.getByRole('heading', { name: 'BTC/USDT', exact: true })).toBeVisible();
      await expect(article).toContainText(ex.name + ' · 10 BTC');
      await expect(article).not.toContainText(/名称待识别|股/);
    } else {
      await expect(article).toContainText(ex.name + ' · 10 股');
    }
    if (ex.fresh) {
      expect(position.price_date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
      expect(position.last_price).toBeGreaterThan(0);
      expect(position.unrealized_pnl_pct).toBeCloseTo(position.last_price - 100, 6);
      expect(position.alerts).not.toContain('price_unverified');
      const formatted = position.last_price.toLocaleString('zh-CN', { maximumFractionDigits: ex.market === 'crypto' ? 8 : 2 });
      await expect(reference).toHaveText(formatted);
      await expect(article).toContainText(position.price_date);
      await expect(article).not.toContainText('行情待更新');
      await expect(article).not.toContainText('历史价格');
    } else {
      expect(position).toMatchObject({
        price_date: null, price_provider: null, last_price: 0, unrealized_pnl_pct: null, alerts: ['price_unverified'],
        data_quality: 'partial', limitations: expect.arrayContaining(['price_missing']),
      });
      await expect(reference).toHaveText('—');
      await expect(article).toContainText('无行情日期');
      await expect(article).toContainText('行情待更新 · 暂不判断');
    }
  }
  if (!cnLive) {
    await page.getByRole('button', { name: '1 笔行情待核实', exact: true }).click();
    const filter = page.getByLabel('筛选持仓', { exact: true });
    await expect(filter).toHaveValue('unpriced');
    await expect(row('600519')).toBeVisible();
    await expect(row('BTCUSDT')).toHaveCount(0);
    await filter.selectOption('all');
    await expect(row('BTCUSDT')).toBeVisible();
    console.log('Unverified prices: the excluded quote is isolated and the verified spot holding stays priced.');
  } else {
    await expect(page.getByRole('button', { name: /笔行情待核实/ })).toHaveCount(0);
    expect(positions['600519'].limitations).not.toContain('price_missing');
  }
});
