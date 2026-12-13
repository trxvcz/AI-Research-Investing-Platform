"""Orchestration: cache -> admitted provider call -> deterministic assessment -> immutable store.

Order of preference follows AGENTS.md: a fresh cached snapshot is reused before any network
call. Every network request passes FreeOnlyGateway (admission + durable quota). There is no
automatic provider fallback; failures are reported with stable codes.
"""

import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import Engine, desc, func, or_, select, text, true
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from alphasense.contracts import Contract, Timestamp
from alphasense.db import StoreUnavailable
from alphasense.db_schema import (
    instruments,
    market_assessments,
    market_snapshot_bodies,
    market_snapshots,
    market_watchlist,
    report_revisions,
    report_streams,
)
from alphasense.market_assessment import InsufficientHistory, assess, verify_checksum
from alphasense.market_contracts import (
    AssetClass,
    Confidence,
    FundamentalInputs,
    MarketAssessment,
    PriceSeries,
    ProviderChoice,
    ResolvedAsset,
    SearchCandidate,
    SearchResult,
    Stance,
)
from alphasense.market_symbols import (
    SymbolUnresolved,
    alias_candidates,
    benchmark_for,
    resolve,
)
from alphasense.market_transport import (
    MarketRequest,
    MarketResponse,
    MarketTransport,
    MarketTransportError,
    binance_request,
    nbp_requests,
    parse_binance,
    parse_nbp,
    parse_tiingo,
    parse_yahoo_chart,
    parse_yahoo_search,
    tiingo_requests,
    yahoo_chart_request,
    yahoo_search_request,
)
from alphasense.provider_policy import ProviderDenied
from alphasense.report_contracts import canonical_sha256

CACHE_TTL = timedelta(hours=6)
WATCHLIST_LIMIT = 30
ROOT = Path(__file__).resolve().parents[4]


class MarketError(Exception):
    def __init__(self, code: str, status: int = 422) -> None:
        self.code = code
        self.status = status
        super().__init__(code)


Invoke = Callable[[str, MarketRequest], MarketResponse]


def tiingo_token() -> str | None:
    for name in ("ALPHASENSE_TIINGO_API_KEY", "TIINGO_API_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    env_file = Path(os.environ.get("ALPHASENSE_AI_ENV_FILE") or ROOT / ".env")
    try:
        for line in env_file.read_text("utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() in {"ALPHASENSE_TIINGO_API_KEY", "TIINGO_API_KEY"} and value.strip():
                return value.strip().strip('"').strip("'")
    except OSError:
        return None
    return None


logger = logging.getLogger(__name__)
PROVIDER_CHOICE: dict[str, ProviderChoice] = {
    "yahoo-chart-public-v1": "yahoo",
    "tiingo-eod-v1": "tiingo",
    "binance-market-data-v1": "binance",
    "nbp-api-v1": "nbp",
}
PROVIDERS = ("yahoo-chart-public-v1", "tiingo-eod-v1", "binance-market-data-v1", "nbp-api-v1")


def gateway_invoke() -> Invoke:
    """Every request passes FreeOnlyGateway: admission, durable quota, then one GET."""
    from alphasense.provider_policy import configured_gateway

    transport = MarketTransport()
    last = threading.local()

    def adapter(payload: object) -> MarketResponse:
        try:
            return transport(payload)
        except MarketTransportError as error:
            last.code = error.code  # stable code only, never a body or credential
            raise

    gateway = configured_gateway({provider: adapter for provider in PROVIDERS})

    def invoke(provider_id: str, request: MarketRequest) -> MarketResponse:
        last.code = None
        try:
            return gateway.invoke(provider_id, request, classification="public")
        except ProviderDenied as error:
            code = getattr(last, "code", None)
            if error.code == "PROVIDER_FAILED" and code:
                raise MarketTransportError(code) from None
            raise MarketError("PROVIDER_" + error.code, 503) from None

    return invoke


class StoredAssessment(Contract):
    assessment_id: uuid.UUID
    created_at: Timestamp
    prices_from_cache: bool
    snapshot_id: uuid.UUID
    benchmark_snapshot_id: uuid.UUID | None
    assessment: MarketAssessment


class AssessmentSummary(Contract):
    assessment_id: uuid.UUID
    created_at: Timestamp
    display_symbol: str
    name: str | None
    asset_class: AssetClass
    stance: Stance
    score: float
    confidence: Confidence
    risk_level: str
    last_close: float
    currency: str | None
    data_cutoff: date
    return_1m: float | None
    return_3m: float | None
    return_12m: float | None
    stale: bool


class WatchItem(Contract):
    display_symbol: str
    query: str
    provider_choice: ProviderChoice
    added_at: Timestamp
    latest: AssessmentSummary | None


class OverviewRefresh(Contract):
    refreshed: list[str]
    failed: dict[str, str]
    items: list[WatchItem]


class ProviderStatus(Contract):
    provider_id: str
    enabled: bool
    configured: bool
    review_expires_at: Timestamp | None
    quota_limit: int
    quota_used: int | None
    window_end: Timestamp
    note: str


def _series_hash(series: PriceSeries) -> str:
    return canonical_sha256(series.model_dump(mode="json"))


class MarketService:
    def __init__(
        self,
        engine: Engine,
        invoke: Invoke | None = None,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        fundamentals: Callable[[str], tuple[FundamentalInputs | None, str | None]] | None = None,
        tiingo_enabled: bool | None = None,
    ) -> None:
        if engine.dialect.name != "postgresql":
            raise StoreUnavailable("PostgreSQL required")
        self.engine = engine
        self._invoke = invoke
        self._clock = clock
        self._fundamentals = fundamentals or self._stored_fundamentals
        self._tiingo = tiingo_enabled

    # ------------------------------------------------------------------ helpers
    def _call(self, provider_id: str, request: MarketRequest) -> MarketResponse:
        if self._invoke is None:
            self._invoke = gateway_invoke()
        return self._invoke(provider_id, request)

    def tiingo_enabled(self) -> bool:
        return tiingo_token() is not None if self._tiingo is None else self._tiingo

    def resolve(
        self, query: str, provider: ProviderChoice = "auto", *, exact: bool = False
    ) -> ResolvedAsset:
        try:
            return resolve(query, provider, tiingo_enabled=self.tiingo_enabled(), exact=exact)
        except SymbolUnresolved as error:
            raise MarketError(error.code) from None

    # ------------------------------------------------------------------ prices
    def _cached(self, asset: ResolvedAsset) -> tuple[uuid.UUID, PriceSeries] | None:
        cutoff = self._clock() - CACHE_TTL
        query = (
            select(
                market_snapshots.c.snapshot_id,
                market_snapshots.c.series,
                market_snapshots.c.series_sha256,
            )
            .where(
                market_snapshots.c.provider_id == asset.provider_id,
                market_snapshots.c.provider_symbol == asset.provider_symbol,
                market_snapshots.c.retrieved_at >= cutoff,
            )
            .order_by(desc(market_snapshots.c.retrieved_at))
            .limit(1)
        )
        with self.engine.connect() as connection:
            row = connection.execute(query).first()
        if row is None:
            return None
        try:
            series = PriceSeries.model_validate(row.series)
        except ValidationError:
            return None
        if _series_hash(series) != row.series_sha256:
            return None  # never reuse a cache row that fails its integrity check
        # Cached series keep their own resolution metadata, but report the current query.
        return row.snapshot_id, series.model_copy(
            update={"asset": series.asset.model_copy(update={"query": asset.query})}
        )

    def _fetch(self, asset: ResolvedAsset) -> tuple[PriceSeries, list[MarketResponse]]:
        provider = asset.provider_id
        today = self._clock().date()
        if provider == "yahoo-chart-public-v1":
            response = self._call(provider, yahoo_chart_request(asset.provider_symbol))
            return parse_yahoo_chart(asset, response), [response]
        if provider == "binance-market-data-v1":
            response = self._call(provider, binance_request(asset.provider_symbol))
            return parse_binance(asset, response, "USDT"), [response]
        if provider == "nbp-api-v1":
            kind = "gold" if asset.provider_symbol == "XAU" else "fx"
            responses = [
                self._call(provider, r) for r in nbp_requests(kind, asset.provider_symbol, today)
            ]
            return parse_nbp(asset, responses, kind, asset.provider_symbol), responses
        token = tiingo_token()
        if token is None:
            raise MarketError("TIINGO_KEY_MISSING")
        meta_request, price_request = tiingo_requests(asset.provider_symbol, token, today)
        meta = self._call(provider, meta_request)
        prices = self._call(provider, price_request)
        return parse_tiingo(asset, meta, prices), [meta, prices]

    def series(self, asset: ResolvedAsset, *, refresh: bool) -> tuple[uuid.UUID, PriceSeries, bool]:
        try:
            if not refresh:
                cached = self._cached(asset)
                if cached is not None:
                    return cached[0], cached[1], True
            series, responses = self._fetch(asset)
        except (MarketError, StoreUnavailable):
            raise
        except SQLAlchemyError:
            raise StoreUnavailable("Market storage unavailable") from None
        except MarketTransportError as error:
            status = (
                404
                if error.code
                in {
                    "MARKET_HTTP_404",
                    "MARKET_SYMBOL_NOT_FOUND",
                    "MARKET_NO_DATA",
                    "MARKET_HTTP_400",
                }
                else 502
            )
            raise MarketError(error.code, status) from None
        except (
            ValidationError,
            AttributeError,
            TypeError,
            KeyError,
            IndexError,
            ValueError,
            OverflowError,
            OSError,
        ):
            # Unexpected provider payload shape: a stable code, never a 500.
            raise MarketError("MARKET_RESPONSE_INVALID", 502) from None
        snapshot_id = uuid.uuid4()
        payload = series.model_dump(mode="json")
        try:
            with self.engine.begin() as connection:
                connection.execute(
                    market_snapshots.insert().values(
                        snapshot_id=snapshot_id,
                        provider_id=asset.provider_id,
                        provider_symbol=asset.provider_symbol,
                        retrieved_at=series.retrieved_at,
                        series=payload,
                        series_sha256=_series_hash(series),
                    )
                )
                for ordinal, response in enumerate(responses):
                    connection.execute(
                        market_snapshot_bodies.insert().values(
                            snapshot_id=snapshot_id,
                            ordinal=ordinal,
                            url=response.url[:512],
                            sha256=response.sha256,
                            content=response.content,
                        )
                    )
        except SQLAlchemyError:
            raise StoreUnavailable("Market storage unavailable") from None
        return snapshot_id, series, False

    # ------------------------------------------------------------------ fundamentals
    def _stored_fundamentals(self, symbol: str) -> tuple[FundamentalInputs | None, str | None]:
        """Read the newest stored live SEC report for the symbol. Never fetches."""
        query = (
            select(report_revisions.c.report_id, report_revisions.c.revision)
            .select_from(
                report_revisions.join(
                    report_streams, report_streams.c.report_id == report_revisions.c.report_id
                ).join(
                    instruments,
                    instruments.c.instrument_id == report_streams.c.registry_instrument_id,
                )
            )
            .where(instruments.c.symbol == symbol, instruments.c.data_origin == "live")
            .order_by(desc(report_revisions.c.generated_at_utc))
            .limit(1)
        )
        try:
            with self.engine.connect() as connection:
                row = connection.execute(query).first()
        except SQLAlchemyError:
            return None, "Archiwum raportów SEC jest niedostępne."
        if row is None:
            return None, (
                "Brak zapisanego raportu SEC dla tego symbolu. Uruchom analizę fundamentalną "
                "w sekcji spółek, aby dodać ten składnik."
            )
        try:
            from fastapi import Response

            from alphasense.db import get_store
            from alphasense.financial_history_api import financial_history
            from alphasense.financial_ratios import build_financial_ratios
            from alphasense.snapshots import get_snapshot_store

            history = financial_history(
                row.report_id, row.revision, Response(), get_store(), get_snapshot_store()
            )
            ratios = build_financial_ratios(history)
        except Exception:  # noqa: BLE001 - any refusal means the component stays missing
            return None, "Zapisany raport SEC nie pozwala bezpiecznie wyliczyć wskaźników."

        def latest(metric: str) -> tuple[float | None, date | None]:
            points = [p for p in ratios.ratios if p.metric == metric and p.value_percent]
            if not points:
                return None, None
            point = max(points, key=lambda p: p.period_end)
            return _percent(point.value_percent), point.period_end

        net_margin, period_end = latest("net_margin")
        fcf_margin, _ = latest("free_cash_flow_margin")
        growth = None
        for series in history.series:
            if series.metric == "revenue" and series.points:
                newest = max(series.points, key=lambda p: p.period_end)
                growth = _percent(newest.delta_percent)
        return (
            FundamentalInputs(
                report_id=str(row.report_id),
                revision=row.revision,
                as_of=history.as_of,
                period_end=period_end,
                net_margin=net_margin,
                revenue_growth=growth,
                fcf_margin=fcf_margin,
                note="Dane roczne z archiwum SEC (bez nowych pobrań).",
            ),
            None,
        )

    # ------------------------------------------------------------------ analysis
    def analyze(
        self,
        query: str,
        provider: ProviderChoice = "auto",
        *,
        refresh: bool = False,
        exact: bool = False,
    ) -> StoredAssessment:
        asset = self.resolve(query, provider, exact=exact)
        snapshot_id, series, from_cache = self.series(asset, refresh=refresh)
        bench_symbol = benchmark_for(series.asset_class, asset.display_symbol, series.currency)
        bench_series: PriceSeries | None = None
        bench_snapshot: uuid.UUID | None = None
        bench_error: str | None = None
        if bench_symbol is not None:
            try:
                bench_asset = self.resolve(bench_symbol, "auto")
                bench_snapshot, bench_series, _ = self.series(bench_asset, refresh=False)
            except MarketError as error:
                bench_error = error.code
        fundamentals, note = (None, None)
        if series.asset_class == "equity" and (series.currency in {None, "USD"}):
            fundamentals, note = self._fundamentals(asset.display_symbol)
        elif series.asset_class == "equity":
            note = "Fundamenty SEC obejmują tylko spółki raportujące w USA."
        try:
            assessment = assess(
                series,
                generated_at=self._clock(),
                benchmark=bench_series,
                benchmark_symbol=bench_symbol,
                benchmark_error=bench_error,
                fundamentals=fundamentals,
                fundamentals_note=note,
            )
        except InsufficientHistory:
            raise MarketError("MARKET_INSUFFICIENT_HISTORY") from None
        assessment_id = uuid.uuid4()
        try:
            with self.engine.begin() as connection:
                created = connection.execute(
                    market_assessments.insert()
                    .values(
                        assessment_id=assessment_id,
                        display_symbol=asset.display_symbol,
                        provider_id=asset.provider_id,
                        snapshot_id=snapshot_id,
                        benchmark_snapshot_id=bench_snapshot,
                        stance=assessment.stance,
                        score=assessment.score,
                        checksum=assessment.checksum,
                        payload=assessment.model_dump(mode="json"),
                    )
                    .returning(market_assessments.c.created_at)
                ).scalar_one()
        except SQLAlchemyError:
            raise StoreUnavailable("Market storage unavailable") from None
        return StoredAssessment(
            assessment_id=assessment_id,
            created_at=created,
            prices_from_cache=from_cache,
            snapshot_id=snapshot_id,
            benchmark_snapshot_id=bench_snapshot,
            assessment=assessment,
        )

    def get(self, assessment_id: uuid.UUID) -> StoredAssessment:
        try:
            with self.engine.connect() as connection:
                row = connection.execute(
                    select(market_assessments).where(
                        market_assessments.c.assessment_id == assessment_id
                    )
                ).first()
        except SQLAlchemyError:
            raise StoreUnavailable("Market storage unavailable") from None
        if row is None:
            raise MarketError("ASSESSMENT_NOT_FOUND", 404)
        try:
            assessment = MarketAssessment.model_validate(row.payload)
        except ValidationError:
            raise MarketError("ASSESSMENT_INTEGRITY", 500) from None
        if not verify_checksum(assessment) or assessment.checksum != row.checksum:
            raise MarketError("ASSESSMENT_INTEGRITY", 500)
        return StoredAssessment(
            assessment_id=row.assessment_id,
            created_at=row.created_at,
            prices_from_cache=False,
            snapshot_id=row.snapshot_id,
            benchmark_snapshot_id=row.benchmark_snapshot_id,
            assessment=assessment,
        )

    def _summary(self, row: Any) -> AssessmentSummary:
        payload = row.payload
        metrics = payload.get("metrics", {})
        cutoff = date.fromisoformat(payload["data_cutoff"])
        return AssessmentSummary(
            assessment_id=row.assessment_id,
            created_at=row.created_at,
            display_symbol=row.display_symbol,
            name=payload.get("name"),
            asset_class=payload["asset_class"],
            stance=payload["stance"],
            score=payload["score"],
            confidence=payload["confidence"],
            risk_level=payload["risk_level"],
            last_close=payload["last_close"],
            currency=payload.get("currency"),
            data_cutoff=cutoff,
            return_1m=metrics.get("return_1m"),
            return_3m=metrics.get("return_3m"),
            return_12m=metrics.get("return_12m"),
            stale=(self._clock().date() - cutoff).days > 5,
        )

    def history(self, symbol: str | None, limit: int = 50) -> list[AssessmentSummary]:
        query = (
            select(market_assessments).order_by(desc(market_assessments.c.created_at)).limit(limit)
        )
        if symbol:
            query = query.where(market_assessments.c.display_symbol == symbol.strip().upper())
        try:
            with self.engine.connect() as connection:
                rows = connection.execute(query).all()
        except SQLAlchemyError:
            raise StoreUnavailable("Market storage unavailable") from None
        return [summary for row in rows if (summary := self._safe_summary(row)) is not None]

    def _safe_summary(self, row: Any) -> AssessmentSummary | None:
        try:
            return self._summary(row)
        except (ValidationError, KeyError, TypeError, ValueError, AttributeError):
            return None  # a damaged row is hidden from lists, never a 500

    # ------------------------------------------------------------------ search
    _search_cache: dict[str, tuple[float, list[SearchCandidate]]] = {}
    _search_lock = threading.Lock()

    def search(self, query: str) -> SearchResult:
        text = " ".join(query.split())[:60]
        if len(text) < 1:
            raise MarketError("SEARCH_EMPTY")
        aliases = alias_candidates(text)
        key = text.lower()
        with self._search_lock:
            cached = self._search_cache.get(key)
        provider: list[SearchCandidate] = []
        if cached and time.monotonic() - cached[0] < 600:
            provider = cached[1]
        elif len(text) >= 2:
            try:
                response = self._call("yahoo-chart-public-v1", yahoo_search_request(text))
                provider = parse_yahoo_search(response.content)
                with self._search_lock:
                    self._search_cache[key] = (time.monotonic(), provider)
                    if len(self._search_cache) > 256:
                        self._search_cache.pop(next(iter(self._search_cache)))
            except (MarketError, MarketTransportError):
                if not aliases:
                    raise MarketError("SEARCH_UNAVAILABLE", 503) from None
        seen: set[str] = set()
        merged: list[SearchCandidate] = []
        for item in aliases + provider:
            if item.symbol not in seen:
                seen.add(item.symbol)
                merged.append(item)
        source: Literal["alias", "provider", "alias+provider"] = (
            "alias+provider" if aliases and provider else "alias" if aliases else "provider"
        )
        return SearchResult(query=text, candidates=merged[:12], source=source)

    # ------------------------------------------------------------------ watchlist
    def watchlist(self) -> list[WatchItem]:
        latest = (
            select(market_assessments)
            .where(
                market_assessments.c.display_symbol == market_watchlist.c.display_symbol,
                or_(
                    market_watchlist.c.provider_choice == "auto",
                    market_assessments.c.provider_id.like(
                        market_watchlist.c.provider_choice + "-%"
                    ),
                ),
            )
            .order_by(desc(market_assessments.c.created_at))
            .limit(1)
            .lateral()
        )
        query = (
            select(
                market_watchlist.c.display_symbol,
                market_watchlist.c.query,
                market_watchlist.c.provider_choice,
                market_watchlist.c.added_at,
                latest.c.assessment_id,
                latest.c.created_at,
                latest.c.payload,
            )
            .select_from(market_watchlist.outerjoin(latest, true()))
            .order_by(market_watchlist.c.added_at)
        )
        try:
            with self.engine.connect() as connection:
                rows = connection.execute(query).all()
        except SQLAlchemyError:
            raise StoreUnavailable("Market storage unavailable") from None
        items: list[WatchItem] = []
        for row in rows:
            summary = self._safe_summary(row) if row.assessment_id is not None else None
            items.append(
                WatchItem(
                    display_symbol=row.display_symbol,
                    query=row.query,
                    provider_choice=row.provider_choice,
                    added_at=row.added_at,
                    latest=summary,
                )
            )
        items.sort(key=lambda i: (i.latest is None, -(i.latest.score if i.latest else 0)))
        return items

    def watch(
        self,
        query: str,
        provider: ProviderChoice,
        action: Literal["add", "remove"],
        *,
        exact: bool = False,
    ) -> list[WatchItem]:
        if action == "remove":
            symbol = query.strip().upper()
            try:
                with self.engine.begin() as connection:
                    connection.execute(
                        market_watchlist.delete().where(market_watchlist.c.display_symbol == symbol)
                    )
            except SQLAlchemyError:
                raise StoreUnavailable("Market storage unavailable") from None
            return self.watchlist()
        current = self.watchlist()
        already = query.strip().upper() in {item.display_symbol for item in current}
        if len(current) >= WATCHLIST_LIMIT and not already:
            raise MarketError("WATCHLIST_FULL")  # checked before any quota is spent
        # Only symbols the source can actually serve are added; this also stores a first
        # assessment (reusing cached prices when fresh) so the overview is never empty.
        asset = self.analyze(query, provider, exact=exact).assessment.asset
        concrete = PROVIDER_CHOICE[asset.provider_id]
        try:
            with self.engine.begin() as connection:
                connection.execute(text("LOCK TABLE market_watchlist IN SHARE ROW EXCLUSIVE MODE"))
                count = connection.execute(
                    select(func.count()).select_from(market_watchlist)
                ).scalar_one()
                exists = connection.execute(
                    select(market_watchlist.c.display_symbol).where(
                        market_watchlist.c.display_symbol == asset.display_symbol
                    )
                ).first()
                if exists is None:
                    if count >= WATCHLIST_LIMIT:
                        raise MarketError("WATCHLIST_FULL")
                    connection.execute(
                        market_watchlist.insert().values(
                            display_symbol=asset.display_symbol,
                            # Stored as the exact provider symbol, so refreshes can never
                            # re-resolve to a different instrument through aliases.
                            query=asset.display_symbol,
                            provider_choice=concrete,
                        )
                    )
        except IntegrityError:
            pass
        except SQLAlchemyError:
            raise StoreUnavailable("Market storage unavailable") from None
        return self.watchlist()

    def refresh_watchlist(self, *, refresh_prices: bool = False) -> OverviewRefresh:
        refreshed: list[str] = []
        failed: dict[str, str] = {}
        for item in self.watchlist():
            try:
                self.analyze(
                    item.query,
                    item.provider_choice,
                    refresh=refresh_prices,
                    exact=item.provider_choice != "auto",
                )
                refreshed.append(item.display_symbol)
            except MarketError as error:
                failed[item.display_symbol] = error.code
            except StoreUnavailable:
                failed[item.display_symbol] = "STORE_UNAVAILABLE"
            except Exception as error:  # one bad item must not abort the whole refresh
                failed[item.display_symbol] = "INTERNAL_ERROR"
                logger.warning("market refresh failed: %s", type(error).__name__)
        return OverviewRefresh(refreshed=refreshed, failed=failed, items=self.watchlist())

    # ------------------------------------------------------------------ providers
    def providers(self) -> list[ProviderStatus]:
        from alphasense.db_schema import provider_quota_windows
        from alphasense.provider_policy import load_policy

        policy = load_policy()
        result: list[ProviderStatus] = []
        notes = {
            "yahoo-chart-public-v1": "Akcje, ETF, GPW, kontrakty "
            "surowcowe, indeksy, waluty, krypto. "
            "Regulamin Yahoo zakazuje automatycznego pobierania — włączone decyzją właściciela "
            "wyłącznie do prywatnego użytku.",
            "tiingo-eod-v1": "Akcje i ETF z USA (ceny skorygowane). Wymaga TIINGO_API_KEY w .env.",
            "binance-market-data-v1": "Kryptowaluty (pary USDT), publiczne API danych rynkowych.",
            "nbp-api-v1": "Kursy średnie NBP (tabela A) i cena złota w PLN.",
            "sec-edgar-public-v1": "Fundamenty spółek z USA (osobny pipeline SEC).",
        }
        try:
            with self.engine.connect() as connection:
                usage = {
                    (r.quota_scope, r.window_start): r.used
                    for r in connection.execute(select(provider_quota_windows)).all()
                }
        except SQLAlchemyError:
            usage = {}
        for grant in policy.providers:
            configured = grant.provider_id != "tiingo-eod-v1" or tiingo_token() is not None
            result.append(
                ProviderStatus(
                    provider_id=grant.provider_id,
                    enabled=grant.enabled,
                    configured=configured,
                    review_expires_at=grant.review_expires_at,
                    quota_limit=grant.quota_limit,
                    quota_used=usage.get((grant.quota_scope, grant.quota_window_start), 0),
                    window_end=grant.quota_window_end,
                    note=notes.get(grant.provider_id, ""),
                )
            )
        return result


def _percent(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(Decimal(value) / 100)
    except (InvalidOperation, ValueError):
        return None


def get_market_service() -> MarketService:
    from alphasense.db import get_store

    return MarketService(get_store().engine)
