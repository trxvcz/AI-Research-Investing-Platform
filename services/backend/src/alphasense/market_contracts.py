"""Versioned contracts for market price series and deterministic market assessments.

Research-only: an assessment is a non-personalised, rules-based research stance. It is
not an order, an execution instruction or individual investment advice.
"""

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, Field

from alphasense.contracts import Contract, Timestamp

MARKET_METHODOLOGY: Literal["market-signal-v1"] = "market-signal-v1"
ASSESSMENT_CONTRACT = "market-assessment-v1"
DISCLAIMER = (
    "Wyłącznie research. Ocena jest regułowym, niespersonalizowanym podsumowaniem sygnałów "
    "z danych historycznych; nie jest poradą inwestycyjną ani instrukcją zawarcia transakcji. "
    "Wyniki historyczne nie gwarantują przyszłych."
)

ProviderId = Literal[
    "yahoo-chart-public-v1", "tiingo-eod-v1", "binance-market-data-v1", "nbp-api-v1"
]
ProviderChoice = Literal["auto", "yahoo", "tiingo", "binance", "nbp"]
AssetClass = Literal["equity", "etf", "commodity", "crypto", "fx", "index", "fund", "other"]
Stance = Literal["pozytywna", "neutralna", "negatywna"]
Confidence = Literal["wysoka", "średnia", "niska"]
ComponentStatus = Literal["available", "missing", "not_applicable"]

_SYMBOL = re.compile(r"[A-Za-z0-9^][A-Za-z0-9.\-=^/&]{0,23}")


def market_symbol(value: str) -> str:
    cleaned = value.strip().upper()
    if not _SYMBOL.fullmatch(cleaned):
        raise ValueError("Unsupported market symbol")
    return cleaned


MarketSymbol = Annotated[str, AfterValidator(market_symbol)]
ShortText = Annotated[str, Field(min_length=1, max_length=400)]


class PriceBar(Contract):
    date: date
    open: float | None
    high: float | None
    low: float | None
    close: float = Field(gt=0)
    adj_close: float | None = Field(default=None, gt=0)
    volume: float | None = Field(default=None, ge=0)


class ResolvedAsset(Contract):
    query: ShortText
    provider_id: ProviderId
    provider_symbol: MarketSymbol
    display_symbol: MarketSymbol
    asset_class: AssetClass
    asset_class_source: Literal["provider", "alias", "rule"]
    name: str | None = Field(default=None, max_length=200)


class PriceSeries(Contract):
    asset: ResolvedAsset
    name: str | None = Field(default=None, max_length=200)
    asset_class: AssetClass
    currency: str | None = Field(default=None, max_length=12)
    exchange: str | None = Field(default=None, max_length=64)
    timezone: str = Field(min_length=1, max_length=64)
    bars: tuple[PriceBar, ...] = Field(min_length=1, max_length=5000)
    source_urls: tuple[str, ...] = Field(min_length=1, max_length=8)
    retrieved_at: Timestamp
    content_sha256: tuple[str, ...] = Field(min_length=1, max_length=8)
    adjusted_close_available: bool
    dropped_partial_bars: int = Field(ge=0)
    notes: tuple[str, ...] = ()


class SearchCandidate(Contract):
    symbol: MarketSymbol
    name: str | None = Field(default=None, max_length=200)
    asset_class: AssetClass
    exchange: str | None = Field(default=None, max_length=64)
    provider_hint: ProviderChoice


class SearchResult(Contract):
    query: ShortText
    candidates: list[SearchCandidate]
    source: Literal["alias", "provider", "alias+provider"]


class SignalComponent(Contract):
    key: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=80)
    status: ComponentStatus
    score: float | None = Field(default=None, ge=-2, le=2)
    weight: float = Field(ge=0, le=5)
    evidence: str = Field(min_length=1, max_length=600)
    values: dict[str, float | str | None] = Field(default_factory=dict)


class MarketLevel(Contract):
    key: str
    label: str
    value: float | None
    note: str


class StanceBucket(Contract):
    stance: Stance
    observations: int = Field(ge=0)
    mean_forward_return: float | None
    share_positive: float | None


class HistoricalCheck(Contract):
    status: ComponentStatus
    horizon_sessions: int
    buckets: list[StanceBucket]
    baseline_mean_forward_return: float | None
    baseline_observations: int
    note: str


class ChartSeries(Contract):
    dates: list[date]
    close: list[float | None]
    sma50: list[float | None]
    sma200: list[float | None]
    volume: list[float | None]
    rsi14: list[float | None]
    macd_histogram: list[float | None]
    drawdown: list[float | None]
    benchmark_relative: list[float | None] | None = None
    price_basis: Literal["adjusted_close", "close"]


class MarketFinding(Contract):
    kind: Literal["fakt", "obliczenie", "interpretacja", "niepewność"]
    text: str = Field(min_length=1, max_length=600)


class MarketAssessment(Contract):
    contract_version: Literal["market-assessment-v1"] = "market-assessment-v1"
    methodology_version: Literal["market-signal-v1"] = MARKET_METHODOLOGY
    asset: ResolvedAsset
    name: str | None
    asset_class: AssetClass
    currency: str | None
    exchange: str | None
    generated_at: Timestamp
    data_cutoff: date
    last_close: float
    bars_used: int
    stance: Stance
    score: float = Field(ge=-100, le=100)
    confidence: Confidence
    coverage: float = Field(ge=0, le=1)
    agreement: float | None = Field(default=None, ge=0, le=1)
    horizon: str
    risk_level: Literal["niskie", "umiarkowane", "wysokie", "brak danych"]
    components: list[SignalComponent]
    levels: list[MarketLevel]
    metrics: dict[str, float | None]
    historical_check: HistoricalCheck
    findings: list[MarketFinding]
    chart: ChartSeries
    benchmark_symbol: str | None
    sources: list[str]
    source_sha256: list[str]
    limitations: list[str]
    disclaimer: str = DISCLAIMER
    checksum: str = Field(pattern=r"^[a-f0-9]{64}$")


class FundamentalInputs(Contract):
    """Optional stored SEC-derived inputs; never fetched implicitly by the assessment."""

    report_id: str
    revision: int
    as_of: Timestamp
    period_end: date | None
    net_margin: float | None
    revenue_growth: float | None
    fcf_margin: float | None
    note: str
