"""评分诊断与优化实验台（纯标准库，不引入 numpy/pandas）。

目的（按用户给定的五步）：
  1. 五维分数的相关矩阵 + 各维度 IC（分数与后续收益），判断「信号弱」还是「打分方式错」；
  2. 根据相关性识别冗余维度 → 残差正交化 → 看增量信息；
  3. 按 market_regime 条件化，比较各维度在不同市况下的 IC；
  4. 成本门槛前置：统计毛收益覆盖不了 0.14% 的样本占比，并对「可覆盖」子集单独评估；
  5. 权重搜索走时序分割（purged K-fold）+ 多重检验校正（deflated Sharpe），不重复使用同批样本。

只读复用冻结区的 signal_engine / market_score / market_regime：
  - 每个 bar 只用「截至该 bar 收盘」的最近 100 根 K 线，与线上 fetch_candles 默认一致；
  - OI / 资金费率取真实历史（OKX 仅约 30 天 / 33 天可用），取不到时按 0 处理并记录；
  - 未来价格只用于计算收益，不进入特征。

输出：
  - 数据集缓存 backend/data/diag/replay_<tf>_<days>d.json（运行态，gitignore）
  - 报告 JSON backend/data/diag/report_<tf>_<days>d.json
  - 汇总 Markdown backend/data/diag/summary_<tf>_<days>d.md

用法：
  python tools/score_diagnostics.py --days 30 --tf 15m
  python tools/score_diagnostics.py --days 30 --tf 15m --reuse     # 复用已有数据集
"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import os
import random
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.config import build_settings  # noqa: E402
from app.services.market_regime import classify as classify_regime  # noqa: E402
from app.services.oke_client import OKEClient, normalize_bar  # noqa: E402
from app.services.signal_engine import signal_engine  # noqa: E402

from backtest_replay import (  # noqa: E402
    fetch_funding_series,
    fetch_history,
    fetch_oi_series,
    funding_at,
    oi_change_at,
)

CANDLE_WINDOW = 100
DIMENSIONS = ("trend", "momentum", "volume", "oi", "funding")
DIM_LIMIT = {"trend": 30, "momentum": 20, "volume": 20, "oi": 20, "funding": 10}
PRODUCTION_WEIGHTS = {"trend": 0.30, "momentum": 0.20, "volume": 0.20, "oi": 0.20, "funding": 0.10}
TF_MINUTES = {"15m": 15, "1H": 60, "4H": 240}
HORIZON_BARS = {"30m": 2, "1h": 4, "4h": 16}
VOL_LOOKBACK_BARS = 20


# ══════════════════════════════════════════════════
# 基础统计（纯 Python）
# ══════════════════════════════════════════════════

def mean(xs):
    return sum(xs) / len(xs) if xs else None


def stdev(xs):
    if len(xs) < 2:
        return None
    m = mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def ranks(xs):
    """平均秩（处理并列），返回与输入等长的秩列表。"""
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    out = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg_rank = (i + j) / 2 + 1
        for k in range(i, j + 1):
            out[order[k]] = avg_rank
        i = j + 1
    return out


def pearson(x, y):
    if len(x) != len(y) or len(x) < 3:
        return None
    mx, my = mean(x), mean(y)
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    dx = math.sqrt(sum((a - mx) ** 2 for a in x))
    dy = math.sqrt(sum((b - my) ** 2 for b in y))
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def spearman(x, y):
    if len(x) < 3:
        return None
    return pearson(ranks(x), ranks(y))


def percentile(sorted_values, p):
    if not sorted_values:
        return None
    k = (len(sorted_values) - 1) * p / 100.0
    lo, hi = int(k), min(int(k) + 1, len(sorted_values) - 1)
    frac = k - lo
    return sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac


def norm_cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _r(value, digits=4):
    """安全四舍五入：None 原样返回。"""
    return round(value, digits) if value is not None else None


def corr_t_p(r, n):
    """相关系数的 t 统计量与双侧 p（正态近似，大样本足够）。"""
    if r is None or n < 3 or abs(r) >= 1:
        return None, None
    t = r * math.sqrt((n - 2) / (1 - r * r))
    p = 2 * (1 - norm_cdf(abs(t)))
    return t, p


def skew_kurt(xs):
    n = len(xs)
    if n < 4:
        return None, None
    m = mean(xs)
    sd = stdev(xs)
    if not sd:
        return None, None
    s = sum((x - m) ** 3 for x in xs) / n / sd ** 3
    k = sum((x - m) ** 4 for x in xs) / n / sd ** 4
    return s, k


def solve_linear(a, b):
    """高斯消元解 Ax=b（a 为方阵）。"""
    n = len(a)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            return None
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(col + 1, n):
            factor = m[r][col] / m[col][col]
            for c in range(col, n + 1):
                m[r][c] -= factor * m[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        acc = m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))
        x[r] = acc / m[r][r]
    return x


def ols(y, X, intercept=True):
    """最小二乘：返回系数与 R²。X 为行列表。"""
    if intercept:
        X = [[1.0] + row for row in X]
    k = len(X[0])
    if len(X) <= k:
        return None, None
    xtx = [[sum(X[i][a] * X[i][b] for i in range(len(X))) for b in range(k)] for a in range(k)]
    # 极小岭项：某些维度在窗口内方差为 0（如资金费率长期钉住 0.01%）时避免奇异
    for a in range(k):
        xtx[a][a] += 1e-6
    xty = [sum(X[i][a] * y[i] for i in range(len(X))) for a in range(k)]
    beta = solve_linear(xtx, xty)
    if beta is None:
        return None, None
    pred = [sum(b * v for b, v in zip(beta, row)) for row in X]
    my = mean(y)
    ss_res = sum((a - b) ** 2 for a, b in zip(y, pred))
    ss_tot = sum((a - my) ** 2 for a in y)
    r2 = 1 - ss_res / ss_tot if ss_tot else None
    return beta, r2


def jacobi_eigen(matrix, iterations=100):
    """对称矩阵 Jacobi 特征分解，返回 (特征值, 特征向量列表)。"""
    n = len(matrix)
    a = [row[:] for row in matrix]
    v = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for _ in range(iterations):
        off = sum(a[i][j] ** 2 for i in range(n) for j in range(n) if i != j)
        if off < 1e-14:
            break
        for p in range(n):
            for q in range(p + 1, n):
                if abs(a[p][q]) < 1e-15:
                    continue
                theta = (a[q][q] - a[p][p]) / (2 * a[p][q])
                t = (1 if theta >= 0 else -1) / (abs(theta) + math.sqrt(theta * theta + 1))
                c = 1 / math.sqrt(t * t + 1)
                s = t * c
                for k in range(n):
                    akp, akq = a[k][p], a[k][q]
                    a[k][p] = c * akp - s * akq
                    a[k][q] = s * akp + c * akq
                for k in range(n):
                    apk, aqk = a[p][k], a[q][k]
                    a[p][k] = c * apk - s * aqk
                    a[q][k] = s * apk + c * aqk
                for k in range(n):
                    vkp, vkq = v[k][p], v[k][q]
                    v[k][p] = c * vkp - s * vkq
                    v[k][q] = s * vkp + c * vkq
    eigvals = [a[i][i] for i in range(n)]
    vecs = [[v[i][j] for i in range(n)] for j in range(n)]
    return eigvals, vecs


def spearman_ci_block(x, y, dates, reps=400, seed=20261130):
    """按日块 bootstrap 重采样，给 IC 的 95% 区间。"""
    if len(x) < 30:
        return None
    buckets = {}
    for i, d in enumerate(dates):
        buckets.setdefault(d, []).append(i)
    keys = list(buckets)
    if len(keys) < 5:
        return None
    rng = random.Random(seed)
    out = []
    for _ in range(reps):
        picked = []
        for _ in range(len(keys)):
            picked.extend(buckets[keys[rng.randrange(len(keys))]])
        if len(picked) < 30:
            continue
        ic = spearman([x[i] for i in picked], [y[i] for i in picked])
        if ic is not None:
            out.append(ic)
    if not out:
        return None
    out.sort()
    return [round(percentile(out, 2.5), 4), round(percentile(out, 97.5), 4)]


def deflated_sharpe(returns, trial_srs, n_trials):
    """Bailey & López de Prado 的 Deflated Sharpe Ratio（按逐笔收益口径）。"""
    n = len(returns)
    if n < 10 or n_trials < 2:
        return None
    sd = stdev(returns)
    if not sd:
        return None
    sr = mean(returns) / sd
    var_sr = stdev(trial_srs) ** 2 if len(trial_srs) > 1 else 0.0
    if not var_sr:
        return None
    gamma = 0.5772156649
    e = math.e
    sr0 = math.sqrt(var_sr) * (
        (1 - gamma) * _norm_ppf(1 - 1.0 / n_trials) + gamma * _norm_ppf(1 - 1.0 / (n_trials * e))
    )
    sk, ku = skew_kurt(returns)
    sk = 0.0 if sk is None else sk
    ku = 3.0 if ku is None else ku
    denom = math.sqrt(max(1e-9, 1 - sk * sr + (ku - 1) / 4 * sr * sr))
    z = (sr - sr0) * math.sqrt(n - 1) / denom
    return {"sr": round(sr, 4), "sr0": round(sr0, 4), "dsr": round(norm_cdf(z), 4),
            "n": n, "trials": n_trials, "skew": round(sk, 3), "kurt": round(ku, 3)}


def _norm_ppf(p):
    """Acklam 有理近似（只用于 DSR，精度足够）。"""
    if p <= 0:
        return -float("inf")
    if p >= 1:
        return float("inf")
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00]
    plow, phigh = 0.02425, 1 - 0.02425
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    if p > phigh:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
           (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)


# ══════════════════════════════════════════════════
# 数据集：历史重放（特征只用过去，收益只看未来）
# ══════════════════════════════════════════════════

def build_dataset(symbols, tf, days, cost, data_dir):
    settings = build_settings()
    base_url = settings.oke_base_url
    client = OKEClient(base_url, "")
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - days * 86400000
    tf_min = TF_MINUTES[tf]
    lookback_ms = 900000 if tf == "15m" else 3600000
    rows = []
    meta = {"symbols": {}, "generated_at": datetime.now(timezone.utc).isoformat(),
            "tf": tf, "days": days, "cost": cost, "dataset_schema": 2}
    for symbol in symbols:
        inst = f"{symbol}-SWAP"
        t0 = time.time()
        candles = fetch_history(client, inst, normalize_bar(tf), start_ms)
        n = len(candles)
        oi_series = fetch_oi_series(client, inst, "15m" if tf == "15m" else "1H",
                                    start_ms - 2 * 86400000, now_ms)
        funding_series = fetch_funding_series(client, inst, start_ms, now_ms)
        meta["symbols"][symbol] = {
            "bars": n, "first_ts": candles[0]["ts"] if n else None,
            "last_ts": candles[-1]["ts"] if n else None,
            "oi_points": len(oi_series), "funding_points": len(funding_series),
            "elapsed_s": round(time.time() - t0, 1),
        }
        if n < CANDLE_WINDOW + max(HORIZON_BARS.values()) + 1:
            print(f"[{symbol}] 数据不足，跳过（bars={n}）")
            continue
        closes = [c["close"] for c in candles]
        for i in range(CANDLE_WINDOW - 1, n):
            window = candles[i - CANDLE_WINDOW + 1: i + 1]
            oi_pct = oi_change_at(oi_series, candles[i]["ts"], lookback_ms)
            fr = funding_at(funding_series, candles[i]["ts"])
            sig = signal_engine.evaluate(symbol, window, closes[i], tf,
                                         {"change_pct": oi_pct}, {"rate": fr})
            analysis = sig["analysis"]
            if not analysis or not analysis.direction:
                continue
            comps = dict(analysis.components or {})
            if not comps:
                continue
            atr14 = sig.get("atr14") or 0
            vol_pct = (atr14 / closes[i] * 100) if closes[i] else None
            regime = classify_regime(closes[i], sig.get("ema20"), sig.get("ema60"),
                                     sig.get("ema120"), atr14)
            row = {
                "ts": candles[i]["ts"], "symbol": symbol, "tf": tf,
                "date": datetime.fromtimestamp(candles[i]["ts"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
                "direction": analysis.direction,
                "score": int(analysis.score),
                "level": analysis.level,
                "regime": regime.get("regime"),
                "ema_spread_pct": regime.get("ema_spread_pct"),
                "atr_pct": round(vol_pct, 4) if vol_pct is not None else None,
                "oi_change_pct": oi_pct,
                "funding_rate": fr,
                "entry": closes[i],
                "atr_abs": atr14,
            }
            for dim in DIMENSIONS:
                row[dim] = int(comps.get(dim, 0) or 0)
            ok = False
            for name, bars in HORIZON_BARS.items():
                j = i + bars
                if j >= n:
                    row[f"gross_{name}"] = None
                    continue
                g = closes[j] / closes[i] - 1
                row[f"gross_{name}"] = round(g, 8)
                ok = True
            if ok:
                # 4h 路径统计（入场之后的 16 根 K 线，不含入场当根），
                # 供仓位标定计算 MAE/MFE 与止损触发。
                j_end = min(i + HORIZON_BARS["4h"], n - 1)
                if j_end > i:
                    highs = [candles[k]["high"] for k in range(i + 1, j_end + 1)]
                    lows = [candles[k]["low"] for k in range(i + 1, j_end + 1)]
                    row["path_high_4h"] = max(highs)
                    row["path_low_4h"] = min(lows)
                rows.append(row)
        print(f"[{symbol}] bars={n} oi={len(oi_series)} funding={len(funding_series)} "
              f"rows={len(rows)} cost={time.time() - t0:.1f}s")
    cache = os.path.join(data_dir, f"replay_{tf}_{days}d.json")
    with open(cache, "w", encoding="utf-8") as fh:
        json.dump({"meta": meta, "rows": rows}, fh, ensure_ascii=False)
    print(f"数据集已缓存：{cache}（{len(rows)} 行）")
    return meta, rows, cache


# ══════════════════════════════════════════════════
# 分析
# ══════════════════════════════════════════════════

def directional_rows(rows):
    return [r for r in rows if r["direction"] in ("LONG", "SHORT")]


def signed_gross(row, horizon):
    g = row.get(f"gross_{horizon}")
    if g is None:
        return None
    return g if row["direction"] == "LONG" else -g


def distributions(rows):
    out = {}
    for dim in DIMENSIONS:
        vals = [r[dim] for r in rows]
        limit = DIM_LIMIT[dim]
        hist = {}
        for v in vals:
            hist[v] = hist.get(v, 0) + 1
        out[dim] = {
            "mean": round(mean(vals), 3), "std": round(stdev(vals) or 0, 3),
            "min": min(vals), "max": max(vals), "distinct": len(hist),
            "share_at_zero_pct": round(sum(1 for v in vals if v == 0) / len(vals) * 100, 1),
            "share_at_limit_pct": round(sum(1 for v in vals if v == limit) / len(vals) * 100, 1)
            if limit else None,
            "hist": {str(k): v for k, v in sorted(hist.items())},
        }
    score = [r["score"] for r in rows]
    out["total"] = {"mean": round(mean(score), 2), "std": round(stdev(score) or 0, 2),
                    "min": min(score), "max": max(score),
                    "distinct": len(set(score))}
    return out


def correlation_matrix(drows):
    keys = list(DIMENSIONS) + ["score"]
    data = {k: [r[k] for r in drows] for k in keys}
    pear = {}
    spear = {}
    for a in keys:
        pear[a] = {}
        spear[a] = {}
        for b in keys:
            pear[a][b] = round(pearson(data[a], data[b]) or 0, 3)
            spear[a][b] = round(spearman(data[a], data[b]) or 0, 3)
    return {"pearson": pear, "spearman": spear}


def ic_by_dimension(drows, horizon, bootstrap=True):
    out = {}
    for key in list(DIMENSIONS) + ["score"]:
        pairs = [(r[key], signed_gross(r, horizon)) for r in drows if signed_gross(r, horizon) is not None]
        if len(pairs) < 30:
            out[key] = {"n": len(pairs)}
            continue
        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
        if len(set(xs)) < 2:
            # 样本内该维度是常数（如资金费率长期钉住同一档），IC 无定义
            out[key] = {"n": len(pairs), "constant": True}
            continue
        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
        ic = spearman(xs, ys)
        t, p = corr_t_p(ic, len(pairs))
        daily = {}
        for (x, y), r in zip(pairs, [r for r in drows if signed_gross(r, horizon) is not None]):
            daily.setdefault(r["date"], []).append((x, y))
        ics = []
        for day, items in daily.items():
            if len(items) >= 10:
                v = spearman([a for a, _ in items], [b for _, b in items])
                if v is not None:
                    ics.append(v)
        icir = mean(ics) / stdev(ics) if ics and stdev(ics) else None
        t_fm = (mean(ics) / (stdev(ics) / math.sqrt(len(ics)))) if ics and stdev(ics) else None
        item = {"n": len(pairs), "ic": round(ic, 4) if ic is not None else None,
                "t": round(t, 2) if t is not None else None,
                "p": round(p, 4) if p is not None else None,
                "days": len(ics),
                "ic_mean_daily": round(mean(ics), 4) if ics else None,
                "icir": round(icir, 2) if icir else None,
                "t_fama_macbeth": round(t_fm, 2) if t_fm else None}
        if bootstrap:
            dates = [r["date"] for r in drows if signed_gross(r, horizon) is not None]
            item["ci95"] = spearman_ci_block(xs, ys, dates)
        out[key] = item
    return out


def cost_gate(drows, horizon, cost):
    grosses = [abs(signed_gross(r, horizon)) for r in drows if signed_gross(r, horizon) is not None]
    sign_gross = [signed_gross(r, horizon) for r in drows if signed_gross(r, horizon) is not None]
    inside = [g for g in grosses if g <= cost]
    outside = [g for g in grosses if g > cost]
    net = [g - cost for g in sign_gross]
    return {
        "n": len(grosses),
        "share_within_cost_pct": round(len(inside) / len(grosses) * 100, 1),
        "share_gross_positive_pct": round(sum(1 for g in sign_gross if g > 0) / len(grosses) * 100, 1),
        "median_abs_gross_pct": round(percentile(sorted(grosses), 50) * 100, 3),
        "mean_net_pct": round(mean(net) * 100, 3),
        "n_above_cost": len(outside),
        "mean_net_above_cost_pct": round(mean([g - cost for g in sign_gross if abs(g) > cost]) * 100, 3)
        if outside else None,
    }


def cost_gated_ic(drows, horizon, cost):
    """只在「毛收益能覆盖成本」的样本上算 IC（注意：用到了未来收益，属敏感性分析）。"""
    subset = [r for r in drows if signed_gross(r, horizon) is not None
              and abs(signed_gross(r, horizon)) > cost]
    if len(subset) < 30:
        return {"n": len(subset)}
    out = {"n": len(subset)}
    for key in list(DIMENSIONS) + ["score"]:
        ic = spearman([r[key] for r in subset], [signed_gross(r, horizon) for r in subset])
        out[key] = round(ic, 4) if ic is not None else None
    return out


def direction_stats(drows, cost):
    """方向本身的准确率与收益（不区分分数高低）。"""
    out = {
        "n": len(drows),
        "long_share_pct": round(sum(1 for r in drows if r["direction"] == "LONG") / len(drows) * 100, 1),
        "short_share_pct": round(sum(1 for r in drows if r["direction"] == "SHORT") / len(drows) * 100, 1),
    }
    for horizon in HORIZON_BARS:
        gs = [signed_gross(r, horizon) for r in drows if signed_gross(r, horizon) is not None]
        if len(gs) < 30:
            continue
        out[horizon] = {
            "n": len(gs),
            "hit_before_cost_pct": round(sum(1 for g in gs if g > 0) / len(gs) * 100, 1),
            "hit_after_cost_pct": round(sum(1 for g in gs if g > cost) / len(gs) * 100, 1),
            "mean_gross_pct": round(mean(gs) * 100, 3),
            "mean_net_pct": round(mean([g - cost for g in gs]) * 100, 3),
            "median_net_pct": round(percentile(sorted([g - cost for g in gs]), 50) * 100, 3),
        }
    return out


SCORE_BUCKETS = ((0, 40), (40, 55), (55, 70), (70, 101))


def permutation_test_ic(drows, horizon, key="score", reps=500, seed=20261130):
    """按日内置换分数，构造 IC 的零分布，给出置换 p 值。

    日内置换保留了「同一天市场共同走势」，只打乱分数与收益的对应关系。
    """
    by_date = {}
    for r in drows:
        g = signed_gross(r, horizon)
        if g is not None:
            by_date.setdefault(r["date"], []).append((r[key], g))
    if len(by_date) < 5:
        return {"n": 0}
    xs_all, ys_all = [], []
    for items in by_date.values():
        xs_all.extend(a for a, _ in items)
        ys_all.extend(b for _, b in items)
    observed = spearman(xs_all, ys_all)
    if observed is None:
        return {"n": 0}
    rng = random.Random(seed)
    hits = 0
    dates = list(by_date)
    for _ in range(reps):
        px, py = [], []
        for d in dates:
            items = by_date[d]
            vals = [a for a, _ in items]
            rng.shuffle(vals)
            px.extend(vals)
            py.extend(b for _, b in items)
        null_ic = spearman(px, py)
        if null_ic is not None and abs(null_ic) >= abs(observed):
            hits += 1
    # 同时给出「反向」单侧占比：置换 IC <= 观测值
    return {"n": len(xs_all), "observed": round(observed, 4), "reps": reps,
            "p_two_sided": round((hits + 1) / (reps + 1), 4)}


def score_bucket_table(drows, cost):
    out = {}
    for horizon in HORIZON_BARS:
        item = {}
        for lo, hi in SCORE_BUCKETS:
            group = [r for r in drows if lo <= r["score"] < hi]
            gs = [signed_gross(r, horizon) for r in group if signed_gross(r, horizon) is not None]
            if not gs:
                continue
            item[f"{lo}-{hi - 1}"] = {
                "n": len(gs),
                "mean_gross_pct": round(mean(gs) * 100, 3),
                "mean_net_pct": round(mean([g - cost for g in gs]) * 100, 3),
                "win_net_pct": round(sum(1 for g in gs if g > cost) / len(gs) * 100, 1),
            }
        out[horizon] = item
    return out


def regime_analysis(drows, cost):
    out = {}
    for regime in ("BULL", "BEAR", "RANGE", "HIGH_VOLATILITY", "UNKNOWN"):
        group = [r for r in drows if r["regime"] == regime]
        if len(group) < 30:
            out[regime] = {"n": len(group)}
            continue
        item = {"n": len(group),
                "share_pct": round(len(group) / len(drows) * 100, 1),
                "long_share_pct": round(sum(1 for r in group if r["direction"] == "LONG") / len(group) * 100, 1)}
        for horizon in HORIZON_BARS:
            pairs = [(r, signed_gross(r, horizon)) for r in group if signed_gross(r, horizon) is not None]
            if len(pairs) < 30:
                continue
            gs = [g for _, g in pairs]
            nets = [g - cost for g in gs]
            item[horizon] = {
                "n": len(pairs),
                "mean_gross_pct": round(mean(gs) * 100, 3),
                "mean_net_pct": round(mean(nets) * 100, 3),
                "win_rate_pct": round(sum(1 for g in gs if g > cost) / len(gs) * 100, 1),
                "ic": {k: _r(spearman([r[k] for r, _ in pairs], gs))
                       for k in list(DIMENSIONS) + ["score"]},
            }
        out[regime] = item
    return out


def orthogonality(drows):
    keys = list(DIMENSIONS)
    data = {k: [r[k] for r in drows] for k in keys}
    n = len(drows)
    constant = [k for k in keys if len(set(data[k])) < 2]
    # VIF：每个维度对其余四个维度回归的 R²
    vif = {}
    residual_ic = {}
    resid_series = {}
    for target in keys:
        if target in constant:
            vif[target] = None
            continue
        y = data[target]
        X = [[data[k][i] for k in keys if k != target] for i in range(n)]
        beta, r2 = ols(y, X)
        vif[target] = round(1 / (1 - r2), 2) if r2 is not None and r2 < 1 else None
        pred = [sum(b * v for b, v in zip(beta, [1.0] + row)) for row in X] if beta else None
        resid_series[target] = [a - b for a, b in zip(y, pred)] if pred else None
    for horizon in HORIZON_BARS:
        item = {}
        for target in keys:
            resid = resid_series.get(target)
            if not resid:
                continue
            pairs = [(resid[i], signed_gross(drows[i], horizon)) for i in range(n)
                     if signed_gross(drows[i], horizon) is not None]
            if len(pairs) < 30:
                continue
            item[target] = _r(spearman([a for a, _ in pairs], [b for _, b in pairs]))
        residual_ic[horizon] = item
    # PCA（相关矩阵）
    mat = []
    for a in keys:
        row = []
        for b in keys:
            r = pearson(data[a], data[b]) or 0
            row.append(1.0 if a == b else r)
        mat.append(row)
    eigvals, eigvecs = jacobi_eigen(mat)
    order = sorted(range(len(eigvals)), key=lambda i: eigvals[i], reverse=True)
    total = sum(eigvals) or 1
    pca = {"eigenvalues": [round(eigvals[i], 3) for i in order],
           "explained_pct": [round(eigvals[i] / total * 100, 1) for i in order],
           "pc1_loadings": {keys[i]: round(eigvecs[order[0]][i], 3) for i in range(len(keys))}}
    return {"vif": vif, "residual_ic": residual_ic, "pca": pca,
            "constant_dims": constant}


def vol_scaled_ic(drows, horizon):
    pairs = [(r, signed_gross(r, horizon) / (r["atr_pct"] or 1e-9))
             for r in drows if signed_gross(r, horizon) is not None and r["atr_pct"]]
    pairs = [(r, v) for r, v in pairs if v is not None]
    if len(pairs) < 30:
        return {"n": len(pairs)}
    out = {"n": len(pairs)}
    for key in list(DIMENSIONS) + ["score"]:
        out[key] = _r(spearman([r[key] for r, _ in pairs], [v for _, v in pairs]))
    return out


def non_overlap_ic(drows, horizon):
    """每 horizon 根取一根，避免重叠样本把 t 值放大。"""
    bars = HORIZON_BARS[horizon]
    seen = {}
    sub = []
    for r in sorted(drows, key=lambda r: (r["symbol"], r["ts"])):
        span_ms = bars * TF_MINUTES[r["tf"]] * 60000
        key = (r["symbol"], r["ts"] // span_ms)
        if key in seen:
            continue
        seen[key] = True
        sub.append(r)
    out = {"n": len(sub)}
    for k in list(DIMENSIONS) + ["score"]:
        pairs = [(r[k], signed_gross(r, horizon)) for r in sub if signed_gross(r, horizon) is not None]
        if len(pairs) >= 30:
            ic = spearman([a for a, _ in pairs], [b for _, b in pairs])
            t, p = corr_t_p(ic, len(pairs))
            out[k] = _r(ic)
            out[f"{k}_t"] = _r(t, 2)
            out[f"{k}_p"] = _r(p, 4)
    return out


# ══════════════════════════════════════════════════
# 权重搜索：purged K-fold + deflated Sharpe
# ══════════════════════════════════════════════════

def composite(row, weights):
    return sum(weights[d] * row[d] / DIM_LIMIT[d] for d in DIMENSIONS) * 100


def strategy_returns(rows, weights, threshold, horizon, cost):
    out = []
    for r in rows:
        if r["direction"] not in ("LONG", "SHORT"):
            continue
        g = signed_gross(r, horizon)
        if g is None:
            continue
        if composite(r, weights) >= threshold:
            out.append(g - cost)
    return out


def purged_folds(dates, k=5, embargo_days=1):
    """按自然日切分，测试折两侧各留 embargo_days 天作为 purge 间隔。"""
    uniq = sorted(set(dates))
    if len(uniq) < k * 3:
        return []
    size = len(uniq) // k
    folds = []
    for i in range(k):
        lo = i * size
        hi = len(uniq) if i == k - 1 else (i + 1) * size
        test_days = set(uniq[lo:hi])
        purge = set(uniq[max(0, lo - embargo_days):lo]) | set(uniq[hi:hi + embargo_days])
        folds.append({"test_days": test_days, "train_days": set(uniq) - test_days - purge})
    return folds


def random_weights(rng):
    raw = [rng.gammavariate(1.0, 1.0) for _ in DIMENSIONS]
    s = sum(raw)
    return {d: raw[i] / s for i, d in enumerate(DIMENSIONS)}


def weight_search(drows, horizon, cost, threshold=70, trials=200, folds_k=5, seed=20261130,
                  select="abs", top_pct=80):
    """时序分割的权重搜索。

    select="abs"：固定绝对阈值（默认 70，与生产一致）；
    select="pct"：每折用训练折的分数分位数（top_pct）当门槛，保证测试折有足够样本，
                  门槛只在训练折上估计，测试折沿用，避免用到测试期信息。
    """
    rng = random.Random(seed)
    candidates = [dict(PRODUCTION_WEIGHTS), {d: 1 / len(DIMENSIONS) for d in DIMENSIONS}]
    for d in DIMENSIONS:
        w = {k: 0.02 for k in DIMENSIONS}
        w[d] = 0.92
        candidates.append(w)
    for _ in range(trials - len(candidates)):
        candidates.append(random_weights(rng))

    folds = purged_folds([r["date"] for r in drows], k=folds_k)
    if not folds:
        return {"error": "样本天数不足，无法做 purged K-fold"}
    fold_rows = [([r for r in drows if r["date"] in f["train_days"]],
                  [r for r in drows if r["date"] in f["test_days"]]) for f in folds]
    trade_cache = {}
    for ci, w in enumerate(candidates):
        for fi, (tr, te) in enumerate(fold_rows):
            if select == "pct":
                pool = [composite(r, w) for r in tr if r["direction"] in ("LONG", "SHORT")]
                cutoff = percentile(sorted(pool), top_pct) if len(pool) >= 20 else None
            else:
                cutoff = threshold
            if cutoff is None:
                trade_cache[(ci, fi, "train")] = []
                trade_cache[(ci, fi, "test")] = []
                continue
            trade_cache[(ci, fi, "train")] = strategy_returns(tr, w, cutoff, horizon, cost)
            trade_cache[(ci, fi, "test")] = strategy_returns(te, w, cutoff, horizon, cost)

    # 每个候选的样本外合并表现（用于 DSR 的 trial SR 分布）
    trial_srs = []
    trial_stats = []
    for ci, w in enumerate(candidates):
        rets = []
        for fi in range(len(folds)):
            rets.extend(trade_cache[(ci, fi, "test")])
        if len(rets) >= 30:
            sd = stdev(rets)
            trial_srs.append(mean(rets) / sd if sd else 0.0)
        trial_stats.append({"idx": ci, "n_oos": len(rets),
                            "mean_net_pct": round(mean(rets) * 100, 4) if rets else None,
                            "win_rate_pct": round(sum(1 for x in rets if x > 0) / len(rets) * 100, 1)
                            if rets else None})

    # 逐折选参：训练折选最优，测试折评估
    fold_details = []
    oos_returns = []
    for fi, fold in enumerate(folds):
        best, best_mean, best_n = None, None, 0
        for ci, w in enumerate(candidates):
            train_rets = trade_cache[(ci, fi, "train")]
            if len(train_rets) < 30:
                continue
            m = mean(train_rets)
            if best_mean is None or m > best_mean:
                best, best_mean, best_n = ci, m, len(train_rets)
        if best is None:
            fold_details.append({"fold": fi, "skipped": "训练折可用样本不足"})
            continue
        test_rets = trade_cache[(best, fi, "test")]
        oos_returns.extend(test_rets)
        fold_details.append({
            "fold": fi,
            "train_best_idx": best,
            "train_n": best_n,
            "train_mean_net_pct": round(best_mean * 100, 4),
            "test_n": len(test_rets),
            "test_mean_net_pct": round(mean(test_rets) * 100, 4) if test_rets else None,
            "test_win_rate_pct": round(sum(1 for x in test_rets if x > 0) / len(test_rets) * 100, 1)
            if test_rets else None,
        })

    # 生产权重的样本外对照（同样逐折合并，不参与选参）
    baseline_rets = []
    for fi in range(len(folds)):
        baseline_rets.extend(trade_cache[(0, fi, "test")])

    oos = {
        "n": len(oos_returns),
        "mean_net_pct": round(mean(oos_returns) * 100, 4) if oos_returns else None,
        "median_net_pct": round(percentile(sorted(oos_returns), 50) * 100, 4) if oos_returns else None,
        "win_rate_pct": round(sum(1 for x in oos_returns if x > 0) / len(oos_returns) * 100, 1)
        if oos_returns else None,
        "profit_factor": round(sum(x for x in oos_returns if x > 0)
                               / abs(sum(x for x in oos_returns if x <= 0)), 3)
        if any(x <= 0 for x in oos_returns) else None,
    }
    return {
        "select": select, "top_pct": top_pct if select == "pct" else None,
        "threshold": threshold if select == "abs" else None,
        "candidates": len(candidates), "folds": len(folds),
        "per_fold": fold_details,
        "oos": oos,
        "baseline_production_weights_oos": {
            "n": len(baseline_rets),
            "mean_net_pct": round(mean(baseline_rets) * 100, 4) if baseline_rets else None,
            "win_rate_pct": round(sum(1 for x in baseline_rets if x > 0) / len(baseline_rets) * 100, 1)
            if baseline_rets else None,
        },
        "dsr": deflated_sharpe(oos_returns, trial_srs, len(candidates)) if oos_returns else None,
        "best_in_sample": max(
            [t for t in trial_stats if t["n_oos"] >= 30],
            key=lambda t: t["mean_net_pct"] or -9, default=None),
    }


# ══════════════════════════════════════════════════
# 报告
# ══════════════════════════════════════════════════

def render_summary(report):
    lines = []
    meta = report["meta"]
    lines.append(f"# 评分诊断摘要（{meta['tf']} / {meta['days']} 天）\n")
    lines.append(f"- 生成时间：{meta['generated_at']}")
    lines.append(f"- 样本：{meta['n_rows']} 行，其中有方向 {meta['n_directional']} 行，"
                 f"中性 {meta['n_neutral']} 行；币种 {', '.join(meta['symbols'].keys())}")
    lines.append(f"- 成本（双边）：{meta['cost_pct']}%\n")

    lines.append("## 1. 维度分布\n")
    lines.append("| 维度 | 均值 | 标准差 | 最小 | 最大 | 取值个数 | 0 分占比 | 满分占比 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for dim in list(DIMENSIONS) + ["total"]:
        d = report["distributions"][dim]
        lines.append(f"| {dim} | {d['mean']} | {d['std']} | {d['min']} | {d['max']} | "
                     f"{d['distinct']} | {d.get('share_at_zero_pct', '-')} | {d.get('share_at_limit_pct', '-')} |")

    lines.append("\n## 2. 维度相关矩阵（Spearman，有方向样本）\n")
    keys = list(DIMENSIONS) + ["score"]
    lines.append("| | " + " | ".join(keys) + " |")
    lines.append("|---|" + "---|" * len(keys))
    for a in keys:
        lines.append(f"| {a} | " + " | ".join(f"{report['corr']['spearman'][a][b]:.3f}" for b in keys) + " |")

    dstat = report.get("direction", {})
    if dstat:
        lines.append("\n## 2b 方向基线（不区分分数高低）\n")
        lines.append("| 视界 | n | 毛收益命中率 | 净收益命中率 | 平均毛收益 | 平均净收益 | 净收益中位数 |")
        lines.append("|---|---|---|---|---|---|---|")
        for horizon in HORIZON_BARS:
            it = dstat.get(horizon)
            if not it:
                continue
            lines.append(f"| {horizon} | {it['n']} | {it['hit_before_cost_pct']}% | "
                         f"{it['hit_after_cost_pct']}% | {it['mean_gross_pct']}% | "
                         f"{it['mean_net_pct']}% | {it['median_net_pct']}% |")
        lines.append(f"\n- 方向分布：LONG {dstat['long_share_pct']}%，SHORT {dstat['short_share_pct']}%")

    buckets = report.get("score_buckets", {})
    if buckets:
        lines.append("\n## 2c 分数分桶（生产口径，已扣成本）\n")
        lines.append("| 视界 | 桶 | n | 平均毛收益 | 平均净收益 | 净胜率 |")
        lines.append("|---|---|---|---|---|---|")
        for horizon in HORIZON_BARS:
            for bucket, it in buckets.get(horizon, {}).items():
                lines.append(f"| {horizon} | {bucket} | {it['n']} | {it['mean_gross_pct']}% | "
                             f"{it['mean_net_pct']}% | {it['win_net_pct']}% |")

    for horizon in HORIZON_BARS:
        lines.append(f"\n## 3.{horizon} IC（Spearman，方向调整后收益）\n")
        lines.append("| 维度 | n | IC | t | p | 日频 IC 均值 | ICIR | 95% CI |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for key in keys:
            it = report["ic"][horizon].get(key, {})
            if it.get("constant"):
                lines.append(f"| {key} | {it['n']} | 常数 | - | - | - | - | - |")
                continue
            if not it.get("ic"):
                continue
            ci = it.get("ci95")
            ci_txt = f"{ci[0]} ~ {ci[1]}" if ci else "-"
            lines.append(f"| {key} | {it['n']} | {it['ic']} | {it['t']} | {it['p']} | "
                         f"{it.get('ic_mean_daily')} | {it.get('icir')} | {ci_txt} |")

    perm = report.get("permutation") or {}
    if perm:
        lines.append("\n## 3b 总分 IC 的日内置换检验\n")
        lines.append("| 视界 | n | 观测 IC | 置换 p（双侧） |")
        lines.append("|---|---|---|---|")
        for horizon, it in perm.items():
            if it.get("n"):
                lines.append(f"| {horizon} | {it['n']} | {it['observed']} | {it['p_two_sided']} |")

    lines.append("\n## 4. 成本门槛\n")
    lines.append("| 视界 | n | 毛收益\\|·\\|≤0.14% 占比 | 毛收益中位数 | 平均净收益 | 覆盖成本样本 | 覆盖组平均净收益 |")
    lines.append("|---|---|---|---|---|---|---|")
    for horizon in HORIZON_BARS:
        c = report["cost_gate"][horizon]
        lines.append(f"| {horizon} | {c['n']} | {c['share_within_cost_pct']}% | "
                     f"{c['median_abs_gross_pct']}% | {c['mean_net_pct']}% | "
                     f"{c['n_above_cost']} | {c['mean_net_above_cost_pct']}% |")

    lines.append("\n## 5. 分市况（regime）\n")
    lines.append("| 市况 | n | 占比 | LONG 占比 | 1h 平均净收益 | 1h 胜率 | 4h 平均净收益 | 4h 胜率 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for regime, item in report["regime"].items():
        if "n" not in item or "1h" not in item:
            lines.append(f"| {regime} | {item.get('n', 0)} | - | - | - | - | - | - |")
            continue
        h1, h4 = item["1h"], item["4h"]
        lines.append(f"| {regime} | {item['n']} | {item['share_pct']}% | {item['long_share_pct']}% | "
                     f"{h1['mean_net_pct']}% | {h1['win_rate_pct']}% | "
                     f"{h4['mean_net_pct']}% | {h4['win_rate_pct']}% |")

    lines.append("\n### 5b 各市况下 1h 维度 IC\n")
    lines.append("| 市况 | " + " | ".join(keys) + " |")
    lines.append("|---|" + "---|" * len(keys))
    for regime, item in report["regime"].items():
        if "1h" not in item:
            continue
        ic = item["1h"].get("ic", {})
        lines.append(f"| {regime} | " + " | ".join(str(ic.get(k, '-')) for k in keys) + " |")

    lines.append("\n## 6. 冗余与正交化\n")
    lines.append("| 维度 | VIF | 1h 残差 IC | 4h 残差 IC |")
    lines.append("|---|---|---|---|")
    constant = set(report["ortho"].get("constant_dims") or [])
    for dim in DIMENSIONS:
        if dim in constant:
            lines.append(f"| {dim} | 常数维度 | - | - |")
            continue
        lines.append(f"| {dim} | {report['ortho']['vif'].get(dim)} | "
                     f"{report['ortho']['residual_ic']['1h'].get(dim)} | "
                     f"{report['ortho']['residual_ic']['4h'].get(dim)} |")
    pca = report["ortho"]["pca"]
    lines.append(f"\n- 特征值：{pca['eigenvalues']}")
    lines.append(f"- 解释方差：{pca['explained_pct']}%")
    lines.append(f"- PC1 载荷：{pca['pc1_loadings']}")

    lines.append("\n## 7. 波动率缩放与去重叠\n")
    lines.append("| 视界 | 维度 | 原始 IC | 波动率缩放 IC | 去重叠 IC |")
    lines.append("|---|---|---|---|---|")
    for horizon in ("1h", "4h"):
        for key in keys:
            lines.append(f"| {horizon} | {key} | {report['ic'][horizon].get(key, {}).get('ic')} | "
                         f"{report['vol_scaled'][horizon].get(key)} | "
                         f"{report['non_overlap'][horizon].get(key)} |")

    lines.append("\n## 8. 权重搜索（purged K-fold + DSR）\n")
    for name, item in report["weight_search"].items():
        if "error" in item:
            lines.append(f"- {name}: {item['error']}")
            continue
        oos = item["oos"]
        base = item["baseline_production_weights_oos"]
        dsr = item.get("dsr") or {}
        lines.append(f"### {name}")
        mode = "绝对阈值 70" if item.get("select", "abs") == "abs" else f"训练折分位 top {100 - item['top_pct']:.0f}%"
        lines.append(f"- 候选 {item['candidates']} 组，{item['folds']} 折；选样方式：{mode}")
        lines.append(f"- 样本外合并：n={oos['n']}，平均净 {oos['mean_net_pct']}%，"
                     f"中位数 {oos['median_net_pct']}%，胜率 {oos['win_rate_pct']}%，PF {oos['profit_factor']}")
        lines.append(f"- 生产权重同口径样本外：n={base['n']}，平均净 {base['mean_net_pct']}%，胜率 {base['win_rate_pct']}%")
        if dsr:
            lines.append(f"- DSR：SR={dsr['sr']}（门槛 {dsr['sr0']}），DSR={dsr['dsr']}，"
                         f"trials={dsr['trials']}，skew={dsr['skew']}，kurt={dsr['kurt']}")
        for f in item["per_fold"]:
            if "skipped" in f:
                lines.append(f"  - 第 {f['fold']} 折：{f['skipped']}")
            else:
                lines.append(f"  - 第 {f['fold']} 折：训练最优 idx={f['train_best_idx']} "
                             f"(训练净 {f['train_mean_net_pct']}%, n={f['train_n']}) → "
                             f"测试 n={f['test_n']}，净 {f['test_mean_net_pct']}%，胜率 {f['test_win_rate_pct']}%")
    return "\n".join(lines) + "\n"


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbols", default="BTC-USDT,ETH-USDT,SOL-USDT,ZEC-USDT")
    parser.add_argument("--tf", default="15m")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--reuse", action="store_true", help="复用已缓存的数据集")
    parser.add_argument("--dataset-only", action="store_true", help="只构建数据集，不跑分析")
    parser.add_argument("--out-dir", default=os.path.join(os.path.dirname(__file__), "..", "data", "diag"))
    args = parser.parse_args()

    settings = build_settings()
    cost = 2 * (settings.verify_fee_rate + settings.verify_slippage_rate)
    out_dir = os.path.abspath(args.out_dir)
    os.makedirs(out_dir, exist_ok=True)
    cache = os.path.join(out_dir, f"replay_{args.tf}_{args.days}d.json")

    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    if args.reuse and os.path.exists(cache):
        with open(cache, encoding="utf-8") as fh:
            payload = json.load(fh)
        if payload.get("meta", {}).get("dataset_schema") != 2:
            print("缓存缺少路径统计（dataset_schema<2），改为重建")
            args.reuse = False
        else:
            meta, rows = payload["meta"], payload["rows"]
            print(f"复用数据集：{cache}（{len(rows)} 行）")
    if not (args.reuse and os.path.exists(cache)):
        meta, rows, cache = build_dataset(symbols, args.tf, args.days, cost, out_dir)

    if args.dataset_only:
        print(f"仅构建数据集完成：{cache}（{len(rows)} 行）")
        return

    drows = directional_rows(rows)
    report = {
        "meta": {
            **{k: v for k, v in meta.items() if k != "symbols"},
            "symbols": meta["symbols"],
            "n_rows": len(rows), "n_directional": len(drows),
            "n_neutral": len(rows) - len(drows),
            "cost_pct": round(cost * 100, 4),
            "threshold": 70,
            "horizons": HORIZON_BARS,
        },
        "distributions": distributions(rows),
        "corr": correlation_matrix(drows),
        "direction": direction_stats(drows, cost),
        "score_buckets": score_bucket_table(drows, cost),
        "ic": {h: ic_by_dimension(drows, h) for h in HORIZON_BARS},
        "permutation": {h: permutation_test_ic(drows, h) for h in ("1h", "4h")},
        "cost_gate": {h: cost_gate(drows, h, cost) for h in HORIZON_BARS},
        "cost_gated_ic": {h: cost_gated_ic(drows, h, cost) for h in HORIZON_BARS},
        "regime": regime_analysis(drows, cost),
        "ortho": orthogonality(drows),
        "vol_scaled": {h: vol_scaled_ic(drows, h) for h in HORIZON_BARS},
        "non_overlap": {h: non_overlap_ic(drows, h) for h in HORIZON_BARS},
        "weight_search": {
            "1h_abs": weight_search(drows, "1h", cost, select="abs"),
            "4h_abs": weight_search(drows, "4h", cost, select="abs"),
            "1h_top20": weight_search(drows, "1h", cost, select="pct", top_pct=80),
            "4h_top20": weight_search(drows, "4h", cost, select="pct", top_pct=80),
        },
    }
    report_path = os.path.join(out_dir, f"report_{args.tf}_{args.days}d.json")
    with open(report_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    summary = render_summary(report)
    summary_path = os.path.join(out_dir, f"summary_{args.tf}_{args.days}d.md")
    with open(summary_path, "w", encoding="utf-8") as fh:
        fh.write(summary)
    print(summary)
    print(f"报告：{report_path}\n摘要：{summary_path}")


if __name__ == "__main__":
    main()
