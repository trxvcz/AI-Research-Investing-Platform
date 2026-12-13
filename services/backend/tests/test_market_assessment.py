"""Parsers and deterministic market-signal-v1 assessment on synthetic data."""

import json
from datetime import UTC, date, datetime

import pytest
from market_fixtures import RETRIEVED, closes, yahoo_chart

from alphasense.market_assessment import assess, stance_for, verify_checksum
from alphasense.market_contracts import FundamentalInputs, ResolvedAsset
from alphasense.market_symbols import resolve
from alphasense.market_transport import (
    MarketResponse,
    MarketTransportError,
    parse_binance,
    parse_nbp,
    parse_yahoo_chart,
    parse_yahoo_search,
)

ASSET = resolve("SYN", "auto", tiingo_enabled=False)
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def series(values: list[float], **kwargs: object):  # type: ignore[no-untyped-def]
    return parse_yahoo_chart(ASSET, yahoo_chart(values, **kwargs))  # type: ignore[arg-type]


def test_yahoo_parser_drops_partial_session_and_missing_close() -> None:
    parsed = series(closes(30), null_at=5)
    assert parsed.dropped_partial_bars == 1
    assert len(parsed.bars) == 29  # one null close skipped, not zero-filled
    assert all(bar.close > 0 for bar in parsed.bars)
    assert parsed.bars[-1].date == date(2026, 12, 11)
    assert parsed.asset_class == "equity" and parsed.asset.asset_class_source == "provider"
    assert parsed.name == "Synthetic Corp" and parsed.currency == "USD"


def test_yahoo_parser_rejects_errors_and_empty() -> None:
    bad = MarketResponse(
        "https://x", b'{"chart":{"result":null,"error":{"code":"Not Found"}}}', RETRIEVED
    )
    with pytest.raises(MarketTransportError) as error:
        parse_yahoo_chart(ASSET, bad)
    assert error.value.code == "MARKET_SYMBOL_NOT_FOUND"
    with pytest.raises(MarketTransportError):
        parse_yahoo_chart(ASSET, MarketResponse("https://x", b"not json", RETRIEVED))
    with pytest.raises(MarketTransportError) as nodata:
        series([100.0])
    assert nodata.value.code == "MARKET_NO_DATA"


def test_binance_parser_drops_open_candle() -> None:
    day_ms = 86_400_000
    start = int(datetime(2026, 12, 1, tzinfo=UTC).timestamp() * 1000)
    rows = [
        [start + i * day_ms, "1", "2", "0.5", str(1 + i), "10", start + (i + 1) * day_ms - 1]
        for i in range(13)
    ]
    response = MarketResponse(
        "https://data-api.binance.vision/x", json.dumps(rows).encode(), RETRIEVED
    )
    asset = resolve("BTC", "auto", tiingo_enabled=False)
    parsed = parse_binance(asset, response, "USDT")
    assert parsed.dropped_partial_bars == 1
    assert parsed.bars[-1].date == date(2026, 12, 12)
    assert parsed.currency == "USDT" and parsed.asset_class == "crypto"


def test_nbp_parser_merges_chunks_without_ohlc() -> None:
    first = [{"data": "2026-01-02", "cena": 400.5}, {"data": "2026-01-05", "cena": 401.0}]
    second = [{"data": "2026-01-06", "cena": 402.25}]
    responses = [
        MarketResponse("https://api.nbp.pl/a", json.dumps(first).encode(), RETRIEVED),
        MarketResponse("https://api.nbp.pl/b", json.dumps(second).encode(), RETRIEVED),
    ]
    asset = resolve("XAU-NBP", "auto", tiingo_enabled=False)
    parsed = parse_nbp(asset, responses, "gold", "XAU")
    assert [bar.close for bar in parsed.bars] == [400.5, 401.0, 402.25]
    assert parsed.bars[0].high is None and parsed.currency == "PLN"
    assert len(parsed.content_sha256) == 2


def test_search_parser_filters_unknown_types() -> None:
    content = json.dumps(
        {
            "quotes": [
                {"symbol": "PKN.WA", "quoteType": "EQUITY", "longname": "Orlen", "exchDisp": "WSE"},
                {"symbol": "X", "quoteType": "OPTION"},
                {"symbol": "<bad>", "quoteType": "EQUITY"},
            ]
        }
    ).encode()
    assert [c.symbol for c in parse_yahoo_search(content)] == ["PKN.WA"]


def test_uptrend_is_positive_downtrend_negative_and_deterministic() -> None:
    up = assess(series(closes(600, drift=0.002, wave=0.01)), generated_at=NOW)
    down = assess(series(closes(600, drift=-0.002, wave=0.01)), generated_at=NOW)
    assert up.stance == "pozytywna" and up.score > 25
    assert down.stance == "negatywna" and down.score < -25
    again = assess(series(closes(600, drift=0.002, wave=0.01)), generated_at=NOW)
    assert again.checksum == up.checksum and verify_checksum(up)
    tampered = up.model_copy(update={"score": 99.0})
    assert not verify_checksum(tampered)


def test_short_history_reports_missing_components_not_zero() -> None:
    result = assess(series(closes(60)), generated_at=NOW)
    statuses = {c.key: c.status for c in result.components}
    assert statuses["momentum_long"] == "missing"
    assert result.historical_check.status == "missing"
    assert result.coverage < 1
    assert any(f.kind == "niepewność" for f in result.findings)
    sma200 = next(c for c in result.components if c.key == "trend").values["sma200"]
    assert sma200 is None


def test_relative_and_fundamental_components() -> None:
    asset_series = series(closes(400, drift=0.003, wave=0.0))
    bench = series(closes(400, drift=0.0005, wave=0.0))
    fundamentals = FundamentalInputs(
        report_id="00000000-0000-4000-8000-000000000001",
        revision=1,
        as_of=NOW,
        period_end=date(2025, 12, 31),
        net_margin=0.25,
        revenue_growth=0.08,
        fcf_margin=0.2,
        note="syntetyczne",
    )
    result = assess(
        asset_series,
        generated_at=NOW,
        benchmark=bench,
        benchmark_symbol="SPY",
        fundamentals=fundamentals,
    )
    components = {c.key: c for c in result.components}
    assert components["relative"].score == 2.0
    assert components["fundamentals"].score == 2.0
    assert result.chart.benchmark_relative is not None
    missing = assess(asset_series, generated_at=NOW, benchmark_symbol="SPY", benchmark_error="X")
    assert {c.key: c.status for c in missing.components}["relative"] == "missing"
    assert any("Benchmark niedostępny" in item for item in missing.limitations)


def test_non_equity_marks_fundamentals_not_applicable() -> None:
    etf_asset = ResolvedAsset.model_validate({**ASSET.model_dump(), "asset_class": "etf"})
    response = yahoo_chart(closes(300), instrument="ETF")
    result = assess(parse_yahoo_chart(etf_asset, response), generated_at=NOW)
    fundamentals = next(c for c in result.components if c.key == "fundamentals")
    assert fundamentals.status == "not_applicable" and fundamentals.score is None


def test_historical_check_uses_forward_returns_only_inside_history() -> None:
    result = assess(series(closes(600)), generated_at=NOW)
    check = result.historical_check
    assert check.status == "available"
    assert sum(b.observations for b in check.buckets) == check.baseline_observations
    assert check.baseline_observations <= 600 - 200 - 20


def test_stance_thresholds() -> None:
    assert stance_for(25) == "pozytywna"
    assert stance_for(24.9) == "neutralna"
    assert stance_for(-25) == "negatywna"


def test_non_us_equity_fundamentals_not_applicable() -> None:
    response = yahoo_chart(closes(300))
    parsed = parse_yahoo_chart(ASSET, response).model_copy(update={"currency": "PLN"})
    fundamentals = next(
        c for c in assess(parsed, generated_at=NOW).components if c.key == "fundamentals"
    )
    assert fundamentals.status == "not_applicable"


def test_insufficient_history_refuses_a_stance() -> None:
    from alphasense.market_assessment import InsufficientHistory

    for count in (14, 20, 49):
        with pytest.raises(InsufficientHistory):
            assess(series(closes(count)), generated_at=NOW)


def test_neutral_stance_is_never_high_confidence() -> None:
    flat = assess(series(closes(600, drift=0.0, wave=0.0005)), generated_at=NOW)
    assert not (flat.stance == "neutralna" and flat.confidence == "wysoka")


def test_malformed_provider_payloads_raise_typed_errors() -> None:
    bad_meta = MarketResponse(
        "https://x", b'{"chart":{"result":[{"meta":[],"indicators":{"quote":[[]]}}]}}', RETRIEVED
    )
    with pytest.raises((MarketTransportError, AttributeError, TypeError)):
        parse_yahoo_chart(ASSET, bad_meta)


def test_tiingo_uses_adjusted_ohlc_across_split() -> None:
    from alphasense.market_transport import parse_tiingo

    rows = []
    for i in range(3):
        raw = 1000.0 if i == 0 else 100.0  # 10:1 split after the first day
        rows.append(
            {
                "date": f"2026-12-0{i + 7}T00:00:00.000Z",
                "close": raw,
                "high": raw * 1.01,
                "low": raw * 0.99,
                "open": raw,
                "adjClose": 100.0,
                "adjHigh": 101.0,
                "adjLow": 99.0,
                "adjOpen": 100.0,
                "adjVolume": 10,
            }
        )
    meta = MarketResponse("https://api.tiingo.com/m", b'{"name":"Northern Trust Corp"}', RETRIEVED)
    prices = MarketResponse("https://api.tiingo.com/p", json.dumps(rows).encode(), RETRIEVED)
    asset = resolve("NTRS", "tiingo", tiingo_enabled=True)
    parsed = parse_tiingo(asset, meta, prices)
    assert max(bar.high or 0 for bar in parsed.bars) == 101.0
    assert parsed.asset_class == "equity"  # "Trust" in a company name is not an ETF
    assert "Token" not in repr(
        __import__("alphasense.market_transport", fromlist=["x"]).tiingo_requests(
            "NTRS", "secret-token", date(2026, 12, 13)
        )
    )
