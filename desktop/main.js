'use strict';

/**
 * OKEworkplace Electron 桌面外壳（迁移期版本）。
 *
 * 职责边界：
 * - 拉起 backend/sidecar_main.py（打包后为 resources/backend/OKEBackend.exe）；
 * - /health 通过后才创建窗口；
 * - preload 只暴露 window.okeShell 的 minimize/toggleMaximize/close；
 * - 托盘、关闭三选项、数据停更提醒、后端异常重启、导航白名单；
 * - 退出时请求 /api/shutdown，兜底 taskkill，确保 sidecar 不残留。
 *
 * 不修改 frontend/，拖拽区域通过 insertCSS 在运行时注入。
 */

const {
  app, BrowserWindow, Tray, Menu, ipcMain, nativeImage, dialog, Notification, session,
} = require('electron');
const http = require('http');
const net = require('net');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { spawn, spawnSync } = require('child_process');
const { shouldAlertStale } = require('./stale-alert');

const DESKTOP_ROOT = __dirname;
const REPO_ROOT = path.resolve(DESKTOP_ROOT, '..');
const BACKEND_DIR = path.join(REPO_ROOT, 'backend');
const IS_PACKAGED = fs.existsSync(path.join(process.resourcesPath || '', 'app.asar'));

// 打包版固定用户数据目录，避免与开发态（package name: oke-workplace-desktop）
// 争抢单实例锁，也避免 Electron 缓存落到带连字符的开发目录。
if (IS_PACKAGED) {
  app.setName('OKEworkplace');
  app.setPath('userData', path.join(app.getPath('appData'), 'OKEworkplace'));
}

function readVersion() {
  if (process.env.OKE_APP_VERSION) return process.env.OKE_APP_VERSION;
  // 打包后 VERSION 随 extraResources 放到 resources/VERSION；开发态读仓库根目录。
  const candidates = [
    path.join(process.resourcesPath || '', 'VERSION'),
    path.join(REPO_ROOT, 'VERSION'),
  ];
  for (const file of candidates) {
    try {
      const value = fs.readFileSync(file, 'utf8').trim();
      if (value) return value;
    } catch (_) { /* try next */ }
  }
  return require('./package.json').version;
}

const APP_VERSION = readVersion();
const APP_TITLE = `OKEworkplace v${APP_VERSION} - 交易分析终端`;
const HOST = '127.0.0.1';
const PORT = Number(process.env.OKE_PORT || 8000);
const TOKEN = process.env.OKE_LOCAL_TOKEN || crypto.randomBytes(18).toString('base64url');
const IS_TEST = process.env.OKE_TEST_MODE === '1';
const IS_SELFTEST = process.env.OKE_TEST_SELFTEST === '1';
const IS_TEST_SECOND = process.env.OKE_TEST_SECOND === '1';

// 测试/并行验证用独立 userData，避免与用户正在运行的外壳争抢单实例锁。
if (process.env.OKE_USER_DATA) {
  app.setPath('userData', process.env.OKE_USER_DATA);
}

const LOG_DIR = process.env.OKE_LOG_DIR || path.join(app.getPath('userData'), 'logs');
const REPORT_FILE = process.env.OKE_TEST_REPORT || path.join(LOG_DIR, 'test-report.json');

const DATA_DIR = process.env.OKE_DATA_DIR || null;
const LOCALAPPDATA_DIR = process.env.OKE_LOCALAPPDATA || null;
const INSTALL_ROOT = process.env.OKE_INSTALL_ROOT
  || (IS_PACKAGED ? path.dirname(app.getPath('exe')) : null);

const PYTHON_EXE = process.env.OKE_PYTHON
  || path.join(REPO_ROOT, '.venv', 'Scripts', 'python.exe');
const SIDECAR_EXE = process.env.OKE_SIDECAR_EXE
  || path.join(process.resourcesPath || '', 'backend', 'OKEBackend.exe');

const EXIT_ALREADY_RUNNING = 3;
const EXIT_PORT_IN_USE = 4;

let mainWindow = null;
let tray = null;
let backend = null;
let backendLogStream = null;
let staleTimer = null;
let lastStaleAlert = null;
let staleAlertCount = 0;
let backendExitCode = null;
let startupComplete = false;
let allowQuit = false;
let quitting = false;
let backendStopped = false;
let restarting = false;
let closeDialogOpen = false;

fs.mkdirSync(LOG_DIR, { recursive: true });
if (DATA_DIR) fs.mkdirSync(DATA_DIR, { recursive: true });
if (LOCALAPPDATA_DIR) fs.mkdirSync(LOCALAPPDATA_DIR, { recursive: true });

function log(...args) {
  const line = `[${new Date().toISOString()}] ${args.join(' ')}`;
  try {
    fs.appendFileSync(path.join(LOG_DIR, 'main.log'), `${line}\n`, 'utf8');
  } catch (_) { /* ignore */ }
}

function writeReport(data) {
  try {
    fs.writeFileSync(REPORT_FILE, JSON.stringify(data, null, 2), 'utf8');
  } catch (err) {
    log('writeReport failed:', err.message);
  }
}

function iconPath() {
  const candidates = [
    path.join(process.resourcesPath || '', '程序图标.ico'),
    path.join(DESKTOP_ROOT, '程序图标.ico'),
    path.join(REPO_ROOT, '程序图标.ico'),
  ];
  return candidates.find((item) => item && fs.existsSync(item)) || candidates[2];
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function isLocalUrl(raw) {
  try {
    const parsed = new URL(raw);
    const host = parsed.hostname;
    const localHost = host === '127.0.0.1' || host === 'localhost' || host === '[::1]' || host === '::1';
    return parsed.protocol === 'http:' && localHost && parsed.port === String(PORT);
  } catch (_) {
    return false;
  }
}

function isAllowedRequestUrl(raw) {
  try {
    const parsed = new URL(raw);
    const host = parsed.hostname;
    const localHost = host === '127.0.0.1' || host === 'localhost' || host === '[::1]' || host === '::1';
    const allowedProtocol = ['http:', 'https:', 'ws:', 'wss:'].includes(parsed.protocol);
    return allowedProtocol && localHost && parsed.port === String(PORT);
  } catch (_) {
    return false;
  }
}

function isPortInUse(port) {
  return new Promise((resolve) => {
    const socket = net.createConnection({ host: HOST, port });
    let settled = false;
    const done = (value) => {
      if (settled) return;
      settled = true;
      socket.destroy();
      resolve(value);
    };
    socket.setTimeout(800);
    socket.once('connect', () => done(true));
    socket.once('timeout', () => done(false));
    socket.once('error', () => done(false));
  });
}

function httpGetJson(pathname, timeout = 2000) {
  return new Promise((resolve, reject) => {
    const req = http.get({
      host: HOST,
      port: PORT,
      path: pathname,
      timeout,
      headers: { 'x-oke-token': TOKEN },
    }, (res) => {
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (chunk) => { body += chunk; });
      res.on('end', () => {
        try {
          resolve({ status: res.statusCode, json: JSON.parse(body) });
        } catch (_) {
          resolve({ status: res.statusCode, text: body });
        }
      });
    });
    req.on('timeout', () => req.destroy(new Error('timeout')));
    req.on('error', reject);
  });
}

function requestShutdown() {
  return new Promise((resolve) => {
    const req = http.request({
      host: HOST,
      port: PORT,
      path: `/api/shutdown?token=${encodeURIComponent(TOKEN)}`,
      method: 'POST',
      timeout: 1500,
    }, (res) => {
      res.resume();
      res.on('end', resolve);
    });
    req.on('timeout', () => req.destroy());
    req.on('error', () => resolve());
    req.end();
  });
}

async function waitForHealth(timeoutMs) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (backendExitCode !== null) {
      return { ok: false, exitCode: backendExitCode };
    }
    try {
      const res = await httpGetJson('/health', 1200);
      if (res.status === 200 && res.json && res.json.status === 'ok') {
        return { ok: true, elapsedMs: Date.now() - started, health: res.json };
      }
    } catch (_) { /* not ready */ }
    await sleep(350);
  }
  return { ok: false, timeout: true };
}

async function waitPortFree(port, timeoutMs = 5000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (!(await isPortInUse(port))) return true;
    await sleep(300);
  }
  return false;
}

function waitChildExit(child, timeoutMs) {
  if (!child || child.exitCode !== null) return Promise.resolve(true);
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(false), timeoutMs);
    child.once('exit', () => {
      clearTimeout(timer);
      resolve(true);
    });
  });
}

function spawnBackend() {
  const env = {
    ...process.env,
    OKE_DESKTOP: '1',
    OKE_LOCAL_TOKEN: TOKEN,
    OKE_PORT: String(PORT),
    OKE_PARENT_PID: String(process.pid),
    PYTHONIOENCODING: 'utf-8',
    PYTHONUTF8: '1',
  };
  if (DATA_DIR) env.OKE_DATA_DIR = DATA_DIR;
  if (LOCALAPPDATA_DIR) env.OKE_LOCALAPPDATA = LOCALAPPDATA_DIR;
  if (INSTALL_ROOT) env.OKE_INSTALL_ROOT = INSTALL_ROOT;

  let exe;
  let args;
  let cwd;
  if (IS_PACKAGED) {
    exe = SIDECAR_EXE;
    args = [];
    cwd = path.dirname(exe);
    if (!fs.existsSync(exe)) throw new Error(`后端 sidecar 不存在: ${exe}`);
  } else {
    exe = PYTHON_EXE;
    args = [path.join(BACKEND_DIR, 'sidecar_main.py')];
    cwd = BACKEND_DIR;
    if (!fs.existsSync(exe)) throw new Error(`python 不存在: ${exe}`);
  }

  backendExitCode = null;
  backendLogStream = fs.createWriteStream(path.join(LOG_DIR, 'backend.log'), { flags: 'a' });
  backend = spawn(exe, args, {
    cwd,
    env,
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  backend.stdout.pipe(backendLogStream, { end: false });
  backend.stderr.pipe(backendLogStream, { end: false });
  backend.on('exit', (code, signal) => {
    backendExitCode = code;
    log(`backend exited pid=${backend ? backend.pid : '?'} code=${code} signal=${signal}`);
    if (!quitting) onBackendExit(code, signal);
  });
  log(`backend spawned pid=${backend.pid} port=${PORT} exe=${exe}`);
}

async function stopBackend() {
  if (!backend || backend.exitCode !== null) return;
  const pid = backend.pid;
  log(`stopping backend pid=${pid}`);
  await requestShutdown();
  let exited = await waitChildExit(backend, 6000);
  if (!exited) {
    log(`graceful shutdown timeout, taskkill /T /F pid=${pid}`);
    spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { windowsHide: true });
    exited = await waitChildExit(backend, 3000);
  }
  log(`backend stop result exited=${exited}`);
  try { backendLogStream?.end(); } catch (_) { /* ignore */ }
}

function installNetworkGuard() {
  const defaultSession = session.defaultSession;
  defaultSession.webRequest.onBeforeRequest(
    { urls: ['http://*/*', 'https://*/*', 'ws://*/*', 'wss://*/*'] },
    (details, callback) => {
      const allowed = isAllowedRequestUrl(details.url);
      if (!allowed) log(`blocked external request: ${details.url}`);
      callback({ cancel: !allowed });
    },
  );
  defaultSession.setPermissionRequestHandler((_contents, _permission, callback) => {
    callback(false);
  });
}

function blockNavigation(contents) {
  const guard = (event, url) => {
    if (!isLocalUrl(url)) {
      log(`blocked navigation: ${url}`);
      event.preventDefault();
    }
  };
  contents.on('will-navigate', guard);
  contents.on('will-redirect', guard);
  contents.on('will-attach-webview', (event) => {
    log('blocked webview attach');
    event.preventDefault();
  });
  contents.setWindowOpenHandler(({ url }) => {
    log(`blocked window.open: ${url}`);
    return { action: 'deny' };
  });
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1280,
    height: 800,
    minWidth: 960,
    minHeight: 600,
    frame: false,
    show: false,
    backgroundColor: '#0f172a',
    title: APP_TITLE,
    icon: iconPath(),
    webPreferences: {
      preload: path.join(DESKTOP_ROOT, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: false,
    },
  });

  blockNavigation(mainWindow.webContents);

  // 页面 beforeunload 会调用 /api/shutdown；F5/Ctrl+R 会让后端被前端误关，这里统一禁用。
  mainWindow.webContents.on('before-input-event', (event, input) => {
    if (input.type !== 'keyDown') return;
    const key = String(input.key || '').toLowerCase();
    if (key === 'f5' || (input.control && key === 'r')) {
      event.preventDefault();
    }
  });

  mainWindow.webContents.on('did-finish-load', () => {
    mainWindow.webContents.insertCSS(`
      header.ide-titlebar { -webkit-app-region: drag; }
      header.ide-titlebar button,
      header.ide-titlebar input,
      header.ide-titlebar select,
      header.ide-titlebar .mode-switch,
      header.ide-titlebar .settings-entry,
      header.ide-titlebar .header-alerts,
      header.ide-titlebar .ide-window-controls { -webkit-app-region: no-drag; }
    `).catch((err) => log('insertCSS failed:', err.message));
  });

  mainWindow.once('ready-to-show', () => {
    mainWindow.show();
    mainWindow.focus();
    log('window shown');
  });

  mainWindow.on('close', onWindowClose);
  mainWindow.on('closed', () => {
    mainWindow = null;
  });

  const query = [`token=${encodeURIComponent(TOKEN)}`];
  if (!IS_PACKAGED) query.push('dev=1');
  mainWindow.loadURL(`http://${HOST}:${PORT}/index.html?${query.join('&')}`);
  log(`loading page port=${PORT}`);
}

function showWindow() {
  if (!mainWindow) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

function createTray() {
  const image = nativeImage.createFromPath(iconPath());
  if (image.isEmpty()) {
    log('tray icon load failed:', iconPath());
    return;
  }
  tray = new Tray(image);
  tray.setToolTip(APP_TITLE);
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: '显示窗口', click: showWindow },
    { type: 'separator' },
    { label: '退出程序', click: () => { allowQuit = true; app.quit(); } },
  ]));
  tray.on('click', showWindow);
  log('tray created');
}

function notify(title, body) {
  staleAlertCount += 1;
  log(`notification: ${title} | ${body}`);
  if (IS_TEST) return;
  try {
    if (Notification.isSupported()) {
      new Notification({ title, body, icon: iconPath() }).show();
    } else if (tray) {
      tray.displayBalloon({ title, content: body, icon: iconPath() });
    }
  } catch (err) {
    log('notification failed:', err.message);
  }
}

function startStaleWatcher() {
  const threshold = Number(process.env.OKE_STALE_ALERT_SECONDS || 300);
  const intervalMs = Math.max(1, Number(process.env.OKE_STALE_POLL_SECONDS || 60)) * 1000;
  const tick = async () => {
    try {
      const res = await httpGetJson('/network/status', 3000);
      const age = res.json ? res.json.data_age_seconds : null;
      const now = Date.now() / 1000;
      if (shouldAlertStale(age, threshold, lastStaleAlert, now)) {
        lastStaleAlert = now;
        notify('OKEworkplace 数据停更', `行情数据已 ${Math.floor(age)} 秒未更新，请检查代理或网络。`);
      }
    } catch (err) {
      log('stale check failed:', err.message);
    }
  };
  staleTimer = setInterval(tick, intervalMs);
  log(`stale watcher started threshold=${threshold}s interval=${intervalMs / 1000}s`);
}

async function askCloseChoice() {
  if (IS_TEST) {
    return process.env.OKE_TEST_CLOSE_CHOICE || 'cancel';
  }
  const result = await dialog.showMessageBox(mainWindow, {
    type: 'question',
    buttons: ['退出程序', '最小化到托盘', '取消'],
    defaultId: 2,
    cancelId: 2,
    noLink: true,
    title: '退出确认',
    message: '确定要退出 OKEworkplace 吗？',
    detail: '选择「最小化到托盘」后程序会继续在后台运行。',
  });
  return ['exit', 'tray', 'cancel'][result.response] || 'cancel';
}

async function onWindowClose(event) {
  if (allowQuit) return;
  event.preventDefault();
  if (closeDialogOpen) return;
  closeDialogOpen = true;
  try {
    const choice = await askCloseChoice();
    log(`close choice: ${choice}`);
    if (choice === 'exit') {
      allowQuit = true;
      app.quit();
    } else if (choice === 'tray') {
      mainWindow?.hide();
    }
  } finally {
    closeDialogOpen = false;
  }
}

async function askBackendCrash(code, signal) {
  if (IS_TEST) return process.env.OKE_TEST_BACKEND_ACTION || 'exit';
  const result = await dialog.showMessageBox(mainWindow, {
    type: 'error',
    buttons: ['重新启动后端', '退出程序'],
    defaultId: 0,
    cancelId: 1,
    noLink: true,
    title: '后端服务已停止',
    message: `后端服务异常退出（code=${code}, signal=${signal || '-'}）。`,
    detail: '可以尝试重新启动后端；若反复失败，请查看日志后再退出。',
  });
  return result.response === 0 ? 'restart' : 'exit';
}

async function restartBackend() {
  restarting = true;
  try {
    log('restarting backend');
    if (!(await waitPortFree(PORT))) {
      throw new Error(`端口 ${PORT} 仍被占用，无法重启后端`);
    }
    spawnBackend();
    const health = await waitForHealth(25000);
    if (!health.ok) {
      throw new Error(health.exitCode !== undefined
        ? `后端重启失败（退出码 ${health.exitCode}）`
        : '后端重启健康检查超时');
    }
    if (mainWindow) {
      // 页面 beforeunload 会发 shutdown beacon，重载前先抑制，避免把刚重启的后端又关掉。
      await mainWindow.webContents.executeJavaScript('window.__okeReloading = true').catch(() => {});
      mainWindow.webContents.reload();
    }
    log('backend restarted');
    return true;
  } catch (err) {
    log('backend restart failed:', err.message);
    if (!IS_TEST) {
      await dialog.showMessageBox(mainWindow, {
        type: 'error',
        buttons: ['退出程序'],
        title: '后端重启失败',
        message: err.message,
      });
    }
    return false;
  } finally {
    restarting = false;
  }
}

async function onBackendExit(code, signal) {
  if (quitting || restarting) return;
  if (!startupComplete) return; // 启动阶段由 boot() 统一处理
  if (code === EXIT_ALREADY_RUNNING) {
    await showAlreadyRunning();
    return;
  }
  const action = await askBackendCrash(code, signal);
  log(`backend crash action: ${action}`);
  if (action === 'restart') {
    const ok = await restartBackend();
    if (ok) return;
  }
  allowQuit = true;
  app.quit();
}

async function showAlreadyRunning() {
  const message = `程序已在运行（端口 ${PORT}）。请从任务栏或系统托盘打开原窗口。`;
  log(message);
  if (!IS_TEST) {
    await dialog.showMessageBox({
      type: 'info',
      buttons: ['确定'],
      title: 'OKEworkplace 已在运行',
      message,
    });
  }
  allowQuit = true;
  app.quit();
}

function backendLogTail(lines = 12) {
  try {
    const text = fs.readFileSync(path.join(LOG_DIR, 'backend.log'), 'utf8');
    return text.split(/\r?\n/).filter(Boolean).slice(-lines).join('\n');
  } catch (_) {
    return '';
  }
}

async function failStartup(message) {
  log(`startup failed: ${message}`);
  writeReport({
    startedAt: new Date().toISOString(),
    port: PORT,
    errors: [message],
    backendLogTail: backendLogTail(),
  });
  if (!IS_TEST) {
    await dialog.showMessageBox({
      type: 'error',
      buttons: ['退出程序'],
      title: 'OKEworkplace 启动失败',
      message,
      detail: backendLogTail(6),
    });
  }
  allowQuit = true;
  app.quit();
}

function registerIpc() {
  ipcMain.on('window:minimize', (event) => {
    BrowserWindow.fromWebContents(event.sender)?.minimize();
  });
  ipcMain.on('window:toggle-maximize', (event) => {
    const win = BrowserWindow.fromWebContents(event.sender);
    if (!win) return;
    if (win.isMaximized()) win.unmaximize();
    else win.maximize();
  });
  ipcMain.on('window:close', (event) => {
    BrowserWindow.fromWebContents(event.sender)?.close();
  });
}

async function runSelftest() {
  const report = {
    startedAt: new Date().toISOString(),
    port: PORT,
    packaged: IS_PACKAGED,
    versions: {
      electron: process.versions.electron,
      chrome: process.versions.chrome,
      node: process.versions.node,
    },
    paths: {
      desktopRoot: DESKTOP_ROOT,
      backendDir: BACKEND_DIR,
      dataDir: DATA_DIR,
      localAppData: LOCALAPPDATA_DIR,
      installRoot: INSTALL_ROOT,
      logDir: LOG_DIR,
    },
    checks: {},
    errors: [],
  };
  const check = (name, value, detail) => {
    report.checks[name] = { ok: Boolean(value), detail: detail === undefined ? value : detail };
    log(`selftest ${name}=${value}`);
  };

  try {
    await sleep(1800);

    const shellType = await mainWindow.webContents.executeJavaScript('typeof window.okeShell');
    check('preload_okeShell', shellType === 'object', shellType);

    const controlsHidden = await mainWindow.webContents.executeJavaScript(
      "document.querySelector('[data-window-controls]')?.hidden",
    );
    check('frontend_bridge_visible', controlsHidden === false, { hidden: controlsHidden });

    const dragRegion = await mainWindow.webContents.executeJavaScript(
      "getComputedStyle(document.querySelector('.ide-titlebar')).getPropertyValue('-webkit-app-region')",
    );
    check('titlebar_drag_region', String(dragRegion).includes('drag'), dragRegion);

    const versionText = await mainWindow.webContents.executeJavaScript(
      "document.querySelector('[data-app-version]')?.textContent || ''",
    );
    check('frontend_rendered', versionText.trim().length > 0, versionText);

    await mainWindow.webContents.executeJavaScript(
      "document.querySelector('[data-window-action=\"minimize\"]').click()",
    );
    await sleep(600);
    check('minimize_via_page_button', mainWindow.isMinimized());
    mainWindow.restore();
    await sleep(400);

    await mainWindow.webContents.executeJavaScript(
      "document.querySelector('[data-window-action=\"maximize\"]').click()",
    );
    await sleep(800);
    check('maximize_via_page_button', mainWindow.isMaximized());
    await mainWindow.webContents.executeJavaScript(
      "document.querySelector('[data-window-action=\"maximize\"]').click()",
    );
    await sleep(700);
    check('restore_via_page_button', !mainWindow.isMaximized());

    check('tray_created', Boolean(tray) && !tray.isDestroyed());
    check('stale_watcher_started', Boolean(staleTimer));

    const staleLogicOk = shouldAlertStale(301, 300, null, 1000) === true
      && shouldAlertStale(299, 300, null, 1000) === false
      && shouldAlertStale(301, 300, 900, 1000) === false;
    check('stale_alert_logic', staleLogicOk);

    const popupOpened = await mainWindow.webContents.executeJavaScript(
      "Boolean(window.open('http://example.com/'))",
    );
    check('window_open_denied', popupOpened === false, { popupOpened });

    const urlBefore = mainWindow.webContents.getURL();
    try {
      // 页面 beforeunload 会调用 /api/shutdown；测试外部导航时先屏蔽，避免误杀后端。
      await mainWindow.webContents.executeJavaScript('window.__okeReloading = true');
      await mainWindow.webContents.executeJavaScript("location.href='http://example.com/'");
    } catch (_) { /* 导航被拦截时执行上下文可能被销毁 */ }
    await sleep(1000);
    const urlAfter = mainWindow.webContents.getURL();
    await mainWindow.webContents.executeJavaScript('window.__okeReloading = false').catch(() => {});
    check('external_navigation_denied',
      urlAfter.startsWith(`http://${HOST}:${PORT}/`),
      { before: urlBefore, after: urlAfter });

    const health = await httpGetJson('/health', 3000);
    check('health_endpoint', health.status === 200 && health.json?.status === 'ok', {
      status: health.status,
      version: health.json?.version,
    });

    const oldPid = backend ? backend.pid : null;
    process.env.OKE_TEST_BACKEND_ACTION = 'restart';
    if (backend) backend.kill();
    let restarted = false;
    const deadline = Date.now() + 25000;
    while (Date.now() < deadline) {
      await sleep(600);
      if (backend && backend.pid !== oldPid && backend.exitCode === null) {
        try {
          const probe = await httpGetJson('/health', 1500);
          if (probe.status === 200 && probe.json?.status === 'ok') {
            restarted = true;
            break;
          }
        } catch (_) { /* still starting */ }
      }
    }
    check('backend_crash_restart', restarted, {
      oldPid,
      newPid: backend ? backend.pid : null,
    });
    if (restarted) {
      await sleep(2000);
    }

    // 页面内刷新不应关掉后端：Electron 下 beforeunload 不发送退出信标。
    const pidBeforeReload = backend ? backend.pid : null;
    await mainWindow.webContents.executeJavaScript('window.__okeReloading = true').catch(() => {});
    mainWindow.webContents.reload();
    await sleep(3000);
    let reloadHealth = null;
    try {
      reloadHealth = await httpGetJson('/health', 3000);
    } catch (_) { /* 仍可能在加载 */ }
    check('refresh_keeps_backend',
      Boolean(pidBeforeReload) && backend && backend.pid === pidBeforeReload
        && backend.exitCode === null && reloadHealth && reloadHealth.status === 200,
      { pidBeforeReload, pidAfterReload: backend ? backend.pid : null });

    let screenshotOk = false;
    let screenshotBytes = 0;
    try {
      mainWindow.show();
      await sleep(400);
      const image = await mainWindow.webContents.capturePage();
      const png = image.toPNG();
      screenshotBytes = png.length;
      fs.writeFileSync(path.join(LOG_DIR, 'test-window.png'), png);
      screenshotOk = png.length > 10000;
    } catch (err) {
      // 远程会话/无 GPU 环境可能出现 UnknownVizError；截图失败不应中断其余验证。
      log('screenshot failed:', err.message);
    }
    check('screenshot_captured', screenshotOk, { bytes: screenshotBytes });

    process.env.OKE_TEST_CLOSE_CHOICE = 'cancel';
    mainWindow.show();
    await sleep(400);
    mainWindow.close();
    await sleep(900);
    check('close_cancel_keeps_window', Boolean(mainWindow) && mainWindow.isVisible());

    process.env.OKE_TEST_CLOSE_CHOICE = 'tray';
    mainWindow.show();
    await sleep(400);
    mainWindow.close();
    await sleep(900);
    check('close_tray_hides_window', Boolean(mainWindow) && !mainWindow.isVisible());
    mainWindow.show();
    await sleep(400);

    report.checks['single_instance_lock'] = {
      ok: app.hasSingleInstanceLock(),
      detail: app.hasSingleInstanceLock(),
    };
    report.checks['stale_alert_count'] = { ok: true, detail: staleAlertCount };
    report.backendRunningBeforeClose = Boolean(backend && backend.exitCode === null);
    report.finishedAt = new Date().toISOString();
    writeReport(report);

    process.env.OKE_TEST_CLOSE_CHOICE = 'exit';
    log('selftest completed, closing via page close button');
    await mainWindow.webContents.executeJavaScript('window.okeShell.close()');
  } catch (err) {
    report.errors.push(`${err.name}: ${err.message}`);
    log('selftest error:', err.stack || err.message);
    report.finishedAt = new Date().toISOString();
    writeReport(report);
    allowQuit = true;
    app.quit();
  }

  setTimeout(() => {
    log('selftest hard timeout');
    app.exit(1);
  }, 30000);
}

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  log('second instance detected, exiting');
  if (IS_TEST_SECOND) {
    writeReport({
      secondInstance: true,
      startedAt: new Date().toISOString(),
      port: PORT,
      result: 'exited_without_starting_backend',
    });
  }
  app.quit();
} else {
  app.on('second-instance', () => {
    log('second-instance event, focusing existing window');
    showWindow();
  });

  registerIpc();

  app.on('window-all-closed', () => {
    log('all windows closed');
    app.quit();
  });

  app.on('before-quit', (event) => {
    if (backendStopped) return;
    event.preventDefault();
    if (quitting) return;
    quitting = true;
    log('before-quit: stopping backend');
    stopBackend().finally(() => {
      backendStopped = true;
      app.quit();
    });
  });

  app.whenReady().then(async () => {
    app.setAppUserModelId('com.oke.workplace');
    installNetworkGuard();

    if (await isPortInUse(PORT)) {
      await failStartup(`端口 ${PORT} 已被占用。请关闭占用该端口的程序后重试。`);
      return;
    }

    try {
      spawnBackend();
    } catch (err) {
      await failStartup(err.message);
      return;
    }

    const health = await waitForHealth(25000);
    if (!health.ok) {
      if (health.exitCode === EXIT_ALREADY_RUNNING) {
        await showAlreadyRunning();
      } else if (health.exitCode === EXIT_PORT_IN_USE) {
        await failStartup(`端口 ${PORT} 已被占用。请关闭占用该端口的程序后重试。`);
      } else {
        await failStartup(health.timeout
          ? '后端健康检查超时（25s）。'
          : `后端启动失败（退出码 ${health.exitCode}）。`);
      }
      return;
    }

    // 健康检查通过后后端立刻退出（例如启动期崩溃）时，不再创建空窗口。
    if (backendExitCode !== null) {
      await failStartup(`后端在启动阶段退出（退出码 ${backendExitCode}）。`);
      return;
    }

    createTray();
    createWindow();
    startStaleWatcher();
    startupComplete = true;

    if (IS_SELFTEST) {
      runSelftest();
    } else if (IS_TEST && Number(process.env.OKE_TEST_AUTOCLOSE_MS || 0) > 0) {
      setTimeout(() => {
        allowQuit = true;
        app.quit();
      }, Number(process.env.OKE_TEST_AUTOCLOSE_MS));
    }
  });
}
