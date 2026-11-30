"""P1：仓位参数标定（读 score_diagnostics 的 4h 路径重放数据，不发网络请求）。

统计口径：
  - 入场：每根 15m K 线的收盘价；持有窗口 4h（16 根）；
  - 路径：入场后 16 根的高/低点（不含入场当根），用于 MAE/MFE 与止损触发；
  - 止损：entry*(1 - k*ATR%)（LONG）/ entry*(1 + k*ATR%)（SHORT）；
  - 结算：触发止损按 -k*ATR% 计，否则按 4h 收盘价计；两者都扣 0.14% 双边成本；
  - 触发判定用路径高低点，属于“先触发”保守假设（真实顺序未知）。

输出：
  backend/data/diag/position_calibration_<tf>_<days>d.md / .json

用法：
  python tools/position_calibration.py --tf 15m --days 30
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.config import build_settings  # noqa: E402

ATR_MULTS = (0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0)
RISKS = (0.25, 0.5, 1.0)


def _pct(values, p):
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] * (1 - (k - lo)) + ordered[hi] * (k - lo)


def _mean(values):
    return sum(values) / len(values) if values else None


def load_rows(path):
    with open(path, encoding="utf-8") as fh:
        payload = json.load(fh)
    rows = payload["rows"]
    usable = [r for r in rows
              if r.get("direction") in ("LONG", "SHORT")
              and r.get("atr_pct")
              and r.get("path_high_4h") and r.get("path_low_4h")
              and r.get("entry") and r.get("gross_4h") is not None]
    return payload.get("meta", {}), rows, usable


def evaluate(rows, k, cost_pct, risk_pct, max_position_pct):
    stats = []
    for r in rows:
        entry = float(r["entry"])
        atr_pct = float(r["atr_pct"])
        stop_pct = k * atr_pct
        if stop_pct <= 0:
            continue
        is_long = r["direction"] == "LONG"
        high = float(r["path_high_4h"])
        low = float(r["path_low_4h"])
        if is_long:
            mfe = (high - entry) / entry * 100
            mae = (entry - low) / entry * 100
            triggered = low <= entry * (1 - stop_pct / 100)
            signed_gross = float(r["gross_4h"]) * 100
        else:
            mfe = (entry - low) / entry * 100
            mae = (high - entry) / entry * 100
            triggered = high >= entry * (1 + stop_pct / 100)
            signed_gross = -float(r["gross_4h"]) * 100
        net = -stop_pct - cost_pct if triggered else signed_gross - cost_pct
        raw_position = risk_pct / stop_pct * 100
        capped = raw_position > max_position_pct
        effective_risk = max_position_pct * stop_pct / 100 if capped else risk_pct
        stats.append({
            "triggered": triggered, "net": net, "mfe": mfe, "mae": mae,
            "stop_pct": stop_pct, "raw_position": raw_position,
            "capped": capped, "effective_risk": effective_risk,
            "mfe_covers_stop": mfe >= stop_pct,
        })
    return stats


def summarize(stats):
    if not stats:
        return {"n": 0}
    nets = [s["net"] for s in stats]
    return {
        "n": len(stats),
        "trigger_rate_pct": round(sum(1 for s in stats if s["triggered"]) / len(stats) * 100, 1),
        "mean_net_pct": round(_mean(nets), 4),
        "median_net_pct": round(_pct(nets, 50), 4),
        "win_rate_pct": round(sum(1 for n in nets if n > 0) / len(nets) * 100, 1),
        "mfe_median_pct": round(_pct([s["mfe"] for s in stats], 50), 3),
        "mfe_p75_pct": round(_pct([s["mfe"] for s in stats], 75), 3),
        "mae_median_pct": round(_pct([s["mae"] for s in stats], 50), 3),
        "mae_p75_pct": round(_pct([s["mae"] for s in stats], 75), 3),
        "mfe_covers_stop_pct": round(sum(1 for s in stats if s["mfe_covers_stop"])
                                    / len(stats) * 100, 1),
        "cap_share_pct": round(sum(1 for s in stats if s["capped"]) / len(stats) * 100, 1),
        "effective_risk_median_pct": round(_pct([s["effective_risk"] for s in stats], 50), 3),
    }


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--tf", default="15m")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--out-dir", default=os.path.join(os.path.dirname(__file__), "..", "data", "diag"))
    args = parser.parse_args()

    settings = build_settings()
    cost_pct = 2 * (settings.verify_fee_rate + settings.verify_slippage_rate) * 100
    out_dir = os.path.abspath(args.out_dir)
    cache = os.path.join(out_dir, f"replay_{args.tf}_{args.days}d.json")
    meta, all_rows, rows = load_rows(cache)
    if not rows:
        print("没有可用的路径数据，请先运行 score_diagnostics.py 重建数据集")
        return

    table = {}
    for k in ATR_MULTS:
        table[str(k)] = summarize(evaluate(
            rows, k, cost_pct, settings.risk_per_trade_pct, settings.max_position_pct))

    # 30% 上限截断矩阵：k × 单笔风险
    cap_matrix = {}
    for k in ATR_MULTS:
        cap_matrix[str(k)] = {}
        for risk in RISKS:
            stats = evaluate(rows, k, cost_pct, risk, settings.max_position_pct)
            cap_matrix[str(k)][str(risk)] = round(
                sum(1 for s in stats if s["capped"]) / len(stats) * 100, 1)

    # 按方向拆分（同一 k 下）
    directional = {}
    for name in ("LONG", "SHORT"):
        subset = [r for r in rows if r["direction"] == name]
        directional[name] = {
            str(k): summarize(evaluate(subset, k, cost_pct,
                                       settings.risk_per_trade_pct,
                                       settings.max_position_pct))
            for k in ATR_MULTS
        }

    report = {
        "meta": {
            "tf": args.tf, "days": args.days,
            "source": cache,
            "samples": len(rows),
            "cost_pct": round(cost_pct, 4),
            "risk_per_trade_pct": settings.risk_per_trade_pct,
            "max_position_pct": settings.max_position_pct,
            "dataset_generated_at": meta.get("generated_at"),
            "caveat": "止损触发用路径高低点判定，属“先触发”保守假设；无法还原分钟级触发顺序",
        },
        "table": table,
        "cap_share_matrix": cap_matrix,
        "directional": directional,
    }
    json_path = os.path.join(out_dir, f"position_calibration_{args.tf}_{args.days}d.json")
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)

    lines = [
        f"# 仓位参数标定（{args.tf} / {args.days} 天，n={len(rows)}）\n",
        f"- 成本 {cost_pct:.2f}% 双边；单笔风险 {settings.risk_per_trade_pct}%；"
        f"仓位上限 {settings.max_position_pct}%",
        "- 止损触发按路径高低点判定（先触发保守假设），结算按 4h 收盘或止损价\n",
        "| ATR 倍数 | 止损距离均值 | 触发率 | 平均净收益 | 净收益中位数 | 胜率 | MFE 中位 | MFE≥止损占比 | MAE 中位 | 封顶占比 | 有效风险中位 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for k in ATR_MULTS:
        it = table[str(k)]
        # 止损距离均值用触发样本反推：stop_pct 由 k*ATR 得出，这里直接给 k*平均 ATR
        lines.append(
            f"| {k} | {k * _mean([float(r['atr_pct']) for r in rows]):.3f}% | "
            f"{it['trigger_rate_pct']}% | {it['mean_net_pct']}% | {it['median_net_pct']}% | "
            f"{it['win_rate_pct']}% | {it['mfe_median_pct']}% | {it['mfe_covers_stop_pct']}% | "
            f"{it['mae_median_pct']}% | {it['cap_share_pct']}% | "
            f"{it['effective_risk_median_pct']}% |")
    lines.append("\n## 30% 上限截断占比（%）\n")
    header = "| ATR 倍数 | " + " | ".join(f"风险 {r}%" for r in RISKS) + " |"
    lines.append(header)
    lines.append("|---|" + "---|" * len(RISKS))
    for k in ATR_MULTS:
        lines.append(f"| {k} | " + " | ".join(str(cap_matrix[str(k)][str(r)]) for r in RISKS) + " |")
    lines.append("\n## 分方向（k=1.5 / 2.0 / 2.5）\n")
    lines.append("| 方向 | ATR 倍数 | 触发率 | 平均净收益 | MFE 中位 | 封顶占比 |")
    lines.append("|---|---|---|---|---|---|")
    for name in ("LONG", "SHORT"):
        for k in (1.5, 2.0, 2.5):
            it = directional[name][str(k)]
            lines.append(f"| {name} | {k} | {it['trigger_rate_pct']}% | {it['mean_net_pct']}% | "
                         f"{it['mfe_median_pct']}% | {it['cap_share_pct']}% |")
    md_path = os.path.join(out_dir, f"position_calibration_{args.tf}_{args.days}d.md")
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")

    print("\n".join(lines))
    print(f"\n报告：{json_path}\n表格：{md_path}")


if __name__ == "__main__":
    main()
