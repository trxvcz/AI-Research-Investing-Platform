"""Golden-value and causality tests for deterministic technical indicators."""

import math

import pytest

from alphasense.technical import (
    atr,
    drawdown,
    ema,
    macd,
    realized_volatility,
    rsi,
    sma,
    total_return,
    window_extreme,
)


def test_sma_hand_computed_and_gap_stays_missing() -> None:
    assert sma([1, 2, 3, 4, 5], 3) == [None, None, 2.0, 3.0, 4.0]
    assert sma([1, None, 3, 4, 5], 2) == [None, None, None, 3.5, 4.5]


def test_ema_seeded_with_sma_and_recursion() -> None:
    values = ema([1, 2, 3, 4], 3)
    assert values[:2] == [None, None]
    assert values[2] == pytest.approx(2.0)
    assert values[3] == pytest.approx(0.5 * 4 + 0.5 * 2.0)


def test_rsi_extremes_and_known_value() -> None:
    rising = [float(i) for i in range(1, 30)]
    assert rsi(rising, 14)[-1] == 100.0
    falling = list(reversed(rising))
    assert rsi(falling, 14)[-1] == pytest.approx(0.0)
    flat = [5.0] * 20
    assert rsi(flat, 14)[-1] == 50.0
    # Alternating +1/-1 has equal average gains and losses at the seed -> 50.
    zigzag = [10.0 + (i % 2) for i in range(16)]
    assert rsi(zigzag, 14)[14] == pytest.approx(50.0)


def test_macd_is_difference_of_emas() -> None:
    closes = [100 + math.sin(i / 3) * 5 + i * 0.1 for i in range(80)]
    line, signal, hist = macd(closes)
    fast, slow = ema(closes, 12), ema(closes, 26)
    assert line[25] is not None and fast[25] is not None and slow[25] is not None
    assert line[25] == pytest.approx(fast[25] - slow[25])
    assert hist[-1] == pytest.approx(line[-1] - signal[-1])  # type: ignore[operator]
    assert line[24] is None


def test_atr_requires_ranges_and_true_range_definition() -> None:
    highs = [11.0] * 20
    lows = [9.0] * 20
    closes = [10.0] * 20
    assert atr(highs, lows, closes, 14)[14] == pytest.approx(2.0)
    assert atr([None] * 20, [None] * 20, closes, 14)[-1] is None
    # Gap up: true range uses previous close.
    assert atr([10.0, 20.0], [10.0, 19.0], [10.0, 19.5], 1)[1] == pytest.approx(10.0)


def test_volatility_drawdown_returns_and_extremes() -> None:
    constant_growth = [100 * 1.01**i for i in range(70)]
    vol = realized_volatility(constant_growth, 60)
    assert vol[59] is None and vol[60] == pytest.approx(0.0, abs=1e-12)
    assert drawdown([100, 120, 90, 130]) == [0.0, 0.0, pytest.approx(-0.25), 0.0]
    assert total_return([100, 110, 121], 2, 2) == pytest.approx(0.21)
    assert total_return([100, 110], 1, 5) is None
    assert window_extreme([3, None, 7, 1], 3, 3, True) == 7
    assert window_extreme([3, None, 7, 1], 3, 2, False) == 1


def test_indicators_are_causal() -> None:
    base = [100 + math.sin(i / 5) * 10 for i in range(300)]
    future_changed = base[:200] + [x * 3 for x in base[200:]]
    for function in (lambda s: sma(s, 50), lambda s: rsi(s, 14), lambda s: macd(s)[2]):
        assert function(base)[:200] == function(future_changed)[:200]
