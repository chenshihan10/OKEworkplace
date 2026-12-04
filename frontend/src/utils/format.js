// ============ 中文标签 ============
export const labels = {
  bid: "买价",
  ask: "卖价",
  trend: "趋势",
  macd: "MACD",
  oi: "持仓量",
  funding: "资金费率",
  noSignals: "暂无信号",
  noOrderFlow: "暂无订单流",
  buyVol: "买入量",
  sellVol: "卖出量",
  bestAsk: "最优卖价",
  bestBid: "最优买价",
  backendOffline: "后端离线",
  realData: "实时数据 (OKX)",
  fallbackData: "数据不可用",
  proxyDisabled: "代理已禁用",
  marketScore: "综合评分",
  directionLong: "看涨",
  directionShort: "看跌",
  directionNeutral: "看不清",
  riskLow: "低风险",
  riskMedium: "中风险",
  riskHigh: "高风险",
  trendComp: "趋势 (30)",
  momentumComp: "动量 (20)",
  volumeComp: "成交量 (20)",
  oiComp: "OI (20)",
  fundingComp: "费率 (10)",
};

// ============ 格式化函数 ============
export function fmtNumber(value, digits) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "-";
  // 自适应小数位：未显式指定时根据价格量级自动调整
  if (digits === undefined) {
    const abs = Math.abs(Number(value));
    if (abs >= 1000) digits = 2;
    else if (abs >= 1) digits = 4;
    else if (abs >= 0.01) digits = 6;
    else digits = 8;
  }
  return Number(value).toLocaleString(undefined, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function fmtPct(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "-";
  return `${(Number(value) * 100).toFixed(4)}%`;
}

// ============ 方向图标 ============
export const dirIcons = { LONG: "🟢", SHORT: "🔴", NEUTRAL: "⚪" };

// ============ 评分颜色 ============
// v2.5.2：总分改为“综合参考指数”，不再用颜色暗示强弱档位
export function scoreColor(score) {
  return "#94a3b8";
}

// ============ 档位表述 ============
// 综合参考指数和可信度都是过程指标：用档位代替 63/100、63% 这类伪精确数字，
// 精确值只放在 title 里供需要时查看。
export function scoreTier(score) {
  const v = Number(score);
  if (!Number.isFinite(v)) return "-";
  if (v >= 70) return "偏高";
  if (v >= 55) return "中性偏高";
  if (v >= 45) return "中性";
  if (v >= 30) return "中性偏低";
  return "偏低";
}

export function scoreTitle(score) {
  return `综合参考指数 ${score ?? "-"}/100：看五项指标是否同向，不代表涨跌概率`;
}

export function confidenceTier(confidence) {
  const v = Number(confidence);
  if (!Number.isFinite(v) || v <= 0) return "";
  if (v >= 70) return "较高";
  if (v >= 45) return "中等";
  return "偏低";
}

export function confidenceTitle(confidence) {
  return `可信度 ${confidence ?? "-"}%：看同向指标数、评分强度与波动大小，不代表涨跌概率`;
}

/** 仓位建议：名义敞口上限 = 账户权益 × 建议比例；权益未配置时只返回比例 */
export function positionPlan(pos, equity) {
  if (!pos || !pos.available || pos.suggested_position_pct === null || pos.suggested_position_pct === undefined) {
    return { available: false };
  }
  const pct = Number(pos.suggested_position_pct);
  const eq = Number(equity);
  if (Number.isFinite(eq) && eq > 0) {
    return { available: true, pct, equity: eq, amount: eq * pct / 100 };
  }
  return { available: true, pct, equity: null, amount: null };
}

// ============ 风险 ============
export const riskColors = { LOW: "#10b981", MEDIUM: "#f59e0b", HIGH: "#ef4444" };
export const riskLabels = { LOW: labels.riskLow, MEDIUM: labels.riskMedium, HIGH: labels.riskHigh };
