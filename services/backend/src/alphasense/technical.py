"""Deterministic, causal technical indicators.

Every function returns a list aligned with its input. Element ``i`` depends only on
inputs ``0..i`` (no look-ahead). Warm-up positions and unavailable inputs are ``None``;
missing data is never replaced by zero.
"""

import math
from collections.abc import Sequence

Series = Sequence[float | None]


def _finite(value: float | None) -> bool:
    return value is not None and math.isfinite(value)


def sma(values: Series, window: int) -> list[float | None]:
    if window < 1:
        raise ValueError("window must be positive")
    result: list[float | None] = []
    for index in range(len(values)):
        if index + 1 < window:
            result.append(None)
            continue
        chunk = values[index + 1 - window : index + 1]
        if all(_finite(item) for item in chunk):
            result.append(math.fsum(item for item in chunk if item is not None) / window)
        else:
            result.append(None)
    return result


def ema(values: Series, span: int) -> list[float | None]:
    """EMA seeded with the SMA of the first ``span`` consecutive finite values."""
    if span < 1:
        raise ValueError("span must be positive")
    alpha = 2 / (span + 1)
    result: list[float | None] = []
    seed: list[float] = []
    current: float | None = None
    for value in values:
        if not _finite(value):
            # A gap invalidates the recursion; restart seeding after it.
            current, seed = None, []
            result.append(None)
            continue
        assert value is not None
        if current is None:
            seed.append(value)
            if len(seed) == span:
                current = math.fsum(seed) / span
                result.append(current)
            else:
                result.append(None)
            continue
        current = alpha * value + (1 - alpha) * current
        result.append(current)
    return result


def rsi(closes: Series, period: int = 14) -> list[float | None]:
    """Wilder RSI. First value at index ``period``."""
    result: list[float | None] = [None] * len(closes)
    gains: list[float] = []
    losses: list[float] = []
    average_gain: float | None = None
    average_loss: float | None = None
    for index in range(1, len(closes)):
        previous, current = closes[index - 1], closes[index]
        if not (_finite(previous) and _finite(current)):
            gains, losses, average_gain, average_loss = [], [], None, None
            continue
        assert previous is not None and current is not None
        change = current - previous
        gain, loss = max(change, 0.0), max(-change, 0.0)
        if average_gain is None or average_loss is None:
            gains.append(gain)
            losses.append(loss)
            if len(gains) < period:
                continue
            average_gain = math.fsum(gains) / period
            average_loss = math.fsum(losses) / period
        else:
            average_gain = (average_gain * (period - 1) + gain) / period
            average_loss = (average_loss * (period - 1) + loss) / period
        if average_loss == 0:
            result[index] = 100.0 if average_gain > 0 else 50.0
        else:
            result[index] = 100 - 100 / (1 + average_gain / average_loss)
    return result


def macd(
    closes: Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    fast_line = ema(closes, fast)
    slow_line = ema(closes, slow)
    line: list[float | None] = [
        a - b if a is not None and b is not None else None
        for a, b in zip(fast_line, slow_line, strict=True)
    ]
    signal_line = ema(line, signal)
    histogram: list[float | None] = [
        a - b if a is not None and b is not None else None
        for a, b in zip(line, signal_line, strict=True)
    ]
    return line, signal_line, histogram


def atr(highs: Series, lows: Series, closes: Series, period: int = 14) -> list[float | None]:
    """Wilder ATR; requires high/low/close. Missing ranges stay missing."""
    size = len(closes)
    if not len(highs) == len(lows) == size:
        raise ValueError("misaligned series")
    result: list[float | None] = [None] * size
    ranges: list[float] = []
    current: float | None = None
    for index in range(1, size):
        high, low, previous = highs[index], lows[index], closes[index - 1]
        if not (_finite(high) and _finite(low) and _finite(previous)):
            ranges, current = [], None
            continue
        assert high is not None and low is not None and previous is not None
        true_range = max(high - low, abs(high - previous), abs(low - previous))
        if current is None:
            ranges.append(true_range)
            if len(ranges) < period:
                continue
            current = math.fsum(ranges) / period
        else:
            current = (current * (period - 1) + true_range) / period
        result[index] = current
    return result


def log_returns(closes: Series) -> list[float | None]:
    result: list[float | None] = [None]
    for previous, current in zip(closes, closes[1:], strict=False):
        if _finite(previous) and _finite(current) and previous and current and previous > 0:
            assert current is not None
            result.append(math.log(current / previous) if current > 0 else None)
        else:
            result.append(None)
    return result[: len(closes)]


def realized_volatility(
    closes: Series, window: int, periods_per_year: int = 252
) -> list[float | None]:
    """Annualized sample standard deviation of log returns over ``window`` returns."""
    returns = log_returns(closes)
    result: list[float | None] = []
    for index in range(len(returns)):
        chunk = returns[max(0, index + 1 - window) : index + 1]
        if index < window or len(chunk) < window or not all(_finite(x) for x in chunk):
            result.append(None)
            continue
        values = [x for x in chunk if x is not None]
        mean = math.fsum(values) / window
        variance = math.fsum((x - mean) ** 2 for x in values) / (window - 1)
        result.append(math.sqrt(variance) * math.sqrt(periods_per_year))
    return result


def total_return(closes: Series, index: int, lookback: int) -> float | None:
    if index - lookback < 0 or index >= len(closes):
        return None
    start, end = closes[index - lookback], closes[index]
    if not (_finite(start) and _finite(end)) or start is None or end is None or start <= 0:
        return None
    return end / start - 1


def drawdown(closes: Series) -> list[float | None]:
    """Running drawdown from the highest prior finite close (0 at a new high)."""
    peak: float | None = None
    result: list[float | None] = []
    for value in closes:
        if not _finite(value) or value is None:
            result.append(None)
            continue
        peak = value if peak is None else max(peak, value)
        result.append(value / peak - 1 if peak > 0 else None)
    return result


def window_extreme(values: Series, end: int, window: int, highest: bool) -> float | None:
    chunk = [v for v in values[max(0, end + 1 - window) : end + 1] if _finite(v) and v is not None]
    if not chunk:
        return None
    return max(chunk) if highest else min(chunk)
