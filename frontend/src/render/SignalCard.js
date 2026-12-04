import { labels, dirIcons, scoreColor, riskLabels } from '../utils/format.js';
import { getAnalysis } from '../stores/analysisStore.js';

/** 去掉句尾标点，便于把多条理由合并成一句 */
function trimClause(text) {
  return String(text || '').trim().replace(/[。；;，,]+$/, '');
}

export function renderSignals(signalsBySymbol) {
  const targets = document.querySelectorAll("[data-signals]");
  const counts = document.querySelectorAll("[data-signal-count]");
  if (!targets.length) return;

  // 快照 signals 是以币种为 key 的字典，对象本身没有 symbol 字段，这里把 key 补回去
  const signals = Object.entries(signalsBySymbol || {}).map(([symbol, s]) => ({ ...s, symbol }));
  const simple = document.body.getAttribute('data-mode') === 'simple';

  // 简单视图只列有明确方向的币；专业视图保留全部
  const visible = signals.filter((signal) => {
    const analysis = getAnalysis(signal.symbol);
    if (!analysis || analysis.isSyncing) return false;
    if (!simple) return true;
    return analysis.direction === 'LONG' || analysis.direction === 'SHORT';
  });

  counts.forEach((node) => { node.textContent = `${visible.length}`; });

  if (!visible.length) {
    const empty = `<div class="empty">${simple ? '现在没有明确方向的币' : labels.noSignals}</div>`;
    targets.forEach((target) => { target.innerHTML = empty; });
    return;
  }

  const html = visible.map((signal) => {
    const analysis = getAnalysis(signal.symbol);
    const dir = analysis.direction || "NEUTRAL";
    const dirText = dir === "LONG" ? labels.directionLong : dir === "SHORT" ? labels.directionShort : labels.directionNeutral;
    const dirEmoji = dirIcons[dir] || "❓";
    const reasons = analysis.reasons || [];
    const sc = scoreColor(analysis.score || 0);

    // 刚刚发生的方向变更前置展示，只在有明确方向时出现
    const changeBadge = analysis.direction_changed && dir !== "NEUTRAL"
      ? `<span class="signal-change-badge">🆕 刚刚转为${dirText}</span>`
      : "";

    // 多条理由合并成一句，最多取两个分句
    const reasonText = reasons.length
      ? `${reasons.slice(0, 2).map(trimClause).join('；')}。`
      : "";

    // 中性方向不显示 0% 可信度；level 恒为“参考”，不再展示
    const confidence = dir !== "NEUTRAL" && analysis.confidence
      ? ` | 可信度: ${analysis.confidence}%` : "";
    const riskText = riskLabels[analysis.risk] || analysis.risk || "-";

    return `
      <div class="signal-item ${dir.toLowerCase()}" data-select-symbol="${signal.symbol}">
        <div class="signal-header">
          <strong>${signal.symbol}</strong>
          <span class="recommendation" style="color:${sc};">
            ${changeBadge}${dirEmoji} ${dirText}
          </span>
        </div>
        ${reasonText ? `<div class="signal-reason"><div>${reasonText}</div></div>` : ''}
        <p class="signal-desc">评分: <strong style="color:${sc};">${analysis.score || 0}/100</strong> | 风险: ${riskText}${confidence}</p>
      </div>
    `;
  }).join("");

  targets.forEach((target) => { target.innerHTML = html; });
}
