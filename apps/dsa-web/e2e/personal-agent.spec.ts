import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync, readFileSync, realpathSync, unlinkSync, writeFileSync } from 'node:fs';
import { isAbsolute, join } from 'node:path';
import { promisify } from 'node:util';
import { expect, test, type APIRequestContext } from '@playwright/test';

// Only use the disposable copy created by scripts/accept_personal_agent.py.
const origin = 'http://127.0.0.1:18082';
const accounts = '/api/v1/portfolio/accounts';
const rules = '/api/v1/alerts/rules';
const preview = '/api/v1/system/config/agent-backends/status/preview';
const root = process.env.DSA_PERSONAL_E2E_ROOT;

test.use({ baseURL: origin, locale: 'zh-CN', serviceWorkers: 'block', video: 'off', trace: 'off' });
test.describe.configure({ retries: 0 });
test.skip(!root, 'Set DSA_PERSONAL_E2E_ROOT to the running disposable verification copy.');

async function verifySandbox(request: APIRequestContext, directory: string) {
  const base = realpathSync(directory);
  expect(base).toMatch(/^\/(?:private\/)?tmp\/aistock-agent-e2e\.[\w-]+$/);
  const state = JSON.parse(readFileSync(join(base, 'status.json'), 'utf8'));
  expect(state).toMatchObject({ preflight: 'passed', browser: 'running' });
  const project = join(base, 'project');
  for (const path of ['static', 'data/e2e.sqlite']) {
    expect(realpathSync(join(project, path))).toBe(join(project, path));
  }
  expect(existsSync(join(project, '.env'))).toBe(false);

  // A matching port alone is insufficient. Challenge the running static file server
  // before allowing any writes, then remove the one-time proof even on failure.
  const file = 'playwright-' + randomUUID() + '.txt';
  const path = join(project, 'static', file);
  const proof = randomUUID();
  writeFileSync(path, proof, { flag: 'wx', mode: 0o600 });
  try {
    const response = await request.get(origin + '/' + file, { maxRedirects: 0 });
    expect(response.status()).toBe(200);
    expect(await response.text()).toBe(proof);
  } finally {
    unlinkSync(path);
  }
  const auth = await request.get(origin + '/api/v1/auth/status', { maxRedirects: 0 });
  expect(auth.ok()).toBe(true);
  expect(await auth.json()).toMatchObject({ deploymentMode: 'local', authEnabled: false, loggedIn: false });
  const status = await request.get(origin + '/api/v1/alerts/status', { maxRedirects: 0 });
  expect(status.ok()).toBe(true);
  expect(await status.json()).toMatchObject({ owner: 'web', enabled: false, channels: [], configured_channels: [] });
}

test('个人助手 · 持仓、确认重试、对账、日报、穿越告警、收件箱和 Codex 预览', async ({ page, request }) => {
  test.setTimeout(150_000);
  await test.step('确认临时副本身份、告警关闭且没有外发渠道', () => verifySandbox(request, root!));
  const name = 'E2E-' + randomUUID().slice(0, 8);
  let accountId = 0;
  let confirmPath = '';
  let firstReceipt = 0;
  let disablePath = '';
  const account = () => accounts + '/' + accountId;
  const holding = page.getByRole('article', { name: new RegExp('600519 ' + name) });
  const panel = page.getByRole('region', { name: '账户日报', exact: true });
  const confirmation = panel.getByRole('button', { name: '确认记入账本' });
  const blocked: string[] = [];
  const waitFor = (method: string, path: string) => page.waitForResponse(response =>
    response.url().split('?')[0] === origin + path && response.request().method() === method,
  );

  await page.addInitScript(() => localStorage.setItem('dsa.uiLanguage', 'zh'));
  await page.route('**/*', async route => {
    const req = route.request();
    const { origin: host, pathname } = new URL(req.url());
    if (host !== origin) return route.abort('blockedbyclient');
    const method = req.method();
    if (method === 'GET' || method === 'HEAD') return route.continue();
    const post = (path: string) => method === 'POST' && pathname === path;
    if (post(accounts) && !accountId && req.postDataJSON().name === name) {
      const response = await route.fetch({ maxRedirects: 0 });
      expect(response.ok()).toBe(true);
      accountId = (await response.json()).id;
      expect(accountId).toBeGreaterThan(0);
      return route.fulfill({ response });
    }
    if (accountId && (
      (post('/api/v1/portfolio/trades') && req.postDataJSON().account_id === accountId) ||
      (method === 'PUT' && pathname === '/api/v1/workspace/portfolio-research/' + accountId + '/600519/backend') ||
      post(account() + '/trade-drafts') ||
      (method === 'PUT' && pathname === account() + '/daily-plan' && req.postDataJSON().notify === false) ||
      (post(rules) && req.postDataJSON().notification_policy?.holding_account_id === accountId) ||
      post(disablePath) || post(preview)
    )) return route.continue();
    if (post(confirmPath)) {
      if (firstReceipt) return route.continue();
      // Commit the real transaction, then drop only its first HTTP response.
      const response = await route.fetch({ maxRedirects: 0 });
      expect(response.ok()).toBe(true);
      const receipt = await response.json();
      expect(receipt.replayed).toBe(false);
      expect(receipt.id).toBeGreaterThan(0);
      firstReceipt = receipt.id;
      return route.abort('failed');
    }
    blocked.push(method + ' ' + pathname);
    return route.abort('blockedbyclient');
  });

  await test.step('新建独立账户，录入 10 股、每股 100 元', async () => {
    await page.goto('/portfolio');
    await page.getByRole('button', { name: '录入持仓', exact: true }).click();
    await page.getByRole('combobox', { name: '账户', exact: true }).selectOption('new');
    await page.getByLabel('账户名称').fill(name);
    await page.getByLabel('股票市场').selectOption('cn');
    await page.getByLabel('股票代码或名称').fill('600519');
    await page.getByLabel('股数', { exact: true }).fill('10');
    await page.getByLabel('每股价格 / 初始成本').fill('100');
    await page.getByLabel('记账日期').fill('2026-01-05');
    await page.getByRole('button', { name: '保存记录' }).click();
    await expect(holding).toContainText(name + ' · 10 股');
    await page.getByRole('button', { name: '账户日报与一句话记账' }).click();
    await panel.getByRole('combobox', { name: '账户' }).selectOption(String(accountId));
    // The explanatory example always includes "10 股", even with an empty ledger.
    await expect(panel.getByText('10 股', { exact: true })).toBeVisible();
  });

  const draft = async (text: string) => {
    await panel.getByLabel('成交描述').fill(text);
    const result = waitFor('POST', account() + '/trade-drafts');
    await panel.getByRole('button', { name: '预览草稿' }).click();
    const response = await result;
    expect(response.ok()).toBe(true);
    return response.json();
  };

  await test.step('英文动词不能拆出证券代码，修改描述后不保留旧确认入口', async () => {
    const valid = await draft('2026-01-06 BUY ING 10 SHARES AT 140 USD');
    expect(valid).toMatchObject({ symbol: 'ING', side: 'buy', currency: 'USD', can_confirm: true });
    await expect(confirmation).toBeVisible();
    for (const verb of ['buying', 'selling']) {
      await panel.getByLabel('成交描述').fill(`2026-01-06 ${verb} 10 shares at 140 USD`);
      await expect(confirmation).toHaveCount(0);
      const result = waitFor('POST', account() + '/trade-drafts');
      await panel.getByRole('button', { name: '预览草稿' }).click();
      const response = await result;
      expect(response.status()).toBe(422);
      await expect(panel.getByRole('alert')).toBeVisible();
      await expect(confirmation).toHaveCount(0);
    }
    const ledger = await request.get(origin + account() + '/daily-brief', { maxRedirects: 0 });
    expect((await ledger.json()).current.positions).toMatchObject([{ symbol: '600519', quantity: 10 }]);
  });

  await test.step('明确成交后再记账，丢失回执后重试同一草稿只写一次', async () => {
    const incomplete = await draft('买入 600519 10 股 成交价 140 元');
    expect(incomplete).toMatchObject({ can_confirm: false, trade_date: null });
    await expect(panel).toContainText('仅保留草稿');
    await expect(confirmation).toHaveCount(0);
    const entry = await draft('2026-01-06 买入 600519 10 股 成交价 140 元');
    expect(entry).toMatchObject({ account_id: accountId, can_confirm: true, quantity: 10, price: 140 });
    confirmPath = account() + '/trade-drafts/' + encodeURIComponent(entry.id) + '/confirm';
    await expect(holding).toContainText(name + ' · 10 股');
    await confirmation.click();
    const result = waitFor('POST', confirmPath);
    await panel.getByRole('button', { name: '用同一草稿重试确认' }).click();
    expect(await (await result).json()).toMatchObject({ id: firstReceipt, replayed: true });
    await expect(panel).toContainText('这笔成交已记账，未重复写入。');
    expect(firstReceipt).toBeGreaterThan(0);
    await expect(holding).toContainText(name + ' · 20 股');
    await expect(panel.getByText('20 股', { exact: true })).toBeVisible();
  });

  await test.step('一致与不一致的持仓描述都只做对账', async () => {
    const historical = await draft('2026-01-05 持有 600519 10 股 成本 100 元');
    expect(historical).toMatchObject({
      can_confirm: false, trade_date: '2026-01-05',
      comparison: { as_of: '2026-01-05', matches: true, ledger_quantity: 10, ledger_avg_cost: 100 },
    });
    await expect(panel).toContainText('持仓与账本一致');
    await expect(panel).toContainText('当日账本 · 2026-01-05 · 10 × 100 CNY');
    await expect(confirmation).toHaveCount(0);
    await expect(holding).toContainText(name + ' · 20 股');
    for (const matches of [true, false]) {
      const result = await draft(matches ? '我持有 600519 20 股 成本 120 元' : '我持有 600519 30 股 成本 130 元');
      expect(result).toMatchObject({
        can_confirm: false, comparison: { matches, ledger_quantity: 20, ledger_avg_cost: 120 },
      });
      await expect(panel).toContainText(matches ? '持仓与账本一致' : '持仓与账本有差异');
      await expect(confirmation).toHaveCount(0);
    }
  });

  await test.step('仅站内保存日报，等待真实调度生成并核对后关闭计划', async () => {
    const enabled = panel.getByRole('checkbox', { name: '每天保存日报' });
    const save = async (on: boolean) => {
      await enabled.setChecked(on);
      await expect(panel.getByRole('checkbox', { name: '通过报告渠道推送覆盖统计' })).not.toBeChecked();
      const result = waitFor('PUT', account() + '/daily-plan');
      await panel.getByRole('button', { name: '保存日报计划' }).click();
      expect(await (await result).json()).toMatchObject({ enabled: on, notify: false, run_at: '00:00' });
      await expect(panel).toContainText('日报计划已保存。');
    };
    await panel.locator('input[type=time]').fill('00:00');
    try {
      await save(true);
      await expect.poll(async () => {
        const response = await request.get(origin + account() + '/daily-brief', { maxRedirects: 0 });
        return (await response.json()).latest;
      }, { timeout: 60_000, intervals: [1000, 2500, 5000] }).toMatchObject({
        delivery: 'saved',
        report: {
          account_id: accountId,
          positions: [{ symbol: '600519', quantity: 20, avg_cost: 120 }],
          totals: { CNY: { cost: 2400 } },
        },
      });
      await panel.getByRole('button', { name: '重读账本与缓存' }).click();
      const last = panel.locator('details').filter({ hasText: '最近保存' });
      await last.locator('summary').click();
      await expect(last).toContainText('仅站内保存');
      await expect(last).toContainText('20 股');
      await save(false);
    } catch (error) {
      // An assertion can fail after the server has already committed the plan.
      const response = await request.get(origin + account() + '/daily-brief', { maxRedirects: 0 });
      if (response.ok()) {
        const { plan, current } = await response.json();
        if (current.account_id === accountId && plan.enabled && !plan.notify && plan.run_at === '00:00') {
          const stopped = await request.put(origin + account() + '/daily-plan', {
            maxRedirects: 0, data: { enabled: false, notify: false, run_at: '00:00', revision: plan.revision },
          });
          expect(stopped.ok(), '清理本次测试的日报计划').toBe(true);
        }
      }
      throw error;
    }
  });

  await test.step('添加绑定账户的上穿提醒，固定行情仅触发一次，再停用规则', async () => {
    await holding.getByRole('button', { name: '设置价格告警' }).click();
    await holding.getByLabel('触发方向').selectOption('above');
    await holding.getByLabel('价格阈值').fill('135');
    await holding.getByRole('checkbox', { name: /仅在价格穿越阈值时提醒/ }).check();
    const result = waitFor('POST', rules);
    await holding.getByRole('button', { name: '添加此阈值告警' }).click();
    const rule = await (await result).json();
    expect(rule.id).toBeGreaterThan(0);
    expect(rule.notification_policy?.holding_account_id).toBe(accountId);
    disablePath = rules + '/' + rule.id + '/disable';
    try {
      expect(rule).toMatchObject({
        enabled: true, target: '600519', parameters: { direction: 'above', trigger_mode: 'cross', price: 135 },
        notification_policy: { holding_account_id: accountId },
      });
      await expect(holding).toContainText('规则已保存。');
      const row = holding.getByText('600519 · ≥ 135', { exact: true }).locator('../..')
        .filter({ hasText: new RegExp('账户 ' + accountId + '(?![0-9])') });
      await expect(row).toContainText('穿越时提醒');
      const python = process.env.DSA_E2E_PYTHON;
      if (!python || !isAbsolute(python)) throw Error('Missing test interpreter');
      const base = realpathSync(root!);
      const fixture = join(base, 'project/scripts/personal_device_fixture.py');
      expect(realpathSync(fixture)).toBe(fixture);
      const { stdout } = await promisify(execFile)(
        python, ['-I', '-B', fixture, '--crossing', String(rule.id)], {
          cwd: join(base, 'project'), timeout: 45_000,
          env: { HOME: join(base, 'home'), TMPDIR: join(base, 'tmp'), PATH: '/usr/bin:/bin',
            DSA_PERSONAL_E2E_ROOT: base, DSA_E2E_DEPS: join(base, 'deps') },
        });
      expect(stdout.trim()).toBe('PRICE_CROSSING_OK');
      const disabled = waitFor('POST', disablePath);
      await row.getByRole('button', { name: '停用', exact: true }).click();
      expect(await (await disabled).json()).toMatchObject({ id: rule.id, enabled: false });
      await expect(row).toContainText('规则停用');
    } catch (error) {
      // Clean up only the specific rule this test just created for its own account.
      const response = await request.get(origin + rules + '/' + rule.id, { maxRedirects: 0 });
      if (response.ok()) {
        const current = await response.json();
        if (current.enabled && current.notification_policy?.holding_account_id === accountId) {
          const stopped = await request.post(origin + disablePath, { maxRedirects: 0 });
          expect(stopped.ok(), '清理本次测试的穿越告警').toBe(true);
        }
      }
      throw error;
    }
  });

  await test.step('刷新告警收件箱，核对服务端记录数，不标记其他消息', async () => {
    await page.goto('/alerts');
    const inbox = page.getByRole('region', { name: '告警收件箱' });
    const refresh = inbox.getByRole('button', { name: '刷新消息' });
    await expect(refresh).toBeEnabled();
    // Hidden tabs defer polling. Observe a new request so an earlier poll's
    // late response cannot be mistaken for the user's explicit refresh.
    const result = page.waitForRequest(req =>
      req.method() === 'GET' && req.url().split('?')[0] === origin + '/api/v1/alerts/inbox',
    );
    await refresh.click();
    const refreshed = await (await result).response();
    if (!refreshed) throw Error('告警收件箱刷新请求未返回响应');
    expect(refreshed.ok()).toBe(true);
    const { items } = await refreshed.json();
    expect(items).toMatchObject([{ target: '600519', read: false, deliveries: [] }]);
    const summary = inbox.locator('details summary');
    await expect(summary).toHaveCount(1);
    await expect(summary).toContainText('600519');
    await expect(summary).toContainText('#' + items[0].triggerId);
    await expect(summary).toContainText('未读');
  });

  await test.step('补录卖出会导致后续超卖时拒绝保存，历史与当前持仓均不变', async () => {
    await page.goto('/portfolio');
    await expect(holding).toContainText(name + ' · 20 股');
    const sell = async (date: string, quantity: string) => {
      await page.getByRole('button', { name: '录入持仓', exact: true }).click();
      await page.getByRole('combobox', { name: '账户', exact: true }).selectOption(String(accountId));
      await page.getByLabel('股票市场').selectOption('cn');
      await page.getByLabel('股票代码或名称').fill('600519');
      await page.getByLabel('记录类型').selectOption('sell');
      await page.getByLabel('股数', { exact: true }).fill(quantity);
      await page.getByLabel('每股价格 / 初始成本').fill('150');
      await page.getByLabel('记账日期').fill(date);
      const result = waitFor('POST', '/api/v1/portfolio/trades');
      await page.getByRole('button', { name: '保存记录' }).click();
      return result;
    };
    const read = async (path: string, query = '') => {
      const response = await request.get(origin + '/api/v1/portfolio/' + path + '?account_id=' + accountId + query,
        { maxRedirects: 0 });
      expect(response.status()).toBe(200);
      return response.json();
    };
    const positions = async (day: string) =>
      (await read('snapshot', '&include_realtime=false&as_of=' + day)).accounts[0].positions;
    const ledger = async () => ({
      trades: await read('trades'), prior: await positions('2026-01-07'), later: await positions('2026-01-08'),
    });
    expect((await sell('2026-01-08', '15')).status()).toBe(200);
    await expect(holding).toContainText(name + ' · 5 股');
    const before = await ledger();
    expect(before).toMatchObject({
      trades: { total: 3 }, prior: [{ symbol: '600519', quantity: 20, avg_cost: 120 }],
      later: [{ symbol: '600519', quantity: 5, avg_cost: 140 }],
    });
    const rejected = await sell('2026-01-07', '10');
    expect(rejected.status()).toBe(409);
    expect(await rejected.json()).toMatchObject({ error: 'portfolio_oversell', message: expect.stringContaining('2026-01-08') });
    await expect(page.locator('form').getByRole('alert')).toContainText(
      '未保存。按本次录入计算，2026-01-08 可用数量为 10，卖出数量为 15，还差 5。请核对日期和数量。',
    );
    expect(await ledger()).toEqual(before);
    // The holdings UI has no delete or split controls. Exercise the real API
    // on this test account, then verify the refreshed holdings card as well.
    const api = origin + '/api/v1/portfolio';
    expect(before.trades.items).toContainEqual(expect.objectContaining({
      id: firstReceipt, account_id: accountId, side: 'buy', trade_date: '2026-01-06', quantity: 10,
    }));
    const removal = await page.request.delete(api + '/trades/' + firstReceipt, { maxRedirects: 0 });
    expect(removal.status()).toBe(409);
    expect(await removal.json()).toMatchObject({ error: 'portfolio_oversell', message: expect.stringContaining('2026-01-08') });
    expect(await ledger()).toEqual(before);
    const reverse = await page.request.post(api + '/corporate-actions', {
      maxRedirects: 0, data: { account_id: accountId, symbol: '600519', effective_date: '2026-01-08',
        action_type: 'split_adjustment', split_ratio: 0.5 },
    });
    expect(reverse.status()).toBe(409);
    expect(await reverse.json()).toMatchObject({ error: 'portfolio_oversell' });
    expect(await read('corporate-actions')).toMatchObject({ total: 0 });
    expect(await ledger()).toEqual(before);
    const submitCsv = (dry: boolean) => page.request.post(api + '/imports/csv/commit', {
      maxRedirects: 0, multipart: {
        account_id: String(accountId), broker: 'huatai', dry_run: String(dry),
        file: { name: 'sale.csv', mimeType: 'text/csv', buffer: Buffer.from(
          '成交日期,证券代码,买卖标志,成交数量,成交均价,成交编号\n2026-01-07,600519,卖出,10,150,HT-SELL-001\n',
        ) },
      },
    });
    const dry = await submitCsv(true);
    expect(dry.status()).toBe(200);
    const preview = await dry.json();
    expect(preview).toMatchObject({
      record_count: 1, inserted_count: 0, duplicate_count: 0, failed_count: 1, dry_run: true,
      errors: [expect.stringContaining('Oversell detected for 600519 on 2026-01-08')],
    });
    expect(await ledger()).toEqual(before);
    const csv = await submitCsv(false);
    expect(csv.status()).toBe(200);
    expect(await csv.json()).toEqual({ ...preview, dry_run: false });
    expect(await ledger()).toEqual(before);
    console.log('CSV preview and commit: same later oversell and no ledger changes.');
    await page.reload();
    await expect(holding).toContainText(name + ' · 5 股');
    await page.getByRole('button', { name: '账户日报与一句话记账' }).click();
    await panel.getByRole('combobox', { name: '账户' }).selectOption(String(accountId));
    const fill = '2026-01-07 卖出 600519 10 股 成交价 150 元';
    const candidate = await draft(fill);
    expect(candidate).toMatchObject({ account_id: accountId, side: 'sell', can_confirm: true });
    confirmPath = account() + '/trade-drafts/' + encodeURIComponent(candidate.id) + '/confirm';
    const conflict = waitFor('POST', confirmPath);
    await confirmation.click();
    expect((await conflict).status()).toBe(409);
    await expect(panel.getByRole('alert')).toContainText('2026-01-08 可用数量为 10，卖出数量为 15，还差 5');
    await expect(panel.getByLabel('成交描述')).toHaveValue(fill);
    await expect(panel.getByRole('button', { name: '用同一草稿重试确认' })).toHaveCount(0);
    await expect(panel.getByRole('button', { name: '预览草稿' })).toBeEnabled();
    expect(await ledger()).toEqual(before);
    console.log('Conflict details: same five-share shortfall in form and draft, CSV rejected one row, ledger unchanged.');
    console.log('Backdated sale rejected: 409, three trades unchanged, 20 shares before the later sale and 5 after.');
    console.log('Buy deletion and reverse split rejected: 409, original trades and positions preserved.');
  });

  await test.step('最小碎股能入账、对账和清仓，空仓再次卖出被拒绝', async () => {
    const fraction = page.getByRole('article', { name: new RegExp('AAPL ' + name) });
    const submit = async (text: string) => {
      const item = await draft(text);
      expect(item).toMatchObject({ account_id: accountId, symbol: 'AAPL', quantity: 1e-8, can_confirm: true });
      confirmPath = account() + '/trade-drafts/' + encodeURIComponent(item.id) + '/confirm';
      const result = waitFor('POST', confirmPath);
      await confirmation.click();
      return result;
    };
    expect((await submit('2026-01-09 BUY AAPL 0.00000001 shares at 100.25 USD')).ok()).toBe(true);
    await expect(fraction).toContainText(name + ' · 0.00000001 股');
    await expect(panel.getByText('0.00000001 股', { exact: true })).toBeVisible();
    const check = await draft('2026-01-09 HOLD AAPL 0.00000001 shares COST 100.25 USD');
    expect(check.comparison).toMatchObject({ matches: true, ledger_quantity: 1e-8, ledger_avg_cost: 100.25 });
    await expect(panel).toContainText('当日账本 · 2026-01-09 · 0.00000001 × 100.25 USD');
    await expect(confirmation).toHaveCount(0);
    expect((await submit('2026-01-12 SELL AAPL 0.00000001 shares at 110 USD')).ok()).toBe(true);
    await expect(fraction).toHaveCount(0);
    const extra = await submit('2026-01-13 SELL AAPL 0.00000001 shares at 120 USD');
    expect(extra.status()).toBe(409);
    expect(await extra.json()).toMatchObject({
      detail: { error: 'portfolio_oversell', requested_quantity: 1e-8, available_quantity: 0 },
    });
    await expect(panel.getByRole('alert')).toContainText('2026-01-13 可用数量为 0');
    const tooSmall = await page.request.post(origin + '/api/v1/portfolio/trades', {
      maxRedirects: 0, data: { account_id: accountId, symbol: 'AAPL', market: 'us', currency: 'USD',
        trade_date: '2026-01-13', side: 'buy', quantity: 1e-9, price: 120 },
    });
    expect(tooSmall.status()).toBe(400);
    expect(await tooSmall.json()).toMatchObject({ message: expect.stringContaining('0.00000001') });
    const fills = await request.get(origin + '/api/v1/portfolio/trades?account_id=' + accountId + '&symbol=AAPL',
      { maxRedirects: 0 });
    expect(await fills.json()).toMatchObject({ total: 2 });
    await expect(holding).toContainText(name + ' · 5 股');
    console.log('Fractional ledger: 0.00000001 share at USD 100.25 reconciled and sold, empty sale 409, two fills.');
  });

  await test.step('日、韩、台股按交易市场补齐币种，人民币汇总保留缺汇率标记', async () => {
    const label = 'E2E-FX-' + randomUUID().slice(0, 8);
    const api = origin + '/api/v1/portfolio';
    const record = async (path: string, data: Record<string, unknown>) => {
      const response = await page.request.post(api + path, { data, maxRedirects: 0 });
      expect(response.status(), await response.text()).toBe(200);
      return (await response.json()).id as number;
    };
    const id = await record('/accounts', { name: label, market: 'cn', base_currency: 'CNY' });
    expect(id).toBeGreaterThan(0);
    const markets = [['jp', '7203.T', 'JPY'], ['kr', '005930.KS', 'KRW'], ['tw', '2330.TW', 'TWD']];
    try {
      let jpSplit = 0;
      for (const [market, symbol, currency] of markets) {
        const item = { account_id: id, symbol, market };
        await record('/trades', { ...item, trade_date: '2026-01-05', side: 'buy', quantity: 2, price: 100 });
        const split = await record('/corporate-actions', { ...item, effective_date: '2026-01-06',
          action_type: 'split_adjustment', split_ratio: 2 });
        if (market === 'jp') jpSplit = split;
        await record('/trades', { ...item, trade_date: '2026-01-07', side: 'sell', currency, quantity: 1, price: 50 });
      }
      const result = await page.request.get(api + '/snapshot?account_id=' + id + '&as_of=2026-01-07&include_realtime=false',
        { maxRedirects: 0 });
      expect(result.status()).toBe(200);
      const snapshot = await result.json();
      expect(snapshot).toMatchObject({ fx_stale: true, accounts: [{ account_id: id, fx_stale: true }] });
      expect(snapshot.accounts[0].positions).toHaveLength(3);
      await page.goto(origin + '/portfolio');
      for (const [market, symbol, currency] of markets) {
        expect(snapshot.accounts[0].positions).toContainEqual(expect.objectContaining({
          symbol, market, currency, quantity: 3, avg_cost: 50,
        }));
        const item = page.getByRole('article').filter({ hasText: label }).filter({ hasText: symbol });
        await expect(item).toContainText(symbol + ' · ' + market.toUpperCase() + ' · ' + currency);
        await expect(item).toContainText(label + ' · 3 股');
      }
      console.log('JPY, KRW and TWD: default buy and split, explicit sell, missing FX propagated to CNY total.');
      await record('/trades', { account_id: id, market: 'jp', symbol: '7203.T', trade_date: '2026-01-08',
        side: 'sell', currency: 'JPY', quantity: 2, price: 55 });
      expect(jpSplit).toBeGreaterThan(0);
      const removal = await page.request.delete(api + '/corporate-actions/' + jpSplit, { maxRedirects: 0 });
      expect(removal.status()).toBe(409);
      expect(await removal.json()).toMatchObject({ error: 'portfolio_oversell', message: expect.stringContaining('2026-01-08') });
      await page.reload();
      await expect(page.getByRole('article').filter({ hasText: label }).filter({ hasText: '7203.T' }))
        .toContainText(label + ' · 1 股');
      console.log('Split deletion rejected: 409, one share remains after both dependent sales.');
    } finally {
      const closed = await page.request.delete(api + '/accounts/' + id, { maxRedirects: 0 });
      expect(closed.status()).toBe(200);
    }
  });

  await test.step('预览 Codex 可用性，不保存配置或发起模型请求', async () => {
    await page.goto('/settings?tab=agent');
    const backend = page.locator('#setting-AGENT_BACKEND');
    await expect(backend).toBeVisible();
    await expect(backend).toHaveValue('auto');
    await page.locator('#setting-AGENT_MODE').setChecked(true);
    await page.locator('#setting-AGENT_ARCH').selectOption('single');
    const result = page.waitForResponse(response =>
      response.url() === origin + preview && response.request().method() === 'POST' &&
      response.request().postData()?.includes('codex_app_server') === true,
    );
    await backend.selectOption('codex_app_server');
    const response = await result;
    expect(response.ok()).toBe(true);
    const status = await response.json();
    expect(status).toMatchObject({ backend: 'codex_app_server', available: expect.any(Boolean) });
    const agent = page.getByTestId('agent-backend-status-panel');
    await expect(agent.getByText('Codex Agent', { exact: true })).toBeVisible();
    await expect(agent.getByText(status.available ? '待保存验证' : '需要处理', { exact: true })).toBeVisible();
    if (status.available) await expect(agent).toContainText('保存后检查登录、订阅通道和只读隔离');
    expect(existsSync(join(root!, 'project', '.env'))).toBe(false);
  });
  expect(blocked).toEqual([]);
});


test('只读收件箱 · 窄屏本地模式不会接受配对码', async ({ page, request }) => {
  await verifySandbox(request, root!);
  await page.setViewportSize({ width: 375, height: 812 });
  await page.addInitScript(() => localStorage.setItem('dsa.uiLanguage', 'zh'));
  const writes: string[] = [];
  await page.route('**/*', route => {
    const req = route.request();
    if (new URL(req.url()).origin !== origin) return route.abort();
    if (['GET', 'HEAD'].includes(req.method())) return route.continue();
    writes.push(req.method() + ' ' + new URL(req.url()).pathname);
    return route.abort();
  });
  const inbox = () => page.waitForResponse(res => res.url() === origin + '/api/v1/devices/inbox');
  const first = inbox();
  await page.goto('/device');
  expect((await first).status()).toBe(403);
  const main = page.getByRole('main');
  await expect(main.getByRole('heading', { name: '提醒收件箱' })).toBeVisible();
  await expect(main.getByRole('alert')).toContainText('需要 HTTPS 服务模式');
  await expect(main.getByRole('textbox')).toHaveCount(0);
  const next = inbox();
  await main.getByRole('button', { name: '刷新', exact: true }).click();
  expect((await next).status()).toBe(403);
  await expect(main.getByRole('button', { name: '刷新', exact: true })).toBeEnabled();
  await expect(main.getByRole('button', { name: '配对设备' })).toHaveCount(0);
  expect(await main.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
  expect(writes).toEqual([]);
});
