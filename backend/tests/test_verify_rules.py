"""回验口径（verify_rules）表驱动测试：多空对称、成本与 FLAT 边界。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.verify_rules import VERIFY_VERSION, compute_returns  # noqa: E402

COST = 0.0006
FLAT = 0.001

CASES = [
    # (方向, 入场, 出场, 窗口最高, 窗口最低, 期望毛收益, 期望净收益, 期望结果)
    ("LONG", 100.0, 102.0, [103.0], [99.0], 0.02, 0.02 - COST, "WIN"),
    ("LONG", 100.0, 99.0, [101.0], [98.0], -0.01, -0.01 - COST, "LOSS"),
    # 净收益 0.0009 落在 |net| <= flat 区间内，判 FLAT
    ("LONG", 100.0, 100.15, [100.5], [99.5], 0.0015, 0.0015 - COST, "FLAT"),
    ("SHORT", 100.0, 98.0, [101.0], [97.0], 0.02, 0.02 - COST, "WIN"),
    ("SHORT", 100.0, 102.0, [103.0], [99.0], -0.02, -0.02 - COST, "LOSS"),
    ("SHORT", 100.0, 99.85, [100.5], [99.5], 0.0015, 0.0015 - COST, "FLAT"),
]


@pytest.mark.parametrize(
    "direction,entry,exit_price,highs,lows,exp_gross,exp_net,exp_outcome",
    CASES,
    ids=[f"{c[0]}-{c[2]}" for c in CASES],
)
def test_compute_returns_table(direction, entry, exit_price, highs, lows,
                               exp_gross, exp_net, exp_outcome):
    result = compute_returns(direction, entry, exit_price, highs, lows, COST, FLAT)
    assert result["gross"] == pytest.approx(exp_gross, abs=1e-12)
    assert result["net"] == pytest.approx(exp_net, abs=1e-12)
    assert result["outcome"] == exp_outcome


def test_short_is_symmetric_with_long():
    long_win = compute_returns("LONG", 100.0, 102.0, [103.0], [99.0], COST, FLAT)
    short_win = compute_returns("SHORT", 100.0, 98.0, [101.0], [97.0], COST, FLAT)
    assert short_win["gross"] == pytest.approx(long_win["gross"], abs=1e-12)
    assert short_win["mfe"] == pytest.approx(long_win["mfe"], abs=1e-12)


def test_short_mfe_mae_direction():
    result = compute_returns("SHORT", 100.0, 99.0, [101.0], [97.0], COST, FLAT)
    assert result["mfe"] == pytest.approx(0.03)   # 向下有利
    assert result["mae"] == pytest.approx(0.01)   # 向上不利


def test_flat_boundary_is_inclusive():
    # 边界值统一取 1/2048 的整数倍：二进制可精确表示，避免浮点误差把
    # “净收益恰好等于 flat”挤到 WIN 一侧（net > flat 才判 WIN）。
    cost = 1 / 1024
    flat = 1 / 2048
    # 毛收益 3/2048，净收益正好 1/2048 = flat → FLAT
    on_edge = compute_returns("LONG", 1.0, 1 + 3 / 2048, [1 + 3 / 2048], [1.0], cost, flat)
    assert on_edge["net"] == flat
    assert on_edge["outcome"] == "FLAT"
    # 毛收益 4/2048，净收益 2/2048 > flat → WIN
    above = compute_returns("LONG", 1.0, 1 + 4 / 2048, [1 + 4 / 2048], [1.0], cost, flat)
    assert above["net"] > flat
    assert above["outcome"] == "WIN"
    # 净收益明显为负（-5/2048 < -flat）→ LOSS
    below = compute_returns("LONG", 1.0, 1 - 3 / 2048, [1.0], [1 - 3 / 2048], cost, flat)
    assert below["net"] < -flat
    assert below["outcome"] == "LOSS"


def test_verify_version_is_2():
    assert VERIFY_VERSION == 2
