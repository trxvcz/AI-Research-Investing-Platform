"""Deterministic asset resolution and provider routing (no network)."""

import pytest

from alphasense.market_symbols import SymbolUnresolved, alias_candidates, benchmark_for, resolve


@pytest.mark.parametrize(
    ("query", "provider", "symbol", "asset_class"),
    [
        ("AAPL", "yahoo-chart-public-v1", "AAPL", "equity"),
        ("pkn.wa", "yahoo-chart-public-v1", "PKN.WA", "equity"),
        ("złoto", "yahoo-chart-public-v1", "GC=F", "commodity"),
        ("Ropa", "yahoo-chart-public-v1", "CL=F", "commodity"),
        ("bitcoin", "binance-market-data-v1", "BTCUSDT", "crypto"),
        ("ETH-USD", "binance-market-data-v1", "ETHUSDT", "crypto"),
        ("EUR/PLN", "nbp-api-v1", "EUR", "fx"),
        ("EURUSD", "yahoo-chart-public-v1", "EURUSD=X", "fx"),
        ("XAU-NBP", "nbp-api-v1", "XAU", "commodity"),
        ("WIG20", "yahoo-chart-public-v1", "ETFBW20TR.WA", "etf"),
    ],
)
def test_auto_routing_without_tiingo(
    query: str, provider: str, symbol: str, asset_class: str
) -> None:
    asset = resolve(query, "auto", tiingo_enabled=False)
    assert (asset.provider_id, asset.provider_symbol, asset.asset_class) == (
        provider,
        symbol,
        asset_class,
    )


def test_tiingo_preferred_for_plain_us_ticker_only_when_key_present() -> None:
    assert resolve("msft", "auto", tiingo_enabled=True).provider_id == "tiingo-eod-v1"
    assert resolve("PKN.WA", "auto", tiingo_enabled=True).provider_id == "yahoo-chart-public-v1"
    with pytest.raises(SymbolUnresolved) as missing:
        resolve("MSFT", "tiingo", tiingo_enabled=False)
    assert missing.value.code == "TIINGO_KEY_MISSING"


def test_explicit_provider_never_silently_falls_back() -> None:
    with pytest.raises(SymbolUnresolved) as error:
        resolve("AAPL", "binance", tiingo_enabled=False)
    assert error.value.code == "SYMBOL_NOT_SUPPORTED_BY_PROVIDER"
    assert resolve("BTC", "yahoo", tiingo_enabled=False).provider_symbol == "BTC-USD"


@pytest.mark.parametrize("query", ["", "   ", "Apple Inc. akcje", "x" * 61, "<script>"])
def test_free_text_requires_search(query: str) -> None:
    with pytest.raises(SymbolUnresolved):
        resolve(query, "auto", tiingo_enabled=False)


def test_alias_candidates_and_benchmarks() -> None:
    assert alias_candidates("zło")[0].symbol == "GC=F"
    assert any(c.symbol == "BTC-USD" for c in alias_candidates("bitc"))
    assert alias_candidates("zloto nbp")[0].symbol == "XAU-NBP"
    assert benchmark_for("equity", "AAPL", "USD") == "SPY"
    assert benchmark_for("etf", "SPY", "USD") is None
    assert benchmark_for("equity", "PKN.WA", "PLN") == "ETFBW20TR.WA"
    assert benchmark_for("crypto", "ETH-USD", "USDT") == "BTC"
    assert benchmark_for("crypto", "BTC-USD", "USDT") is None
    assert benchmark_for("commodity", "GC=F", "USD") is None


@pytest.mark.parametrize(
    ("symbol", "provider_symbol"),
    [("WTI", "WTI"), ("GOLD", "GOLD"), ("DAX", "DAX"), ("ATOM", "ATOM"), ("SOL", "SOL")],
)
def test_exact_yahoo_symbol_never_goes_through_aliases(symbol: str, provider_symbol: str) -> None:
    asset = resolve(symbol, "yahoo", tiingo_enabled=False, exact=True)
    assert (asset.provider_id, asset.provider_symbol) == ("yahoo-chart-public-v1", provider_symbol)


def test_exact_symbols_of_other_providers_still_resolve() -> None:
    assert (
        resolve("BTC-USD", "binance", tiingo_enabled=False, exact=True).provider_symbol == "BTCUSDT"
    )
    assert resolve("XAU-NBP", "nbp", tiingo_enabled=False, exact=True).provider_symbol == "XAU"
    assert resolve("EURPLN", "nbp", tiingo_enabled=False, exact=True).provider_symbol == "EUR"
    assert resolve("NEAR", "auto", tiingo_enabled=False, exact=True).provider_id == (
        "yahoo-chart-public-v1"
    )
    with pytest.raises(SymbolUnresolved):
        resolve("two words", "yahoo", tiingo_enabled=False, exact=True)


def test_exact_yahoo_symbol_with_ampersand() -> None:
    asset = resolve("M&M.NS", "yahoo", tiingo_enabled=False, exact=True)
    assert asset.provider_symbol == "M&M.NS"
