import { spawn } from 'node:child_process';
import { createHash, randomBytes, X509Certificate } from 'node:crypto';
import { existsSync, mkdtempSync, readFileSync, readdirSync, realpathSync } from 'node:fs';
import { isAbsolute, join } from 'node:path';
import { createInterface } from 'node:readline';
import { expect, test, type BrowserContext, type Page } from '@playwright/test';

const root = process.env.DSA_PERSONAL_E2E_ROOT;
test.skip(!root || process.env.DSA_DEVICE_RACE !== '1', 'Requires accept_personal_device_race.py');
test.use({ screenshot: 'off', video: 'off', trace: 'off' });
test.describe.configure({ retries: 0 });

test('双进程设备配对 · 同码竞争、独立权限、重启与单向撤销', async ({ playwright, channel, headless }, info) => {
  test.setTimeout(160_000);
  expect({ channel, headless }).toEqual({ channel: 'chrome', headless: true });
  const base = realpathSync(root!);
  expect(base).toMatch(/^\/(?:private\/)?tmp\/aistock-agent-e2e\.[\w-]+$/);
  expect(realpathSync(info.file)).toBe(join(base, 'web/e2e/personal-device-race.spec.ts'));
  const project = join(base, 'project');
  const fixture = join(project, 'scripts/personal_device_fixture.py');
  const python = process.env.DSA_E2E_PYTHON;
  if (!python || !isAbsolute(python) || realpathSync(fixture) !== fixture || existsSync(join(project, '.env'))) {
    throw Error('Expected isolated device fixture');
  }
  const child = spawn(python, ['-I', '-B', '-u', fixture, '--serve'], {
    cwd: project, stdio: ['pipe', 'pipe', 'ignore'],
    env: { HOME: join(base, 'home'), TMPDIR: join(base, 'tmp'), PATH: '/usr/bin:/bin:/usr/sbin:/sbin',
      LANG: 'en_US.UTF-8', DSA_PERSONAL_E2E_ROOT: base },
  });
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  const closed = new Promise<void>(resolve => child.once('close', () => resolve()));
  child.once('error', () => {});
  child.stdin.on('error', () => {});
  const active = new Set<BrowserContext>();
  let owner: Awaited<ReturnType<typeof playwright.request.newContext>> | undefined;
  try {
    console.log('Race step fixture');
    const password = randomBytes(24).toString('hex');
    child.stdin.write(password + '\n');
    const port = Number((await lines.next()).value);
    expect(Number.isInteger(port) && port > 0 && port <= 65535).toBe(true);
    const origin = 'https://127.0.0.1:' + port;
    const devices = origin + '/api/v1/devices';
    const inbox = devices + '/inbox';
    const redeem = devices + '/redeem';
    const states = readdirSync(base).filter(name => /^device-[\w-]+$/.test(name));
    expect(states).toHaveLength(1);
    const state = join(base, states[0]);
    const cert = join(state, 'cert.pem');
    expect(realpathSync(cert)).toBe(cert);
    const key = new X509Certificate(readFileSync(cert)).publicKey.export({ type: 'spki', format: 'der' });
    const pin = createHash('sha256').update(key).digest('base64');
    const admin = owner = await playwright.request.newContext({ ignoreHTTPSErrors: true, maxRedirects: 0 });
    const login = await admin.post(origin + '/api/v1/auth/login', {
      data: { email: 'device-owner@example.org', password },
    });
    expect(login.status()).toBe(200);
    const issue = async (name: string, include: boolean) => {
      const response = await admin.post(devices, { data: { name, include_symbol: include } });
      expect(response.status()).toBe(200);
      return await response.json() as { id: string; code: string };
    };
    const emit = async () => {
      child.stdin.write('emit\n');
      expect((await lines.next()).value).toBe('added');
    };

    // Hold the two actual browser POSTs at the transport boundary until both
    // have arrived. Neither response is synthesized or replayed.
    const waiting = new Set<BrowserContext>();
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    const processes = new Set<number>();
    let chrome = '';
    const launch = async (profile: string) => {
      const context = await playwright.chromium.launchPersistentContext(profile, {
        channel, headless, baseURL: origin, locale: 'zh-CN', viewport: { width: 390, height: 812 },
        serviceWorkers: 'block', args: ['--ignore-certificate-errors-spki-list=' + pin],
      });
      active.add(context);
      const browser = context.browser();
      if (!browser) throw Error('Missing Chrome browser handle');
      chrome = browser.version();
      const cdp = await browser.newBrowserCDPSession();
      const { processInfo } = await cdp.send('SystemInfo.getProcessInfo');
      await cdp.detach();
      const pid = processInfo.find(process => process.type === 'browser')?.id;
      if (!pid || processes.has(pid)) throw Error('Expected a new Chrome process');
      processes.add(pid); // Only the count may leave this process.
      await context.route('**/*', async route => {
        const req = route.request();
        if (new URL(req.url()).origin !== origin) return route.abort('blockedbyclient');
        if (req.url() === redeem && req.method() === 'POST' && waiting.size < 2) {
          waiting.add(context);
          if (waiting.size === 2) release();
          await gate;
        }
        await route.continue();
      });
      await context.addInitScript(() => localStorage.setItem('dsa.uiLanguage', 'zh'));
      const page = context.pages()[0] ?? await context.newPage();
      page.setDefaultTimeout(12_000);
      return { context, page, profile };
    };
    const read = async (page: Page, open: boolean) => {
      const [response] = await Promise.all([
        page.waitForResponse(inbox),
        open ? page.goto('/device') : page.getByRole('button', { name: '刷新', exact: true }).click(),
      ]);
      return response;
    };
    const summaries = async (page: Page, open: boolean, count: number, symbols: boolean) => {
      const response = await read(page, open);
      expect(response.status()).toBe(200);
      expect(response.headers()['cache-control']).toContain('no-store');
      const body = await response.text();
      expect(/PRIVATE|987\.65|BEFORE/.test(body)).toBe(false);
      if (!symbols) expect(body.includes('DEMO')).toBe(false);
      const { items } = JSON.parse(body) as { items: { symbol: string | null; cursor: number }[] };
      expect(items.map(row => row.cursor)).toEqual(Array.from({ length: count }, (_, i) => count - i));
      expect(items.every(row => row.symbol === (symbols ? 'DEMO' : null))).toBe(true);
      await expect(page.getByRole('article')).toHaveCount(count);
      await expect(page.getByText('DEMO 策略提醒')).toHaveCount(symbols ? count : 0);
      return { status: response.status(), count: items.length, symbolsHidden: items.every(row => row.symbol === null) };
    };
    const submit = async (page: Page, code: string): Promise<number> => {
      await page.getByRole('textbox').fill(code);
      const [result] = await Promise.all([
        page.waitForResponse(redeem), page.getByRole('button', { name: '配对设备' }).click(),
      ]);
      return result.status();
    };
    console.log('Race step initial');
    const pair = await Promise.all([0, 1].map(() => launch(mkdtempSync(join(state, 'profile-')))));
    const initial = await Promise.all(pair.map(({ page }) => read(page, true)));
    expect(initial.map(r => r.status())).toEqual([401, 401]);
    const first = await issue('Race-Symbol', true);
    console.log('Race step redemption');
    const answers = await Promise.all(pair.map(({ page }) => submit(page, first.code)));
    const redemption = [...answers].sort();
    expect(redemption).toEqual([200, 401]);
    const winner = pair[answers.indexOf(200)];
    const loser = pair[answers.indexOf(401)];
    await expect(winner.page.getByText('配对后还没有新提醒。')).toBeVisible();
    await expect(loser.page.getByRole('alert')).toContainText('配对码已失效或已使用');
    expect((await read(loser.page, false)).status()).toBe(401);
    await emit();
    await summaries(winner.page, false, 1, true);
    console.log('Race step permissions');
    const second = await issue('Race-Private', false);
    expect(await submit(loser.page, second.code)).toBe(200);
    await expect(loser.page.getByText('配对后还没有新提醒。')).toBeVisible();
    await emit();
    await Promise.all([summaries(winner.page, false, 2, true), summaries(loser.page, false, 1, false)]);
    await Promise.all(pair.map(async ({ context }) => { await context.close(); active.delete(context); }));

    console.log('Race step restart');
    const [shared, hidden] = await Promise.all([launch(winner.profile), launch(loser.profile)]);
    const restarted = await Promise.all([summaries(shared.page, true, 2, true), summaries(hidden.page, true, 1, false)]);
    expect(processes.size).toBe(4);
    console.log('Race step revoke');
    expect((await admin.delete(devices + '/' + first.id)).status()).toBe(200);
    await emit();
    const [denied, remaining] = await Promise.all([read(shared.page, false), summaries(hidden.page, false, 2, false)]);
    expect(denied.status()).toBe(401);
    await expect(shared.page.getByRole('article')).toHaveCount(0);
    await expect(shared.page.getByRole('textbox')).toBeVisible();
    const list = await (await admin.get(devices)).json();
    expect(list.length === 1 && list[0].id === second.id && list[0].paired && !list[0].include_symbol).toBe(true);

    // The two tabs share a cookie. Hold the first real 200 after the server
    // consumes the code, before Chrome can install the session cookie.
    console.log('Race step same-profile');
    const left = await issue('Race-Left', true);
    const right = await issue('Race-Right', false);
    const grants = async () => {
      const response = await admin.get(devices);
      expect(response.status()).toBe(200);
      const rows = await response.json() as { id: string; paired: boolean }[];
      return [left, right].map(grant => rows.find(row => row.id === grant.id)?.paired ?? null);
    };
    let posts = 0;
    shared.context.on('request', request => {
      if (request.url() === redeem && request.method() === 'POST') posts++;
    });
    await shared.page.setExtraHTTPHeaders({ 'x-aistock-fixture': 'hold' });
    await shared.page.getByRole('textbox').fill(left.code);
    child.stdin.write('hold-redeem\n');
    expect((await lines.next()).value).toBe('armed');
    const exchange = shared.page.waitForResponse(redeem);
    let tab: Page;
    try {
      await shared.page.getByRole('button', { name: '配对设备' }).click();
      expect((await lines.next()).value).toBe('held 200');
      tab = await shared.context.newPage();
      tab.setDefaultTimeout(12_000);
      await tab.bringToFront();
      expect((await read(tab, true)).status()).toBe(401);
      await tab.getByRole('textbox').fill(right.code);
      await tab.getByRole('button', { name: '配对设备' }).click();
      await expect(tab.getByRole('alert')).toContainText('另一标签页正在配对');
      await expect(tab.getByRole('textbox')).toHaveValue('');
      expect(posts).toBe(1);
      expect(await grants()).toEqual([true, false]);
    } finally { child.stdin.write('release-redeem\n'); }
    expect((await exchange).status()).toBe(200);
    // No focus change, refresh or second redemption should be needed for the
    // blocked tab to reauthorize and display the newly paired inbox.
    await expect(tab.getByText('配对后还没有新提醒。')).toBeVisible();
    await expect(tab.getByRole('alert')).toHaveCount(0);
    const concurrentPosts = posts;
    expect(concurrentPosts).toBe(1);
    const leave = async () => {
      const [response] = await Promise.all([
        tab.waitForResponse(inbox + '/session'), tab.getByRole('button', { name: '退出此设备' }).click(),
      ]);
      expect(response.status()).toBe(200);
      await expect(tab.getByRole('textbox')).toBeVisible();
    };
    // The server has already revoked the grant, but Chrome has not yet
    // received the cookie deletion. A 401 alone cannot permit a second POST.
    console.log('Race step pending-signout');
    await tab.setExtraHTTPHeaders({ 'x-aistock-fixture': 'hold' });
    child.stdin.write('hold-signout\n');
    expect((await lines.next()).value).toBe('armed');
    const signingOut = leave();
    let during: Page;
    try {
      expect((await lines.next()).value).toBe('held 200');
      expect(await grants()).toEqual([null, false]);
      during = await shared.context.newPage();
      during.setDefaultTimeout(12_000);
      await during.bringToFront();
      expect((await read(during, true)).status()).toBe(401);
      await during.getByRole('textbox').fill(right.code);
      await during.getByRole('button', { name: '配对设备' }).click();
      await expect(during.getByRole('alert')).toContainText('另一标签页正在配对或退出');
      await expect(during.getByRole('textbox')).toHaveValue('');
      expect(posts).toBe(concurrentPosts);
      expect(await grants()).toEqual([null, false]);
    } finally { child.stdin.write('release-signout\n'); }
    await signingOut;
    await expect(during.getByRole('alert')).toHaveCount(0);
    await expect(during.getByRole('textbox')).toHaveValue('');
    await during.close();
    await tab.bringToFront();
    expect((await read(tab, true)).status()).toBe(401);
    expect(posts).toBe(concurrentPosts);
    expect(await grants()).toEqual([null, false]);
    const deferred = await submit(tab, right.code);
    expect(deferred).toBe(200);
    await expect(tab.getByText('配对后还没有新提醒。')).toBeVisible();
    expect(posts).toBe(2);
    expect(await grants()).toEqual([null, true]);
    await leave();
    const finalGrants = await grants();
    expect(finalGrants).toEqual([null, null]);
    console.log('Race receipt ' + JSON.stringify({ chrome, headless, processes: processes.size, concurrent: waiting.size,
      redemption, afterRestart: restarted.map(row => row.count), afterRevocation: [denied.status(), remaining.status],
      remaining: remaining.count, symbolsHidden: remaining.symbolsHidden,
      sharedTabs: { concurrentPosts, deferred, orphanGrants: finalGrants.filter(Boolean).length } }));
  } finally {
    await Promise.allSettled([...active].map(context => context.close()));
    child.stdin.end();
    const force = setTimeout(() => child.kill('SIGKILL'), 10_000);
    try { await Promise.all([owner?.dispose(), closed]); } finally { clearTimeout(force); }
  }
});
