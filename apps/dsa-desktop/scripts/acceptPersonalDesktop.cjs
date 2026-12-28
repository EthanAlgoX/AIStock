// macOS: node apps/dsa-desktop/scripts/acceptPersonalDesktop.cjs
// DSA_ELECTRON may point to a separately installed Electron executable.
// DSA_DESKTOP_CALENDAR_DEPS reuses an earlier isolated calendar dependency
// directory for an offline run with no package installation.
// The harness chooses the native dialog responses and emits macOS activation.
// Both user interfaces share the real desktop backend and disposable SQLite DB.
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { randomUUID } = require('node:crypto');
const { once } = require('node:events');
const fs = require('node:fs');
const net = require('node:net');
const path = require('node:path');

function isolatedRoot(directory) {
  const root = fs.realpathSync(directory);
  assert.match(root, /^\/(?:private\/)?tmp\/aistock-agent-e2e\.[\w-]+$/);
  assert.equal(fs.statSync(root).mode & 0o077, 0);
  return root;
}

// This branch runs only inside the fresh Electron process and temporary copy.
function bootstrap() {
  const root = isolatedRoot(__dirname);
  const { app, dialog, session } = require('electron');
  const profile = path.join(root, 'profile');
  app.setPath('userData', profile);
  app.setPath('sessionData', profile);
  app.setPath('logs', path.join(root, 'logs'));
  // Keep the desktop update probe and renderer off external networks.
  require('node:https').request = () => { throw new Error('Offline acceptance'); };
  dialog.showErrorBox = (title, message) => {
    assert.equal(title, 'AIStock 后台服务不可用');
    assert.match(message, /无法恢复本机后台服务/);
    fs.appendFileSync(path.join(root, 'recovery-errors.log'), 'failed\n');
  };
  app.whenReady().then(() => {
    session.defaultSession.webRequest.onBeforeRequest(({ url }, done) => {
      const { protocol, hostname } = new URL(url);
      done({ cancel: !['file:', 'data:', 'blob:', 'about:'].includes(protocol) &&
        !(protocol === 'http:' && hostname === '127.0.0.1') });
    });
  });
  dialog.showMessageBox = async (...args) => {
    const { buttons } = args.at(-1);
    const choice = buttons.length === 3 ? 0 : 1;
    assert.match(buttons[choice], /^(后台运行|最小化|停止并退出)$/);
    fs.appendFileSync(path.join(root, 'dialogs.log'), buttons[choice] + '\n');
    return { response: choice };
  };
  app.desktopTest = require('./project/apps/dsa-desktop/main.js');
}

async function backgroundState(desktop) {
  return desktop.evaluate(({ app, BrowserWindow }) => {
    const [win] = BrowserWindow.getAllWindows();
    return {
      backend: app.desktopTest.__getBackendProcessForTest()?.pid,
      window: win.id, hidden: !win.isVisible() || win.isMinimized(),
    };
  });
}

async function readyWindow(desktop) {
  const page = await desktop.firstWindow({ timeout: 30_000 });
  const local = /^http:\/\/127\.0\.0\.1:8\d{3}\//;
  await page.waitForURL(url => local.test(url.href) ||
    (url.protocol === 'file:' && url.searchParams.has('error')), { timeout: 90_000 });
  assert.match(page.url(), local, 'Desktop backend failed to start. See profile/logs/desktop.log.');
  return page;
}

// Hold the first free desktop candidate in a separate process from Electron.
// Do not connect to or stop any existing listener on the host.
async function reserveFirstCandidate() {
  const server = net.createServer(socket => socket.destroy());
  for (let port = 8000; port < 8100; port++) {
    try {
      server.listen(port, '127.0.0.1');
      await once(server, 'listening');
      return server;
    } catch (error) {
      if (error.code !== 'EADDRINUSE') throw error;
    }
  }
  throw new Error('Two available desktop ports are required.');
}

function prepareCopy(repo, python) {
  if (!process.env.DSA_DESKTOP_CALENDAR_DEPS) {
    const preflight = execFileSync(python, ['-I', '-B', 'scripts/accept_personal_agent.py', '--preflight'],
      { cwd: repo, encoding: 'utf8', timeout: 600_000 });
    const root = isolatedRoot(preflight.match(/^本次验收目录 (.+)$/m)?.[1] || '');
    assert.equal(JSON.parse(fs.readFileSync(path.join(root, 'status.json'), 'utf8')).preflight, 'passed');
    return root;
  }
  const deps = fs.realpathSync(process.env.DSA_DESKTOP_CALENDAR_DEPS);
  assert.equal(deps, path.join(isolatedRoot(path.dirname(deps)), 'deps'));
  assert.ok(fs.existsSync(path.join(deps, 'exchange_calendars/__init__.py')));
  assert.ok(!fs.existsSync(path.join(deps, 'sitecustomize.py')));
  const root = isolatedRoot(fs.mkdtempSync('/tmp/aistock-agent-e2e.'));
  for (const name of ['home', 'tmp']) fs.mkdirSync(path.join(root, name));
  const env = { HOME: path.join(root, 'home'), TMPDIR: path.join(root, 'tmp'), PATH: process.env.PATH };
  execFileSync(python, ['-I', '-B', '-c', [
    'from pathlib import Path',
    'import sys',
    'sys.path.insert(0, str(Path.cwd()))',
    'from scripts.accept_personal_agent import snapshot',
    'snapshot(Path(sys.argv[1]), 0)',
  ].join('\n'), root], { cwd: repo, env, timeout: 90_000 });
  fs.cpSync(deps, path.join(root, 'deps'), { recursive: true });
  const web = path.join(root, 'web');
  fs.symlinkSync(path.join(repo, 'apps/dsa-web/node_modules'), path.join(web, 'node_modules'), 'dir');
  execFileSync(process.execPath, ['node_modules/vite/bin/vite.js', 'build', '--outDir', path.join(root, 'project/static')],
    { cwd: web, env, timeout: 180_000 });
  return root;
}

async function crashOwnedChild(desktop, profile, expectedPid) {
  await desktop.evaluate(async ({ app }, { expectedPid, profile }) => {
    const child = app.desktopTest.__getBackendProcessForTest();
    if (app.desktopTest.resolveAppDir() !== profile || !child || child.pid !== expectedPid
      || child.exitCode !== null || child.signalCode || child.killed) throw Error('Not the owned test process');
    await new Promise((resolve, reject) => {
      child.once('exit', resolve);
      if (!child.kill('SIGKILL')) reject(Error('Unable to interrupt the test child'));
    });
  }, { expectedPid, profile });
}

async function pauseTestChild(desktop, root, expectedPid, paused) {
  await desktop.evaluate(({ app }, { root, expectedPid, paused }) => {
    const child = app.desktopTest.__getBackendProcessForTest();
    if (app.desktopTest.resolveAppDir() !== root + '/profile' || !child || child.pid !== expectedPid
      || !child.spawnargs.includes(root + '/project/main.py') || child.exitCode !== null || child.signalCode) {
      throw Error('Refusing to signal anything except the isolated Python test child');
    }
    if (!child.kill(paused ? 'SIGSTOP' : 'SIGCONT')) throw Error('Cannot change test child state');
  }, { root, expectedPid, paused });
}

async function run() {
  process.umask(0o077);
  const source = path.resolve(__dirname, '..');
  const repo = path.resolve(source, '../..');
  const electron = process.env.DSA_ELECTRON || require('electron');
  fs.accessSync(electron, fs.constants.X_OK);
  const python = process.env.DSA_PYTHON ||
    (fs.existsSync('/opt/anaconda3/bin/python3') ? '/opt/anaconda3/bin/python3' : 'python3');
  const root = prepareCopy(repo, python);
  console.log('Isolated Electron acceptance', root);
  const file = name => path.join(root, name);
  const { _electron, chromium } = require(file('web/node_modules/playwright'));
  const { expect } = require(file('web/node_modules/@playwright/test'));
  const dest = file('project/apps/dsa-desktop');
  fs.mkdirSync(dest, { recursive: true });
  for (const name of ['main.js', 'preload.js', 'lifecycle.js', 'package.json', 'renderer']) {
    fs.cpSync(path.join(source, name), path.join(dest, name), { recursive: true });
  }
  for (const name of ['profile', 'logs']) fs.mkdirSync(file(name));
  fs.writeFileSync(file('profile/.env'), '', { flag: 'wx' });
  fs.copyFileSync(__filename, file('bootstrap.cjs'));
  // The backend must never contact a remote quote, provider or delivery service.
  fs.writeFileSync(file('deps/sitecustomize.py'), [
    'import sys',
    'def only_local(event, args):',
    '    if event in ("subprocess.Popen", "os.system", "os.posix_spawn", "os.exec"):',
    '        raise PermissionError("No subprocesses in the disposable desktop backend")',
    '    if event in ("socket.connect", "socket.getaddrinfo"):',
    '        addr = args[1] if event == "socket.connect" else args[0]',
    '        host = addr[0] if isinstance(addr, tuple) else addr',
    '        if host not in ("127.0.0.1", "::1", "localhost", None):',
    '            raise PermissionError("Offline desktop acceptance")',
    'sys.addaudithook(only_local)',
  ].join('\n'), { flag: 'wx' });
  const env = {
    HOME: file('home'), TMPDIR: file('tmp'), PATH: process.env.PATH, LANG: 'en_US.UTF-8',
    DSA_PYTHON: python, PYTHONPATH: file('deps'), PYTHONNOUSERSITE: '1', PYTHONDONTWRITEBYTECODE: '1',
    LITELLM_LOCAL_MODEL_COST_MAP: 'True', STOCK_INDEX_REMOTE_UPDATE_ENABLED: 'false',
    ADMIN_ACCESS_MODE: 'local', WEBUI_HOST: '127.0.0.1', WEBUI_AUTO_BUILD: 'false',
    SCHEDULE_ENABLED: 'false', AGENT_EVENT_MONITOR_ENABLED: 'false', STOCK_LIST: '600519',
  };
  const launch = () => _electron.launch({ executablePath: electron, cwd: root, env, timeout: 45_000,
    args: ['--user-data-dir=' + file('profile'), file('bootstrap.cjs')] });
  const result = { passed: false, nativeDialogResponses: 'automated' };
  const record = () => fs.writeFileSync(file('desktop.json'), JSON.stringify(result, null, 2) + '\n');
  const stop = async (app, origin) => {
    await app.close();
    if (origin) {
      await assert.rejects(fetch(origin + '/api/health', { redirect: 'error', signal: AbortSignal.timeout(3000) }),
        error => error.cause?.code === 'ECONNREFUSED');
    }
  };
  record();
  const occupied = await reserveFirstCandidate();
  let desktop;
  let chrome;
  let origin;
  let blocker;
  try {
    desktop = await launch();
    let page = await readyWindow(desktop);
    origin = new URL(page.url()).origin;
    result.occupiedPort = occupied.address().port;
    result.port = Number(new URL(origin).port);
    assert.notEqual(result.port, result.occupiedPort);
    result.electron = await desktop.evaluate(() => process.versions.electron);
    assert.equal(await desktop.evaluate(({ app }) => app.desktopTest.resolveAppDir()), file('profile'));
    assert.ok(fs.existsSync(file('profile/data/stock_analysis.db')));
    const initial = await backgroundState(desktop);
    assert.ok(initial.backend > 0 && !initial.hidden);
    const proof = randomUUID();
    const challenge = '/' + randomUUID() + '.txt';
    fs.writeFileSync(file('project/static' + challenge), proof, { flag: 'wx' });
    const get = async route => {
      const response = await page.request.get(origin + route, { maxRedirects: 0 });
      assert.equal(response.status(), 200);
      return response;
    };
    try {
      assert.equal(await (await get(challenge)).text(), proof);
    } finally {
      fs.unlinkSync(file('project/static' + challenge));
    }
    const launchId = async () => {
      const marker = (await get('/api/health')).headers()['x-dsa-desktop-health'];
      assert.match(marker, /^[0-9a-f]{32}$/);
      return marker;
    };
    const initialMarker = await launchId();
    assert.equal((await get('/health')).headers()['x-dsa-desktop-health'], undefined);
    expect(await (await get('/api/v1/auth/status')).json()).toMatchObject({ deploymentMode: 'local' });
    expect(await (await get('/api/v1/alerts/status')).json()).toMatchObject({
      enabled: false, configured_channels: [], channels: [],
    });
    const accounts = '/api/v1/portfolio/accounts';
    const response = await page.request.post(origin + accounts, {
      data: { name: 'Desktop-' + randomUUID().slice(0, 8), market: 'cn' }, maxRedirects: 0,
    });
    assert.ok(response.ok());
    const { id } = await response.json();
    const brief = async () => (await get(accounts + '/' + id + '/daily-brief')).json();
    const panel = async client => {
      await client.addInitScript(() => localStorage.setItem('dsa.uiLanguage', 'zh'));
      await client.goto(origin + '/portfolio');
      await client.getByRole('button', { name: '账户日报与一句话记账' }).click();
      const section = client.getByRole('region', { name: '账户日报', exact: true });
      await section.getByRole('combobox', { name: '账户' }).selectOption(String(id));
      return section;
    };
    const ledger = await panel(page);
    await ledger.getByLabel('成交描述').fill('2026-01-06 买入 600519 10 股 成交价 120 元');
    await ledger.getByRole('button', { name: '预览草稿' }).click();
    const confirm = ledger.getByRole('button', { name: '确认记入账本' });
    await expect(confirm).toBeVisible();
    assert.deepEqual((await brief()).current.positions, []);
    await confirm.click();
    await expect(ledger.getByText('10 股', { exact: true })).toBeVisible();
    result.draftConfirmed = true;
    await desktop.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close());
    const hidden = { ...initial, hidden: true };
    await expect.poll(() => backgroundState(desktop)).toEqual(hidden);
    result.inBackground = true;
    console.log('Electron window in background. Starting Chrome against the same backend.');
    chrome = await chromium.launch({ channel: 'chrome', headless: false, env });
    result.chrome = chrome.version();
    const second = await chrome.newPage({ locale: 'zh-CN', serviceWorkers: 'block' });
    await second.route('**/*', route => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort());
    const web = await panel(second);
    await expect(web.getByText('10 股', { exact: true })).toBeVisible();
    assert.equal((await brief()).latest, null);
    await web.getByRole('checkbox', { name: '每天保存日报' }).check();
    await expect(web.getByRole('checkbox', { name: '通过报告渠道推送覆盖统计' })).not.toBeChecked();
    await web.locator('input[type=time]').fill('00:00');
    await web.getByRole('button', { name: '保存日报计划' }).click();
    await expect.poll(async () => (await brief()).latest, { timeout: 75_000 }).toMatchObject({
      delivery: 'saved', report: { account_id: id, totals: { CNY: { cost: 1200 } },
        positions: [{ symbol: '600519', quantity: 10, avg_cost: 120 }] },
    });
    assert.deepEqual(await backgroundState(desktop), hidden);
    const saved = (await brief()).latest;
    result.dailyBriefWhileHidden = true;
    await desktop.evaluate(({ app }) => { app.emit('activate'); });
    await expect.poll(() => backgroundState(desktop)).toEqual(initial);
    await ledger.getByRole('button', { name: '重读账本与缓存' }).click();
    const latest = ledger.locator('details').filter({ hasText: '最近保存' });
    await latest.locator('summary').click();
    await expect(latest).toContainText('仅站内保存');
    await expect(latest.getByText('10 股', { exact: true })).toBeVisible();
    await latest.evaluate(element => element.scrollIntoView({ block: 'center' }));
    await page.screenshot({ path: file('restored.png'), scale: 'css' });
    result.sameWindowAndBackend = true;
    // Interrupt only the disposable child. No signalled process is obtained
    // by searching the machine, looking up a port or trusting a PID file.
    await desktop.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].hide());
    await expect.poll(() => backgroundState(desktop)).toEqual(hidden);
    console.log('Testing unexpected exit of the owned hidden backend.');
    await crashOwnedChild(desktop, file('profile'), initial.backend);
    await page.waitForURL(url => url.protocol === 'file:' && url.searchParams.has('recovering'));
    await page.waitForURL(url => url.origin === origin && url.pathname === '/portfolio', { timeout: 90_000 });
    const replacement = await backgroundState(desktop);
    assert.ok(replacement.hidden && replacement.window === initial.window);
    assert.ok(replacement.backend > 0 && replacement.backend !== initial.backend);
    const replacementMarker = await launchId();
    assert.notEqual(replacementMarker, initialMarker);
    assert.deepEqual((await brief()).latest, saved);
    await web.getByRole('button', { name: '重读账本与缓存' }).click();
    await expect(web.locator('summary')).toContainText('仅站内保存');
    await expect(web.getByText('10 股', { exact: true }).first()).toBeVisible();
    await desktop.evaluate(({ app }) => { app.emit('activate'); });
    await expect.poll(() => backgroundState(desktop)).toEqual({ ...replacement, hidden: false });
    const restored = await panel(page);
    await expect(restored.locator('summary')).toContainText('仅站内保存');
    result.unexpectedExitRecovered = true;
    result.launchIdentityChanged = true;
    result.sameWindowAndOrigin = true;
    result.chromeReadAfterRecovery = true;
    record();

    console.log('Pausing only the replacement test backend while Electron is hidden.');
    await desktop.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].hide());
    const logText = () => fs.readFileSync(file('profile/logs/desktop.log'), 'utf8');
    const logStart = logText().length;
    await pauseTestChild(desktop, root, replacement.backend, true);
    try {
      await assert.rejects(second.request.get(origin + '/api/health', { timeout: 2000 }), /timeout/i);
      await expect.poll(() => logText().slice(logStart), { timeout: 30_000 }).toContain('health timeout (1/5)');
    } finally {
      await pauseTestChild(desktop, root, replacement.backend, false);
    }
    await expect.poll(() => logText().slice(logStart), { timeout: 30_000 })
      .toContain('health restored without restart');
    assert.equal(await launchId(), replacementMarker);
    assert.deepEqual(await backgroundState(desktop), replacement);
    result.briefPausePreservedBackend = true;
    console.log('Short pause cleared. Testing five consecutive real HTTP timeouts.');
    const beforePause = logText().length;
    const pauseStarted = Date.now();
    await pauseTestChild(desktop, root, replacement.backend, true);
    await page.waitForURL(url => url.protocol === 'file:' && url.searchParams.has('recovering'),
      { timeout: 140_000 });
    const stalledLog = logText().slice(beforePause);
    assert.equal(stalledLog.match(/health timeout/g)?.length, 5);
    assert.match(stalledLog, /health timeout \(5\/5\)/);
    result.stallDetectedMs = Date.now() - pauseStarted;
    await page.waitForURL(url => url.origin === origin && url.pathname === '/portfolio', { timeout: 100_000 });
    const afterPause = await backgroundState(desktop);
    assert.ok(afterPause.hidden && afterPause.window === initial.window);
    assert.ok(afterPause.backend > 0 && afterPause.backend !== replacement.backend);
    assert.notEqual(await launchId(), replacementMarker);
    assert.deepEqual((await brief()).latest, saved);
    const reread = await panel(second);
    await expect(reread.locator('summary')).toContainText('仅站内保存');
    await expect(reread.getByText('10 股', { exact: true }).first()).toBeVisible();
    await desktop.evaluate(({ app }) => { app.emit('activate'); });
    await expect.poll(() => backgroundState(desktop)).toEqual({ ...afterPause, hidden: false });
    const resumed = await panel(page);
    await expect(resumed.locator('summary')).toContainText('仅站内保存');
    await second.screenshot({ path: file('after-stall.png'), scale: 'css' });
    result.stallRecoveredMs = Date.now() - pauseStarted;
    result.chromeAndElectronReadAfterStall = true;
    record();
    await chrome.close();
    chrome = null;
    const exiting = desktop;
    desktop = null;
    await stop(exiting, origin);
    origin = null;
    result.backendStopped = true;
    record();

    // The second launch must reuse the saved report without recreating it.
    desktop = await launch();
    page = await readyWindow(desktop);
    origin = new URL(page.url()).origin;
    result.restartPort = Number(new URL(origin).port);
    assert.equal(result.restartPort, result.port);
    assert.ok(occupied.listening);
    const restarted = await backgroundState(desktop);
    assert.ok(restarted.backend > 0 && restarted.backend !== initial.backend && !restarted.hidden);
    assert.deepEqual((await brief()).latest, saved);
    const recovered = await panel(page);
    await expect(recovered.getByRole('checkbox', { name: '每天保存日报' })).toBeChecked();
    await expect(recovered.locator('summary')).toContainText('仅站内保存');
    result.restartPreservedReport = true;

    // A different listener occupies the just-released port. The desktop
    // must neither probe nor stop it, even after repeated retries and quit.
    const port = result.port;
    let probes = 0;
    blocker = net.createServer(socket => { probes++; socket.destroy(); });
    await crashOwnedChild(desktop, file('profile'), restarted.backend);
    origin = null;
    blocker.listen(port, '127.0.0.1');
    await once(blocker, 'listening');
    await page.waitForURL(url => url.protocol === 'file:' && url.searchParams.has('error'), { timeout: 30_000 });
    await expect(page.locator('#errorBox')).toContainText('无法恢复本机后台服务');
    await page.screenshot({ path: file('unavailable.png'), scale: 'css' });
    assert.equal(fs.readFileSync(file('recovery-errors.log'), 'utf8'), 'failed\n');
    const log = fs.readFileSync(file('profile/logs/desktop.log'), 'utf8');
    assert.equal(log.match(/\[backend\] recovery attempt \d+ failed/g)?.length, 3);
    const stopped = desktop;
    desktop = null;
    await stop(stopped, null);
    assert.ok(blocker.listening && occupied.listening);
    assert.equal(probes, 0);
    result.occupiedRecoveryAttempts = 3;
    result.unrelatedListenerUntouched = true;
  } finally {
    blocker?.close();
    occupied.close();
    record();
    try {
      await chrome?.close();
    } finally {
      if (desktop) await stop(desktop, origin);
    }
  }
  result.dialogChoices = fs.readFileSync(file('dialogs.log'), 'utf8').trim().split('\n');
  assert.match(result.dialogChoices[0], /^(后台运行|最小化)$/);
  assert.deepEqual(result.dialogChoices.slice(1), ['停止并退出']);
  result.passed = true;
  record();
  console.log(result);
}

if (process.versions.electron) bootstrap();
else run().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
