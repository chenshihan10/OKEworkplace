import { apiBase, getJson } from './api/okx.js';
import { fetchNetworkStatus } from './api/network.js';
import { fetchSnapshot, fetchAnalysis } from './api/analysis.js';
import { updateSnapshot, getPrices, getSignals, getSnapshot } from './stores/marketStore.js';
import { updateAnalysis, getAllAnalysis } from './stores/analysisStore.js';
import { updateNetwork, setOffline, eventBus } from './stores/systemStore.js';
import { renderMarketCards } from './render/MarketCard.js';
import { renderSignals } from './render/SignalCard.js';
import { renderWatchlist } from './render/WatchlistCard.js';
import { initOrderCard, renderOrders } from './render/OrderCard.js';
import { renderPerformance } from './render/PerformanceCard.js';
import { renderResearch } from './render/ResearchCard.js';
import { refreshMtf, getMtfItems } from './stores/mtfStore.js';
import { renderMtf } from './render/MtfCard.js';
import { refreshOrderflow } from './stores/flowStore.js';
import { renderOrderflow } from './render/OrderFlowCard.js';
import { refreshAccount } from './stores/accountStore.js';
import { renderAccount } from './render/AccountCard.js';
import { refreshOrders, getRiskSettings, fetchRiskSettings, saveRiskSettings } from './stores/orderStore.js';
import { initTabs, switchTab } from './views/tabManager.js';
import { initShell, renderDetailPanel, renderCoinTabs } from './views/shellView.js';
import { initWindowBridge } from './views/windowBridge.js';
import { initCredentials } from './views/CredentialView.js';

const CONFIG = {
  refreshInterval: 1000,
  analysisInterval: 2000,
};

// ============================================================
// 简单 / 专业 视图：同一套页面，按 body[data-mode] 条件显示
// ============================================================
const MODE_KEY = 'oke.uiMode';

function getUiMode() {
  return document.body.getAttribute('data-mode') === 'pro' ? 'pro' : 'simple';
}

function syncModeUi(mode) {
  document.body.setAttribute('data-mode', mode);

  document.querySelectorAll('[data-mode-btn]').forEach((btn) => {
    btn.classList.toggle('active', btn.getAttribute('data-mode-btn') === mode);
  });

  // 简单视图下用更直白的 Tab 名称
  const orderTab = document.querySelector('.tab[data-tab="orderflow"]');
  const perfTab = document.querySelector('.tab[data-tab="performance"]');
  if (orderTab) orderTab.textContent = mode === 'simple' ? '我的订单' : '订单';
  if (perfTab) perfTab.textContent = mode === 'simple' ? '复盘' : '绩效';

  // 若当前停留的 Tab 在该模式下不可见，回到概览
  const activeContent = document.querySelector('.tab-content.active');
  const activeName = activeContent && activeContent.id ? activeContent.id.replace('tab-', '') : 'overview';
  const activeBtn = document.querySelector(`.tab[data-tab="${activeName}"]`);
  if (!activeBtn || activeBtn.offsetParent === null) switchTab('overview');

  // 通知 IDE 外壳更新顶部标签条与右侧详情
  window.dispatchEvent(new Event('oke:modechange'));
}

function initUiMode() {
  let saved = 'simple';
  try {
    saved = localStorage.getItem(MODE_KEY) || 'simple';
  } catch (e) {
    // 隐私模式下读不到时用默认值
  }
  if (saved !== 'simple' && saved !== 'pro') saved = 'simple';
  syncModeUi(saved);

  document.querySelectorAll('[data-mode-btn]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const mode = btn.getAttribute('data-mode-btn');
      if (!mode || mode === getUiMode()) return;
      try {
        localStorage.setItem(MODE_KEY, mode);
      } catch (e) {
        // 忽略写入失败
      }
      syncModeUi(mode);
      const snapshot = getSnapshot();
      if (snapshot) renderSnapshot(snapshot);
      if (typeof window.__okeRefreshPerformance === 'function') window.__okeRefreshPerformance();
    });
  });
}

// 开发模式：仅在 ?dev=1 时启用前端文件变更自动刷新；正式版无该参数，不产生任何请求
const DEV_RELOAD = new URLSearchParams(window.location.search).has('dev');

// 主动刷新（热更新/手动）时不要触发退出信标，否则 reload 会把后端一起关掉
function reloadPage() {
  window.__okeReloading = true;
  window.location.reload();
}

function watchFrontendChanges() {
  if (!DEV_RELOAD) return;
  let baseline = null;
  setInterval(async () => {
    try {
      const res = await fetch(`${apiBase}/dev/frontend-version`, { cache: 'no-store' });
      if (!res.ok) return;
      const data = await res.json();
      if (baseline === null) {
        baseline = data.version;
        return;
      }
      if (data.version !== baseline) {
        reloadPage();
      }
    } catch (error) {
      // 后端未就绪时忽略，下一轮再试
    }
  }, 1500);
}

// 手动刷新兜底：F5 / Ctrl+R
document.addEventListener('keydown', (event) => {
  const isF5 = event.key === 'F5';
  const isReload = (event.ctrlKey || event.metaKey) && (event.key === 'r' || event.key === 'R');
  if (isF5 || isReload) {
    event.preventDefault();
    reloadPage();
  }
});

let globalData = {
  network: null,
  snapshot: null,
  analysis: {},
  lastAnalysisUpdate: 0,
};

async function refresh() {
  try {
    const [network, snapshot] = await Promise.all([
      fetchNetworkStatus(),
      fetchSnapshot(),
    ]);

    if (network) {
      globalData.network = network;
      updateNetwork(network);
      setOffline(false);
      renderNetwork(network);
    }
    
    if (snapshot) {
      globalData.snapshot = snapshot;
      updateSnapshot(snapshot);
      renderSnapshot(snapshot);
    }

    // 数据可用性提示：启动判定一次 + 长时间停更判定
    if (network) checkDataAvailability(network, snapshot || globalData.snapshot);

    // 订单刷新（独立轮询，不阻塞行情渲染）
    refreshOrders().then(renderOrders).catch(() => {});

    const now = Date.now();
    if (now - globalData.lastAnalysisUpdate > CONFIG.analysisInterval) {
      await refreshAnalysis(snapshot);
      globalData.lastAnalysisUpdate = now;
    }
  } catch (error) {
    setOffline(true);
    renderOffline(error);
  }
}

async function refreshAnalysis(snapshot) {
  if (!snapshot) return;
  const items = snapshot.watch_items || [];
  
  for (const item of items) {
    try {
      const analysis = await fetchAnalysis(item.symbol);
      if (analysis) {
        globalData.analysis[item.symbol] = analysis;
        updateAnalysis(item.symbol, analysis);
      }
    } catch (error) {
      console.error(`分析错误: ${item.symbol}`, error);
    }
  }
}

function renderSnapshot(data) {
  const updated = document.querySelector('[data-updated-at]');
  if (updated) {
    updated.textContent = data.updated_at 
      ? new Date(data.updated_at).toLocaleTimeString('zh-CN') 
      : '--';
  }

  const prices = getPrices();
  const signals = getSignals();
  const items = data.watch_items || [];

  renderMarketCards(items, prices, signals, getMtfItems());
  renderSignals(signals);
  renderWatchlist(items, prices, signals);
  renderCoinTabs(items);
  renderDetailPanel();
}

// 顶部轻提示：5 秒自动消失，不打断操作
let toastTimer = null;
// 提示策略：启动检查一次；之后仅在数据长时间停更时提示一次
const toastState = { startupChecked: false, staleNotified: false, pageStartedAt: Date.now() };

function showToast(text, duration = 5000) {
  const el = document.getElementById('app-toast');
  if (!el) return;
  el.textContent = text;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), duration);
}

// 顶部状态条告警：代理断开 / 数据停更 / 授权失效集中在这里，不再散落到各卡片
const headerAlerts = new Map();
const ALERT_ORDER = { error: 0, warn: 1, info: 2 };

function renderHeaderAlerts() {
  const box = document.querySelector('[data-header-alerts]');
  if (!box) return;
  const items = [...headerAlerts.entries()].sort((a, b) =>
    (ALERT_ORDER[a[1].level] ?? 9) - (ALERT_ORDER[b[1].level] ?? 9));
  box.innerHTML = items.map(([key, a]) =>
    `<button type="button" class="header-alert ${a.level || 'error'}" data-alert-key="${key}" title="${a.title || a.text}">${a.text}</button>`
  ).join('');
  box.querySelectorAll('[data-alert-key]').forEach(btn => {
    btn.addEventListener('click', () => {
      const alert = headerAlerts.get(btn.getAttribute('data-alert-key'));
      if (alert && alert.tab && typeof window.switchTab === 'function') window.switchTab(alert.tab);
    });
  });
}

function setHeaderAlert(key, alert) {
  if (alert) headerAlerts.set(key, alert);
  else headerAlerts.delete(key);
  renderHeaderAlerts();
}

window.__okeSetHeaderAlert = setHeaderAlert;

/** 后端进程运行时长：按 天/时/分/秒 展示，数据来自 /network/status */
function formatUptime(seconds) {
  if (typeof seconds !== 'number' || seconds < 0 || Number.isNaN(seconds)) return '--';
  const total = Math.floor(seconds);
  const days = Math.floor(total / 86400);
  const hh = String(Math.floor((total % 86400) / 3600)).padStart(2, '0');
  const mm = String(Math.floor((total % 3600) / 60)).padStart(2, '0');
  const ss = String(total % 60).padStart(2, '0');
  return days > 0 ? `${days}天 ${hh}:${mm}:${ss}` : `${hh}:${mm}:${ss}`;
}

const PROXY_SOURCE_LABELS = {
  '环境变量': '环境变量代理',
  '系统代理': '系统代理',
  '本地端口探测': '本地端口探测',
  '手动配置': '手动配置',
  '应用配置': '应用配置',
  '直连': '直连'
};

/** 当前网络出口的简短展示：来源 + host:port；直连时明确提示未使用代理 */
function proxyExitText(data) {
  const host = (data.proxy || '').replace(/^https?:\/\//, '');
  if (!host) return '直连（未检测到代理）';
  const label = PROXY_SOURCE_LABELS[data.proxy_source] || data.proxy_source || '代理';
  return `${label} ${host}`;
}

function renderNetwork(data) {
  const target = document.querySelector('[data-network-status]');
  if (!target) return;

  const uptimeEl = document.querySelector('[data-uptime]');
  if (uptimeEl) uptimeEl.textContent = formatUptime(data.uptime_seconds);

  const exitEl = document.querySelector('[data-proxy-exit]');
  if (exitEl) {
    exitEl.textContent = proxyExitText(data);
    const line = exitEl.closest('.proxy-exit');
    if (line) line.classList.toggle('is-direct', !data.proxy);
  }

  // 设置窗「出口代理」页：检测方式与数据新鲜度
  const sourceEl = document.querySelector('[data-proxy-source]');
  if (sourceEl) {
    sourceEl.textContent = data.proxy
      ? (PROXY_SOURCE_LABELS[data.proxy_source] || data.proxy_source || '代理')
      : '直连（未使用代理）';
  }
  const ageEl = document.querySelector('[data-proxy-age]');
  if (ageEl) {
    ageEl.textContent = typeof data.data_age_seconds === 'number'
      ? `最近数据 ${data.data_age_seconds}s 前`
      : '--';
  }

  const realDot = '\u{1F7E2}';
  const fallbackDot = '\u{1F7E1}';
  const isReal = data.data_source === 'REAL';
  const labels = { realData: '实时数据 (OKX)', fallbackData: '数据不可用', proxyDisabled: '代理已禁用' };
  
  target.textContent = isReal ? `${realDot} ${labels.realData}` : `${fallbackDot} ${labels.fallbackData}`;
  target.classList.toggle('real', isReal);
  target.classList.toggle('fallback', !isReal);

  setHeaderAlert('offline', null);
  if (isReal) {
    setHeaderAlert('network', null);
  } else {
    // 启动首笔数据到位前先不闪告警，等 boot_check 结束再显示
    const bootWaitMs = (data.boot_check_seconds || 10) * 1000;
    const bootPending = !toastState.startupChecked
      && (Date.now() - toastState.pageStartedAt) < bootWaitMs;
    if (!bootPending) {
      setHeaderAlert('network', {
        level: 'error',
        text: data.proxy_enabled ? '行情不可用' : '未检测到代理',
        title: data.proxy_enabled
          ? `已检测到代理（${proxyHostPort(data)}），但行情不可用，请确认代理已放行 OKX`
          : '请先打开代理软件；如端口特殊，可在程序目录 proxy.txt 中填写端口',
        tab: 'overview',
      });
    }
  }

  // 中间态直接体现在 title 上：仍显示实时数据，但能看到最近一次更新距今多久
  const ageNote = typeof data.data_age_seconds === 'number' ? ` · 最近数据 ${data.data_age_seconds}s 前` : '';
  target.title = `出口: ${proxyExitText(data)}${ageNote}`;
}

/** 提示里只展示 host:port，不要把完整代理 URL 抛给用户 */
function proxyHostPort(data) {
  return (data.proxy || '').replace(/^https?:\/\//, '') || '未配置';
}

/**
 * 提示策略（替换原先的“每次轮询重新触发”）：
 * 1. 进入界面后判断一次，数据不可用才提示（带代理端口）；
 * 2. 之后只在数据超过 stale_seconds 无更新时提示一次，恢复后自动复位；
 * 3. 单次失败/抖动完全静默，状态不翻转，界面继续用上一次数据。
 */
function checkDataAvailability(network, snapshot) {
  const isReal = network.data_source === 'REAL';
  const bootCheck = network.boot_check_seconds || 10;
  const staleAfter = network.stale_seconds || 60;
  const lastSuccessAt = snapshot?.last_success_at || network.last_success_at || null;
  const age = lastSuccessAt ? (Date.now() - new Date(lastSuccessAt).getTime()) / 1000 : null;

  if (!toastState.startupChecked) {
    if (isReal) {
      toastState.startupChecked = true;
    } else if (age === null && (Date.now() - toastState.pageStartedAt) / 1000 < bootCheck) {
      return; // 刚启动，首笔数据还没到，先不判定
    } else {
      toastState.startupChecked = true;
      // 行情/代理告警已由顶部状态条展示，这里不再弹 toast
    }
  }

  // 从未成功取数时，启动提示已经覆盖，不再重复提示
  if (age === null) return;

  if (age > staleAfter) {
    if (!toastState.staleNotified) {
      toastState.staleNotified = true;
      setHeaderAlert('stale', {
        level: 'warn',
        text: `数据停更 ${Math.floor(age)}s`,
        title: '行情超过阈值未更新，请检查代理或网络连接',
        tab: 'overview',
      });
    }
  } else {
    toastState.staleNotified = false;
    setHeaderAlert('stale', null);
  }
}

function renderOffline(error) {
  const fallbackDot = '\u{1F7E1}';
  const status = document.querySelector('[data-network-status]');
  if (status) {
    status.textContent = `${fallbackDot} 后端离线`;
    status.classList.add('fallback');
  }
  setHeaderAlert('offline', {
    level: 'error',
    text: '后端离线',
    title: error.message || '无法连接本地服务',
    tab: 'overview',
  });
  const grid = document.querySelector('[data-market-grid]');
  if (grid) grid.innerHTML = `<article class="market-card skeleton">${error.message}</article>`;
}

// 暴露 refresh 给全局，供 api/analysis.js 等模块调用
window.refresh = refresh;

// 点击外部关闭下拉框
document.addEventListener("click", function(e) {
  const wrapper = document.querySelector(".coin-search-wrapper");
  if (wrapper && !wrapper.contains(e.target)) {
    const dd = document.getElementById("coin-dropdown");
    if (dd) dd.classList.remove("show");
  }
});

// ============================================================
// 开单模态框（全局函数，供 onclick 调用）
// ============================================================
let _modalDirection = 'LONG';

window.__openOrderModal = function(symbol, price) {
  document.getElementById('modal-symbol').value = symbol;
  document.getElementById('modal-price').value = price || 0;
  document.getElementById('modal-quantity').value = '';
  document.getElementById('modal-note').value = '';
  document.getElementById('modal-stop-loss').value = '';
  document.getElementById('modal-take-profit').value = '';
  _modalDirection = 'LONG';
  _updateModalDirectionBtn();
  _updateSuggestedQty();
  document.getElementById('order-modal').style.display = 'flex';
};

function closeOrderModal() {
  document.getElementById('order-modal').style.display = 'none';
}
window.closeOrderModal = closeOrderModal;

function _updateModalDirectionBtn() {
  const longBtn = document.getElementById('modal-direction-long');
  const shortBtn = document.getElementById('modal-direction-short');
  if (_modalDirection === 'LONG') {
    longBtn.style.background = '#22c55e';
    longBtn.style.color = '#fff';
    shortBtn.style.background = '#334155';
    shortBtn.style.color = '#94a3b8';
  } else {
    shortBtn.style.background = '#ef4444';
    shortBtn.style.color = '#fff';
    longBtn.style.background = '#334155';
    longBtn.style.color = '#94a3b8';
  }
  _updateSuggestedQty();
}

// 建议数量 = 权益 × 单笔风险% / |开仓价 - 止损价|（仅提示，不自动填数量）
function _updateSuggestedQty() {
  const target = document.getElementById('modal-suggested');
  if (!target) return;
  const settings = getRiskSettings() || {};
  const equity = Number(settings.equity);
  const riskPct = Number(settings.risk_per_trade_pct || 1);
  const entry = parseFloat(document.getElementById('modal-price')?.value);
  const sl = parseFloat(document.getElementById('modal-stop-loss')?.value);

  if (!equity || !entry || !sl || entry <= 0 || entry === sl) {
    target.textContent = settings.equity
      ? '建议数量：填写开仓价与止损价后显示'
      : '建议数量：请先在「风险设置」配置账户权益';
    return;
  }
  const qty = equity * riskPct / 100 / Math.abs(entry - sl);
  target.textContent = `建议数量：${qty.toFixed(6)}（按单笔风险 ${riskPct}%，仅提示）`;
}

document.addEventListener('click', function(e) {
  if (e.target.id === 'modal-direction-long') {
    _modalDirection = 'LONG';
    _updateModalDirectionBtn();
  } else if (e.target.id === 'modal-direction-short') {
    _modalDirection = 'SHORT';
    _updateModalDirectionBtn();
  } else if (e.target.id === 'modal-confirm') {
    _submitOrder();
  } else if (e.target.id === 'risk-confirm') {
    _saveRiskModal();
  }
});

// 开仓价 / 止损价变化时实时更新建议数量
['modal-price', 'modal-stop-loss'].forEach(id => {
  document.getElementById(id)?.addEventListener('input', _updateSuggestedQty);
});

async function _submitOrder() {
  const symbol = document.getElementById('modal-symbol').value;
  const price = parseFloat(document.getElementById('modal-price').value);
  const quantity = parseFloat(document.getElementById('modal-quantity').value) || 0;
  const note = document.getElementById('modal-note').value;
  const stopLoss = document.getElementById('modal-stop-loss').value;
  const takeProfit = document.getElementById('modal-take-profit').value;

  if (!symbol || !price || price <= 0) {
    alert('请输入有效的价格');
    return;
  }

  try {
    const { createOrder } = await import('./stores/orderStore.js');
    await createOrder(symbol, _modalDirection, price, quantity, note, stopLoss, takeProfit);
    closeOrderModal();
    // 通知订单模块刷新
    const { refreshOrders } = await import('./stores/orderStore.js');
    const { renderOrders } = await import('./render/OrderCard.js');
    await refreshOrders();
    renderOrders();
  } catch (e) {
    alert(`开单失败: ${e.message}`);
  }
}

// ============================================================
// 风险设置模态框
// ============================================================
async function _openRiskModal() {
  try {
    const settings = await fetchRiskSettings();
    document.getElementById('risk-equity').value = settings.equity ?? '';
    document.getElementById('risk-per-trade').value = settings.risk_per_trade_pct ?? 1;
    document.getElementById('risk-portfolio').value = settings.max_portfolio_risk_pct ?? 6;
    document.getElementById('risk-concentration').value = settings.max_symbol_concentration_pct ?? 50;
  } catch (e) {
    // 读取失败也允许填写后保存
  }
  document.getElementById('risk-modal').style.display = 'flex';
}
window.__openRiskModal = _openRiskModal;

function closeRiskModal() {
  document.getElementById('risk-modal').style.display = 'none';
}
window.closeRiskModal = closeRiskModal;

async function _saveRiskModal() {
  const equityText = document.getElementById('risk-equity').value.trim();
  const equity = equityText === '' ? null : Number(equityText);
  const payload = {
    equity,
    risk_per_trade_pct: Number(document.getElementById('risk-per-trade').value) || 1,
    max_portfolio_risk_pct: Number(document.getElementById('risk-portfolio').value) || 6,
    max_symbol_concentration_pct: Number(document.getElementById('risk-concentration').value) || 50,
  };
  if (equity !== null && (!Number.isFinite(equity) || equity <= 0)) {
    alert('账户权益必须大于 0，留空表示未配置');
    return;
  }
  try {
    await saveRiskSettings(payload);
    closeRiskModal();
    const { renderOrders } = await import('./render/OrderCard.js');
    renderOrders();
    _updateSuggestedQty();
  } catch (e) {
    alert(`保存失败: ${e.message}`);
  }
}

// 版本号来自后端 /health，保证界面与真正运行的进程一致
async function loadVersion() {
  const target = document.querySelector('[data-app-version]');
  if (!target) return;
  try {
    const res = await fetch(`${apiBase}/health`, { cache: 'no-store' });
    const data = await res.json();
    if (data && data.version) target.textContent = `v${data.version}`;
  } catch (error) {
    // 后端未就绪时保留占位，不打断主流程
  }
}

// 顶栏吸顶：Tab 行始终可见；页头在滚动时压缩成紧凑一行
function initStickyHeader() {
  const header = document.querySelector('header');
  const tabs = document.querySelector('.tabs');
  if (!header || !tabs) return;
  const root = document.documentElement;
  const syncHeights = () => {
    root.style.setProperty('--header-h', `${header.offsetHeight}px`);
    root.style.setProperty('--tabs-h', `${tabs.offsetHeight}px`);
  };
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(syncHeights);
    ro.observe(header);
    ro.observe(tabs);
  }
  // padding 过渡期间 ResizeObserver 可能只回调中间值，过渡结束与兜底定时各同步一次
  header.addEventListener('transitionend', syncHeights);
  syncHeights();
  let compact = false;
  const apply = () => {
    const y = window.scrollY || window.pageYOffset || 0;
    if (!compact && y > 32) {
      compact = true;
      header.classList.add('compact');
      setTimeout(syncHeights, 200);
    } else if (compact && y < 12) {
      compact = false;
      header.classList.remove('compact');
      setTimeout(syncHeights, 200);
    }
  };
  window.addEventListener('scroll', apply, { passive: true });
  apply();
}

// 初始化
/** 诊断包导出：日志 + 环境/配置摘要，后端已脱敏；保留最近 10 份 */
function initDiagnosticsExport() {
  const btn = document.querySelector('[data-diagnostics-export]');
  if (!btn) return;
  btn.addEventListener('click', async () => {
    const original = btn.textContent;
    btn.disabled = true;
    btn.textContent = '导出中…';
    try {
      const headers = {};
      if (window.__OKE_TOKEN) headers['x-oke-token'] = window.__OKE_TOKEN;
      const res = await fetch('/api/v3/diagnostics/export', { headers, cache: 'no-store' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const blob = await res.blob();
      const disposition = res.headers.get('content-disposition') || '';
      const match = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(disposition);
      const name = match ? decodeURIComponent(match[1]) : 'oke_diagnostics.zip';
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = name;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      const savedPath = decodeURIComponent(res.headers.get('x-diagnostics-path') || '');
      showToast(savedPath
        ? `诊断包已保存到：${savedPath}`
        : '诊断包已导出（已自动去除密钥）');
    } catch (error) {
      showToast(`诊断包导出失败：${error.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = original;
    }
  });
}

// 设置小窗：左侧导航切换口径 / 关于 / 授权管理 / 诊断 / 出口代理
function initInfoPanels() {
  const settings = document.getElementById('settings-overlay');
  if (!settings) return;
  const navItems = Array.from(settings.querySelectorAll('[data-settings-tab]'));
  const sections = Array.from(settings.querySelectorAll('[data-settings-section]'));
  const apiHeaders = () => {
    const headers = {};
    if (window.__OKE_TOKEN) headers['x-oke-token'] = window.__OKE_TOKEN;
    return headers;
  };
  const setText = (selector, text) => {
    const node = document.querySelector(selector);
    if (node) node.textContent = text;
  };
  const postJson = async (url, body) => {
    const headers = { ...apiHeaders(), 'Content-Type': 'application/json' };
    const res = await fetch(url, {
      method: 'POST',
      headers,
      body: JSON.stringify(body),
      cache: 'no-store',
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    return data;
  };

  const loadAbout = async () => {
    setText('[data-about-version]', '读取中…');
    setText('[data-about-app-dir]', '读取中…');
    setText('[data-about-data-dir]', '读取中…');
    setText('[data-about-storage]', '读取中…');
    setText('[data-about-diagnostics]', '读取中…');
    setText('[data-about-disclaimer-version]', '读取中…');
    setText('[data-about-disclaimer-state]', '读取中…');
    setText('[data-about-disclaimer-time]', '读取中…');
    try {
      const [envRes, credRes, locRes] = await Promise.all([
        fetch('/api/v3/diagnostics/environment', { headers: apiHeaders(), cache: 'no-store' }),
        fetch('/api/v3/credentials', { headers: apiHeaders(), cache: 'no-store' }),
        fetch('/api/v3/settings/locations', { headers: apiHeaders(), cache: 'no-store' }),
      ]);
      if (!envRes.ok || !credRes.ok || !locRes.ok) throw new Error('需要从桌面程序内打开');
      const env = await envRes.json();
      const cred = await credRes.json();
      const loc = await locRes.json();
      setText('[data-about-version]', env.app_version || '--');
      setText('[data-about-app-dir]', env.app_dir || '--');
      setText('[data-about-data-dir]', loc.data_dir || env.data_dir || '--');
      setText('[data-about-storage]', cred.storage_dir || '--');
      setText('[data-about-diagnostics]', loc.diagnostics_dir || '--');
      const pending = [];
      if (loc.data_pending_restart) {
        pending.push(`数据目录 → ${loc.data_pending_target}`);
      }
      if (loc.credentials_pending_restart) {
        pending.push(`凭证存储 → ${loc.credentials_pending_target}`);
      }
      const pendingEl = document.querySelector('[data-about-pending]');
      if (pendingEl) {
        pendingEl.hidden = pending.length === 0;
        pendingEl.textContent = pending.length
          ? `已登记迁移：${pending.join('；')}。退出并重新打开程序后自动完成，当前仍使用原位置。`
          : '';
      }
      const migrationEl = document.querySelector('[data-about-migration]');
      if (migrationEl) {
        const last = loc.last_migration;
        if (!last || !last.kind) {
          migrationEl.hidden = true;
          migrationEl.textContent = '';
        } else {
          const label = LOCATION_LABELS[last.kind] || last.kind;
          const statusText = {
            completed: '完成',
            partial: '部分完成',
            failed: '失败',
            pending_restart: '待重启',
          }[last.status] || last.status || '未知';
          const when = last.at ? new Date(last.at).toLocaleString('zh-CN') : '';
          let text = `上次迁移${when ? `（${when}）` : ''}：${label} ${statusText}`;
          const kept = last.source_kept_files || [];
          if (last.status === 'partial') {
            const reasons = kept.slice(0, 5)
              .map((item) => `${item.path}：${item.detail || item.reason || '未能删除'}`)
              .join('；');
            text += `。旧位置保留了 ${kept.length} 个文件（${reasons}${kept.length > 5 ? ' 等' : ''}），位置在 ${last.from}，确认无用后可手动删除。`;
          } else if (last.status === 'failed') {
            text += `。${last.message || '迁移未完成'}；仍使用原位置 ${last.from}。`;
          } else if (last.status === 'completed') {
            text += `，新位置为 ${last.to}，旧位置已清理。`;
          } else if (last.to) {
            text += `，目标位置 ${last.to}。`;
          }
          migrationEl.hidden = false;
          migrationEl.textContent = text;
        }
      }
      const disclaimer = cred.disclaimer || {};
      setText('[data-about-disclaimer-version]', disclaimer.version || '--');
      setText('[data-about-disclaimer-state]', disclaimer.accepted ? '已确认' : '未确认');
      setText('[data-about-disclaimer-time]', disclaimer.accepted_at
        ? new Date(disclaimer.accepted_at).toLocaleString('zh-CN')
        : '—');
    } catch (error) {
      setText('[data-about-version]', '读取失败');
      setText('[data-about-data-dir]', error.message);
      setText('[data-about-storage]', '—');
      setText('[data-about-diagnostics]', '—');
    }
  };

  const loadCredSummary = async () => {
    setText('[data-settings-cred-state]', '读取中…');
    setText('[data-settings-cred-count]', '读取中…');
    setText('[data-settings-cred-storage]', '读取中…');
    try {
      const res = await fetch('/api/v3/credentials', { headers: apiHeaders(), cache: 'no-store' });
      if (!res.ok) throw new Error('需要从桌面程序内打开');
      const cred = await res.json();
      setText('[data-settings-cred-state]', cred.has_active ? '已接入只读凭证' : '未接入（仅行情）');
      setText('[data-settings-cred-count]', `${(cred.profiles || []).length} 套`);
      setText('[data-settings-cred-storage]', cred.storage_dir || '--');
    } catch (error) {
      setText('[data-settings-cred-state]', '读取失败');
      setText('[data-settings-cred-count]', '—');
      setText('[data-settings-cred-storage]', error.message);
    }
  };

  const LOCATION_LABELS = { data: '数据目录', credentials: '凭证存储', diagnostics: '诊断包位置' };

  const changeLocation = async (btn) => {
    const kind = btn.dataset.changeLocation;
    const label = LOCATION_LABELS[kind] || '目录';
    const original = btn.textContent;
    btn.disabled = true;
    btn.textContent = '选择中…';
    try {
      const picked = await postJson('/api/v3/settings/pick-directory', { title: `选择${label}` });
      if (!picked.path) return;
      const tip = kind === 'diagnostics'
        ? `诊断包以后保存到：\n${picked.path}\n\n继续吗？`
        : `将把${label}迁移到：\n${picked.path}\n\n退出并重新打开程序后自动完成迁移；复制和校验通过后才删除原位置副本。继续吗？`;
      if (!window.confirm(tip)) return;
      btn.textContent = '处理中…';
      const result = await postJson('/api/v3/settings/migrate', { kind, target: picked.path });
      const kept = result.source_kept_files || [];
      if (result.status === 'pending_restart') {
        showToast(`${label}迁移已登记：退出并重新打开程序后自动迁移到 ${result.to}；当前仍使用 ${result.from}`);
      } else if (result.status === 'partial') {
        const first = kept[0] ? `${kept[0].path}（${kept[0].detail || kept[0].reason}）` : '';
        showToast(`${label}已切换到 ${result.to}，但旧位置有 ${kept.length} 个文件未能删除：${first}；详见设置 → 关于`);
      } else if (result.status === 'failed') {
        showToast(`${label}迁移失败：${result.message || '未知错误'}；仍使用原位置 ${result.from}`);
      } else {
        showToast(`${label}已切换到 ${result.to}，旧文件已清理`);
      }
      loadAbout();
    } catch (error) {
      showToast(`${label}更改失败：${error.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = original;
    }
  };

  const openDir = async (btn) => {
    const pathText = btn.closest('td')?.querySelector('.path-text')?.textContent || '';
    if (!pathText || pathText === '--') return;
    try {
      await postJson('/api/v3/settings/open-directory', { path: pathText });
    } catch (error) {
      showToast(`打开目录失败：${error.message}`);
    }
  };

  const loadProxy = async () => {
    setText('[data-proxy-source]', '检测中…');
    try {
      const data = await fetchNetworkStatus();
      if (data) renderNetwork(data);
    } catch (error) {
      setText('[data-proxy-source]', '检测失败');
    }
  };

  const show = (key) => {
    navItems.forEach((btn) => btn.classList.toggle('active', btn.dataset.settingsTab === key));
    sections.forEach((sec) => sec.classList.toggle('active', sec.dataset.settingsSection === key));
    if (key === 'about') loadAbout();
    if (key === 'credentials') loadCredSummary();
    if (key === 'proxy') loadProxy();
  };
  const open = (key = 'methodology') => {
    settings.hidden = false;
    show(key);
  };
  const close = () => { settings.hidden = true; };

  document.querySelector('[data-settings-entry]')?.addEventListener('click', () => open());
  document.querySelector('[data-settings-close]')?.addEventListener('click', close);
  settings.addEventListener('click', (event) => { if (event.target === settings) close(); });
  navItems.forEach((btn) => btn.addEventListener('click', () => show(btn.dataset.settingsTab)));
  settings.querySelector('[data-proxy-refresh]')?.addEventListener('click', loadProxy);
  // 关于页：路径行里的「更改位置 / 打开目录」按钮
  settings.querySelectorAll('[data-change-location]').forEach((btn) => {
    btn.addEventListener('click', () => changeLocation(btn));
  });
  settings.querySelectorAll('[data-open-dir]').forEach((btn) => {
    btn.addEventListener('click', () => openDir(btn));
  });
  // 打开授权弹层时收起设置，避免两层叠加
  settings.querySelector('[data-credential-entry]')?.addEventListener('click', close);
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && !settings.hidden) close();
  });
}

function init() {
  initStickyHeader();
  // 初始化订单模块
  initOrderCard();
  
  // 初始化标签页
  initTabs();
  // 恢复简单 / 专业视图（在 Tab 恢复之后执行，必要时回到概览）
  initUiMode();
  // IDE 外壳：左侧导航、顶部标签条、右侧详情面板
  initShell();
  // 窗口控制桥接：pywebview / Electron 共用同一套按钮
  initWindowBridge();

  // 多周期：后端 60 秒一轮，前端 10 秒轮询只读缓存
  const refreshMtfView = () => refreshMtf().then(() => {
    renderMtf();
    // 概览卡片也带多周期徽标，数据到达后立即重绘一次
    const snap = getSnapshot();
    if (snap) renderSnapshot(snap);
  }).catch(() => {});
  window.__okeRefreshMtf = refreshMtfView;
  refreshMtfView();
  setInterval(refreshMtfView, 10000);

  // 订单流：后端 10 秒采样一轮，前端同步 10 秒轮询
  const refreshOrderflowView = () => refreshOrderflow().then(renderOrderflow).catch(() => {});
  window.__okeRefreshOrderflow = refreshOrderflowView;
  refreshOrderflowView();
  setInterval(refreshOrderflowView, 10000);

  // 实盘（只读）：默认隐藏 Tab，也不轮询。
  // 恢复方式：backend/.env 设 OKE_PRIVATE_READ_ENABLED=true 并填好只读 Key，重启即可；
  // 本函数只在启动时判定一次，未启用时不产生任何账户请求。
  window.__okeRefreshAccount = () => refreshAccount().then(renderAccount).catch(() => {});
  const initAccountTab = async () => {
    const state = await refreshAccount().catch(() => null);
    const status = state && state.status;
    const enabled = Boolean(status && status.enabled && status.configured);
    const btn = document.getElementById('tab-btn-account');
    if (!enabled) {
      if (btn) btn.style.display = 'none';
      return;
    }
    if (btn) btn.style.display = '';
    renderAccount();
    setInterval(() => refreshAccount().then(renderAccount).catch(() => {}), 15000);
  };
  initAccountTab();
  // 授权变化后（接入/切换/移除）重新判定实盘 Tab 是否展示
  window.__okeInitAccountTab = initAccountTab;
  // API 授权：首次启动打开「连接交易所」，之后由顶栏「设置 → 授权管理」进入
  initCredentials();
  initDiagnosticsExport();
  initInfoPanels();
  
  // 添加呼吸动画
  const style = document.createElement('style');
  style.innerHTML = '@keyframes pulse { 0% { opacity: 0.6; } 50% { opacity: 1; } 100% { opacity: 0.6; } }';
  document.head.appendChild(style);
  
  // 启动
  loadVersion();
  watchFrontendChanges();
  refresh();
  renderPerformance();
  setInterval(refresh, CONFIG.refreshInterval);
  // 绩效页数据变化慢，30 秒刷新即可
  setInterval(renderPerformance, 30000);

  // 研究页：绩效质量只读视图，60 秒刷新一次，切到该 Tab 时立即拉取
  const refreshResearchView = () => renderResearch().catch(() => {});
  window.__okeRefreshResearch = refreshResearchView;
  refreshResearchView();
  setInterval(refreshResearchView, 60000);
  
  // 关闭时通知后端（热刷新/手动刷新时不通知，否则会把后端一起关掉）
  // 只在 pywebview 外壳下发送：Electron 由壳的关闭流程结束后端，页面刷新/外部跳转不能触发退出
  window.addEventListener('beforeunload', function() {
    if (window.__okeReloading) return;
    if (!window.pywebview) return;
    const token = window.__OKE_TOKEN || '';
    navigator.sendBeacon(`${apiBase}/api/shutdown?token=${encodeURIComponent(token)}`, '{}');
  });
  
  console.log(`行情终端已启动 [刷新: ${CONFIG.refreshInterval}ms, 分析: ${CONFIG.analysisInterval}ms]`);
}

// 启动
init();
