"""Bounded HTTPS GETs to allowlisted market-data hosts and pure response parsers.

Admission, quota and caching belong to the caller (FreeOnlyGateway + market_store).
Errors carry stable codes only; never response bodies or credentials.
"""

import hashlib
import http.client
import json
import math
import re
import ssl
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from alphasense.market_contracts import (
    AssetClass,
    PriceBar,
    PriceSeries,
    ProviderId,
    ResolvedAsset,
    SearchCandidate,
)

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
HOSTS: dict[ProviderId, str] = {
    "yahoo-chart-public-v1": "query1.finance.yahoo.com",
    "tiingo-eod-v1": "api.tiingo.com",
    "binance-market-data-v1": "data-api.binance.vision",
    "nbp-api-v1": "api.nbp.pl",
}


class MarketTransportError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class MarketRequest:
    provider_id: ProviderId
    path: str
    query: tuple[tuple[str, str], ...] = ()
    # e.g. Tiingo token; never stored, echoed or included in repr()
    secret_header: str | None = field(default=None, repr=False)

    @property
    def url(self) -> str:
        suffix = "?" + urlencode(self.query) if self.query else ""
        return f"https://{HOSTS[self.provider_id]}{self.path}{suffix}"


@dataclass(frozen=True)
class MarketResponse:
    url: str
    content: bytes
    retrieved_at: datetime

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


class MarketTransport:
    """One GET per call. No redirects, proxies, cookies or retries."""

    def __init__(self, *, timeout: float = 15) -> None:
        if not 1 <= timeout <= 30:
            raise MarketTransportError("MARKET_TIMEOUT_INVALID")
        self._timeout = float(timeout)

    def __call__(self, request: object) -> MarketResponse:
        if not isinstance(request, MarketRequest) or request.provider_id not in HOSTS:
            raise MarketTransportError("MARKET_REQUEST_INVALID")
        if not re.fullmatch(r"/[A-Za-z0-9/._\-=%^]{1,200}", request.path):
            raise MarketTransportError("MARKET_REQUEST_INVALID")
        host = HOSTS[request.provider_id]
        target = request.path + ("?" + urlencode(request.query) if request.query else "")
        headers = {
            "User-Agent": "Mozilla/5.0 (research-only local client)",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Connection": "close",
        }
        if request.secret_header is not None:
            headers["Authorization"] = request.secret_header
        connection = http.client.HTTPSConnection(
            host, timeout=self._timeout, context=ssl.create_default_context()
        )
        try:
            connection.request("GET", target, headers=headers)
            response = connection.getresponse()
            status = response.status
            if status != 200:
                code = status if isinstance(status, int) and 100 <= status <= 599 else 0
                raise MarketTransportError(f"MARKET_HTTP_{code}")
            length = response.getheader("content-length")
            if length is not None and (
                not re.fullmatch(r"[0-9]{1,10}", length) or int(length) > MAX_RESPONSE_BYTES
            ):
                raise MarketTransportError("MARKET_RESPONSE_TOO_LARGE")
            encoding = (response.getheader("content-encoding") or "identity").strip().lower()
            if encoding != "identity":
                raise MarketTransportError("MARKET_RESPONSE_ENCODING")
            content = response.read(MAX_RESPONSE_BYTES + 1)
            if len(content) > MAX_RESPONSE_BYTES:
                raise MarketTransportError("MARKET_RESPONSE_TOO_LARGE")
        except MarketTransportError:
            raise
        except (OSError, http.client.HTTPException, ValueError):
            raise MarketTransportError("MARKET_NETWORK") from None
        finally:
            connection.close()
        return MarketResponse(url=request.url, content=content, retrieved_at=datetime.now(UTC))


# --------------------------------------------------------------------------- requests


def yahoo_chart_request(symbol: str, years: int = 5) -> MarketRequest:
    return MarketRequest(
        "yahoo-chart-public-v1",
        "/v8/finance/chart/" + quote(symbol, safe="=^.-"),
        (("range", f"{years}y"), ("interval", "1d"), ("includeAdjustedClose", "true")),
    )


def yahoo_search_request(text: str) -> MarketRequest:
    return MarketRequest(
        "yahoo-chart-public-v1",
        "/v1/finance/search",
        (("q", text), ("quotesCount", "10"), ("newsCount", "0"), ("listsCount", "0")),
    )


def tiingo_requests(symbol: str, token: str, today: date) -> tuple[MarketRequest, MarketRequest]:
    secret = "Token " + token
    path = "/tiingo/daily/" + quote(symbol.lower(), safe="-.")
    start = (today - timedelta(days=5 * 366)).isoformat()
    return (
        MarketRequest("tiingo-eod-v1", path, (), secret),
        MarketRequest("tiingo-eod-v1", path + "/prices", (("startDate", start),), secret),
    )


def binance_request(pair: str) -> MarketRequest:
    return MarketRequest(
        "binance-market-data-v1",
        "/api/v3/klines",
        (("symbol", pair), ("interval", "1d"), ("limit", "1000")),
    )


def nbp_requests(kind: str, code: str, today: date, chunks: int = 2) -> list[MarketRequest]:
    """NBP limits one query to 367 days; request consecutive non-overlapping chunks."""
    result: list[MarketRequest] = []
    end = today - timedelta(days=1)
    for _ in range(chunks):
        start = end - timedelta(days=366)
        if kind == "gold":
            path = f"/api/cenyzlota/{start.isoformat()}/{end.isoformat()}/"
        else:
            path = (
                f"/api/exchangerates/rates/a/{code.lower()}/{start.isoformat()}/{end.isoformat()}/"
            )
        result.append(MarketRequest("nbp-api-v1", path, (("format", "json"),)))
        end = start - timedelta(days=1)
    return list(reversed(result))


# --------------------------------------------------------------------------- parsing


def _json(content: bytes) -> Any:
    try:
        return json.loads(content.decode("utf-8"), parse_constant=_reject)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise MarketTransportError("MARKET_RESPONSE_INVALID") from None


def _reject(_: str) -> None:
    raise ValueError("non-finite")


def _num(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


def _positive(value: object) -> float | None:
    number = _num(value)
    return number if number is not None and number > 0 else None


def _zone(name: object) -> ZoneInfo:
    try:
        return ZoneInfo(str(name))
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


YAHOO_CLASS: dict[str, AssetClass] = {
    "EQUITY": "equity",
    "ETF": "etf",
    "FUTURE": "commodity",
    "CRYPTOCURRENCY": "crypto",
    "CURRENCY": "fx",
    "INDEX": "index",
    "MUTUALFUND": "fund",
}


def _finish(
    asset: ResolvedAsset,
    bars: dict[date, PriceBar],
    today_local: date,
    **fields: Any,
) -> PriceSeries:
    complete = {day: bar for day, bar in bars.items() if day < today_local}
    if len(complete) < 2:
        raise MarketTransportError("MARKET_NO_DATA")
    ordered = tuple(complete[day] for day in sorted(complete))[-5000:]
    return PriceSeries(
        asset=asset,
        bars=ordered,
        dropped_partial_bars=len(bars) - len(complete),
        **fields,
    )


def parse_yahoo_chart(asset: ResolvedAsset, response: MarketResponse) -> PriceSeries:
    payload = _json(response.content)
    try:
        chart = payload["chart"]
        if chart.get("error"):
            raise MarketTransportError("MARKET_SYMBOL_NOT_FOUND")
        result = chart["result"][0]
        meta = result["meta"]
        stamps = result.get("timestamp") or []
        quote_data = result["indicators"]["quote"][0]
        adjusted = (result["indicators"].get("adjclose") or [{}])[0].get("adjclose")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise MarketTransportError("MARKET_RESPONSE_INVALID") from None
    zone = _zone(meta.get("exchangeTimezoneName"))
    bars: dict[date, PriceBar] = {}
    for index, stamp in enumerate(stamps):
        if not isinstance(stamp, int):
            continue
        day = datetime.fromtimestamp(stamp, zone).date()
        close = _positive(_at(quote_data.get("close"), index))
        if close is None:
            continue  # missing close stays missing; the bar is skipped, not zero-filled
        bars[day] = PriceBar(
            date=day,
            open=_positive(_at(quote_data.get("open"), index)),
            high=_positive(_at(quote_data.get("high"), index)),
            low=_positive(_at(quote_data.get("low"), index)),
            close=close,
            adj_close=_positive(_at(adjusted, index)),
            volume=_nonneg(_at(quote_data.get("volume"), index)),
        )
    instrument = str(meta.get("instrumentType") or "")
    asset_class = YAHOO_CLASS.get(instrument, asset.asset_class)
    checked = asset.model_copy(
        update={"asset_class": asset_class, "asset_class_source": "provider"}
        if instrument in YAHOO_CLASS
        else {}
    )
    name = meta.get("longName") or meta.get("shortName")
    return _finish(
        checked,
        bars,
        response.retrieved_at.astimezone(zone).date(),
        name=str(name)[:200] if name else asset.name,
        asset_class=asset_class,
        currency=_text(meta.get("currency"), 12),
        exchange=_text(meta.get("fullExchangeName") or meta.get("exchangeName"), 64),
        timezone=zone.key,
        source_urls=(response.url,),
        retrieved_at=response.retrieved_at,
        content_sha256=(response.sha256,),
        adjusted_close_available=adjusted is not None,
        notes=(),
    )


def _at(values: object, index: int) -> object:
    if isinstance(values, list) and index < len(values):
        return values[index]
    return None


def _nonneg(value: object) -> float | None:
    number = _num(value)
    return number if number is not None and number >= 0 else None


def _text(value: object, limit: int) -> str | None:
    return str(value)[:limit] if isinstance(value, str) and value.strip() else None


def parse_yahoo_search(content: bytes) -> list[SearchCandidate]:
    payload = _json(content)
    quotes = payload.get("quotes") if isinstance(payload, dict) else None
    result: list[SearchCandidate] = []
    for item in quotes if isinstance(quotes, list) else []:
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol")
        kind = YAHOO_CLASS.get(str(item.get("quoteType") or ""))
        if not isinstance(symbol, str) or kind is None:
            continue
        try:
            result.append(
                SearchCandidate(
                    symbol=symbol,
                    name=_text(item.get("longname") or item.get("shortname"), 200),
                    asset_class=kind,
                    exchange=_text(item.get("exchDisp") or item.get("exchange"), 64),
                    provider_hint="yahoo",
                )
            )
        except ValueError:
            continue
    return result[:10]


def parse_tiingo(
    asset: ResolvedAsset, meta_response: MarketResponse, price_response: MarketResponse
) -> PriceSeries:
    meta = _json(meta_response.content)
    prices = _json(price_response.content)
    if not isinstance(meta, dict) or not isinstance(prices, list):
        raise MarketTransportError("MARKET_RESPONSE_INVALID")
    bars: dict[date, PriceBar] = {}
    for item in prices:
        if not isinstance(item, dict) or not isinstance(item.get("date"), str):
            continue
        try:
            day = date.fromisoformat(item["date"][:10])
        except ValueError:
            continue
        close = _positive(item.get("close"))
        if close is None:
            continue
        # Use Tiingo's adjusted OHLC throughout: raw highs/lows are not split-adjusted,
        # which would distort 52-week levels and ATR after a split.
        adjusted = _positive(item.get("adjClose"))
        if adjusted is None:
            continue
        bars[day] = PriceBar(
            date=day,
            open=_positive(item.get("adjOpen")),
            high=_positive(item.get("adjHigh")),
            low=_positive(item.get("adjLow")),
            close=adjusted,
            adj_close=adjusted,
            volume=_nonneg(item.get("adjVolume")),
        )
    name = _text(meta.get("name"), 200)
    is_fund = bool(name and re.search(r"\b(ETF|ETN|Fund)\b", name, re.I))
    asset_class: AssetClass = "etf" if is_fund else "equity"
    zone = ZoneInfo("America/New_York")
    return _finish(
        asset.model_copy(update={"asset_class": asset_class, "asset_class_source": "rule"}),
        bars,
        price_response.retrieved_at.astimezone(zone).date(),
        name=name,
        asset_class=asset_class,
        currency="USD",
        exchange=_text(meta.get("exchangeCode"), 64),
        timezone=zone.key,
        source_urls=(meta_response.url, price_response.url),
        retrieved_at=price_response.retrieved_at,
        content_sha256=(meta_response.sha256, price_response.sha256),
        adjusted_close_available=True,
        notes=(
            "Tiingo nie podaje waluty notowania; przyjęto USD dla rynku amerykańskiego.",
            "Klasa ETF/akcja ustalona regułą na podstawie nazwy instrumentu.",
            "Ceny Tiingo skorygowane (adjOpen/High/Low/Close); zamknięcie jest skorygowane.",
        ),
    )


def parse_binance(asset: ResolvedAsset, response: MarketResponse, quote_asset: str) -> PriceSeries:
    payload = _json(response.content)
    if not isinstance(payload, list):
        raise MarketTransportError("MARKET_RESPONSE_INVALID")
    bars: dict[date, PriceBar] = {}
    now_ms = int(response.retrieved_at.timestamp() * 1000)
    partial = 0
    for row in payload:
        if not isinstance(row, list) or len(row) < 7 or not isinstance(row[0], int):
            continue
        if isinstance(row[6], int) and row[6] >= now_ms:
            partial += 1
            continue
        day = datetime.fromtimestamp(row[0] / 1000, UTC).date()
        close = _positive(row[4])
        if close is None:
            continue
        bars[day] = PriceBar(
            date=day,
            open=_positive(row[1]),
            high=_positive(row[2]),
            low=_positive(row[3]),
            close=close,
            volume=_nonneg(row[5]),
        )
    series = _finish(
        asset,
        bars,
        response.retrieved_at.date() + timedelta(days=1),
        name=asset.name,
        asset_class="crypto",
        currency=quote_asset,
        exchange="Binance",
        timezone="UTC",
        source_urls=(response.url,),
        retrieved_at=response.retrieved_at,
        content_sha256=(response.sha256,),
        adjusted_close_available=False,
        notes=("Świeca dzienna Binance zamyka się o 00:00 UTC; wolumen w jednostkach aktywa.",),
    )
    return series.model_copy(update={"dropped_partial_bars": partial})


def parse_nbp(
    asset: ResolvedAsset, responses: list[MarketResponse], kind: str, code: str
) -> PriceSeries:
    bars: dict[date, PriceBar] = {}
    for response in responses:
        payload = _json(response.content)
        rows = payload if kind == "gold" else (payload or {}).get("rates")
        for item in rows if isinstance(rows, list) else []:
            if not isinstance(item, dict):
                continue
            raw_day = item.get("data") if kind == "gold" else item.get("effectiveDate")
            value = _positive(item.get("cena") if kind == "gold" else item.get("mid"))
            if not isinstance(raw_day, str) or value is None:
                continue
            try:
                day = date.fromisoformat(raw_day)
            except ValueError:
                continue
            bars[day] = PriceBar(date=day, open=None, high=None, low=None, close=value)
    last = responses[-1]
    zone = ZoneInfo("Europe/Warsaw")
    name = "Złoto (cena NBP, 1 g próby 1000)" if kind == "gold" else f"Kurs średni NBP {code}/PLN"
    return _finish(
        asset,
        bars,
        last.retrieved_at.astimezone(zone).date() + timedelta(days=1),
        name=name,
        asset_class="commodity" if kind == "gold" else "fx",
        currency="PLN",
        exchange="NBP",
        timezone=zone.key,
        source_urls=tuple(r.url for r in responses),
        retrieved_at=last.retrieved_at,
        content_sha256=tuple(r.sha256 for r in responses),
        adjusted_close_available=False,
        notes=(
            "NBP publikuje jedną wartość dziennie (bez OHLC i wolumenu); "
            "wskaźniki wymagające zakresu dnia są niedostępne.",
        ),
    )
