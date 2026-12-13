"""Deterministic market assessment ``market-signal-v1``.

Pure computation over a frozen PriceSeries (plus optional benchmark series and stored
fundamental inputs). No network, no LLM, no randomness. Every indicator is causal, so the
historical check reuses the same arrays without look-ahead.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from alphasense.market_contracts import (
    ChartSeries,
    FundamentalInputs,
    HistoricalCheck,
    MarketAssessment,
    MarketFinding,
    MarketLevel,
    PriceSeries,
    SignalComponent,
    Stance,
    StanceBucket,
)
from alphasense.report_contracts import canonical_sha256
from alphasense.technical import (
    atr,
    drawdown,
    macd,
    realized_volatility,
    rsi,
    sma,
    total_return,
    window_extreme,
)

POSITIVE_THRESHOLD = 25.0
NEGATIVE_THRESHOLD = -25.0
FORWARD_SESSIONS = 20
MIN_BARS = 50
MIN_COVERAGE = 0.4


class InsufficientHistory(ValueError):
    """Too little data for a stance; refusing is better than a stance from one signal."""


CHART_SESSIONS = 260
WEIGHTS = {
    "trend": 2.0,
    "momentum_long": 1.5,
    "momentum_short": 1.0,
    "macd": 1.0,
    "rsi": 0.75,
    "relative": 1.0,
    "volatility": 0.75,
    "fundamentals": 1.5,
}


@dataclass(frozen=True)
class _Arrays:
    dates: list[date]
    price: list[float | None]
    close: list[float | None]
    highs: list[float | None]
    lows: list[float | None]
    volume: list[float | None]
    sma50: list[float | None]
    sma200: list[float | None]
    rsi14: list[float | None]
    macd_line: list[float | None]
    macd_hist: list[float | None]
    atr14: list[float | None]
    vol60: list[float | None]
    dd: list[float | None]
    basis: str


def _arrays(series: PriceSeries) -> _Arrays:
    bars = series.bars
    adjusted = series.adjusted_close_available and all(b.adj_close is not None for b in bars)
    price: list[float | None] = [b.adj_close if adjusted else b.close for b in bars]
    close: list[float | None] = [b.close for b in bars]
    highs: list[float | None] = [b.high for b in bars]
    lows: list[float | None] = [b.low for b in bars]
    line, _signal, hist = macd(price)
    return _Arrays(
        dates=[b.date for b in bars],
        price=price,
        close=close,
        highs=highs,
        lows=lows,
        volume=[b.volume for b in bars],
        sma50=sma(price, 50),
        sma200=sma(price, 200),
        rsi14=rsi(price, 14),
        macd_line=line,
        macd_hist=hist,
        atr14=atr(highs, lows, close, 14),
        vol60=realized_volatility(price, 60, 365 if series.asset_class == "crypto" else 252),
        dd=drawdown(price),
        basis="adjusted_close" if adjusted else "close",
    )


def _sign(value: float) -> float:
    return 1.0 if value > 0 else -1.0 if value < 0 else 0.0


def _pct(value: float | None) -> str:
    return "brak danych" if value is None else f"{value * 100:+.1f}%".replace(".", ",")


def _num(value: float | None, digits: int = 2) -> str:
    if value is None:
        return "brak danych"
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def _sessions_per_year(asset_class: str) -> int:
    return 365 if asset_class == "crypto" else 252


def _technical_scores(a: _Arrays, i: int, year: int) -> dict[str, float | None]:
    """Score technical components at index ``i`` using only data up to ``i``."""
    p = a.price[i]
    scores: dict[str, float | None] = {}
    s50, s200 = a.sma50[i], a.sma200[i]
    if p is not None and s50 is not None and s200 is not None:
        scores["trend"] = _sign(p - s200) + _sign(s50 - s200)
    elif p is not None and s50 is not None:
        scores["trend"] = _sign(p - s50)
    else:
        scores["trend"] = None
    long_return = total_return(a.price, i - 21, year - 21) if i >= year else None
    if long_return is None:
        long_return = total_return(a.price, i, year // 2)
    scores["momentum_long"] = (
        None
        if long_return is None
        else 2.0
        if long_return > 0.10
        else 1.0
        if long_return > 0
        else -2.0
        if long_return < -0.10
        else -1.0
    )
    short = total_return(a.price, i, year // 4)
    scores["momentum_short"] = (
        None
        if short is None
        else 2.0
        if short > 0.08
        else 1.0
        if short > 0
        else -2.0
        if short < -0.08
        else -1.0
    )
    line, hist = a.macd_line[i], a.macd_hist[i]
    scores["macd"] = None if line is None or hist is None else _sign(hist) + _sign(line)
    value = a.rsi14[i]
    scores["rsi"] = (
        None
        if value is None
        else -1.0
        if value >= 70
        else 1.0
        if value <= 30
        else 0.5
        if value >= 50
        else -0.5
    )
    vol = a.vol60[i]
    scores["volatility"] = None if vol is None else -1.0 if vol > 0.6 else 0.0 if vol > 0.3 else 0.5
    return scores


def _combine(scores: dict[str, float | None]) -> tuple[float, float, float | None]:
    available = {k: v for k, v in scores.items() if v is not None}
    total_weight = sum(WEIGHTS[k] for k in scores)
    used_weight = sum(WEIGHTS[k] for k in available)
    if used_weight == 0:
        return 0.0, 0.0, None
    raw = math.fsum(v * WEIGHTS[k] for k, v in available.items()) / (2 * used_weight)
    score = max(-100.0, min(100.0, round(raw * 100, 1)))
    direction = _sign(score)
    voting = [v for v in available.values() if v != 0]
    agreement = (
        None
        if not voting or direction == 0
        else sum(1 for v in voting if _sign(v) == direction) / len(voting)
    )
    return score, used_weight / total_weight, agreement


def stance_for(score: float) -> Stance:
    if score >= POSITIVE_THRESHOLD:
        return "pozytywna"
    if score <= NEGATIVE_THRESHOLD:
        return "negatywna"
    return "neutralna"


def _historical(a: _Arrays, year: int) -> HistoricalCheck:
    buckets: dict[Stance, list[float]] = {"pozytywna": [], "neutralna": [], "negatywna": []}
    baseline: list[float] = []
    start = 200
    for i in range(start, len(a.price) - FORWARD_SESSIONS):
        forward = total_return(a.price, i + FORWARD_SESSIONS, FORWARD_SESSIONS)
        if forward is None:
            continue
        score, coverage, _ = _combine(_technical_scores(a, i, year))
        if coverage < 0.5:
            continue
        buckets[stance_for(score)].append(forward)
        baseline.append(forward)
    if len(baseline) < 60:
        return HistoricalCheck(
            status="missing",
            horizon_sessions=FORWARD_SESSIONS,
            buckets=[],
            baseline_mean_forward_return=None,
            baseline_observations=len(baseline),
            note=(
                "Za krótka historia (wymagane co najmniej 280 sesji), aby sprawdzić sygnał wstecz."
            ),
        )
    return HistoricalCheck(
        status="available",
        horizon_sessions=FORWARD_SESSIONS,
        buckets=[
            StanceBucket(
                stance=stance,
                observations=len(values),
                mean_forward_return=(math.fsum(values) / len(values)) if values else None,
                share_positive=(sum(1 for v in values if v > 0) / len(values)) if values else None,
            )
            for stance, values in buckets.items()
        ],
        baseline_mean_forward_return=math.fsum(baseline) / len(baseline),
        baseline_observations=len(baseline),
        note=(
            "Sprawdzenie w próbie na tym samym aktywie, tylko składowe techniczne, nakładające się "
            "okna 20 sesji (obserwacje nie są niezależne), bez kosztów transakcyjnych. "
            "To ilustracja zachowania reguły, nie skalibrowane prawdopodobieństwo ani test OOS."
        ),
    )


def _aligned_relative(
    a: _Arrays, benchmark: PriceSeries | None, lookback: int
) -> tuple[float | None, float | None, float | None, list[float | None] | None]:
    if benchmark is None:
        return None, None, None, None
    bench = _arrays(benchmark)
    by_day = dict(zip(bench.dates, bench.price, strict=True))
    aligned: list[float | None] = [by_day.get(day) for day in a.dates]
    i = len(a.price) - 1
    own = total_return(a.price, i, lookback)
    other = total_return(aligned, i, lookback)
    excess = None if own is None or other is None else own - other
    # Relative line (asset / benchmark, rebased to 1 at chart start) for display.
    start = max(0, len(a.price) - CHART_SESSIONS)
    base_pair = next(
        (
            (a.price[k], aligned[k])
            for k in range(start, len(a.price))
            if a.price[k] is not None and aligned[k] is not None
        ),
        None,
    )
    relative: list[float | None] | None = None
    if base_pair is not None and base_pair[0] and base_pair[1]:
        b0 = base_pair[0] / base_pair[1]
        relative = [
            (p / q) / b0 if p is not None and q is not None and q > 0 else None
            for p, q in zip(a.price[start:], aligned[start:], strict=True)
        ]
    return own, other, excess, relative


def assess(
    series: PriceSeries,
    *,
    generated_at: datetime,
    benchmark: PriceSeries | None = None,
    benchmark_symbol: str | None = None,
    benchmark_error: str | None = None,
    fundamentals: FundamentalInputs | None = None,
    fundamentals_note: str | None = None,
) -> MarketAssessment:
    a = _arrays(series)
    i = len(a.price) - 1
    year = _sessions_per_year(series.asset_class)
    tech = _technical_scores(a, i, year)
    last_price = a.price[i]
    assert last_price is not None
    limitations: list[str] = list(series.notes)
    components: list[SignalComponent] = []

    def add(
        key: str, label: str, score: float | None, evidence: str, **values: float | str | None
    ) -> None:
        components.append(
            SignalComponent(
                key=key,
                label=label,
                status="available" if score is not None else "missing",
                score=score,
                weight=WEIGHTS[key],
                evidence=evidence,
                values=values,
            )
        )

    s50, s200 = a.sma50[i], a.sma200[i]
    add(
        "trend",
        "Trend (średnie 50/200 sesji)",
        tech["trend"],
        (
            f"Cena {_num(last_price)} vs SMA50 {_num(s50)} i SMA200 {_num(s200)}."
            if s200 is not None
            else "Mniej niż 200 sesji historii — trend oceniono tylko względem SMA50."
            if s50 is not None
            else "Za mało sesji (wymagane ≥50) do oceny trendu."
        ),
        price=last_price,
        sma50=s50,
        sma200=s200,
    )
    r12 = total_return(a.price, i - 21, year - 21) if i >= year else None
    r6 = total_return(a.price, i, year // 2)
    add(
        "momentum_long",
        "Momentum 12–1 mies.",
        tech["momentum_long"],
        (
            f"Stopa zwrotu 12 mies. bez ostatniego miesiąca: {_pct(r12)}."
            if r12 is not None
            else f"Brak pełnego roku; użyto zwrotu 6 mies.: {_pct(r6)}."
        ),
        return_12_1=r12,
        return_6m=r6,
    )
    r3 = total_return(a.price, i, year // 4)
    add(
        "momentum_short",
        "Momentum 3 mies.",
        tech["momentum_short"],
        f"Stopa zwrotu 3 mies.: {_pct(r3)}.",
        return_3m=r3,
    )
    add(
        "macd",
        "MACD (12, 26, 9)",
        tech["macd"],
        f"Linia MACD {_num(a.macd_line[i], 3)}, histogram {_num(a.macd_hist[i], 3)}.",
        macd=a.macd_line[i],
        histogram=a.macd_hist[i],
    )
    rsi_now = a.rsi14[i]
    rsi_note = (
        " — wykupienie (ryzyko korekty)."
        if rsi_now is not None and rsi_now >= 70
        else " — wyprzedanie."
        if rsi_now is not None and rsi_now <= 30
        else "."
    )
    add(
        "rsi",
        "RSI 14",
        tech["rsi"],
        f"RSI {_num(rsi_now, 1)}{rsi_note}",
        rsi=a.rsi14[i],
    )

    lookback = year // 2
    own, other, excess, relative = _aligned_relative(a, benchmark, lookback)
    if benchmark_symbol is None:
        components.append(
            SignalComponent(
                key="relative",
                label="Siła względna",
                status="not_applicable",
                weight=WEIGHTS["relative"],
                evidence=(
                    "Brak ustalonego benchmarku dla tej klasy aktywa lub aktywo jest benchmarkiem."
                ),
            )
        )
    else:
        rel_score = (
            None
            if excess is None
            else 2.0
            if excess > 0.10
            else 1.0
            if excess > 0.02
            else -2.0
            if excess < -0.10
            else -1.0
            if excess < -0.02
            else 0.0
        )
        add(
            "relative",
            f"Siła względna vs {benchmark_symbol} (6 mies.)",
            rel_score,
            (
                f"Aktywo {_pct(own)} vs {benchmark_symbol} {_pct(other)}; różnica {_pct(excess)}."
                if excess is not None
                else f"Brak porównywalnych danych benchmarku {benchmark_symbol}"
                + (f" ({benchmark_error})." if benchmark_error else ".")
            ),
            excess_6m=excess,
            asset_6m=own,
            benchmark_6m=other,
        )
    vol = a.vol60[i]
    add(
        "volatility",
        "Zmienność 60 sesji",
        tech["volatility"],
        f"Zmienność roczna (60 sesji): {_pct(vol).lstrip('+')}. Wysoka zmienność obniża ocenę.",
        volatility_60d=vol,
    )

    us_equity = series.asset_class == "equity" and series.currency in {None, "USD"}
    if not us_equity:
        components.append(
            SignalComponent(
                key="fundamentals",
                label="Fundamenty (SEC)",
                status="not_applicable",
                weight=WEIGHTS["fundamentals"],
                evidence=(
                    "Fundamenty SEC obejmują tylko spółki raportujące w USA; dla tego "
                    "aktywa ten składnik nie jest stosowany."
                    if series.asset_class == "equity"
                    else "Składnik fundamentalny dotyczy tylko spółek; dla tej klasy "
                    "aktywa nie stosuje się wskaźników spółek."
                ),
            )
        )
        fundamental_score: float | None = None
    elif fundamentals is None:
        fundamental_score = None
        add(
            "fundamentals",
            "Fundamenty (SEC)",
            None,
            fundamentals_note
            or "Brak zapisanego raportu SEC dla tego symbolu; fundamenty nie zostały uwzględnione.",
        )
    else:
        parts: list[float] = []
        if fundamentals.net_margin is not None:
            parts.append(
                1.0
                if fundamentals.net_margin > 0.15
                else 0.0
                if fundamentals.net_margin > 0
                else -1.0
            )
        if fundamentals.revenue_growth is not None:
            parts.append(
                1.0
                if fundamentals.revenue_growth > 0.05
                else 0.0
                if fundamentals.revenue_growth >= 0
                else -1.0
            )
        if fundamentals.fcf_margin is not None:
            parts.append(
                0.5
                if fundamentals.fcf_margin > 0.1
                else 0.0
                if fundamentals.fcf_margin > 0
                else -0.5
            )
        fundamental_score = max(-2.0, min(2.0, sum(parts))) if parts else None
        add(
            "fundamentals",
            "Fundamenty (SEC)",
            fundamental_score,
            (
                f"Marża netto {_pct(fundamentals.net_margin)}, dynamika przychodów r/r "
                f"{_pct(fundamentals.revenue_growth)}, marża FCF {_pct(fundamentals.fcf_margin)} "
                f"(raport {fundamentals.report_id[:8]} rew. "
                f"{fundamentals.revision}). {fundamentals.note}"
            ),
            net_margin=fundamentals.net_margin,
            revenue_growth=fundamentals.revenue_growth,
            fcf_margin=fundamentals.fcf_margin,
        )

    scored = {c.key: c.score for c in components if c.status != "not_applicable"}
    score, coverage, agreement = _combine(scored)
    # Sufficiency is judged on the asset's own history: a benchmark outage or missing
    # fundamentals must not be reported as "too short history".
    own_scores = {k: v for k, v in scored.items() if k not in {"relative", "fundamentals"}}
    own_coverage = _combine(own_scores)[1] if own_scores else 0.0
    if len(a.price) < MIN_BARS or own_coverage < MIN_COVERAGE:
        raise InsufficientHistory(f"{len(a.price)} bars, coverage {own_coverage:.2f}")
    stance = stance_for(score)
    if coverage < 0.5 or agreement is None or agreement < 0.55:
        confidence = "niska"
    elif coverage >= 0.8 and agreement >= 0.75:
        confidence = "wysoka"
    else:
        confidence = "średnia"
    if score == 0 and agreement is None:
        confidence = "niska"
    if stance == "neutralna" and confidence == "wysoka":
        # Agreement measures direction; a sub-threshold score is not a confident view.
        confidence = "średnia"

    dd_now = a.dd[i]
    max_dd_year = min(
        (d for d in a.dd[max(0, i - year + 1) : i + 1] if d is not None), default=None
    )
    risk = (
        "brak danych"
        if vol is None
        else "wysokie"
        if vol > 0.45 or (max_dd_year is not None and max_dd_year < -0.35)
        else "umiarkowane"
        if vol > 0.2
        else "niskie"
    )
    atr_now = a.atr14[i]
    high_52 = window_extreme(a.highs if a.highs[i] is not None else a.close, i, year, True)
    low_52 = window_extreme(a.lows if a.lows[i] is not None else a.close, i, year, False)
    support = window_extreme(a.lows if a.lows[i] is not None else a.close, i, 60, False)
    resistance = window_extreme(a.highs if a.highs[i] is not None else a.close, i, 60, True)
    close_now = a.close[i]
    assert close_now is not None
    levels = [
        MarketLevel(
            key="support_60",
            label="Wsparcie (min. 60 sesji)",
            value=support,
            note="Najniższy poziom z 60 sesji.",
        ),
        MarketLevel(
            key="resistance_60",
            label="Opór (maks. 60 sesji)",
            value=resistance,
            note="Najwyższy poziom z 60 sesji.",
        ),
        MarketLevel(
            key="high_52w",
            label="Maksimum 52 tyg.",
            value=high_52,
            note="Z cen dziennych w ostatnim roku.",
        ),
        MarketLevel(
            key="low_52w",
            label="Minimum 52 tyg.",
            value=low_52,
            note="Z cen dziennych w ostatnim roku.",
        ),
        MarketLevel(
            key="atr14",
            label="ATR 14 (typowy dzienny zakres)",
            value=atr_now,
            note="Średni prawdziwy zakres; brak przy źródłach bez OHLC."
            if atr_now is None
            else f"{_pct(atr_now / close_now)} ceny zamknięcia.",
        ),
    ]
    if a.basis == "adjusted_close":
        limitations.append(
            "Wskaźniki liczone na cenach skorygowanych o "
            "dywidendy i splity; poziomy wsparcia/oporu "
            "i ATR na cenach nominalnych."
        )

    metrics: dict[str, float | None] = {
        "return_1m": total_return(a.price, i, year // 12),
        "return_3m": r3,
        "return_6m": r6,
        "return_12m": total_return(a.price, i, year),
        "volatility_60d": vol,
        "drawdown_from_peak": dd_now,
        "max_drawdown_1y": max_dd_year,
        "rsi14": a.rsi14[i],
        "distance_sma200": (last_price / s200 - 1) if s200 else None,
    }

    findings: list[MarketFinding] = [
        MarketFinding(
            kind="fakt",
            text=(
                f"Ostatnie zamknięcie {_num(close_now)} {series.currency or ''} z dnia "
                f"{a.dates[i].isoformat()}; {len(a.price)} sesji "
                f"danych ({series.asset.provider_id})."
            ).replace("  ", " "),
        ),
        MarketFinding(
            kind="obliczenie",
            text=(
                f"Zwrot 1/3/12 mies.: {_pct(metrics['return_1m'])} / {_pct(r3)} / "
                f"{_pct(metrics['return_12m'])}; spadek od szczytu {_pct(dd_now)}."
            ),
        ),
    ]
    strongest = sorted(
        (c for c in components if c.score is not None and c.score != 0),
        key=lambda c: -abs(c.score or 0) * c.weight,
    )[:3]
    if strongest:
        findings.append(
            MarketFinding(
                kind="interpretacja",
                text=(
                    "Najsilniej na ocenę wpływają: "
                    + "; ".join(
                        f"{c.label} ({'+' if (c.score or 0) > 0 else '−'})" for c in strongest
                    )
                    + "."
                ),
            )
        )
    findings.append(
        MarketFinding(
            kind="interpretacja",
            text={
                "pozytywna": (
                    "Przeważają sygnały wzrostowe; trend i momentum "
                    "wspierają scenariusz kontynuacji."
                ),
                "negatywna": (
                    "Przeważają sygnały spadkowe; trend lub momentum są słabe względem historii."
                ),
                "neutralna": (
                    "Sygnały są mieszane lub słabe; reguła nie wskazuje wyraźnej przewagi."
                ),
            }[stance],
        )
    )
    missing = [c.label for c in components if c.status == "missing"]
    if missing:
        findings.append(
            MarketFinding(kind="niepewność", text="Brakujące składowe: " + ", ".join(missing) + ".")
        )
    findings.append(
        MarketFinding(
            kind="niepewność",
            text=f"Pewność „{confidence}” wynika z pokrycia danych ({coverage:.0%}) i zgodności "
            "sygnałów; to ocena jakościowa, nie prawdopodobieństwo.",
        )
    )

    start = max(0, len(a.price) - CHART_SESSIONS)
    chart = ChartSeries(
        dates=a.dates[start:],
        close=_round(a.price[start:]),
        sma50=_round(a.sma50[start:]),
        sma200=_round(a.sma200[start:]),
        volume=a.volume[start:],
        rsi14=_round(a.rsi14[start:], 2),
        macd_histogram=_round(a.macd_hist[start:], 6),
        drawdown=_round(a.dd[start:], 6),
        benchmark_relative=_round(relative, 6) if relative is not None else None,
        price_basis=a.basis,  # type: ignore[arg-type]
    )
    limitations.extend(
        [
            "Dane dzienne (EOD); ostatnia niepełna sesja jest pomijana.",
            "Progi reguły ustalono z góry (market-signal-v1); nie "
            "były optymalizowane na tym aktywie.",
            "Brak danych point-in-time o zmianach składu indeksów, "
            "delistingach i korektach dostawcy.",
        ]
    )
    if benchmark_error:
        limitations.append(f"Benchmark niedostępny: {benchmark_error}.")
    sources = list(series.source_urls) + (list(benchmark.source_urls) if benchmark else [])
    hashes = list(series.content_sha256) + (list(benchmark.content_sha256) if benchmark else [])
    payload = {
        "asset": series.asset,
        "name": series.name,
        "asset_class": series.asset_class,
        "currency": series.currency,
        "exchange": series.exchange,
        "generated_at": generated_at,
        "data_cutoff": a.dates[i],
        "last_close": close_now,
        "bars_used": len(a.price),
        "stance": stance,
        "score": score,
        "confidence": confidence,
        "coverage": round(coverage, 4),
        "agreement": None if agreement is None else round(agreement, 4),
        "horizon": "1–6 miesięcy (sygnały średnioterminowe, dane dzienne)",
        "risk_level": risk,
        "components": components,
        "levels": levels,
        "metrics": metrics,
        "historical_check": _historical(a, year),
        "findings": findings,
        "chart": chart,
        "benchmark_symbol": benchmark_symbol,
        "sources": sources,
        "source_sha256": hashes,
        "limitations": limitations,
    }
    draft = MarketAssessment.model_validate({**payload, "checksum": "0" * 64})
    checksum = canonical_sha256(draft.model_dump(mode="json", exclude={"checksum"}))
    return draft.model_copy(update={"checksum": checksum})


def _round(values: Sequence[float | None] | None, digits: int = 4) -> list[float | None]:
    return [None if v is None else round(v, digits) for v in values or []]


def verify_checksum(assessment: MarketAssessment) -> bool:
    return assessment.checksum == canonical_sha256(
        assessment.model_dump(mode="json", exclude={"checksum"})
    )
