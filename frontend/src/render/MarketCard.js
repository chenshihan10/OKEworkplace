import { fmtNumber, labels, dirIcons, scoreColor, riskLabels, riskColors } from '../utils/format.js';
import { getAnalysis } from '../stores/analysisStore.js';

// 折叠状态按币种持久：轮询重绘后仍保持展开，不会自动回缩
const openCards = new Set();
let toggleBound = false;
const TYPING_TAGS = ['INPUT', 'SELECT', 'TEXTAREA'];

const ACTION_TEXT = {
  LONG: '方向偏多，等回调再考虑，别追高',
  SHORT: '方向偏空，等反弹再考虑，别追空',
  NEUTRAL: '方向不明，先观望',
};

function bindToggle(target) {
  if (toggleBound) return;
  toggleBound = true;
  // toggle 事件不冒泡，只能在捕获阶段监听
  target.addEventListener('toggle', (event) => {
    const details = event.target;
    if (!details || !details.classList || !details.classList.contains('card-more')) return;
    const card = details.closest('[data-card-symbol]');
    if (!card) return;
    if (details.open) openCards.add(card.dataset.cardSymbol);
    else openCards.delete(card.dataset.cardSymbol);
  }, true);
}

function dirTextOf(dir) {
  return dir === 'LONG' ? labels.directionLong : dir === 'SHORT' ? labels.directionShort : labels.directionNeutral;
}

function changeHtml(ticker) {
  if (ticker.change_24h === null || ticker.change_24h === undefined) return '';
  const v = Number(ticker.change_24h);
  if (!Number.isFinite(v)) return '';
  return `<span class="change-pill ${v >= 0 ? 'up' : 'down'}">${v >= 0 ? '+' : ''}${v.toFixed(2)}%</span>`;
}

/** 二级信息：综合参考指数 + 同向指标数（5 项指标里 N 项同向） */
function scoreSummary(analysis, dir) {
  const items = (analysis.decision_trace && analysis.decision_trace.items) || [];
  const score = analysis.score != null ? `${analysis.score}/100` : '—';
  if (!items.length || dir === 'NEUTRAL') return `综合参考指数 ${score}`;
  const same = items.filter((item) => item.direction === dir).length;
  return `综合参考指数 ${score} · ${items.length} 项指标里 ${same} 项同向`;
}

function simpleCard(item, ticker, analysis) {
  const dir = analysis.direction || 'NEUTRAL';
  const pos = analysis.position || {};
  const risk = analysis.risk;
  const riskText = riskLabels[risk] || '未知';
  const riskColor = riskColors[risk] || '#94a3b8';
  const riskReason = (analysis.risk_factors && analysis.risk_factors[0])
    || (pos.available ? `${pos.vol_regime_label || '波动正常'}` : '暂无额外风险提示');

  if (analysis.isSyncing || analysis.score == null) {
    const pending = analysis.isSyncing
      ? `⌛ 正在加载数据 (~${analysis.estimated_data_size})，预计需 ${analysis.estimated_wait_time}`
      : '指标准备中…';
    return `
      <article class="market-card" data-card-symbol="${item.symbol}">
        <div class="market-top">
          <div><span class="symbol">${item.symbol}</span><span class="alias">${item.alias || item.timeframe || ''}</span></div>
          <div class="simple-price">
            <span class="price">${fmtNumber(ticker.price)}</span>
            ${changeHtml(ticker)}
          </div>
        </div>
        <div style="color:#f59e0b;font-size:0.85rem;animation:pulse 1.5s infinite;">${pending}</div>
      </article>`;
  }

  const positionLine = pos.available
    ? `<span>最多用 <strong style="color:#e2e8f0;">≤ ${pos.suggested_position_pct ?? '-'}%</strong> 资金</span>`
    : `<span>仓位建议暂不可用</span>`;

  return `
    <article class="market-card" data-card-symbol="${item.symbol}">
      <div class="market-top">
        <div>
          <span class="symbol">${item.symbol}</span>
          <span class="alias">${item.alias || item.timeframe || ''}</span>
        </div>
        <div class="simple-price">
          <span class="price">${fmtNumber(ticker.price)}</span>
          ${changeHtml(ticker)}
        </div>
      </div>

      <div class="simple-direction">
        <span>${dirIcons[dir] || '⚪'} <strong style="color:${dir === 'LONG' ? '#22c55e' : dir === 'SHORT' ? '#ef4444' : '#94a3b8'};">${dirTextOf(dir)}</strong></span>
        <span class="simple-action">${ACTION_TEXT[dir]}</span>
      </div>

      <div class="simple-facts">
        ${positionLine}
        <span>风险 <strong style="color:${riskColor};">${riskText}</strong><span class="simple-risk-reason"> · ${riskReason}</span></span>
      </div>

      <details class="card-more"${openCards.has(item.symbol) ? ' open' : ''}>
        <summary>评分与更多</summary>
        <div class="simple-score">${scoreSummary(analysis, dir)}</div>
        <div class="simple-extra">
          <span>标记价 <strong>${fmtNumber(analysis.mark_price)}</strong></span>
          <span>指数价 <strong>${fmtNumber(analysis.index_price)}</strong></span>
          <span>价差 <strong>${fmtNumber(analysis.mark_index_spread)}</strong></span>
        </div>
        <div style="margin-top:10px;text-align:right;">
          <button data-focus-key="open-order-${item.symbol}"
                  onclick="window.__openOrderModal('${item.symbol}', ${ticker.price || 0})"
                  style="padding:6px 16px;background:#2563eb;color:#fff;border:none;border-radius:6px;cursor:pointer;font-size:0.85rem;font-weight:600;">
            📝 记录一笔持仓
          </button>
        </div>
      </details>
    </article>`;
}

function proCard(item, ticker, analysis, signal, mtf) {
  const hasData = ticker.price != null;
  const macd = signal.macd || {};

  // v3.0：市场状态（纯规则），数据缺失时不显示
  const regime = analysis.market_regime || {};
  const regimeLabel = regime.regime && regime.regime !== "UNKNOWN" ? regime.label : "";

  // 市场状态 / 方向
  let stateText = "-";
  let scoreText = "-/100";
  let dir = 'NEUTRAL';

  if (analysis.isSyncing) {
    stateText = `<span style="color: #f59e0b; font-size: 0.75rem; animation: pulse 1.5s infinite;">⌛ 正在加载数据 (~${analysis.estimated_data_size})</span>`;
    scoreText = `<span style="color: #94a3b8; font-size: 0.75rem;">预计需 ${analysis.estimated_wait_time}</span>`;
  } else if (analysis.score != null) {
    dir = analysis.direction || "NEUTRAL";
    const icon = dirIcons[dir] || "❓";
    const sc = scoreColor(analysis.score);
    stateText = `${icon} ${dirTextOf(dir)}`;
    // 中性方向不显示 0% 可信度；level 恒为“参考”，不再展示
    const confidence = dir !== "NEUTRAL" && analysis.confidence
      ? ` 可信度 ${analysis.confidence}%` : "";
    scoreText = `<span style="color:${sc};font-weight:bold;">${analysis.score || "-"}/100</span><span style="color:#94a3b8;font-size:0.75rem;margin-left:4px;">${confidence}</span>`;
  }

  // 多周期徽标（旁路展示，不参与评分；仅专业视图显示）
  let mtfLine = "";
  if (mtf && (mtf.timeframes || []).length) {
    const badges = mtf.timeframes.map(tf => {
      const icon = dirIcons[tf.direction] || "⚪";
      return `<span style="border:1px solid #334155;border-radius:3px;padding:0 5px;">${tf.timeframe} ${icon}${tf.score ?? "-"}</span>`;
    }).join("");
    const counter = mtf.counter_trend
      ? `<span style="color:#f59e0b;">⚠ 逆大周期</span>`
      : "";
    mtfLine = `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px;font-size:0.72rem;color:#94a3b8;">${badges}${counter}</div>`;
  }

  // 波动率与仓位建议（v2.5.2：方向不再给交易门槛，重心转向风险度量）
  const pos = analysis.position || {};
  const posLine = pos.available
    ? `<div style="font-size:0.78rem;color:#cbd5e1;">仓位建议: <strong style="color:#e2e8f0;">≤ ${pos.suggested_position_pct ?? "-"}%</strong><span style="color:#94a3b8;"> · ${pos.vol_regime_label || "-"}（ATR ${pos.atr_pct}%）</span></div>`
    : "";

  return `
    <article class="market-card" data-card-symbol="${item.symbol}">
      <div class="market-top">
        <div>
          <span class="symbol">${item.symbol}</span>
          <span class="alias">${item.alias || item.timeframe || ""}</span>
        </div>
        <div style="display:flex;align-items:center;gap:8px;">
          ${regimeLabel ? `<span style="font-size:0.72rem;color:#94a3b8;border:1px solid #334155;border-radius:4px;padding:1px 6px;" title="市场状态：${regimeLabel}">${regimeLabel}</span>` : ""}
          ${hasData ? "" : '<span class="source source-fallback">数据不可用</span>'}
        </div>
      </div>

      <div class="market-price-row">
        <div style="display:flex;align-items:baseline;gap:10px;">
          <div class="price">${fmtNumber(ticker.price)}</div>
          ${changeHtml(ticker)}
        </div>
        <div class="market-meta">
          <div>方向: <strong>${stateText}</strong></div>
          <div>评分: <strong>${scoreText}</strong></div>
          ${posLine}
        </div>
      </div>

      <details class="card-more"${openCards.has(item.symbol) ? " open" : ""}>
        <summary>更多指标与操作</summary>
        <div class="metric-grid">
          <div><label>${labels.bid}</label><strong>${fmtNumber(ticker.bid_px)}</strong></div>
          <div><label>${labels.ask}</label><strong>${fmtNumber(ticker.ask_px)}</strong></div>
          <div><label>${labels.macd}</label><strong>${fmtNumber(macd.diff)} / ${fmtNumber(macd.dea)}</strong></div>
        </div>
        ${mtfLine}
        <!-- v2.2：标记价 / 指数价 -->
        <div style="display:flex;gap:12px;margin-top:8px;font-size:0.75rem;color:#94a3b8;border-top:1px solid #1e293b;padding-top:6px;">
          <span>标记价: <strong>${fmtNumber(analysis.mark_price)}</strong></span>
          <span>指数价: <strong>${fmtNumber(analysis.index_price)}</strong></span>
          <span>价差: <strong>${fmtNumber(analysis.mark_index_spread)}</strong></span>
        </div>
        <!-- v2.3：记录持仓按钮 -->
        <div style="margin-top:10px;text-align:right;border-top:1px solid #1e293b;padding-top:8px;">
          <button data-focus-key="open-order-${item.symbol}"
                  onclick="window.__openOrderModal('${item.symbol}', ${ticker.price || 0})"
                  style="padding:6px 16px;background:#2563eb;color:#fff;border:none;border-radius:6px;cursor:pointer;font-size:0.85rem;font-weight:600;">
            📝 记录一笔持仓
          </button>
        </div>
      </details>
    </article>`;
}

export function renderMarketCards(items, prices, signals, mtfItems = []) {
  const target = document.querySelector("[data-market-grid]");
  if (!target) return;
  bindToggle(target);

  // 正在输入时整轮跳过：重建节点会丢焦点、丢已输入内容
  const active = document.activeElement;
  const activeInside = !!(active && target.contains(active));
  if (activeInside && TYPING_TAGS.includes(active.tagName)) return;
  const focusKey = activeInside ? active.getAttribute('data-focus-key') : null;

  const simple = document.body.getAttribute('data-mode') === 'simple';
  const mtfMap = {};
  for (const mtf of mtfItems || []) mtfMap[mtf.symbol] = mtf;

  target.innerHTML = items.map((item) => {
    const ticker = prices[item.symbol] || {};
    const signal = signals[item.symbol] || {};
    const analysis = getAnalysis(item.symbol) || {};
    return simple
      ? simpleCard(item, ticker, analysis)
      : proCard(item, ticker, analysis, signal, mtfMap[item.symbol]);
  }).join("");

  // 重绘后恢复焦点（按钮等可聚焦元素），避免轮询把焦点抢走
  if (focusKey) {
    const restored = target.querySelector(`[data-focus-key="${focusKey}"]`);
    if (restored && typeof restored.focus === 'function') restored.focus({ preventScroll: true });
  }
}
