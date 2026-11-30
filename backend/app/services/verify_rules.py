"""回验口径计算（纯函数，无任何 IO）。

口径版本：
- v1（历史数据）：SHORT 毛收益用 `entry/exit - 1` 近似，会高估空头收益；
- v2（2026-11-27 起的新数据）：SHORT 使用 `(entry - exit) / entry`，与多头对称。

旧结果保留 v1 原值，不做重算；`prediction_results.verify_version` 区分两者。
"""
from __future__ import annotations

from typing import Dict, Sequence

VERIFY_VERSION = 2

OUTCOMES = ("WIN", "LOSS", "FLAT")


def compute_returns(direction: str,
                    entry_price: float,
                    exit_price: float,
                    highs: Sequence[float],
                    lows: Sequence[float],
                    cost: float,
                    flat_threshold: float) -> Dict[str, float]:
    """按方向计算毛收益、净收益、MFE/MAE 与结果。

    - LONG:  gross = exit/entry - 1
    - SHORT: gross = (entry-exit)/entry   ← v2 修正
    - 结果判定：net > +flat → WIN，net < -flat → LOSS，其余 FLAT（边界含入 FLAT）
    """
    if direction == "LONG":
        gross = exit_price / entry_price - 1
        mfe = (max(highs) - entry_price) / entry_price
        mae = (entry_price - min(lows)) / entry_price
    else:
        gross = (entry_price - exit_price) / entry_price
        mfe = (entry_price - min(lows)) / entry_price
        mae = (max(highs) - entry_price) / entry_price

    net = gross - cost
    if net > flat_threshold:
        outcome = "WIN"
    elif net < -flat_threshold:
        outcome = "LOSS"
    else:
        outcome = "FLAT"
    return {"gross": gross, "net": net, "mfe": mfe, "mae": mae, "outcome": outcome}
