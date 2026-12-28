const assert = require('node:assert/strict');
const test = require('node:test');
const { EventEmitter, once } = require('node:events');
const { fork } = require('node:child_process');
const { createDesktopLifecycle, superviseBackend } = require('../lifecycle');

const settle = () => new Promise((resolve) => setImmediate(resolve));

function ownedChild() {
  const child = new EventEmitter();
  child.exitCode = child.signalCode = null;
  child.crash = () => {
    child.signalCode = 'SIGKILL';
    child.emit('exit', null, child.signalCode);
  };
  return child;
}

function heartbeat(t, overrides = {}) {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'], now: 100 });
  const run = { child: ownedChild(), calls: 0, restarts: 0, states: [], result: 'timeout' };
  run.monitor = superviseBackend({
    child: run.child, current: () => run.child, running: () => true,
    log() {}, status: state => run.states.push(state),
    probe: async () => run.result, delays: [1000],
    terminate: async (child, owned) => {
      assert.equal(child, run.child);
      assert.equal(owned(), true);
      run.calls++;
      child.crash();
    },
    restart: async () => { run.restarts++; run.child = ownedChild(); return run.child; },
    ...overrides,
  });
  run.check = async (count = 1) => {
    for (let i = 0; i < count; i++) {
      t.mock.timers.tick(15_000);
      await settle();
    }
  };
  return run;
}

test('a healthy reply or system sleep resets the timeout streak; only confirmed exit permits restart', async t => {
  const run = heartbeat(t);
  await run.check(4);
  run.result = 'healthy';
  await run.check();
  run.result = 'timeout';
  await run.check(4);
  t.mock.timers.tick(120_000);
  await settle();
  await run.check(3);
  assert.equal(run.calls, 0);
  await run.check();
  assert.equal(run.calls, 1);
  assert.equal(run.restarts, 0);
  assert.deepEqual(run.states, ['recovering']);
  t.mock.timers.tick(1000);
  await settle();
  assert.equal(run.restarts, 1);
  await run.check(5);
  assert.deepEqual(run.states, ['recovering', 'ready', 'unverified']);
  assert.equal(run.calls, 1, 'a healthy worker is never stopped when the retry budget is exhausted');
});

for (const result of ['mismatch', 'unreachable']) {
  test('no automatic termination for ' + result, async t => {
    const run = heartbeat(t);
    run.result = result;
    await run.check(7);
    assert.equal(run.calls, 0);
    assert.equal(run.restarts, 0);
    assert.deepEqual(run.states, ['unverified']);
  });
}

test('a termination request alone does not start a competing process', async t => {
  const run = heartbeat(t, { terminate: async () => {} });
  await run.check(7);
  assert.deepEqual(run.states, ['recovering', 'unverified']);
  assert.equal(run.restarts, 0);
});

test('without a safe stop mechanism the warning leaves the child alone until actual exit', async t => {
  const run = heartbeat(t, { terminate: null });
  await run.check(6);
  assert.deepEqual(run.states, ['unverified']);
  assert.equal(run.child.exitCode, null);
  assert.equal(run.restarts, 0);
  run.child.crash();
  t.mock.timers.tick(1000);
  await settle();
  assert.equal(run.restarts, 1);
});

for (const reason of ['shutdown', 'replaced', 'install']) {
  test('delayed unhealthy probe is ignored after ' + reason, async t => {
    let release;
    let running = true;
    const pending = new Promise(resolve => { release = resolve; });
    let probes = 0;
    const run = heartbeat(t, {
      running: () => running, probe: async () => ++probes === 5 ? pending : 'timeout',
    });
    await run.check(7);
    assert.equal(probes, 5, 'no concurrent probes');
    if (reason === 'shutdown') run.monitor.stop();
    if (reason === 'replaced') run.child = ownedChild();
    if (reason === 'install') running = false;
    release('timeout');
    await settle();
    await run.check();
    assert.equal(run.calls, 0);
    assert.deepEqual(run.states, []);
  });
}

test('a brief healthy interval does not reset the crash limit, a stable interval does', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let child = ownedChild();
  let time = 0;
  let calls = 0;
  const states = [];
  const recovery = superviseBackend({
    child, current: () => child, running: () => true, log() {}, now: () => time,
    status: state => states.push(state), delays: [10, 20],
    restart: async () => { calls++; child = ownedChild(); return child; },
  });
  for (const delay of [10, 20, 10, 20]) {
    if (calls === 2) time += 300_000;
    child.crash();
    assert.equal(recovery.state, 'recovering');
    t.mock.timers.tick(delay - 1);
    await settle();
    assert.equal(recovery.state, 'recovering');
    t.mock.timers.tick(1);
    await settle();
    assert.equal(recovery.state, 'ready');
  }
  child.crash();
  t.mock.timers.tick(60_000);
  await settle();
  assert.equal(calls, 4);
  assert.equal(states.at(-1), 'failed');
});

test('shutdown, update and child replacement suppress queued restarts', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  for (const reason of ['stop', 'install', 'replaced']) {
    let child = ownedChild();
    let running = true;
    let calls = 0;
    const recovery = superviseBackend({
      child, current: () => child, running: () => running, log() {}, status() {},
      restart: async () => { calls++; },
    });
    child.crash();
    if (reason === 'stop') recovery.stop();
    if (reason === 'install') running = false;
    if (reason === 'replaced') child = ownedChild();
    t.mock.timers.tick(60_000);
    await settle();
    assert.equal(calls, 0);
  }
});

test('quit during the asynchronous port check invalidates launch permission', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const child = ownedChild();
  let check;
  const recovery = superviseBackend({
    child, current: () => child, running: () => true, log() {}, status() {},
    restart: async maySpawn => { check = maySpawn; await settle(); return null; },
  });
  child.crash();
  t.mock.timers.tick(1000);
  assert.equal(check(), true);
  recovery.stop();
  assert.equal(check(), false);
  await settle();
});

test('a replacement with indeterminate health never gets a second worker', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let child = ownedChild();
  let calls = 0;
  const recovery = superviseBackend({
    child, current: () => child, running: () => true, log() {}, status() {},
    restart: async () => { calls++; child = ownedChild(); throw Error('timeout'); },
  });
  child.crash();
  t.mock.timers.tick(1000);
  await settle();
  assert.equal(recovery.state, 'failed');
  t.mock.timers.tick(60_000);
  await settle();
  assert.equal(calls, 1);
});

function request(emitter, eventName) {
  const event = { prevented: false, preventDefault() { this.prevented = true; } };
  emitter.emit(eventName, event);
  return event.prevented;
}

function fixture({ primary = true, noTray = false, stop, hasBackend = () => true } = {}) {
  const app = new EventEmitter();
  const result = { dialogs: [], answers: [], app, opens: 0, quits: 0, errors: [] };
  app.requestSingleInstanceLock = () => primary;
  app.whenReady = () => Promise.resolve();
  app.quit = () => {
    if (request(app, 'before-quit')) return;
    result.quits++;
    app.emit('will-quit');
  };
  class Tray extends EventEmitter {
    constructor() {
      super();
      if (noTray) throw new Error('no notification area');
      result.tray = this;
    }
    setToolTip() {}
    setContextMenu(items) { this.menu = items; }
    destroy() { this.destroyed = true; }
  }
  const lifecycle = createDesktopLifecycle({
    app, Tray, Menu: { buildFromTemplate: (items) => items },
    nativeImage: { createFromBitmap: () => ({ setTemplateImage() {} }) },
    dialog: {
      showMessageBox: async (...args) => {
        result.dialogs.push(args.at(-1));
        return { response: result.answers.shift() };
      },
      showErrorBox: (...args) => result.errors.push(args),
    },
    hasBackend, stop, log() {},
    open: async () => {
      result.opens++;
      const win = Object.assign(new EventEmitter(), {
        visible: true, minimized: false, destroyed: false,
        isVisible() { return this.visible; },
        isMinimized() { return this.minimized; },
        isDestroyed() { return this.destroyed; },
        minimize() { this.minimized = true; },
        restore() { this.minimized = false; },
        show() { this.visible = true; },
        hide() { this.visible = false; },
        focus() { this.focused = true; },
      });
      lifecycle.attach(win);
      result.win = win;
    },
  });
  lifecycle.start();
  return { result, lifecycle };
}

test('close keeps a real child alive, reopen reuses it, exit waits for shutdown', async (t) => {
  const child = fork('-e', ['process.on("message", () => process.send(process.pid))'], {
    execArgv: [], silent: true,
  });
  t.after(() => { if (child.exitCode === null && !child.signalCode) child.kill(); });
  const { result } = fixture({
    hasBackend: () => child.exitCode === null && !child.signalCode,
    stop: async () => {
      const exited = once(child, 'exit');
      child.kill();
      await exited;
    },
  });
  await settle();
  result.answers.push(0, 0, 1);
  assert.equal(request(result.win, 'close'), true);
  await settle();
  assert.equal(result.win.visible, false);
  const echo = once(child, 'message');
  child.send('still working');
  assert.equal((await echo)[0], child.pid);
  result.tray.menu[0].click();
  assert.equal(result.win.visible, true);
  result.app.emit('second-instance');
  result.app.emit('activate');
  assert.equal(result.opens, 1);
  assert.equal(result.win.focused, true);
  assert.equal(request(result.app, 'before-quit'), true);
  await settle();
  assert.equal(result.quits, 0);
  const shuttingDown = result.tray.menu[2].click();
  assert.equal(result.quits, 0);
  await shuttingDown;
  assert.equal(result.quits, 1);
  assert.ok(child.exitCode !== null || child.signalCode);
  assert.equal(result.tray.destroyed, true);
});

test('second instance cannot launch, install exits without prompting and failure restores controls', async () => {
  const secondary = fixture({ primary: false }).result;
  assert.equal(secondary.quits, 1);
  assert.equal(secondary.opens, 0);
  const { lifecycle, result } = fixture();
  await settle();
  lifecycle.beginInstall();
  assert.equal(request(result.win, 'close'), false);
  assert.equal(request(result.app, 'before-quit'), false);
  assert.equal(result.dialogs.length, 0);
  lifecycle.cancelInstall();
  result.answers.push(2);
  assert.equal(request(result.win, 'close'), true);
  await settle();
  assert.equal(result.win.visible, true);
});

test('missing tray leaves a restorable minimized window; failed stop remains recoverable', async () => {
  const { result } = fixture({ noTray: true, stop: async () => {} });
  await settle();
  result.answers.push(0, 1);
  request(result.win, 'close');
  request(result.win, 'close');
  await settle();
  assert.equal(result.dialogs.length, 1);
  assert.equal(result.win.minimized, true);
  result.app.emit('second-instance');
  assert.equal(result.win.minimized, false);
  request(result.win, 'close');
  await settle();
  assert.equal(result.quits, 0);
  assert.equal(result.errors.length, 1);
  assert.equal(result.win.visible, true);
});
