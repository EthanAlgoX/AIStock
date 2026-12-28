import { spawn } from 'node:child_process';
import { createHash, randomBytes, X509Certificate } from 'node:crypto';
import { existsSync, mkdtempSync, readdirSync, readFileSync, realpathSync } from 'node:fs';
import { isAbsolute, join } from 'node:path';
import { createInterface } from 'node:readline';
import { expect, test, type BrowserContext, type Page } from '@playwright/test';

// All credentials, TLS files and device records belong to this one temporary run.
const root = process.env.DSA_PERSONAL_E2E_ROOT;
const python = process.env.DSA_E2E_PYTHON;
const deps = process.env.DSA_E2E_DEPS;
const devices = '/api/v1/devices';
const auth = '/api/v1/auth/';
test.skip(!root, 'Run the isolated personal agent acceptance launcher.');
test.use({ trace: 'off', screenshot: 'off', video: 'off' });
test.describe.configure({ retries: 0 });

// Separate real-browser cases. Never substitute focus loss for a hidden tab.
const visibleBlur = process.env.DSA_DEVICE_VISIBLE_BLUR === '1';
async function expectTabSwitch(front: Page, back: Page) {
  const state = (page: Page) => page.evaluate(() => [document.visibilityState, document.hasFocus()]);
  await expect.poll(() => Promise.all([state(front), state(back)])).toEqual([
    ['visible', true], [visibleBlur ? 'visible' : 'hidden', false],
  ]);
}

async function prepareRealTabSwitch(context: BrowserContext, app: Page) {
  const cover = await context.newPage();
  await app.bringToFront();
  // Playwright 1.58 forces *every* tab to be visible on its own CDP
  // session. A newCDPSession cannot remove another session's override.
  // Disable just that override on the original connection. Never replace
  // document.hidden or dispatch a visibility event. Fail if PW changes.
  const windows = [];
  for (const page of [app, cover]) {
    const { _connection } = page as Page & {
      _connection: { toImpl(p: Page): { delegate: { _mainFrameSession: {
        _client: { send(name: string, options: { enabled: false }): Promise<unknown> };
      } } } };
    };
    const client = _connection.toImpl(page).delegate._mainFrameSession._client;
    await client.send('Emulation.setFocusEmulationEnabled', { enabled: false });
    const session = await context.newCDPSession(page);
    windows.push((await session.send('Browser.getWindowForTarget')).windowId);
    await session.detach();
  }
  expect(windows[0]).toBe(windows[1]);
  await expectTabSwitch(app, cover);
  return cover;
}

test('HTTPS 设备配对 · 只读提醒、重复兑换、撤销和退出', async ({ browser, playwright, channel, headless }, info) => {
  test.setTimeout(210_000);
  const base = realpathSync(root!);
  expect(base).toMatch(/^\/(?:private\/)?tmp\/aistock-agent-e2e\.[\w-]+$/);
  expect(realpathSync(info.file)).toBe(join(base, 'web/e2e/personal-device.spec.ts'));
  const project = join(base, 'project');
  const script = join(project, 'scripts/personal_device_fixture.py');
  expect(realpathSync(script)).toBe(script);
  expect(existsSync(join(project, '.env'))).toBe(false);
  if (!python || !isAbsolute(python)) throw Error('DSA_E2E_PYTHON must be an absolute interpreter path');
  if (deps) {
    expect(isAbsolute(deps)).toBe(true);
    expect(realpathSync(deps)).toBe(join(base, 'deps'));
  }
  const child = spawn(python, ['-I', '-B', '-u', script, '--serve'], {
    cwd: project,
    env: {
      HOME: base, TMPDIR: base, PATH: '/usr/bin:/bin:/usr/sbin:/sbin', LANG: 'en_US.UTF-8',
      DSA_PERSONAL_E2E_ROOT: base, ...(deps ? { DSA_E2E_DEPS: deps } : {}),
    },
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  const exit = new Promise<void>(resolve => child.once('close', () => resolve()));
  // Only report the error class. Never dump process output, cookies or pairing codes.
  let startup = 'not ready';
  child.once('error', err => { startup = err.name; });
  child.stdin.on('error', err => { startup = err.name; });
  child.stderr.on('data', chunk => {
    const category = String(chunk).match(/^([A-Za-z]+Error):/m);
    if (category) startup = category[1];
  });
  const contexts: BrowserContext[] = [];
  const password = randomBytes(24).toString('hex');
  try {
    child.stdin.write(password + '\n');
    const line = await lines.next();
    if (line.done) throw Error('HTTPS 设备验收服务启动失败 (' + startup + ')');
    const port = Number(line.value);
    expect(Number.isInteger(port) && port > 0 && port <= 65535).toBe(true);
    const origin = 'https://127.0.0.1:' + port;
    // Chrome fetches service workers outside the page's TLS override. Trust
    // only this run's public fixture key, in a disposable browser process.
    const states = readdirSync(base).filter(name => /^device-[\w-]+$/.test(name));
    expect(states).toHaveLength(1);
    const cert = join(base, states[0], 'cert.pem');
    expect(realpathSync(cert)).toBe(cert);
    const spki = new X509Certificate(readFileSync(cert)).publicKey.export({ type: 'spki', format: 'der' });
    const pin = createHash('sha256').update(spki).digest('base64');
    const profile = mkdtempSync(join(base, states[0], 'pwa-'));
    console.log('Device browser:', channel, browser.version(), headless ? 'headless' : 'headed');
    const context = async (width: number, pwa?: { offline: boolean }, touch = false) => {
      const shared = { baseURL: origin, locale: 'zh-CN', viewport: { width, height: 812 } };
      const client = pwa
        ? await playwright.chromium.launchPersistentContext(touch ? mkdtempSync(join(base, states[0], 'touch-')) : profile, {
            ...shared, channel, headless, offline: pwa.offline, serviceWorkers: 'allow',
            ...(touch ? { isMobile: true, hasTouch: true, deviceScaleFactor: 2 } : {}),
            ignoreDefaultArgs: ['--disable-background-timer-throttling',
              '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding'],
            args: ['--ignore-certificate-errors-spki-list=' + pin],
          })
        : await browser.newContext({ ...shared, serviceWorkers: 'block', ignoreHTTPSErrors: true });
      contexts.push(client);
      await client.route('**/*', route => {
        if (new URL(route.request().url()).origin !== origin) return route.abort('blockedbyclient');
        // Chrome's offline emulation may affect the tab but leave the worker
        // online. Disconnect its network too, without supplying a response.
        if (pwa?.offline && route.request().serviceWorker()) return route.abort('internetdisconnected');
        return route.continue();
      });
      await client.addInitScript(() => localStorage.setItem('dsa.uiLanguage', 'zh'));
      return client;
    };
    const admin = await context(1300);
    const phone = await context(375);
    const other = await context(375);
    const signIn = async () => {
      const result = await admin.request.post(auth + 'login', {
        data: { email: 'device-owner@example.org', password }, maxRedirects: 0,
      });
      expect(result.status()).toBe(200);
      expect(await (await admin.request.get(auth + 'status', { maxRedirects: 0 })).json())
        .toMatchObject({ deploymentMode: 'server', loggedIn: true, role: 'admin' });
    };
    await signIn();
    const owner = await admin.newPage();
    const mobile = await phone.newPage();
    const list = owner.waitForResponse(response =>
      response.url() === origin + devices && response.request().method() === 'GET');
    await owner.goto('/settings?tab=system');
    expect((await list).status()).toBe(200);
    const section = owner.getByRole('heading', { name: '配对只读设备' }).locator('..');
    const invite = section.locator('code');
    const issue = async (name: string, symbol = true) => {
      await section.getByRole('button', { name: '刷新设备' }).click();
      await expect(invite).toHaveCount(0);
      await section.getByLabel('设备名称').fill(name);
      const checkbox = section.getByLabel('允许显示证券代码');
      await expect(checkbox).not.toBeChecked();
      if (symbol) await checkbox.check();
      await section.getByRole('button', { name: '生成配对码' }).click();
      const value = await invite.innerText({ timeout: 10_000 });
      expect(value.length).toBe(16);
      return value;
    };
    const rejectReplay = async (code: string) => {
      const response = await other.request.post(devices + '/redeem', {
        headers: { Authorization: 'Pair ' + code }, maxRedirects: 0,
      }).catch(() => { throw Error('重复兑换请求未完成'); });
      expect(response.status()).toBe(401);
    };
    const inboxUrl = origin + devices + '/inbox';
    await test.step('未配对时跨过定时刷新，保留半段输入和焦点，补齐后一次兑换', async () => {
      const code = await issue('E2E-Editing');
      // Advance only this disposable, unpaired context. Background notification
      // and tab visibility checks below continue to use real Chrome time.
      const editing = await context(390);
      const tab = await editing.newPage();
      await tab.clock.install();
      let reads = 0;
      let posts = 0;
      tab.on('request', request => {
        if (request.url() === inboxUrl) reads++;
        if (request.url() === origin + devices + '/redeem') posts++;
      });
      await tab.goto('/device');
      const field = tab.getByRole('textbox');
      await expect(field).toBeVisible();
      const [empty] = await Promise.all([
        tab.waitForResponse(inboxUrl, { timeout: 5000 }), tab.clock.fastForward(61_000),
      ]);
      expect(empty.status()).toBe(401);
      await expect(field).toBeVisible();
      expect(reads).toBe(2);
      await field.fill(code.slice(0, 8));
      await tab.clock.fastForward(61_000);
      const retained = await field.evaluate(node =>
        node === document.activeElement && (node as HTMLInputElement).value.length === 8);
      console.log('Pairing poll:', JSON.stringify({ reads, posts, retained }));
      expect({ reads, posts, retained }).toEqual({ reads: 2, posts: 0, retained: true });
      await tab.keyboard.insertText(code.slice(8));
      await tab.getByRole('button', { name: '配对设备' }).click();
      await expect(tab.getByText('配对后还没有新提醒。')).toBeVisible();
      expect(posts).toBe(1);
      await tab.getByRole('button', { name: '退出此设备' }).click();
      await expect(field).toBeVisible();
      await editing.close();
    });
    await test.step('移动触控仿真 · 兑换响应在途时切走，恢复后只读且不重复兑换', async () => {
      const code = await issue('E2E-Touch');
      const touch = await context(390, { offline: false }, true);
      await touch.setExtraHTTPHeaders({ 'x-aistock-fixture': 'hold' });
      const tab = await touch.newPage();
      await tab.goto('/device');
      const cover = await prepareRealTabSwitch(touch, tab);
      await expect(tab.getByRole('textbox')).toBeVisible();
      expect(await tab.evaluate(() => navigator.maxTouchPoints > 0 && matchMedia('(pointer: coarse)').matches)).toBe(true);
      const redeem = origin + devices + '/redeem';
      const calls: string[] = [];
      tab.on('request', request => {
        if (request.url() === redeem) calls.push(request.method());
        if (request.url() === inboxUrl + '?notice=true') calls.push('notice-' + request.method());
        else if (request.url().startsWith(inboxUrl)) calls.push('read');
      });
      await tab.getByRole('textbox').fill(code);
      child.stdin.write('hold-redeem\n');
      expect((await lines.next()).value).toBe('armed');
      const outcome = Promise.race([
        tab.waitForResponse(redeem).then(r => r.status()),
        tab.waitForEvent('requestfailed', r => r.url() === redeem).then(() => 0),
      ]);
      try {
        await tab.getByRole('button', { name: '配对设备' }).tap();
        expect((await lines.next()).value).toBe('held 200');
        expect(calls).toEqual(['notice-GET', 'POST']);
        await cover.bringToFront();
        await expectTabSwitch(cover, tab);
        const list = await (await admin.request.get(devices)).json();
        expect(list.some((item: { name: string; paired: boolean }) => item.name === 'E2E-Touch' && item.paired)).toBe(true);
        await expect(tab.locator('article')).toHaveCount(0);
        expect(await tab.evaluate(() => !document.querySelector('input')?.value)).toBe(true);
      } finally { child.stdin.write('release-redeem\n'); }
      const sent = await outcome;
      await expect(tab.getByRole('button', { name: '刷新', exact: true })).toBeEnabled();
      expect(calls).toEqual(['notice-GET', 'POST']);
      const [read] = await Promise.all([tab.waitForResponse(inboxUrl), tab.bringToFront()]);
      await expectTabSwitch(tab, cover);
      console.log(`Mobile touch emulation: host paired, single redemption ${sent || 'aborted'}, zero reads while away, resume ${read.status()}.`);
      expect(sent).toBe(200);
      expect(read.status()).toBe(200);
      await expect(tab.getByText('配对后还没有新提醒。')).toBeVisible();
      expect(calls).toEqual(['notice-GET', 'POST', 'read']);
      await rejectReplay(code);
      await tab.getByRole('button', { name: '退出此设备' }).tap();
      await expect(tab.getByRole('textbox')).toBeVisible();
      const [signedOut] = await Promise.all([
        tab.waitForResponse(inboxUrl), tab.getByRole('button', { name: '刷新', exact: true }).tap(),
      ]);
      expect(signedOut.status()).toBe(401);
      console.log('Mobile touch emulation: replay refused, tapped sign-out, browser refresh 401.');
      await touch.close();
    });
    await test.step('独立会话兑换一次，拒绝重复兑换和读取持仓', async () => {
      const code = await issue('E2E-Mobile');
      const initial = mobile.waitForResponse(response => response.url() === origin + devices + '/inbox');
      await mobile.goto('/device');
      expect((await initial).status()).toBe(401);
      await mobile.getByRole('textbox').fill(code);
      await mobile.getByRole('button', { name: '配对设备' }).click();
      await expect(mobile.getByText('配对后还没有新提醒。')).toBeVisible();
      await rejectReplay(code);
      expect((await phone.request.get('/api/v1/portfolio/accounts', { maxRedirects: 0 })).status()).toBe(401);
    });
    const refresh = mobile.getByRole('button', { name: '刷新', exact: true });
    const emit = async (count: number) => {
      child.stdin.write('emit\n'.repeat(count));
      for (let i = 0; i < count; i++) expect((await lines.next()).value).toBe('added');
    };
    await test.step('仅显示配对后的提醒，刷新和重开页面保持只读', async () => {
      await emit(1);
      const inbox = mobile.waitForResponse(response => response.url() === origin + devices + '/inbox');
      await refresh.click();
      const response = await inbox;
      expect(response.status()).toBe(200);
      expect(response.headers()['cache-control']).toContain('no-store');
      expect(await response.text()).not.toMatch(/PRIVATE|987\.65|BEFORE/);
      await expect(mobile.getByText('DEMO 策略提醒')).toBeVisible();
      await mobile.reload();
      await expect(mobile.getByText('DEMO 策略提醒')).toBeVisible();
      await expect(mobile.getByRole('main')).not.toContainText(/PRIVATE|987\.65|BEFORE/);
    });
    await test.step('翻页时插入新提醒，断网期间累积多页，恢复后不漏不重', async () => {
      const articles = mobile.getByRole('article');
      const older = mobile.getByRole('button', { name: '查看更早的提醒' });
      await emit(33);
      await refresh.click();
      await expect(articles).toHaveCount(30);
      await emit(1);
      await older.click();
      await expect(articles).toHaveCount(34);
      await refresh.click();
      await expect(articles).toHaveCount(35);
      await phone.setOffline(true);
      await expect(mobile.getByRole('alert')).toContainText('连接中断');
      await expect(articles).toHaveCount(0);
      await emit(31);
      const resume = mobile.waitForResponse(inboxUrl);
      await phone.setOffline(false);
      expect((await resume).status()).toBe(200);
      await expect(articles).toHaveCount(30);
      for (const total of [60, 66]) {
        await older.click();
        await expect(articles).toHaveCount(total);
      }
      await expect(older).toHaveCount(0);
    });
    const tablet = await other.newPage();
    await test.step('另一设备默认只显示新提醒时间，管理员不能使用设备接口', async () => {
      const code = await issue('E2E-Private', false);
      await tablet.goto('/device');
      await tablet.getByRole('textbox').fill(code);
      await tablet.getByRole('button', { name: '配对设备' }).click();
      await expect(tablet.getByText('配对后还没有新提醒。')).toBeVisible();
      await emit(1);
      const read = tablet.waitForResponse(inboxUrl);
      await tablet.getByRole('button', { name: '刷新', exact: true }).click();
      const response = await read;
      expect(response.status()).toBe(200);
      expect(await response.text()).not.toMatch(/DEMO|PRIVATE|987\.65|BEFORE/);
      await expect(tablet.getByRole('article')).toHaveCount(1);
      await expect(tablet.getByRole('main')).not.toContainText('DEMO');
      expect((await admin.request.delete(devices + '/inbox/session')).status()).toBe(403);
    });
    await test.step('主动退出当前浏览器，拦截同浏览器其他标签的迟到结果，其他设备继续可用', async () => {
      const second = await phone.newPage();
      await second.goto('/device');
      await expect(second.getByRole('article')).toHaveCount(30);
      let ready!: () => void;
      let release!: () => void;
      const delayed = new Promise<void>(resolve => { ready = resolve; });
      const gate = new Promise<void>(resolve => { release = resolve; });
      await second.route(inboxUrl, async route => {
        const response = await route.fetch();
        expect(response.status()).toBe(200);
        ready();
        await gate;
        // Logout may already have cancelled this request.
        await route.fulfill({ response }).catch(() => {});
      }, { times: 1 });
      await second.getByRole('button', { name: '刷新', exact: true }).click();
      await delayed;
      try {
        await mobile.bringToFront();
        const left = mobile.waitForResponse(response =>
          response.request().method() === 'DELETE' && response.url() === inboxUrl + '/session');
        await mobile.getByRole('button', { name: '退出此设备' }).click();
        expect((await left).status()).toBe(200);
        await expect(mobile.getByRole('textbox')).toBeVisible();
        await expect(second.getByRole('article')).toHaveCount(0);
      } finally { release(); }
      await second.unrouteAll({ behavior: 'wait' });
      await expect(second.getByRole('main')).not.toContainText('DEMO');
      expect((await phone.cookies(inboxUrl)).some(c => c.name === '__Secure-aistock-inbox')).toBe(false);
      expect((await phone.request.get(inboxUrl)).status()).toBe(401);
      expect((await other.request.get(inboxUrl)).status()).toBe(200);
      await second.close();
      await section.getByRole('button', { name: '刷新设备' }).click();
      await expect(invite).toHaveCount(0);
      await expect(section.getByText('E2E-Mobile', { exact: true })).toHaveCount(0);
      await expect(section.getByText('E2E-Private', { exact: true })).toBeVisible();
    });
    await test.step('真实 PWA 注册、设备安装入口、离线重开与恢复后重新鉴权', async () => {
      const pwa = await context(375, { offline: false });
      const app = await pwa.newPage();
      await app.goto('/');
      const worker = origin + '/aistock-sw.js';
      await expect.poll(() => app.evaluate(async () => {
        const registration = await navigator.serviceWorker.getRegistration();
        return [isSecureContext, registration?.scope, registration?.active?.scriptURL, registration?.active?.state];
      }), { timeout: 15000 }).toEqual([true, origin + '/', worker, 'activated']);
      const cdp = await pwa.newCDPSession(app);
      const checkManifest = async (path: string, file: string) => {
        const manifest = await cdp.send('Page.getAppManifest');
        expect(manifest.url).toBe(origin + '/' + file);
        expect(manifest.errors).toEqual([]);
        expect(JSON.parse(manifest.data!)).toMatchObject({
          id: path, start_url: path, scope: path, display: 'standalone',
        });
        const { installabilityErrors } = await cdp.send('Page.getInstallabilityErrors');
        const blockers = installabilityErrors.map(error => error.errorId);
        console.log('Chrome PWA installability', path, JSON.stringify(blockers));
        expect(blockers).toEqual([]);
      };
      await checkManifest('/', 'manifest.webmanifest');
      await app.goto('/device');
      await expect(app.getByRole('textbox')).toBeVisible();
      await checkManifest('/device', 'device.webmanifest');
      await cdp.detach();
      expect(await app.evaluate(() => navigator.serviceWorker.controller?.scriptURL)).toBe(worker);
      const code = await issue('E2E-PWA');
      await app.getByRole('textbox').fill(code);
      const redemption = app.waitForResponse(origin + devices + '/redeem');
      await app.getByRole('button', { name: '配对设备' }).click();
      expect((await redemption).fromServiceWorker()).toBe(false);
      expect((await redemption).headers()['cache-control']).toContain('no-store');
      await expect(app.getByRole('button', { name: '安装提醒收件箱' })).toBeVisible();
      // Only this disposable Chrome profile and random HTTPS loopback origin.
      await pwa.grantPermissions(['notifications'], { origin });
      const notices = () => app.evaluate(async () => {
        const registration = await navigator.serviceWorker.ready;
        return (await registration.getNotifications()).map(n => ({
          title: n.title, body: n.body, data: n.data, tag: n.tag, silent: n.silent,
        }));
      });
      expect(await notices()).toEqual([]);
      await app.getByRole('button', { name: '开启本页通知' }).click();
      await expect(app.getByRole('button', { name: '关闭本页通知' })).toBeVisible();
      expect(await notices()).toEqual([]);
      await emit(1);
      const read = app.waitForResponse(inboxUrl);
      await app.getByRole('button', { name: '刷新', exact: true }).click();
      expect((await read).fromServiceWorker()).toBe(false);
      expect((await read).headers()['cache-control']).toContain('no-store');
      await expect(app.getByText('DEMO 策略提醒')).toBeVisible();
      await expect.poll(notices, { timeout: 10000 }).toEqual([{
        title: 'AI Stock · 新提醒', body: '打开只读收件箱查看。', data: null,
        tag: expect.stringMatching(/^aistock-inbox-[a-f0-9-]{36}$/), silent: true,
      }]);
      const delivered = await notices();
      await app.getByRole('button', { name: '刷新', exact: true }).click();
      await expect(app.getByRole('button', { name: '刷新', exact: true })).toBeEnabled();
      expect(await notices()).toEqual(delivered);
      await app.getByRole('button', { name: '关闭本页通知' }).click();
      await expect.poll(notices).toEqual([]);
      console.log('Browser notice verified: single silent notification, generic content, cleared on opt-out.');
      const noticeUrl = inboxUrl + '?notice=true';
      const cover = await prepareRealTabSwitch(pwa, app);
      await app.getByRole('button', { name: '开启本页通知' }).click();
      const background = app.getByRole('checkbox', { name: '标签页在后台时也提醒' });
      await expect(background).not.toBeChecked();
      const backgroundReads: string[] = [];
      app.on('request', request => {
        if (request.url().startsWith(inboxUrl)) backgroundReads.push(request.url());
      });
      // Foreground-only consent must not silently opt in to hidden reads.
      await cover.bringToFront();
      await expectTabSwitch(cover, app);
      await expect(app.locator('article')).toHaveCount(0);
      expect(backgroundReads).toEqual([]);
      await Promise.all([app.waitForResponse(inboxUrl), app.bringToFront()]);
      await expectTabSwitch(app, cover);
      await app.getByRole('button', { name: '开启本页通知' }).click();
      await expect(background).not.toBeChecked();
      // The second read validates the grant before rendering the foreground list.
      expect(backgroundReads).toEqual([inboxUrl, noticeUrl]);
      backgroundReads.length = 0;
      await background.check();
      const [first] = await Promise.all([app.waitForResponse(noticeUrl), cover.bringToFront()]);
      await expectTabSwitch(cover, app);
      await expect(app.locator('article')).toHaveCount(0);
      await expect(app.locator('main')).not.toContainText(/DEMO|PRIVATE|987\.65/);
      expect(first.status()).toBe(200);
      expect(first.headers()['cache-control']).toContain('no-store');
      expect(first.fromServiceWorker()).toBe(false);
      expect(await first.json()).toEqual({
        cursor: 1, expires_at: expect.any(String), valid_until: expect.any(String),
      });
      expect(await notices()).toEqual([]);
      await emit(1);
      // Wait for an actual background timer. Do not simulate visibility or
      // advance the browser clock. A positive cursor requires a second GET.
      await expect.poll(notices, { timeout: 85_000, intervals: [1000] }).toEqual([{
        ...delivered[0], tag: expect.stringMatching(/^aistock-inbox-[a-f0-9-]{36}$/),
      }]);
      await expectTabSwitch(cover, app);
      expect(backgroundReads).toEqual([noticeUrl, noticeUrl, noticeUrl]);
      await expect(app.locator('article')).toHaveCount(0);
      // Dismiss rather than relying on a repeated tag to mask duplicates.
      await app.evaluate(async () => {
        const registration = await navigator.serviceWorker.ready;
        (await registration.getNotifications()).forEach(n => n.close());
      });
      await expect.poll(notices).toEqual([]);
      const resumed = app.waitForResponse(inboxUrl);
      await app.bringToFront();
      expect((await resumed).status()).toBe(200);
      await expectTabSwitch(app, cover);
      await expect(app.locator('article')).toHaveCount(2);
      await expect(background).toBeChecked();
      expect(backgroundReads).toEqual([noticeUrl, noticeUrl, noticeUrl, inboxUrl, noticeUrl]);
      expect(await notices()).toEqual([]);
      console.log((visibleBlur ? 'Visible unfocused' : 'Hidden') + ' Chrome tab verified: real timer, three status-only GETs, one generic notice, no replay on return.');
      await test.step('同一浏览器只允许一页发出通知，关闭后可由另一页接手', async () => {
        const enable = (page: Page) => page.getByRole('button', { name: '开启本页通知' });
        const disable = (page: Page) => page.getByRole('button', { name: '关闭本页通知' });
        await cover.bringToFront();
        await expectTabSwitch(cover, app);
        await cover.goto('/device');
        await expect(cover.locator('article')).toHaveCount(2);
        await enable(cover).click();
        await expect(cover.getByText(/另一标签页已开启通知/)).toBeVisible();
        await expect(disable(cover)).toHaveCount(0);
        await expect(cover.getByRole('checkbox')).toHaveCount(0);
        await app.bringToFront();
        await expectTabSwitch(app, cover);
        await expect(background).toBeChecked();
        await disable(app).click();
        await expect(enable(app)).toBeEnabled();
        await cover.bringToFront();
        await expectTabSwitch(cover, app);
        await enable(cover).click();
        await expect(disable(cover)).toBeVisible();
        await expect(cover.getByRole('checkbox', { name: '标签页在后台时也提醒' })).not.toBeChecked();
        await cover.close();
        await app.bringToFront();
        await enable(app).click();
        await expect(disable(app)).toBeVisible();
        await expect(background).not.toBeChecked();
        expect(await notices()).toEqual([]);
        console.log('Notice ownership: second tab blocked, opt-out and tab close released ownership, no replay.');
      });
      expect(await app.evaluate(async invite => {
        const stored = JSON.stringify([localStorage, sessionStorage]);
        return !stored.includes(invite) && !/DEMO|PRIVATE|987\.65|__Secure-aistock-inbox/.test(stored)
          && !(await caches.keys()).length;
      }, code)).toBe(true);
      await pwa.setOffline(true);
      await expect(app.getByRole('article')).toHaveCount(0);
      await expect.poll(notices).toEqual([]);
      await pwa.clearPermissions();
      expect(await app.evaluate(url => fetch(url).then(() => false, () => true), inboxUrl)).toBe(true);
      await pwa.close();
      const network = { offline: true };
      const restarted = await context(375, network);
      await restarted.setExtraHTTPHeaders({ 'x-aistock-fixture': 'hold' });
      const reopened = await restarted.newPage();
      expect(await reopened.evaluate(() => navigator.onLine)).toBe(false);
      const home = await reopened.goto('/');
      expect(home?.fromServiceWorker()).toBe(true);
      expect(home?.status()).toBe(503);
      await expect(reopened.getByRole('link', { name: /重新连接/ })).toHaveAttribute('href', '/');
      const offline = await reopened.goto('/device?test=DISCARD_ME');
      expect(offline?.fromServiceWorker()).toBe(true);
      expect(offline?.status()).toBe(503);
      expect(offline?.headers()['cache-control']).toBe('no-store');
      expect(offline?.headers()['referrer-policy']).toBe('no-referrer');
      expect(offline?.headers()['content-security-policy']).toContain("default-src 'none'");
      const pageSource = await reopened.content();
      expect(pageSource.includes(code)).toBe(false);
      await expect(reopened.getByRole('heading')).toHaveText('暂时无法连接服务');
      await expect(reopened.getByRole('article')).toHaveCount(0);
      expect(/DEMO|PRIVATE|987\.65|DISCARD_ME/.test(pageSource)).toBe(false);
      expect(await reopened.evaluate(() => caches.keys())).toEqual([]);
      const retry = reopened.getByRole('link', { name: /重新连接/ });
      await expect(retry).toHaveAttribute('href', '/device');
      network.offline = false;
      await restarted.setOffline(false);
      const fresh = reopened.waitForResponse(inboxUrl);
      await retry.click();
      expect((await fresh).status()).toBe(200);
      expect((await fresh).fromServiceWorker()).toBe(false);
      await expect(reopened).toHaveURL(origin + '/device');
      await expect(reopened.getByText('DEMO 策略提醒')).toHaveCount(2);
      await expect(reopened.getByRole('button', { name: '开启本页通知' })).toBeVisible();
      await reopened.getByRole('button', { name: '退出此设备' }).click();
      await expect(reopened.getByRole('textbox')).toBeVisible();
      const delayedCode = await issue('E2E-Delayed');
      await reopened.getByRole('textbox').fill(delayedCode);
      await reopened.getByRole('button', { name: '配对设备' }).click();
      await expect(reopened.getByText('配对后还没有新提醒。')).toBeVisible();
      const delayedDevice = (await (await admin.request.get(devices)).json())
        .find((item: { name: string }) => item.name === 'E2E-Delayed');
      expect(delayedDevice.paired).toBe(true);
      const covering = await prepareRealTabSwitch(restarted, reopened);
      await restarted.grantPermissions(['notifications'], { origin });
      await reopened.getByRole('button', { name: '开启本页通知' }).click();
      await reopened.getByRole('checkbox', { name: '标签页在后台时也提醒' }).check();
      await emit(1);
      child.stdin.write('hold-notice\n');
      expect((await lines.next()).value).toBe('armed');
      // A second device's simultaneous poll must not consume the delay.
      expect((await other.request.get(noticeUrl, { timeout: 4000 })).status()).toBe(200);
      const awayAt = Date.now();
      await covering.bringToFront();
      let receipts;
      try {
        await expectTabSwitch(covering, reopened);
        expect((await lines.next()).value).toBe('held 200');
        expect((await admin.request.delete(devices + '/' + delayedDevice.id)).status()).toBe(200);
        receipts = Promise.all([
          reopened.waitForResponse(r => r.url() === noticeUrl && r.status() === 200, { timeout: 12_000 })
            .then(async stale => {
              expect((await stale.json()).cursor).toBe(1);
              console.log(`Targeted hold: concurrent device unaffected, delayed cursor 1 returned after ${Date.now() - awayAt} ms.`);
            }),
          reopened.waitForResponse(r => r.url() === noticeUrl && r.status() === 401, { timeout: 12_000 }),
        ]);
      } finally { child.stdin.write('release-notice\n'); }
      const [, refused] = await receipts;
      expect(refused.headers()['cache-control']).toContain('no-store');
      expect(await reopened.evaluate(async () => (await (await navigator.serviceWorker.ready).getNotifications()).length)).toBe(0);
      await reopened.bringToFront();
      await expectTabSwitch(reopened, covering);
      await expect(reopened.getByRole('textbox')).toBeVisible();
      await expect(reopened.getByRole('article')).toHaveCount(0);
      console.log('Revoked ' + (visibleBlur ? 'unfocused' : 'hidden') + ' device: delayed positive 200 superseded by authenticated 401, zero notifications.');
      await test.step('切回前台时暂扣真实摘要，主机撤销后不得显示或发出提醒', async () => {
        const resumeCode = await issue('E2E-Resume');
        await reopened.bringToFront();
        await expectTabSwitch(reopened, covering);
        await reopened.getByRole('textbox').fill(resumeCode);
        await reopened.getByRole('button', { name: '配对设备' }).click();
        await expect(reopened.getByText('配对后还没有新提醒。')).toBeVisible();
        const paired = (await (await admin.request.get(devices)).json())
          .find((item: { name: string }) => item.name === 'E2E-Resume');
        expect(paired.paired).toBe(true);
        await reopened.getByRole('button', { name: '开启本页通知' }).click();
        await reopened.getByRole('checkbox', { name: '标签页在后台时也提醒' }).check();
        const [empty] = await Promise.all([reopened.waitForResponse(noticeUrl), covering.bringToFront()]);
        await expectTabSwitch(covering, reopened);
        expect((await empty.json()).cursor).toBe(0);
        await emit(1);
        // Observe transient inserts, not only the final state after the 401.
        const leaked = await reopened.evaluateHandle(() => {
          let seen = false;
          const observer = new MutationObserver(records => {
            for (const change of records) for (const node of change.addedNodes) {
              if (node.textContent?.includes('DEMO') || (node instanceof Element &&
                  (node.matches('article') || node.querySelector('article')))) seen = true;
            }
          });
          observer.observe(document.body, { childList: true, subtree: true });
          return () => { observer.disconnect(); return seen; };
        });
        child.stdin.write('hold-inbox\n');
        expect((await lines.next()).value).toBe('armed');
        const results = Promise.all([
          reopened.waitForResponse(r => r.url() === inboxUrl && r.status() === 200, { timeout: 12_000 }),
          reopened.waitForResponse(r => r.url() === noticeUrl && r.status() === 401, { timeout: 12_000 }),
        ]);
        try {
          await reopened.bringToFront();
          await expectTabSwitch(reopened, covering);
          expect((await lines.next()).value).toBe('held 200');
          expect((await admin.request.delete(devices + '/' + paired.id)).status()).toBe(200);
        } finally { child.stdin.write('release-inbox\n'); }
        const [summary, denied] = await results;
        expect((await summary.json()).items[0].symbol).toBe('DEMO');
        expect(denied.headers()['cache-control']).toContain('no-store');
        await expect(reopened.getByRole('textbox')).toBeVisible();
        await expect(reopened.getByRole('article')).toHaveCount(0);
        expect(await leaked.evaluate(check => check())).toBe(false);
        await leaked.dispose();
        expect(await reopened.evaluate(async () => (await (await navigator.serviceWorker.ready).getNotifications()).length)).toBe(0);
        console.log('Foreground resume: real delayed summary 200, host revoke, status 401, no transient rows or notifications.');
      });
      await restarted.clearPermissions();
      if (!headless) await test.step('首次浏览器通知授权使标签页失焦，切回后重新鉴权再开启本页通知', async () => {
        const promptCode = await issue('E2E-Prompt');
        await reopened.bringToFront();
        await expectTabSwitch(reopened, covering);
        expect(await reopened.evaluate(() => Notification.permission)).toBe('default');
        await reopened.getByRole('textbox').fill(promptCode);
        await reopened.getByRole('button', { name: '配对设备' }).click();
        await expect(reopened.getByText('配对后还没有新提醒。')).toBeVisible();
        await emit(1);
        const refresh = reopened.getByRole('button', { name: '刷新', exact: true });
        await refresh.click();
        await expect(reopened.getByText('DEMO 策略提醒')).toHaveCount(1);
        const reads: string[] = [];
        reopened.on('request', request => {
          if (request.url().startsWith(inboxUrl)) reads.push(request.url());
        });
        const countNotices = () => reopened.evaluate(async () =>
          (await (await navigator.serviceWorker.ready).getNotifications()).length);
        // Exercise Chrome's native request *before* overriding permission in
        // the disposable context. Never change system or profile preferences.
        await reopened.getByRole('button', { name: '开启本页通知' }).click();
        await expect.poll(() => reopened.evaluate(() => [
          document.visibilityState, document.hasFocus(), Notification.permission,
        ])).toEqual(['visible', false, 'default']);
        await expect(reopened.getByRole('article')).toHaveCount(0);
        await expect(reopened.getByRole('main')).not.toContainText('DEMO');
        await emit(1);
        expect(reads).toEqual([]);
        expect(await countNotices()).toBe(0);
        await restarted.grantPermissions(['notifications'], { origin });
        if (!await reopened.evaluate(() => document.hasFocus())) await reopened.keyboard.press('Escape');
        await expectTabSwitch(reopened, covering);
        await expect(reopened.getByRole('button', { name: '关闭本页通知' })).toBeVisible();
        const optIn = reopened.getByRole('checkbox', { name: '标签页在后台时也提醒' });
        await expect(optIn).toBeVisible();
        await expect(optIn).not.toBeChecked();
        await expect(reopened.getByRole('article')).toHaveCount(2);
        expect(reads).toEqual([inboxUrl, noticeUrl]);
        expect(await countNotices()).toBe(0);
        await emit(1);
        await refresh.click();
        await expect.poll(countNotices).toBe(1);
        await reopened.getByRole('button', { name: '退出此设备' }).click();
        await expect(reopened.getByRole('textbox')).toBeVisible();
        await expect.poll(countNotices).toBe(0);
        await restarted.clearPermissions();
        console.log('Native notification request blurred the visible inbox. Zero reads until refocus, verified grant, no backlog, one new notice, background off.');
      });
      await restarted.close();
      const [updated] = await Promise.all([
        owner.waitForResponse(response => response.url() === origin + devices && response.request().method() === 'GET'),
        section.getByRole('button', { name: '刷新设备' }).click(),
      ]);
      expect(updated.status()).toBe(200);
      await expect(section.getByText('E2E-PWA', { exact: true })).toHaveCount(0);
      await expect(section.getByText('E2E-Delayed', { exact: true })).toHaveCount(0);
      await expect(section.getByText('E2E-Resume', { exact: true })).toHaveCount(0);
      await expect(section.getByText('E2E-Prompt', { exact: true })).toHaveCount(0);
      await expect(section.getByText('E2E-Private', { exact: true })).toBeVisible();
      await expect(section.getByRole('button', { name: '撤销', exact: true })).toHaveCount(1);
      console.log('PWA verified: SW controlled /device, offline browser restart 503, no private cache, online reauthorization.');
    });
    await test.step('主机撤销离线设备，恢复后收到 401，管理员退出时新配对码和已配设备失效', async () => {
      await other.setOffline(true);
      await expect(tablet.getByRole('article')).toHaveCount(0);
      const [result] = await Promise.all([
        owner.waitForResponse(response =>
          response.request().method() === 'DELETE' && response.url().startsWith(origin + devices + '/')),
        section.getByRole('button', { name: '撤销', exact: true }).click(),
      ]);
      expect(result.status()).toBe(200);
      expect(await result.json()).toEqual({ revoked: true });
      await expect(section.getByText('E2E-Private', { exact: true })).toHaveCount(0);
      // A transport error also clears the UI. Verify the server rejected this session.
      const rejected = tablet.waitForResponse(inboxUrl);
      await other.setOffline(false);
      expect((await rejected).status()).toBe(401);
      await expect(tablet.getByRole('textbox')).toBeVisible();
      await expect(tablet.getByRole('main').getByRole('alert')).toHaveCount(0);
      await expect(tablet.getByRole('article')).toHaveCount(0);
      const code = await issue('E2E-Repaired');
      await tablet.getByRole('textbox').fill(code);
      await tablet.getByRole('button', { name: '配对设备' }).click();
      await expect(tablet.getByText('配对后还没有新提醒。')).toBeVisible();
      const pending = await issue('E2E-Pending');
      expect((await admin.request.post(auth + 'logout', { maxRedirects: 0 })).status()).toBe(204);
      expect((await other.request.get(inboxUrl)).status()).toBe(401);
      await signIn();
      expect(await (await admin.request.get(devices, { maxRedirects: 0 })).json()).toEqual([]);
      await rejectReplay(pending);
    });
  } finally {
    // Closing the fixture also removes its temporary Chrome user profile.
    await Promise.allSettled(contexts.map(client => client.close()));
    child.stdin.end();
    const timer = setTimeout(() => child.kill('SIGTERM'), 5000);
    await exit;
    clearTimeout(timer);
  }
});
