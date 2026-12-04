import {
  labels, dirIcons, riskLabels, scoreTier, scoreTitle, confidenceTier, confidenceTitle,
} from '../utils/format.js';
import { getAnalysis } from '../stores/analysisStore.js';
import { getMtfItems } from '../stores/mtfStore.js';

/** 去掉句尾标点，便于把多条理由合并成一句 */
function trimClause(text) {
  return String(text || '').trim().replace(/[。；;，,]+$/, '');
}

const RESONANCE_DIR = {
  STRONG_LONG: 'LONG',
  LONG: 'LONG',
  SHORT: 'SHORT',
  STRONG_SHORT: 'SHORT',
};
const RISK_RANK = { LOW: 2, MEDIUM: 1, HIGH: 0 };
const CONF_RANK = { 较高: 2, 中等: 1, 偏低: 0 };

/** 多周期是否支持当前方向：只做展示排序，不参与任何评分计算 */
function mtfFact(mtf, dir) {
  if (!mtf || !mtf.resonance) return { rank: 0, text: '' };
  const resDir = RESONANCE_DIR[mtf.resonance];
  if (resDir === dir) {
    const strong = String(mtf.resonance).startsWith('STRONG');
    return { rank: strong ? 3 : 2, text: strong ? '多周期强共振' : '多周期同向' };
  }
  if (resDir && dir !== 'NEUTRAL') return { rank: -1, text: '多周期方向相反' };
  if (mtf.resonance === 'MIXED') return { rank: 0, text: '多周期分歧' };
  return { rank: 0, text: '' };
}

function signalItem(signal, analysis, mtf, showWhy) {
  const dir = analysis.direction || 'NEUTRAL';
  const dirText = dir === 'LONG' ? labels.directionLong : dir === 'SHORT' ? labels.directionShort : labels.directionNeutral;
  const dirEmoji = dirIcons[dir] || '❓';
  const reasons = analysis.reasons || [];
  const riskText = riskLabels[analysis.risk] || analysis.risk || '-';
  const scoreLabel = scoreTier(analysis.score);
  const confLabel = dir !== 'NEUTRAL' ? confidenceTier(analysis.confidence) : '';

  // 刚刚发生的方向变更前置展示，只在有明确方向时出现
  const changeBadge = analysis.direction_changed && dir !== 'NEUTRAL'
    ? `<span class="signal-change-badge">🆕 刚刚转为${dirText}</span>`
    : '';

  // 多条理由合并成一句，最多取两个分句
  const reasonText = reasons.length
    ? `${reasons.slice(0, 2).map(trimClause).join('；')}。`
    : '';

  const confidence = confLabel
    ? ` · 可信度 <span title="${confidenceTitle(analysis.confidence)}">${confLabel}</span>`
    : '';

  // 「今日值得看」只展示排序依据本身，不额外造分
  const fact = mtfFact(mtf, dir);
  const why = showWhy && (fact.text || riskText || confLabel)
    ? `<div class="signal-why"><span>为什么排前面</span>${[fact.text, riskText, confLabel ? `可信度${confLabel}` : '']
      .filter(Boolean).join(' · ')}</div>`
    : '';

  return `
    <div class="signal-item ${dir.toLowerCase()}" data-select-symbol="${signal.symbol}">
      <div class="signal-header">
        <strong>${signal.symbol}</strong>
        <span class="recommendation">
          ${changeBadge}${dirEmoji} ${dirText}
        </span>
      </div>
      ${reasonText ? `<div class="signal-reason"><div>${reasonText}</div></div>` : ''}
      <p class="signal-desc">参考指数 <strong title="${scoreTitle(analysis.score)}">${scoreLabel}</strong> · ${riskText}${confidence}</p>
      ${why}
    </div>
  `;
}

export function renderSignals(signalsBySymbol) {
  const targets = document.querySelectorAll('[data-signals]');
  const counts = document.querySelectorAll('[data-signal-count]');
  if (!targets.length) return;

  // 快照 signals 是以币种为 key 的字典，对象本身没有 symbol 字段，这里把 key 补回去
  const signals = Object.entries(signalsBySymbol || {}).map(([symbol, s]) => ({ ...s, symbol }));
  const simple = document.body.getAttribute('data-mode') === 'simple';
  const mtfMap = {};
  for (const item of getMtfItems()) mtfMap[item.symbol] = item;

  // 简单视图只列有明确方向的币；专业视图保留全部
  const visible = signals.map((signal) => {
    const analysis = getAnalysis(signal.symbol) || {};
    return {
      signal,
      analysis,
      mtf: mtfMap[signal.symbol],
      riskRank: RISK_RANK[analysis.risk] ?? 0,
      confRank: CONF_RANK[confidenceTier(analysis.confidence)] ?? 0,
    };
  }).filter((row) => {
    if (!row.analysis || row.analysis.isSyncing) return false;
    if (!simple) return true;
    return row.analysis.direction === 'LONG' || row.analysis.direction === 'SHORT';
  });

  // 今日值得看：多周期共振 → 风险 → 可信度，依次比较；相同则按币种名稳定排序
  const ranked = [...visible].sort((a, b) => {
    const ma = mtfFact(a.mtf, a.analysis.direction || 'NEUTRAL').rank;
    const mb = mtfFact(b.mtf, b.analysis.direction || 'NEUTRAL').rank;
    if (ma !== mb) return mb - ma;
    if (a.riskRank !== b.riskRank) return b.riskRank - a.riskRank;
    if (a.confRank !== b.confRank) return b.confRank - a.confRank;
    return a.signal.symbol.localeCompare(b.signal.symbol);
  });

  counts.forEach((node) => { node.textContent = `${visible.length}`; });

  if (!visible.length) {
    const empty = `<div class="empty">${simple ? '现在没有明确方向的币' : labels.noSignals}</div>`;
    targets.forEach((target) => { target.innerHTML = empty; });
    return;
  }

  targets.forEach((target) => {
    // 概览顶部排序并解释依据；专业视图的交易信号 Tab 保持自选顺序
    const worth = Boolean(target.closest('[data-worth-watching]'));
    const list = worth ? ranked : visible;
    target.innerHTML = list.map((row) => signalItem(
      row.signal,
      row.analysis,
      row.mtf,
      worth,
    )).join('');
  });
}
