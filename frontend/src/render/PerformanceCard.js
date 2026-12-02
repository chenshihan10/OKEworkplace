/** V3.0 预测绩效：风险视角（R 倍数 / 止损触发 / MFE-MAE / 成本），胜率仅作参考 */

const API = '/api/v3/performance';
const STYLE_ID = 'perf-tab-style';

const STATUS_META = {
  verified: { label: '已回验', tone: 'ok' },
  insufficient_data: { label: '数据不足', tone: 'warn' },
  invalid: { label: '数据无效', tone: 'bad' },
  failed: { label: '取数失败', tone: 'bad' },
};

const fmtPct = (v, digits = 2) => (v === null || v === undefined
  ? '—' : `${v >= 0 ? '+' : ''}${Number(v).toFixed(digits)}%`);
const fmtRate = (v) => (v === null || v === undefined ? '—' : `${Number(v).toFixed(1)}%`);
const fmtR = (v) => (v === null || v === undefined ? '—' : `${v >= 0 ? '+' : ''}${Number(v).toFixed(2)}R`);
const fmtNum = (v, digits = 2) => (v === null || v === undefined ? '—' : Number(v).toFixed(digits));
const toneOf = (v) => (v === null || v === undefined ? 'flat' : v > 0 ? 'up' : v < 0 ? 'down' : 'flat');
const clampPct = (v) => Math.max(0, Math.min(100, Number(v) || 0));
const isNegativeBucket = (label) => label.includes('-') && !label.startsWith('0');

function ensureStyle() {
  if (document.getElementById(STYLE_ID)) return;
  const style = document.createElement('style');
  style.id = STYLE_ID;
  style.textContent = `
    .perf { display: flex; flex-direction: column; gap: 14px; }
    .perf-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
    .perf-title { font-size: 1.05rem; font-weight: 700; color: #e2e8f0; margin: 0 0 4px; }
    .perf-def { font-size: 0.74rem; color: #64748b; line-height: 1.6; max-width: 820px; }
    .perf-meta { font-size: 0.74rem; color: #94a3b8; border: 1px solid #334155; background: rgba(30, 41, 59, 0.5); border-radius: 999px; padding: 4px 12px; white-space: nowrap; }

    .perf-kpis { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
    .perf-kpi { background: linear-gradient(135deg, #1e293b 0%, #0f172a 100%); border: 1px solid #334155; border-left: 3px solid #3b82f6; border-radius: 10px; padding: 14px 16px; }
    .perf-kpi.r { border-left-color: #22c55e; }
    .perf-kpi.stop { border-left-color: #ef4444; }
    .perf-kpi.cost { border-left-color: #f59e0b; }
    .perf-kpi-label { font-size: 0.78rem; color: #94a3b8; }
    .perf-kpi-value { font-size: 1.85rem; font-weight: 700; line-height: 1.2; margin: 8px 0 2px; color: #e2e8f0; font-variant-numeric: tabular-nums; }
    .perf-kpi-value.up { color: #22c55e; }
    .perf-kpi-value.down { color: #ef4444; }
    .perf-kpi-value.flat { color: #94a3b8; }
    .perf-kpi-foot { font-size: 0.73rem; color: #64748b; line-height: 1.6; }

    .perf-stats { display: flex; flex-wrap: wrap; gap: 8px 26px; background: rgba(30, 41, 59, 0.32); border: 1px solid #1e293b; border-radius: 10px; padding: 11px 16px; }
    .perf-stat { font-size: 0.75rem; color: #94a3b8; display: inline-flex; align-items: baseline; gap: 6px; }
    .perf-stat b { font-size: 0.92rem; font-weight: 600; color: #e2e8f0; font-variant-numeric: tabular-nums; }
    .perf-stat b.warn { color: #f59e0b; }
    .perf-stat b.muted { color: #64748b; }

    .perf-notice { display: flex; gap: 10px; align-items: flex-start; background: rgba(245, 158, 11, 0.07); border: 1px solid rgba(245, 158, 11, 0.3); border-left: 3px solid #f59e0b; border-radius: 8px; padding: 10px 14px; font-size: 0.79rem; color: #fbbf24; line-height: 1.6; }

    .perf-panels { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
    .perf-panel { background: rgba(15, 23, 42, 0.6); border: 1px solid #1e293b; border-radius: var(--card-radius, 10px); padding: var(--card-pad, 14px 16px); overflow-x: auto; }
    .perf-panel-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
    .perf-panel-title { font-size: var(--card-title-size, 0.88rem); font-weight: 600; color: #cbd5e1; }
    .perf-panel-sub { font-size: var(--card-sub-size, 0.72rem); color: #64748b; }

    .perf-table { width: 100%; border-collapse: collapse; font-size: 0.8rem; font-variant-numeric: tabular-nums; }
    .perf-table th { padding: 6px 8px; font-size: 0.71rem; font-weight: 500; color: #64748b; text-align: right; border-bottom: 1px solid #334155; white-space: nowrap; }
    .perf-table th:first-child, .perf-table td:first-child { text-align: left; }
    .perf-table td { padding: 7px 8px; text-align: right; color: #cbd5e1; border-bottom: 1px solid rgba(30, 41, 59, 0.7); white-space: nowrap; }
    .perf-table tbody tr:hover { background: rgba(59, 130, 246, 0.07); }
    .perf-table .dim { color: #94a3b8; }
    .perf-table .strong { color: #e2e8f0; font-weight: 600; }
    .perf-table .up { color: #22c55e; font-weight: 600; }
    .perf-table .down { color: #ef4444; font-weight: 600; }
    .perf-table .flat { color: #94a3b8; }
    .perf-table tbody tr.group-start td { border-top: 1px solid #334155; }

    .perf-dist { display: flex; flex-direction: column; gap: 6px; }
    .perf-dist-row { display: grid; grid-template-columns: 92px 1fr 56px; align-items: center; gap: 8px; font-size: 0.75rem; color: #94a3b8; }
    .perf-dist-row .bar { height: 9px; background: #1e293b; border-radius: 999px; overflow: hidden; }
    .perf-dist-row .bar i { display: block; height: 100%; border-radius: 999px; background: #3b82f6; }
    .perf-dist-row .bar i.down { background: #ef4444; }
    .perf-dist-row .bar i.up { background: #22c55e; }
    .perf-dist-row .num { text-align: right; font-variant-numeric: tabular-nums; color: #cbd5e1; }

    .perf-cost-big { font-size: 2.1rem; font-weight: 700; color: #f59e0b; line-height: 1.1; margin: 2px 0 6px; font-variant-numeric: tabular-nums; }
    .perf-cost-rows { display: flex; flex-direction: column; gap: 5px; font-size: 0.76rem; color: #94a3b8; }
    .perf-cost-rows span { display: flex; justify-content: space-between; gap: 12px; }
    .perf-cost-rows b { color: #e2e8f0; font-weight: 600; font-variant-numeric: tabular-nums; }

    .perf-chip { display: inline-block; padding: 1px 7px; border-radius: 999px; font-size: 0.7rem; line-height: 1.5; border: 1px solid #334155; color: #94a3b8; background: rgba(148, 163, 184, 0.06); }
    .perf-chip.ok { color: #22c55e; border-color: rgba(34, 197, 94, 0.4); background: rgba(34, 197, 94, 0.08); }
    .perf-chip.warn { color: #f59e0b; border-color: rgba(245, 158, 11, 0.4); background: rgba(245, 158, 11, 0.08); }
    .perf-chip.bad { color: #ef4444; border-color: rgba(239, 68, 68, 0.4); background: rgba(239, 68, 68, 0.08); }
    .perf-chip.long { color: #22c55e; border-color: rgba(34, 197, 94, 0.35); }
    .perf-chip.short { color: #ef4444; border-color: rgba(239, 68, 68, 0.35); }

    .perf-empty { color: #64748b; font-size: 0.8rem; text-align: center; padding: 26px 0; }
    .perf-detail-panel { overflow-x: auto; }

    .perf-simple-rows { display: flex; flex-direction: column; gap: 10px; }
    .perf-simple-row { background: linear-gradient(135deg, #1e293b 0%, #0f172a 100%); border: 1px solid #334155; border-left: 3px solid #3b82f6; border-radius: 10px; padding: 14px 16px; font-size: 0.86rem; color: #94a3b8; line-height: 1.7; }
    .perf-simple-row b { color: #e2e8f0; font-weight: 600; }
    .perf-simple-row b.ok { color: #22c55e; }
    .perf-simple-row b.warn { color: #f59e0b; }

    @media (max-width: 1100px) { .perf-panels { grid-template-columns: 1fr; } }
    @media (max-width: 760px) { .perf-kpis { grid-template-columns: 1fr; } }
  `;
  document.head.appendChild(style);
}

function kpiCard({ label, value, foot = '', valueTone = '', extraClass = '' }) {
  return `<div class="perf-kpi ${extraClass}">
    <div class="perf-kpi-label">${label}</div>
    <div class="perf-kpi-value ${valueTone}">${value}</div>
    <div class="perf-kpi-foot">${foot}</div>
  </div>`;
}

function statItem(label, value, tone = '') {
  return `<span class="perf-stat">${label}<b class="${tone}">${value}</b></span>`;
}

function distributionPanel(r) {
  const buckets = r.buckets || [];
  const max = Math.max(1, ...buckets.map((b) => b.count));
  const bars = buckets.map((b) => {
    const tone = isNegativeBucket(b.label) ? 'down' : b.label === '0 ~ 0.5R' ? '' : 'up';
    return `<div class="perf-dist-row">
      <span>${b.label}</span>
      <span class="bar"><i class="${tone}" style="width:${(b.count / max) * 100}%"></i></span>
      <span class="num">${b.count}（${fmtRate(b.share_pct)}）</span>
    </div>`;
  }).join('');
  const percentiles = `<div class="perf-cost-rows" style="margin-top:10px;">
    <span>中位 R <b>${fmtR(r.median)}</b></span>
    <span>p25 / p75 <b>${fmtR(r.p25)} / ${fmtR(r.p75)}</b></span>
    <span>p90 <b>${fmtR(r.p90)}</b></span>
    <span>正 R 占比 <b>${fmtRate(r.positive_share_pct)}</b></span>
  </div>`;
  return `<div class="perf-panel">
    <div class="perf-panel-head">
      <span class="perf-panel-title">R 倍数分布</span>
      <span class="perf-panel-sub">R = 净收益 ÷ 初始风险（止损距离）</span>
    </div>
    <div class="perf-dist">${bars || '<div class="perf-empty">暂无可算 R 的样本：仅统计有特征快照且已回验的预测；新预测会在 30 分钟～4 小时到期后陆续产生结果。</div>'}</div>
    ${percentiles}
    <div style="font-size:0.7rem;color:#64748b;margin-top:8px;">${r.note || ''}</div>
  </div>`;
}

function excursionPanel(excursion) {
  return `<div class="perf-panel">
    <div class="perf-panel-head">
      <span class="perf-panel-title">MFE / MAE 分布</span>
      <span class="perf-panel-sub">样本 ${excursion.samples ?? 0} 条</span>
    </div>
    <table class="perf-table">
      <thead><tr><th>指标</th><th>p25</th><th>p50</th><th>p75</th><th>p90</th><th>均值</th></tr></thead>
      <tbody>
        <tr><td class="strong">MFE（有利偏移）</td>
          <td>${fmtPct(excursion.mfe_pct && excursion.mfe_pct.p25)}</td>
          <td>${fmtPct(excursion.mfe_pct && excursion.mfe_pct.p50)}</td>
          <td>${fmtPct(excursion.mfe_pct && excursion.mfe_pct.p75)}</td>
          <td>${fmtPct(excursion.mfe_pct && excursion.mfe_pct.p90)}</td>
          <td>${fmtPct(excursion.mfe_pct && excursion.mfe_pct.mean)}</td></tr>
        <tr><td class="strong">MAE（不利偏移）</td>
          <td>${fmtPct(excursion.mae_pct && excursion.mae_pct.p25)}</td>
          <td>${fmtPct(excursion.mae_pct && excursion.mae_pct.p50)}</td>
          <td>${fmtPct(excursion.mae_pct && excursion.mae_pct.p75)}</td>
          <td>${fmtPct(excursion.mae_pct && excursion.mae_pct.p90)}</td>
          <td>${fmtPct(excursion.mae_pct && excursion.mae_pct.mean)}</td></tr>
      </tbody>
    </table>
    <div style="font-size:0.7rem;color:#64748b;margin-top:8px;">${excursion.note || ''}</div>
  </div>`;
}

function costPanel(cost) {
  return `<div class="perf-panel">
    <div class="perf-panel-head">
      <span class="perf-panel-title">往返成本</span>
      <span class="perf-panel-sub">双边手续费 + 滑点</span>
    </div>
    <div class="perf-cost-big">${fmtNum(cost.per_trade_pct, 2)}%</div>
    <div class="perf-cost-rows">
      <span>毛收益 ≤ 成本的样本 <b>${cost.gross_le_cost_samples ?? 0} / ${cost.samples ?? 0}（${fmtRate(cost.gross_le_cost_share_pct)}）</b></span>
      <span>总成本（${cost.samples ?? 0} 笔合计） <b>${fmtNum(cost.total_cost_pct, 1)}%</b></span>
      <span>总毛收益 <b>${fmtPct(cost.total_gross_pct, 1)}</b></span>
      <span>成本 ÷ 盈利单毛收益合计 <b>${fmtRate(cost.cost_over_positive_gross_pct)}</b></span>
      <span>成本 ÷ 总绝对毛收益 <b>${fmtRate(cost.cost_over_abs_gross_pct)}</b></span>
      <span>平均每笔毛收益 <b>${fmtPct(cost.mean_gross_pct)}</b></span>
    </div>
    <div style="font-size:0.7rem;color:#64748b;margin-top:8px;">${cost.note || ''}</div>
  </div>`;
}

function horizonPanel(rows) {
  const body = (rows || []).map((r) => `<tr>
    <td class="strong">${r.horizon}</td>
    <td>${r.samples}</td>
    <td class="${toneOf(r.avg_r)}">${fmtR(r.avg_r)}</td>
    <td>${fmtR(r.median_r)}</td>
    <td>${fmtRate(r.stop_trigger_rate_pct)}</td>
  </tr>`).join('');
  return `<div class="perf-panel">
    <div class="perf-panel-head">
      <span class="perf-panel-title">按持有期看 R</span>
      <span class="perf-panel-sub">仅统计可算 R 的样本</span>
    </div>
    ${body ? `<table class="perf-table">
      <thead><tr><th>周期</th><th>样本</th><th>平均 R</th><th>中位 R</th><th>止损触发率</th></tr></thead>
      <tbody>${body}</tbody>
    </table>` : '<div class="perf-empty">暂无可算 R 的样本：需要该周期预测已到期并完成回验。</div>'}
  </div>`;
}

function detailTable(items, total, limit) {
  if (!items || !items.length) {
    return `<div class="perf-panel">
      <div class="perf-panel-head"><span class="perf-panel-title">回验明细</span></div>
      <div class="perf-empty">暂无回验数据：预测会在 30 分钟 / 1 小时 / 4 小时三个视界到期后自动回验，通常启动后 30 分钟起出现第一批结果。</div>
    </div>`;
  }

  let prevPredictionId = null;
  const rows = items.map((it) => {
    const meta = it.verify_status ? (STATUS_META[it.verify_status] || { label: it.verify_status, tone: '' }) : { label: '待回验', tone: '' };
    const dirCls = it.direction === 'LONG' ? 'long' : it.direction === 'SHORT' ? 'short' : '';
    const outcomeCls = it.outcome === 'WIN' ? 'up' : it.outcome === 'LOSS' ? 'down' : 'flat';
    const groupStart = prevPredictionId !== null && it.prediction_id !== prevPredictionId ? ' group-start' : '';
    prevPredictionId = it.prediction_id;
    return `<tr class="${groupStart.trim()}">
      <td class="dim">${(it.created_at || '').replace('T', ' ').slice(5, 16)}</td>
      <td class="strong">${it.symbol || '—'}</td>
      <td><span class="perf-chip ${dirCls}">${it.direction || '—'}</span></td>
      <td class="dim">${it.horizon || '—'}</td>
      <td><span class="perf-chip ${meta.tone}">${meta.label}</span></td>
      <td class="${outcomeCls}">${it.outcome || '—'}</td>
      <td class="${toneOf(it.net_return)}">${fmtPct(it.net_return)}</td>
      <td class="dim">${fmtPct(it.mfe)}</td>
      <td class="dim">${fmtPct(it.mae)}</td>
    </tr>`;
  }).join('');

  const shown = items.length;
  const sub = total > shown ? `共 ${total} 条，显示最近 ${shown} 条` : `共 ${total} 条`;
  return `<div class="perf-panel perf-detail-panel">
    <div class="perf-panel-head">
      <span class="perf-panel-title">回验明细</span>
      <span class="perf-panel-sub">${sub}</span>
    </div>
    <table class="perf-table">
      <thead><tr>
        <th>时间(UTC)</th><th>币种</th><th>方向</th><th>周期</th><th>状态</th>
        <th>结果</th><th>净收益</th><th>MFE</th><th>MAE</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>
  </div>`;
}

async function renderPerformanceSimple(container) {
  try {
    const res = await fetch(`${API}/quality`, { cache: 'no-store' });
    if (!res.ok) throw new Error(`接口返回 ${res.status}`);
    const data = await res.json();
    const o = data.overall || {};
    const verified = o.verified ?? 0;
    const wins = o.wins ?? 0;
    const rate = o.win_rate;
    const avgNet = o.avg_net_pct;
    const median = o.median_gross_pct;
    const costPct = o.cost_pct;
    const verdict = o.cost_verdict || '';
    const costOk = verdict === '毛收益高于成本门槛';

    const dirLine = verified
      ? `回验 ${verified} 次，方向对了 ${wins} 次${rate != null ? `（胜率 ${fmtRate(rate)}）` : ''}`
      : '还没有回验结果，跑一段时间后再回来看';
    const netLine = avgNet == null
      ? '—'
      : `${Number(avgNet) >= 0 ? '+' : ''}${Number(avgNet).toFixed(3)}%`;
    const costLine = (median == null || costPct == null)
      ? '样本还不够，暂不判断'
      : `单次往返成本 ${fmtNum(costPct, 2)}%，毛收益中位数 ${fmtNum(median, 3)}%：${verdict}`;

    container.innerHTML = `
      <div class="perf">
        <div class="perf-head">
          <div>
            <div class="perf-title">复盘 · 预测表现</div>
            <div class="perf-def">只统计已经到期并回验过的预测，样本会随程序运行时间增加。</div>
          </div>
          <div class="perf-meta">已回验 ${verified} 次</div>
        </div>
        <div class="perf-simple-rows">
          <div class="perf-simple-row">方向对了几次：<b>${dirLine}</b></div>
          <div class="perf-simple-row">扣掉手续费后：<b>平均每笔 ${netLine}</b></div>
          <div class="perf-simple-row">手续费够不够覆盖：<b class="${costOk ? 'ok' : 'warn'}">${costLine}</b></div>
        </div>
        <div class="perf-def">想看 R 倍数、止损触发、多周期和订单流，请切到右上角「专业」。</div>
      </div>`;
  } catch (error) {
    container.innerHTML = `<div class="perf"><div class="perf-notice" style="border-color:rgba(239,68,68,.4);background:rgba(239,68,68,.08);border-left-color:#ef4444;color:#f87171;">
      <i>✕</i><span>绩效数据加载失败：${error.message}</span></div></div>`;
  }
}

export async function renderPerformance() {
  const container = document.querySelector('[data-performance]');
  if (!container) return;
  ensureStyle();
  // 简单视图：只给三句话的复盘摘要
  if (document.body.getAttribute('data-mode') === 'simple') {
    await renderPerformanceSimple(container);
    return;
  }
  try {
    const [sumRes, riskRes, detailRes] = await Promise.all([
      fetch(`${API}/summary`, { cache: 'no-store' }),
      fetch(`${API}/risk`, { cache: 'no-store' }),
      fetch(`${API}/detail?limit=30`, { cache: 'no-store' }),
    ]);
    if (!sumRes.ok || !riskRes.ok || !detailRes.ok) {
      throw new Error(`接口返回 ${sumRes.status} / ${riskRes.status} / ${detailRes.status}`);
    }
    const summary = await sumRes.json();
    const risk = await riskRes.json();
    const detail = await detailRes.json();
    const o = summary.overall || {};
    const r = risk.r || {};
    const stop = risk.stop || {};
    const sample = risk.sample || {};
    const verified = o.verified ?? sample.results ?? 0;

    container.innerHTML = `
      <div class="perf">
        <div class="perf-head">
          <div>
            <div class="perf-title">预测绩效 · 风险视角</div>
            <div class="perf-def">以 R 倍数（净收益 ÷ 初始风险）看分布，关注止损触发与回撤路径；胜率退到参考位置。成本按往返 0.14% 单独计量。</div>
          </div>
          <div class="perf-meta">有效样本 ${verified} 条 · 每次进入自动刷新</div>
        </div>

        <div class="perf-kpis">
          ${kpiCard({
            label: '平均 R',
            value: fmtR(r.mean),
            valueTone: toneOf(r.mean),
            foot: `中位 ${fmtR(r.median)} · p25–p75 ${fmtR(r.p25)} ~ ${fmtR(r.p75)}`,
            extraClass: 'r',
          })}
          ${kpiCard({
            label: '止损触发率',
            value: fmtRate(stop.trigger_rate_pct),
            foot: `触发 ${stop.triggered ?? 0} / 可算样本 ${stop.samples ?? 0} · 触发时均 R ${fmtR(stop.avg_r_triggered)}`,
            extraClass: 'stop',
          })}
          ${kpiCard({
            label: '往返成本',
            value: `${fmtNum(risk.cost && risk.cost.per_trade_pct, 2)}%`,
            foot: `毛收益被成本吃掉的样本 ${fmtRate(risk.cost && risk.cost.gross_le_cost_share_pct)}`,
            extraClass: 'cost',
          })}
        </div>

        <div class="perf-stats">
          ${statItem('回验结果', sample.results ?? 0)}
          ${statItem('可算 R', sample.r_available ?? 0)}
          ${statItem('R 覆盖率', fmtRate(sample.r_coverage_pct), 'warn')}
          ${statItem('正 R 占比', fmtRate(r.positive_share_pct))}
          ${statItem('MFE/MAE 样本', risk.excursion ? risk.excursion.samples : 0)}
          ${statItem('胜率（参考）', fmtRate(risk.win_rate_reference && risk.win_rate_reference.win_rate_pct), 'muted')}
          ${statItem('待回验', o.pending_predictions ?? 0, 'warn')}
        </div>

        ${sample.r_coverage_pct !== null && sample.r_coverage_pct < 50 ? `<div class="perf-notice"><i>⚠</i><span>R 覆盖率 ${fmtRate(sample.r_coverage_pct)}：初始风险（止损距离）只存在于有特征快照的预测，历史结果无法回补。R 相关结论仅代表这批样本，随新口径积累自动扩大。</span></div>` : ''}

        <div class="perf-panels">
          ${distributionPanel(r)}
          ${excursionPanel(risk.excursion || {})}
        </div>

        <div class="perf-panels">
          ${costPanel(risk.cost || {})}
          ${horizonPanel(risk.by_horizon)}
        </div>

        ${detailTable(detail.items || [], detail.total ?? 0, detail.limit ?? 30)}
      </div>
    `;
  } catch (error) {
    container.innerHTML = `<div class="perf"><div class="perf-notice" style="border-color:rgba(239,68,68,.4);background:rgba(239,68,68,.08);border-left-color:#ef4444;color:#f87171;">
      <i>✕</i><span>绩效数据加载失败：${error.message}</span></div></div>`;
  }
}

// 供 Tab 切换时立即刷新
window.__okeRefreshPerformance = renderPerformance;
