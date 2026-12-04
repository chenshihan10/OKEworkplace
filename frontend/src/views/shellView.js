import { getAnalysis } from '../stores/analysisStore.js';
import { getPrices } from '../stores/marketStore.js';
import { switchTab } from './tabManager.js';
import { addCoin, deleteCoin, fetchAvailableCoins } from '../api/analysis.js';
import {
  fmtNumber, dirIcons, riskLabels, riskColors,
  scoreTier, scoreTitle, confidenceTier, confidenceTitle, positionPlan,
} from '../utils/format.js';
import { getRiskSettings } from '../stores/orderStore.js';

// IDE 外壳：左侧导航、顶部标签条、右侧详情面板。
// 只读取现有 store 的展示数据，不参与评分/风控/交易/回测计算。
const NAV_KEY = 'oke.navCollapsed';
const INSPECTOR_KEY = 'oke.inspectorHidden.v2';
const SYMBOL_KEY = 'oke.selectedSymbol';

const INDICATOR_LABELS = {
  ema: 'EMA 趋势',
  rsi: 'RSI 强弱',
  macd: 'MACD 动能',
  oi: '持仓量变化',
  volume: '成交量',
  funding: '资金费率',
};

let selectedSymbol = '';
let lastHtml = '';
let lastWatchHtml = '';
let coinOptionsLoaded = false;
let bound = false;

function readFlag(key) {
  try {
    return localStorage.getItem(key) === '1';
  } catch (e) {
    return false;
  }
}

function writeFlag(key, value) {
  try {
    localStorage.setItem(key, value ? '1' : '0');
  } catch (e) {
    // 隐私模式下忽略
  }
}

function dirClass(dir) {
  return dir === 'LONG' ? 'dir-long' : dir === 'SHORT' ? 'dir-short' : 'dir-neutral';
}

function dirText(dir) {
  return dir === 'LONG' ? '看涨' : dir === 'SHORT' ? '看跌' : '看不清';
}

function applyChromeState() {
  const inspectorHidden = readFlag(INSPECTOR_KEY);
  document.body.setAttribute('data-nav', readFlag(NAV_KEY) ? 'collapsed' : 'expanded');
  document.body.setAttribute('data-inspector', inspectorHidden ? 'hidden' : 'shown');

  // 所有入口共用同一份状态：标题栏按钮、左侧导航按钮、副页内的收起按钮
  document.querySelectorAll('[data-inspector-toggle]').forEach((btn) => {
    btn.setAttribute('aria-pressed', inspectorHidden ? 'false' : 'true');
    btn.title = inspectorHidden ? '展开右侧详情面板' : '收起右侧详情面板';
  });
}

/** 收起 / 展开副页的唯一写入口，避免多个入口各写各的状态 */
function setInspectorHidden(hidden) {
  writeFlag(INSPECTOR_KEY, hidden);
  applyChromeState();
}

export function getSelectedSymbol() {
  return selectedSymbol;
}

export function selectSymbol(symbol) {
  if (!symbol) return;
  selectedSymbol = symbol;
  try {
    localStorage.setItem(SYMBOL_KEY, symbol);
  } catch (e) {
    // 忽略
  }
  // 从卡片/信号选中时，如果副页收起了，自动展开
  if (readFlag(INSPECTOR_KEY)) setInspectorHidden(false);
  lastHtml = '';
  renderDetailPanel(true);
}

/** 顶部标签条：镜像左侧当前可见 Tab，点击可切换 */
export function renderTopTabs() {
  const box = document.querySelector('[data-ide-tabbar]');
  if (!box) return;

  const mode = document.body.getAttribute('data-mode') === 'pro' ? 'pro' : 'simple';
  document.querySelectorAll('[data-ide-mode-label]').forEach((el) => {
    el.textContent = mode === 'pro' ? '专业模式' : '简单模式';
  });
  const statusMode = document.querySelector('[data-status-mode]');
  if (statusMode) statusMode.textContent = mode === 'pro' ? '专业' : '简单';

  const tabs = [...document.querySelectorAll('.tab')].filter((tab) => (
    tab.getAttribute('data-tab') && tab.offsetParent !== null
  ));
  const active = document.querySelector('.tab.active')?.getAttribute('data-tab') || 'overview';

  box.innerHTML = tabs.map((tab) => {
    const name = tab.getAttribute('data-tab');
    return `<button type="button" class="ide-tab-chip${name === active ? ' active' : ''}" data-ide-tab="${name}">
      <span class="chip-dot"></span>${tab.textContent.trim()}
    </button>`;
  }).join('');
}

/** 简单模式顶部币种标签条：与专业视图的币种列表共用同一份 watch_items */
export function renderCoinTabs(items) {
  const box = document.querySelector('[data-coin-tabs]');
  if (!box) return;
  const symbols = (items || []).map((item) => item.symbol).filter(Boolean);

  // 选中的币种被删除（本页或其他入口）时回退到第一个或空状态
  if (selectedSymbol && !symbols.includes(selectedSymbol)) {
    if (symbols.length) selectSymbol(symbols[0]);
    else clearDetail();
  }

  const html = symbols.length
    ? symbols.map((symbol) => `
        <div class="ide-coin-tab${symbol === selectedSymbol ? ' active' : ''}">
          <button type="button" class="ide-coin-name" data-coin-select="${symbol}" title="查看 ${symbol}">${symbol}</button>
          <button type="button" class="ide-coin-del" data-coin-remove="${symbol}" title="从自选删除 ${symbol}">×</button>
        </div>`).join('')
    : '<div class="ide-coin-empty">还没有自选币种</div>';

  if (html === lastWatchHtml) return;
  lastWatchHtml = html;
  const prevScroll = box.scrollLeft;
  box.innerHTML = html;
  box.scrollLeft = prevScroll;
}

async function fillCoinOptions() {
  if (coinOptionsLoaded) return;
  const datalist = document.querySelector('[data-coin-options]');
  if (!datalist) return;
  try {
    const coins = await fetchAvailableCoins();
    datalist.innerHTML = coins.slice(0, 400)
      .map((coin) => `<option value="${coin.symbol}"></option>`).join('');
    coinOptionsLoaded = true;
  } catch (e) {
    // 可用币种加载失败时仍允许手动输入
  }
}

function toggleCoinAddPanel(show) {
  const panel = document.querySelector('[data-coin-add-panel]');
  if (!panel) return;
  const visible = show === undefined ? panel.hidden : show;
  panel.hidden = !visible;
  if (visible) {
    fillCoinOptions();
    document.querySelector('[data-coin-input]')?.focus();
  }
}

async function addCoinSymbol() {
  const input = document.querySelector('[data-coin-input]');
  if (!input) return;
  const raw = input.value.trim();
  if (!raw) { input.focus(); return; }
  const btn = document.querySelector('[data-coin-add]');
  if (btn) btn.disabled = true;
  try {
    const symbol = await addCoin(raw);
    input.value = '';
    toggleCoinAddPanel(false);
    if (typeof window.refresh === 'function') await window.refresh();
    selectSymbol(symbol);
    switchTab('overview');
  } catch (e) {
    window.alert(`添加失败：${e.message}`);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function removeCoinSymbol(symbol) {
  const nextSymbols = [...document.querySelectorAll('[data-coin-select]')]
    .map((el) => el.getAttribute('data-coin-select'))
    .filter((item) => item && item !== symbol);
  try {
    await deleteCoin(symbol);
    if (selectedSymbol === symbol) {
      if (nextSymbols.length) selectSymbol(nextSymbols[0]);
      else clearDetail();
    }
    if (typeof window.refresh === 'function') window.refresh();
  } catch (e) {
    window.alert(`删除失败：${e.message}`);
  }
}

function clearDetail() {
  selectedSymbol = '';
  lastHtml = '';
  lastWatchHtml = '';
  try { localStorage.removeItem(SYMBOL_KEY); } catch (e) { /* 忽略 */ }
  const box = document.querySelector('[data-inspector-body]');
  if (box) {
    box.innerHTML = '<div class="ins-empty">还没有自选币种，点上方「＋」添加一个后这里会显示它的指标依据、关键价位与仓位风险。</div>';
  }
}

function indicatorRows(items) {
  if (!items.length) {
    return '<div class="ins-empty">指标依据还在准备中，稍后再看。</div>';
  }
  return items.map((item) => {
    const label = INDICATOR_LABELS[item.indicator] || item.indicator;
    const weight = Math.max(0, Math.min(1, Number(item.weight) || 0));
    return `
      <div class="ins-ind">
        <div class="ins-ind-head">
          <span class="ins-ind-name">${label}</span>
          <span class="ins-ind-dir ${dirClass(item.direction)}">${dirText(item.direction)} · ${Math.round(weight * 100)}%</span>
        </div>
        <div class="ins-bar"><span style="width:${Math.round(weight * 100)}%"></span></div>
        <div class="ins-ind-desc">${item.description || ''}</div>
      </div>`;
  }).join('');
}

function renderDetailHtml(symbol) {
  const ticker = getPrices()[symbol] || {};
  const analysis = getAnalysis(symbol) || {};

  if (!analysis || analysis.score == null) {
    return `
      <div class="ins-symbol">
        <div>
          <div class="ins-symbol-name">${symbol}</div>
          <div class="ins-symbol-sub">指标准备中</div>
        </div>
        <div class="ins-symbol-price">${fmtNumber(ticker.price)}</div>
      </div>
      <div class="ins-empty">正在等待这个币种的分析数据，行情和分析会自动刷新。</div>`;
  }

  const dir = analysis.direction || 'NEUTRAL';
  const riskText = riskLabels[analysis.risk] || '未知';
  const riskColor = riskColors[analysis.risk] || '#8b949e';
  const change = ticker.change_24h;
  const changeHtml = change === null || change === undefined
    ? ''
    : `<div class="ins-change ${Number(change) >= 0 ? 'up' : 'down'}">${Number(change) >= 0 ? '+' : ''}${Number(change).toFixed(2)}%</div>`;
  const items = (analysis.decision_trace && analysis.decision_trace.items) || [];
  const reasons = (analysis.reasons || []).slice(0, 3).map((r) => String(r).replace(/[。；;]+$/, '')).filter(Boolean);
  const pos = analysis.position || {};
  const regime = analysis.market_regime || {};
  const same = items.filter((item) => item.direction === dir && dir !== 'NEUTRAL').length;
  const confidence = dir !== 'NEUTRAL' && analysis.confidence
    ? `<span class="ins-tag" title="${confidenceTitle(analysis.confidence)}">可信度 ${confidenceTier(analysis.confidence)}</span>`
    : '';
  const plan = positionPlan(pos, getRiskSettings()?.equity);
  const amountText = plan.available && plan.amount !== null
    ? `约 ${fmtNumber(plan.amount, plan.amount >= 100 ? 0 : 2)} USDT`
    : (plan.available ? `≤ ${plan.pct}%` : '暂不可用');
  const amountNote = !plan.available
    ? ''
    : (plan.amount !== null
      ? `<div class="ins-note">按账户权益 ${fmtNumber(plan.equity, 0)} USDT × ${plan.pct}% 计算</div>`
      : '<div class="ins-note">账户权益未配置，先显示比例；在「设置 → 风险设置」填写权益后可换算金额。</div>');

  return `
    <div class="ins-symbol">
      <div>
        <div class="ins-symbol-name">${symbol}</div>
        <div class="ins-symbol-sub">${analysis.position_timeframe || ''}</div>
      </div>
      <div>
        <div class="ins-symbol-price">${fmtNumber(ticker.price)}</div>
        ${changeHtml}
      </div>
    </div>

    <div class="ins-tags">
      <span class="ins-tag ${dirClass(dir)}">${dirIcons[dir] || ''} ${dirText(dir)}</span>
      <span class="ins-tag" title="${scoreTitle(analysis.score)}">参考指数 ${scoreTier(analysis.score)}</span>
      <span class="ins-tag" style="color:${riskColor};border-color:${riskColor}55;">风险 ${riskText}</span>
      ${confidence}
      ${regime.label && regime.regime !== 'UNKNOWN' ? `<span class="ins-tag">${regime.label}</span>` : ''}
    </div>
    <div class="ins-note">参考指数看五项指标是否同向；可信度看同向指标数、评分强度与波动。两者都不代表涨跌概率。</div>

    <div class="ins-section">
      <div class="ins-section-title">指标依据</div>
      ${indicatorRows(items)}
    </div>

    <div class="ins-section">
      <div class="ins-section-title">同向与结论</div>
      <div class="ins-row"><span>指标同向</span><strong>${dir === 'NEUTRAL' ? '—' : `${items.length} 项里 ${same} 项`}</strong></div>
      <div class="ins-reasons" style="margin-top:4px;">${reasons.length ? reasons.join('；') + '。' : '暂无补充说明。'}</div>
    </div>

    <div class="ins-section">
      <div class="ins-section-title">关键价位</div>
      <div class="ins-row"><span>标记价</span><strong>${fmtNumber(analysis.mark_price)}</strong></div>
      <div class="ins-row"><span>指数价</span><strong>${fmtNumber(analysis.index_price)}</strong></div>
      <div class="ins-row"><span>价差</span><strong>${fmtNumber(analysis.mark_index_spread)}</strong></div>
      <div class="ins-row"><span>买一 / 卖一</span><strong>${fmtNumber(ticker.bid_px)} / ${fmtNumber(ticker.ask_px)}</strong></div>
    </div>

    <div class="ins-section">
      <div class="ins-section-title">仓位与风险</div>
      <div class="ins-row"><span>最多用资金</span><strong>${amountText}</strong></div>
      ${amountNote}
      <div class="ins-row"><span>波动档 · ATR</span><strong>${pos.available ? `${pos.vol_regime_label || '-'} · ${pos.atr_pct}%` : '—'}</strong></div>
      <div class="ins-row"><span>风险原因</span><strong>${(analysis.risk_factors && analysis.risk_factors[0]) || '暂无额外风险提示'}</strong></div>
    </div>

    <button type="button" class="ins-action"
            onclick="window.__openOrderModal('${symbol}', ${Number(ticker.price) || 0})">📝 记录一笔持仓</button>
  `;
}

/** 重新绘制右侧详情；内容未变时不重建，避免轮询导致滚动位置抖动 */
export function renderDetailPanel(force = false) {
  const box = document.querySelector('[data-inspector-body]');
  if (!box) return;

  // 没选过币种时自动选中第一张卡片，避免右栏长期空白
  if (!selectedSymbol) {
    const saved = (() => {
      try { return localStorage.getItem(SYMBOL_KEY) || ''; } catch (e) { return ''; }
    })();
    const first = document.querySelector('[data-card-symbol]');
    selectedSymbol = saved || (first && first.getAttribute('data-card-symbol')) || '';
  }
  if (!selectedSymbol) {
    box.innerHTML = '<div class="ins-empty">从中间工作区选择一个币种，这里会显示它的指标依据、关键价位与仓位风险。</div>';
    return;
  }

  document.querySelectorAll('.market-card.selected').forEach((el) => el.classList.remove('selected'));
  const card = document.querySelector(`[data-card-symbol="${selectedSymbol}"]`);
  if (card) card.classList.add('selected');

  const html = renderDetailHtml(selectedSymbol);
  if (!force && html === lastHtml) return;
  lastHtml = html;

  const scrollTop = box.scrollTop;
  box.innerHTML = html;
  box.scrollTop = scrollTop;
}

function bindEvents() {
  if (bound) return;
  bound = true;

  document.addEventListener('click', (event) => {
    const toggleNav = event.target.closest('[data-nav-toggle]');
    if (toggleNav) {
      writeFlag(NAV_KEY, !readFlag(NAV_KEY));
      applyChromeState();
      return;
    }

    const toggleInspector = event.target.closest('[data-inspector-toggle]');
    if (toggleInspector) {
      setInspectorHidden(!readFlag(INSPECTOR_KEY));
      return;
    }

    const closeInspector = event.target.closest('[data-inspector-close]');
    if (closeInspector) {
      setInspectorHidden(true);
      return;
    }

    const chip = event.target.closest('[data-ide-tab]');
    if (chip) {
      switchTab(chip.getAttribute('data-ide-tab'));
      return;
    }

    // 简单模式币种标签条：切换、删除、添加
    const coinSelect = event.target.closest('[data-coin-select]');
    if (coinSelect) {
      selectSymbol(coinSelect.getAttribute('data-coin-select'));
      switchTab('overview');
      return;
    }

    const coinRemove = event.target.closest('[data-coin-remove]');
    if (coinRemove) {
      removeCoinSymbol(coinRemove.getAttribute('data-coin-remove'));
      return;
    }

    const coinAddToggle = event.target.closest('[data-coin-add-toggle]');
    if (coinAddToggle) {
      toggleCoinAddPanel();
      return;
    }

    const coinAdd = event.target.closest('[data-coin-add]');
    if (coinAdd) {
      addCoinSymbol();
      return;
    }

    // 信号卡片也能选中
    const signal = event.target.closest('[data-select-symbol]');
    if (signal) {
      selectSymbol(signal.getAttribute('data-select-symbol'));
      return;
    }

    // 行情卡片：点击非交互元素区域时选中，避免抢走按钮/折叠标题的点击
    const card = event.target.closest('[data-card-symbol]');
    if (card) {
      if (event.target.closest('button, a, summary, input, select, textarea')) return;
      selectSymbol(card.getAttribute('data-card-symbol'));
    }
  });

  window.addEventListener('oke:tabchange', () => {
    renderTopTabs();
    renderDetailPanel();
  });
  window.addEventListener('oke:modechange', () => {
    renderTopTabs();
    lastHtml = '';
    renderDetailPanel(true);
  });

  const coinInput = document.querySelector('[data-coin-input]');
  if (coinInput) {
    coinInput.addEventListener('focus', fillCoinOptions);
    coinInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        addCoinSymbol();
      } else if (event.key === 'Escape') {
        toggleCoinAddPanel(false);
      }
    });
  }
}

export function initShell() {
  applyChromeState();
  bindEvents();
  renderTopTabs();
  renderDetailPanel(true);
}
