/**
 * 桌面外壳桥接层。
 *
 * 默认外壳是 Electron（window.okeShell）；下面的 pywebview 分支为 LEGACY，
 * 只用于已安装的 2.5.3 / 回滚验证，等 Electron 正式包替换安装版后再清理。
 *
 * 页面只调用 minimize / toggleMaximize / close，不关心当前是哪套外壳。
 */
let adapter = null;

function detectAdapter() {
  if (window.okeShell && typeof window.okeShell === 'object') {
    const shell = window.okeShell;
    if (typeof shell.minimize === 'function' || typeof shell.toggleMaximize === 'function') {
      return {
        minimize: () => shell.minimize && shell.minimize(),
        toggleMaximize: () => shell.toggleMaximize && shell.toggleMaximize(),
        close: () => shell.close && shell.close(),
      };
    }
  }

  const api = window.pywebview && window.pywebview.api;
  if (api && (typeof api.minimize === 'function'
    || typeof api.toggle_maximize === 'function'
    || typeof api.close === 'function')) {
    return {
      minimize: () => api.minimize && api.minimize(),
      toggleMaximize: () => api.toggle_maximize && api.toggle_maximize(),
      close: () => api.close && api.close(),
    };
  }

  return null;
}

export function initWindowBridge() {
  const box = document.querySelector('[data-window-controls]');
  if (!box) return;

  const refresh = () => {
    adapter = detectAdapter();
    // 没有可用外壳时隐藏按钮，避免出现点了没反应的死控件
    box.hidden = !adapter;
  };

  box.addEventListener('click', (event) => {
    const btn = event.target.closest('[data-window-action]');
    if (!btn || !adapter) return;
    const action = btn.getAttribute('data-window-action');
    if (action === 'minimize') adapter.minimize();
    else if (action === 'maximize') adapter.toggleMaximize();
    else if (action === 'close') adapter.close();
  });

  // 双击标题栏空白处最大化 / 还原（Electron 无边框窗口下生效）
  const titlebar = document.querySelector('.ide-titlebar');
  if (titlebar) {
    titlebar.addEventListener('dblclick', (event) => {
      if (!adapter) return;
      if (event.target.closest('button, .mode-switch, .settings-entry, .header-alerts')) return;
      adapter.toggleMaximize();
    });
  }

  // pywebview 的 js_api 在页面加载后注入，收到 ready 事件或轮询即可拿到
  window.addEventListener('pywebviewready', refresh);
  refresh();
  let tries = 0;
  const timer = setInterval(() => {
    refresh();
    if (adapter || ++tries > 20) clearInterval(timer);
  }, 250);
}
