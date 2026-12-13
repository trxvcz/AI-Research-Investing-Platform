"""Deterministic resolution of free-text asset input to one provider symbol.

Routing is chosen before any network call. A provider failure is reported, never
silently retried against another provider (no automatic fallback).
"""

import re
import unicodedata
from dataclasses import dataclass

from alphasense.market_contracts import (
    AssetClass,
    ProviderChoice,
    ProviderId,
    ResolvedAsset,
    SearchCandidate,
)


class SymbolUnresolved(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Alias:
    symbol: str
    asset_class: AssetClass
    name: str


ALIASES: dict[str, Alias] = {
    "ZLOTO": Alias("GC=F", "commodity", "Złoto (kontrakt COMEX)"),
    "GOLD": Alias("GC=F", "commodity", "Złoto (kontrakt COMEX)"),
    "SREBRO": Alias("SI=F", "commodity", "Srebro (kontrakt COMEX)"),
    "SILVER": Alias("SI=F", "commodity", "Srebro (kontrakt COMEX)"),
    "ROPA": Alias("CL=F", "commodity", "Ropa WTI (kontrakt NYMEX)"),
    "OIL": Alias("CL=F", "commodity", "Ropa WTI (kontrakt NYMEX)"),
    "WTI": Alias("CL=F", "commodity", "Ropa WTI (kontrakt NYMEX)"),
    "BRENT": Alias("BZ=F", "commodity", "Ropa Brent (kontrakt)"),
    "GAZ": Alias("NG=F", "commodity", "Gaz ziemny (kontrakt NYMEX)"),
    "NATGAS": Alias("NG=F", "commodity", "Gaz ziemny (kontrakt NYMEX)"),
    "MIEDZ": Alias("HG=F", "commodity", "Miedź (kontrakt COMEX)"),
    "COPPER": Alias("HG=F", "commodity", "Miedź (kontrakt COMEX)"),
    "PLATYNA": Alias("PL=F", "commodity", "Platyna (kontrakt)"),
    "PSZENICA": Alias("ZW=F", "commodity", "Pszenica (kontrakt CBOT)"),
    "KUKURYDZA": Alias("ZC=F", "commodity", "Kukurydza (kontrakt CBOT)"),
    "SP500": Alias("^GSPC", "index", "S&P 500"),
    "S&P500": Alias("^GSPC", "index", "S&P 500"),
    "NASDAQ": Alias("^IXIC", "index", "Nasdaq Composite"),
    "DOWJONES": Alias("^DJI", "index", "Dow Jones Industrial Average"),
    "DAX": Alias("^GDAXI", "index", "DAX"),
    # Yahoo exposes no history for GPW indices; listed total-return ETFs are explicit proxies.
    "WIG20": Alias("ETFBW20TR.WA", "etf", "Beta ETF WIG20TR (przybliżenie WIG20)"),
    "MWIG40": Alias("ETFBM40TR.WA", "etf", "Beta ETF mWIG40TR (przybliżenie mWIG40)"),
}

CRYPTO_NAMES = {
    "BITCOIN": "BTC",
    "ETHEREUM": "ETH",
    "ETHER": "ETH",
    "SOLANA": "SOL",
    "RIPPLE": "XRP",
    "CARDANO": "ADA",
    "DOGECOIN": "DOGE",
    "POLKADOT": "DOT",
    "LITECOIN": "LTC",
    "CHAINLINK": "LINK",
    "AVALANCHE": "AVAX",
}
CRYPTO_BASES = frozenset(
    {
        "BTC",
        "ETH",
        "SOL",
        "BNB",
        "XRP",
        "ADA",
        "DOGE",
        "DOT",
        "LTC",
        "LINK",
        "AVAX",
        "TRX",
        "ATOM",
        "XLM",
        "NEAR",
        "UNI",
        "AAVE",
        "SHIB",
        "PEPE",
        "TON",
        "SUI",
        "APT",
        "ARB",
        "OP",
        "FIL",
        "ETC",
        "BCH",
        "ICP",
        "HBAR",
        "POL",
        "INJ",
        "RENDER",
        "TAO",
    }
)
FIAT = frozenset(
    {"USD", "EUR", "PLN", "GBP", "CHF", "JPY", "CZK", "SEK", "NOK", "DKK", "HUF", "CAD", "AUD"}
)
NBP_TABLE_A = FIAT - {"PLN"}
_TICKER = re.compile(r"[A-Z0-9^][A-Z0-9.\-=^&]{0,19}")
_US_TICKER = re.compile(r"[A-Z]{1,5}(?:-[A-Z])?")


def _key(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.replace("ł", "l").replace("Ł", "L"))
    ascii_only = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return re.sub(r"\s+", "", ascii_only).upper()


def alias_candidates(query: str) -> list[SearchCandidate]:
    key = _key(query)
    result: list[SearchCandidate] = []
    if len(key) >= 2:
        for word, alias in ALIASES.items():
            if word.startswith(key) and alias.symbol not in {c.symbol for c in result}:
                result.append(
                    SearchCandidate(
                        symbol=alias.symbol,
                        name=alias.name,
                        asset_class=alias.asset_class,
                        exchange=None,
                        provider_hint="yahoo",
                    )
                )
        for word, base in CRYPTO_NAMES.items():
            if word.startswith(key) or base == key:
                symbol = base + "-USD"
                if symbol not in {c.symbol for c in result}:
                    result.append(
                        SearchCandidate(
                            symbol=symbol,
                            name=word.title(),
                            asset_class="crypto",
                            exchange="Binance (USDT)",
                            provider_hint="binance",
                        )
                    )
    if key in {"ZLOTONBP", "GOLDNBP"}:
        result.insert(
            0,
            SearchCandidate(
                symbol="XAU-NBP",
                name="Złoto — cena NBP w PLN",
                asset_class="commodity",
                exchange="NBP",
                provider_hint="nbp",
            ),
        )
    return result[:10]


def _crypto_base(key: str) -> str | None:
    if key in CRYPTO_NAMES:
        return CRYPTO_NAMES[key]
    for suffix in ("-USD", "USDT", "-USDT", "/USDT", "/USD"):
        if key.endswith(suffix) and key[: -len(suffix)] in CRYPTO_BASES:
            return key[: -len(suffix)]
    return key if key in CRYPTO_BASES else None


def _fx_pair(key: str) -> tuple[str, str] | None:
    cleaned = key.replace("/", "").replace("=X", "")
    if len(cleaned) == 6 and cleaned[:3] in FIAT and cleaned[3:] in FIAT:
        return cleaned[:3], cleaned[3:]
    return None


def resolve(
    query: str,
    provider: ProviderChoice = "auto",
    *,
    tiingo_enabled: bool,
    exact: bool = False,
) -> ResolvedAsset:
    """``exact`` means the query is already a symbol of ``provider`` (a chosen search
    candidate or a stored watchlist entry): aliases and crypto names are not applied, so
    e.g. the Yahoo ticker ``WTI`` stays W&T Offshore and never becomes crude oil."""
    raw = query.strip()
    if not 1 <= len(raw) <= 60:
        raise SymbolUnresolved("SYMBOL_EMPTY")
    key = _key(raw)

    def make(
        provider_id: ProviderId,
        provider_symbol: str,
        display: str,
        asset_class: AssetClass,
        source: str,
        name: str | None = None,
    ) -> ResolvedAsset:
        try:
            return ResolvedAsset(
                query=raw,
                provider_id=provider_id,
                provider_symbol=provider_symbol,
                display_symbol=display,
                asset_class=asset_class,
                asset_class_source=source,  # type: ignore[arg-type]
                name=name,
            )
        except ValueError:
            raise SymbolUnresolved("SYMBOL_INVALID") from None

    if key in {"XAU-NBP", "ZLOTONBP", "GOLDNBP"} or (
        provider == "nbp" and key in {"ZLOTO", "GOLD", "XAU"}
    ):
        return make("nbp-api-v1", "XAU", "XAU-NBP", "commodity", "alias", "Złoto — cena NBP")
    fx = _fx_pair(key)
    if fx is not None:
        base, quote_ccy = fx
        if quote_ccy == "PLN" and base in NBP_TABLE_A and provider in {"auto", "nbp"}:
            return make("nbp-api-v1", base, f"{base}PLN", "fx", "rule", f"{base}/PLN (NBP)")
        if provider == "nbp":
            raise SymbolUnresolved("SYMBOL_NOT_SUPPORTED_BY_PROVIDER")
        return make(
            "yahoo-chart-public-v1", f"{base}{quote_ccy}=X", f"{base}{quote_ccy}", "fx", "rule"
        )
    if exact and provider == "yahoo":
        if re.search(r"\s", raw) or not _TICKER.fullmatch(key):
            raise SymbolUnresolved("SYMBOL_INVALID")
        return make("yahoo-chart-public-v1", key, key, "other", "rule")
    if key in ALIASES and provider in {"auto", "yahoo"} and not exact:
        alias = ALIASES[key]
        return make(
            "yahoo-chart-public-v1",
            alias.symbol,
            alias.symbol,
            alias.asset_class,
            "alias",
            alias.name,
        )
    crypto = _crypto_base(key)
    if crypto is not None and (provider == "binance" or (provider == "auto" and not exact)):
        return make(
            "binance-market-data-v1", crypto + "USDT", crypto + "-USD", "crypto", "rule", crypto
        )
    if crypto is not None and provider == "yahoo" and not exact:
        return make(
            "yahoo-chart-public-v1", crypto + "-USD", crypto + "-USD", "crypto", "rule", crypto
        )
    if re.search(r"\s", raw) or not _TICKER.fullmatch(key):
        # Multi-word text is a name, not a ticker; the user picks a search candidate.
        raise SymbolUnresolved("SYMBOL_NEEDS_SEARCH")
    if provider == "tiingo" or (
        provider == "auto" and tiingo_enabled and _US_TICKER.fullmatch(key)
    ):
        if not tiingo_enabled:
            raise SymbolUnresolved("TIINGO_KEY_MISSING")
        if not _US_TICKER.fullmatch(key):
            raise SymbolUnresolved("SYMBOL_NOT_SUPPORTED_BY_PROVIDER")
        return make("tiingo-eod-v1", key, key, "equity", "rule")
    if provider in {"binance", "nbp"}:
        raise SymbolUnresolved("SYMBOL_NOT_SUPPORTED_BY_PROVIDER")
    return make("yahoo-chart-public-v1", key, key, "equity", "rule")


def benchmark_for(asset_class: AssetClass, display_symbol: str, currency: str | None) -> str | None:
    """Fixed, documented benchmark per market; ``None`` means not applicable."""
    if asset_class == "crypto":
        return None if display_symbol.startswith("BTC") else "BTC"
    if asset_class in {"equity", "etf", "fund"}:
        if display_symbol.endswith(".WA"):
            return None if display_symbol == "ETFBW20TR.WA" else "ETFBW20TR.WA"
        if currency in {None, "USD"} and display_symbol != "SPY":
            return "SPY"
    return None
