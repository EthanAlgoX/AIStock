// The OS process owns one backend. A window may be hidden or recreated.
function createDesktopLifecycle({ app, dialog, Tray, Menu, nativeImage, open, stop, hasBackend, log }) {
  let tray = null;
  let window = null;
  let opening = null;
  let prompt = null;
  let state = 'running';
  let ready = false;

  const running = () => state === 'running';

  function reveal() {
    if (!ready || !running()) return;
    if (window && !window.isDestroyed()) {
      if (window.isMinimized()) window.restore();
      window.show();
      window.focus();
      return;
    }
    if (!opening) {
      opening = open().catch((error) => {
        log('[desktop] ' + error.message);
        if (running()) dialog.showErrorBox('无法打开 AIStock', error.message);
      }).finally(() => { opening = null; });
    }
    return opening;
  }

  async function shutdown() {
    if (!running()) return;
    state = 'stopping';
    try {
      await stop();
      if (hasBackend()) throw new Error('后台进程仍在运行，请稍后再试。');
      state = 'exiting';
      app.quit();
    } catch (error) {
      state = 'running';
      dialog.showErrorBox('未能停止后台服务', error.message);
      reveal();
    }
  }

  function choose(closing) {
    if (!running() || prompt) return prompt;
    const canHide = Boolean(tray);
    const options = {
      title: 'AIStock',
      message: closing ? '关闭窗口后，如何处理后台任务？' : '停止后台服务并退出 AIStock？',
      detail: '退出将停止本机的行情监测、提醒和定时任务。' + (closing
        ? (canHide ? '后台运行后，可从系统托盘或菜单栏重新打开窗口。' : '系统托盘不可用，最小化后仍可从任务栏恢复。')
        : '选择取消可保持运行。'),
      buttons: closing ? [canHide ? '后台运行' : '最小化', '停止并退出', '取消'] : ['取消', '停止并退出'],
      defaultId: 0,
      cancelId: closing ? 2 : 0,
      type: 'question',
      noLink: true,
    };
    const parent = window && !window.isDestroyed() && window.isVisible() ? [window] : [];
    prompt = dialog.showMessageBox(...parent, options).then(({ response }) => {
      if (!running()) return;
      if (response === 1) return shutdown();
      if (closing && response === 0 && window && !window.isDestroyed()) {
        if (canHide) window.hide();
        else window.minimize();
      }
    }).catch((error) => {
      log('[desktop] ' + error.message);
      reveal();
    }).finally(() => { prompt = null; });
    return prompt;
  }

  function attach(win) {
    window = win;
    win.on('close', (event) => {
      if (state === 'exiting' || state === 'installing') return;
      event.preventDefault();
      choose(true);
    });
    win.once('closed', () => {
      if (window === win) window = null;
    });
  }

  function installTray() {
    try {
      // Draw the four bars of the AIStock mark at small sizes without
      // depending on a renderer asset path or a network fetch.
      const bitmap = Buffer.alloc(32 * 32 * 4);
      for (const [x, top] of [[3, 12], [10, 6], [17, 16], [24, 9]]) {
        for (let y = top; y < 27; y += 1) {
          bitmap.fill(Buffer.from([237, 201, 4, 255]), (y * 32 + x) * 4, (y * 32 + x + 5) * 4);
        }
      }
      const icon = nativeImage.createFromBitmap(bitmap, { width: 32, height: 32, scaleFactor: 2 });
      if (process.platform === 'darwin') icon.setTemplateImage(true);
      tray = new Tray(icon);
      tray.setToolTip('AIStock');
      tray.setContextMenu(Menu.buildFromTemplate([
        { label: '打开 AIStock', click: reveal },
        { type: 'separator' },
        { label: '停止后台服务并退出…', click: () => choose(false) },
      ]));
      if (process.platform !== 'darwin') tray.on('click', reveal);
    } catch (error) {
      tray?.destroy();
      tray = null;
      log('[desktop] tray unavailable: ' + error.message);
    }
  }

  function start() {
    if (!app.requestSingleInstanceLock()) {
      app.quit();
      return;
    }
    app.on('second-instance', reveal);
    app.on('activate', reveal);
    app.on('window-all-closed', () => {
      // If a window was destroyed without a close event, keep a route back.
      if (!tray && running()) reveal();
    });
    app.on('before-quit', (event) => {
      if (state === 'exiting' || state === 'installing') return;
      event.preventDefault();
      if (!ready || !hasBackend()) return shutdown();
      return choose(false);
    });
    app.on('will-quit', () => {
      tray?.destroy();
      tray = null;
    });
    app.whenReady().then(() => {
      if (!running()) return;
      ready = true;
      installTray();
      return reveal();
    });
  }

  return {
    attach, start, running,
    backendStatus(message) {
      tray?.setToolTip(message ? 'AIStock · ' + message : 'AIStock');
    },
    beginInstall() {
      if (!running() || prompt) throw new Error('正在处理退出请求，请稍后重试。');
      state = 'installing';
    },
    cancelInstall() { state = 'running'; },
  };
}

// Only watch a child the desktop spawned and already saw become healthy.
// A short-lived replacement consumes an attempt even if /api/health was 200.
function superviseBackend({
  child, current, running, restart, status, log, delays = [1000, 3000, 9000],
  now = () => performance.now(), probe, terminate,
}) {
  let stopped = false;
  let timer;
  let checkTimer;
  let attempts = 0;
  let state = 'ready';
  const active = () => !stopped && running();
  const publish = (next) => {
    if (!active() || next === state) return;
    state = next;
    status(next);
  };
  function schedule() {
    if (!active()) return;
    if (attempts >= delays.length) return publish('failed');
    publish('recovering');
    const previous = current();
    timer = setTimeout(async () => {
      const maySpawn = () => active() && previous === current();
      if (!maySpawn()) return;
      try {
        const replacement = await restart(maySpawn);
        if (!active() || replacement !== current()) return;
        if (!replacement || replacement.exitCode !== null || replacement.signalCode) {
          throw new Error('Replacement exited before readiness');
        }
        watch(replacement);
        publish('ready');
      } catch (error) {
        if (!active()) return;
        log('[backend] recovery attempt ' + attempts + ' failed: ' + error.message);
        const pending = current();
        // A timeout is not proof of exit. Never start a competing worker.
        if (pending && pending.exitCode === null && !pending.signalCode) return publish('failed');
        schedule();
      }
    }, delays[attempts++]);
  }
  function watch(processRef) {
    const started = now();
    let lastCheck = Date.now();
    let misses = 0;
    let timeouts = 0;
    const owned = () => active() && current() === processRef &&
      processRef.exitCode === null && !processRef.signalCode;
    const arm = () => {
      checkTimer = setTimeout(check, 15_000);
      checkTimer.unref?.();
    };
    async function check() {
      if (!owned()) return;
      let result;
      try { result = await probe(); } catch { result = 'unreachable'; }
      if (!owned()) return;
      // Do not count a machine sleep or a frozen Electron loop as evidence
      // that the backend was continuously unresponsive.
      const wall = Date.now();
      if (wall - lastCheck > 30_000 || wall < lastCheck) misses = timeouts = 0;
      lastCheck = wall;
      if (result === 'healthy') {
        if (misses) log('[backend] health restored without restart');
        misses = timeouts = 0;
        if (now() - started >= 5 * 60_000) attempts = 0;
      } else {
        log(`[backend] health ${result} (${++misses}/5)`);
        // Never signal on a wrong identity, a refused connection, or an
        // exhausted restart budget. A successful probe resets the streak.
        if (result === 'mismatch') return publish('unverified');
        if (result === 'timeout') timeouts++;
        if (misses >= 5) {
          if (timeouts !== misses || !terminate || attempts >= delays.length) return publish('unverified');
          publish('recovering');
          try { await terminate(processRef, owned); }
          catch (error) { log('[backend] stop failed: ' + error.message); }
          // Only the actual exit event below may schedule another worker.
          if (owned()) publish('unverified');
          return;
        }
      }
      arm();
    }
    if (probe) arm();
    processRef.once('exit', () => {
      if (!active() || current() !== processRef) return;
      clearTimeout(checkTimer);
      if (!probe && now() - started >= 5 * 60_000) attempts = 0;
      schedule();
    });
  }
  watch(child);
  return {
    get state() { return state; },
    stop() {
      stopped = true;
      clearTimeout(timer);
      clearTimeout(checkTimer);
    },
  };
}

module.exports = { createDesktopLifecycle, superviseBackend };
