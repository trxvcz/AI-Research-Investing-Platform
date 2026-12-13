# ruff: noqa: E501  -- inline HTML/CSS report template; wrapping would hurt readability
"""Market analysis endpoints. Mutating/network-triggering calls live under /v1/panel/*
and are covered by the panel write boundary (same-origin JSON with the panel header)."""

import html
import re
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import HTMLResponse
from pydantic import Field

from alphasense.contracts import Contract
from alphasense.db import StoreUnavailable
from alphasense.market_contracts import MarketAssessment, ProviderChoice, SearchResult
from alphasense.market_service import (
    AssessmentSummary,
    MarketError,
    MarketService,
    OverviewRefresh,
    ProviderStatus,
    StoredAssessment,
    WatchItem,
    get_market_service,
)

router = APIRouter(tags=["markets"])
Service = Annotated[MarketService, Depends(get_market_service)]

MESSAGES = {
    "SYMBOL_EMPTY": "Wpisz symbol lub nazwę aktywa.",
    "SYMBOL_INVALID": "Nieprawidłowy symbol.",
    "SYMBOL_NEEDS_SEARCH": "To nie wygląda na symbol — wybierz aktywo z wyników wyszukiwania.",
    "SYMBOL_NOT_SUPPORTED_BY_PROVIDER": "Wybrane źródło nie obsługuje tego aktywa.",
    "TIINGO_KEY_MISSING": "Brak klucza Tiingo (TIINGO_API_KEY w .env); wybierz inne źródło.",
    "MARKET_SYMBOL_NOT_FOUND": "Źródło nie zna tego symbolu.",
    "MARKET_NO_DATA": "Źródło nie zwróciło historii notowań dla tego symbolu.",
    "MARKET_HTTP_404": "Źródło nie zna tego symbolu.",
    "MARKET_HTTP_400": "Źródło odrzuciło zapytanie (nieznany symbol lub para).",
    "MARKET_HTTP_429": "Przekroczono limit zapytań dostawcy; spróbuj później.",
    "MARKET_NETWORK": "Brak połączenia ze źródłem danych.",
    "MARKET_RESPONSE_INVALID": "Odpowiedź źródła ma nieoczekiwany format.",
    "SEARCH_EMPTY": "Wpisz frazę do wyszukania.",
    "SEARCH_UNAVAILABLE": "Wyszukiwarka źródła jest niedostępna.",
    "WATCHLIST_FULL": "Lista obserwowanych ma już 30 pozycji.",
    "ASSESSMENT_NOT_FOUND": "Nie znaleziono zapisanej analizy.",
    "ASSESSMENT_INTEGRITY": "Zapisana analiza nie przeszła kontroli integralności.",
    "MARKET_INSUFFICIENT_HISTORY": "Za krótka historia notowań (min. 50 sesji i wystarczające pokrycie wskaźników) — ocena nie zostanie wystawiona.",
    "PROVIDER_QUOTA_EXHAUSTED": "Wyczerpano lokalny limit zapytań do źródła w bieżącym oknie.",
    "PROVIDER_QUOTA_WINDOW": "Okno limitu źródła wygasło — wymaga odnowienia w polityce.",
    "PROVIDER_TERMS_UNVERIFIED": "Przegląd warunków źródła wygasł — wymaga odnowienia.",
    "PROVIDER_PROVIDER_DISABLED": "Źródło jest wyłączone w polityce dostawców.",
}


def _fail(error: MarketError) -> HTTPException:
    return HTTPException(
        error.status,
        detail={
            "code": error.code,
            "message": MESSAGES.get(
                error.code, "Nie udało się wykonać analizy (" + error.code + ")."
            ),
        },
    )


class AnalyzeRequest(Contract):
    query: Annotated[str, Field(min_length=1, max_length=60)]
    provider: ProviderChoice = "auto"
    refresh: bool = False
    exact: bool = False  # query is already a symbol of ``provider`` (no aliases)


class SearchRequest(Contract):
    query: Annotated[str, Field(min_length=1, max_length=60)]


class WatchRequest(Contract):
    query: Annotated[str, Field(min_length=1, max_length=60)]
    provider: ProviderChoice = "auto"
    action: Literal["add", "remove"]
    exact: bool = False


class RefreshRequest(Contract):
    refresh_prices: bool = False


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"


@router.post("/v1/panel/market-analyses")
def analyze(body: AnalyzeRequest, service: Service, response: Response) -> StoredAssessment:
    _no_store(response)
    try:
        return service.analyze(body.query, body.provider, refresh=body.refresh, exact=body.exact)
    except MarketError as error:
        raise _fail(error) from None


@router.post("/v1/panel/market-search")
def search(body: SearchRequest, service: Service, response: Response) -> SearchResult:
    _no_store(response)
    try:
        return service.search(body.query)
    except MarketError as error:
        raise _fail(error) from None


@router.post("/v1/panel/watchlist")
def watch(body: WatchRequest, service: Service, response: Response) -> list[WatchItem]:
    _no_store(response)
    try:
        return service.watch(body.query, body.provider, body.action, exact=body.exact)
    except MarketError as error:
        raise _fail(error) from None


@router.post("/v1/panel/market-overview/refresh")
def refresh(body: RefreshRequest, service: Service, response: Response) -> OverviewRefresh:
    _no_store(response)
    return service.refresh_watchlist(refresh_prices=body.refresh_prices)


@router.get("/v1/markets/watchlist")
def watchlist(service: Service, response: Response) -> list[WatchItem]:
    _no_store(response)
    return service.watchlist()


@router.get("/v1/markets/assessments")
def assessments(
    service: Service,
    response: Response,
    symbol: Annotated[str | None, Query(max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[AssessmentSummary]:
    _no_store(response)
    return service.history(symbol, limit)


@router.get("/v1/markets/assessments/{assessment_id}")
def assessment(assessment_id: uuid.UUID, service: Service, response: Response) -> StoredAssessment:
    _no_store(response)
    try:
        return service.get(assessment_id)
    except MarketError as error:
        raise _fail(error) from None


@router.get("/v1/markets/providers")
def providers(service: Service, response: Response) -> list[ProviderStatus]:
    _no_store(response)
    try:
        return service.providers()
    except StoreUnavailable:
        raise
    except Exception:  # noqa: BLE001 - policy errors become a stable 503
        raise HTTPException(503, detail={"code": "POLICY_INVALID"}) from None


@router.get("/v1/markets/assessments/{assessment_id}/html", response_class=HTMLResponse)
def assessment_html(assessment_id: uuid.UUID, service: Service) -> HTMLResponse:
    try:
        stored = service.get(assessment_id)
    except MarketError as error:
        raise _fail(error) from None
    return HTMLResponse(
        render_html(stored),
        headers={
            "Content-Disposition": f'attachment; filename="analiza-{re.sub(r"[^A-Za-z0-9.=-]", "_", stored.assessment.asset.display_symbol)}-{assessment_id}.html"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:",
        },
    )


def _fmt(value: float | None, pct: bool = False) -> str:
    if value is None:
        return "brak danych"
    if pct:
        return f"{value * 100:+.2f}%".replace(".", ",")
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")


def _svg(a: MarketAssessment) -> str:
    points = [(i, v) for i, v in enumerate(a.chart.close) if v is not None]
    if len(points) < 2:
        return ""
    low = min(v for _, v in points)
    high = max(v for _, v in points)
    span = (high - low) or 1
    width, height = 720, 240
    count = max(len(a.chart.close) - 1, 1)

    def path(values: list[float | None]) -> str:
        parts: list[str] = []
        pen = "M"
        for index, value in enumerate(values):
            if value is None:
                pen = "M"
                continue
            x = index / count * width
            y = height - (value - low) / span * (height - 10) - 5
            parts.append(f"{pen}{x:.1f},{y:.1f}")
            pen = "L"
        return " ".join(parts)

    first, last = a.chart.dates[0].isoformat(), a.chart.dates[-1].isoformat()
    return (
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Cena zamknięcia od {first} do '
        f'{last} z średnimi 50 i 200 sesji" style="width:100%;max-width:720px;border:1px solid #ccd">'
        f'<path d="{path(a.chart.close)}" fill="none" stroke="#1d4e89" stroke-width="1.6"/>'
        f'<path d="{path(a.chart.sma50)}" fill="none" stroke="#c46a00" stroke-width="1"/>'
        f'<path d="{path(a.chart.sma200)}" fill="none" stroke="#6b6b6b" stroke-width="1" '
        'stroke-dasharray="4 3"/></svg>'
        f"<p><small>Niebieska: cena ({a.chart.price_basis}), pomarańczowa: SMA50, szara przerywana: "
        f"SMA200. Zakres {_fmt(low)}–{_fmt(high)} {html.escape(a.currency or '')}, {first} – {last}.</small></p>"
    )


def render_html(stored: StoredAssessment) -> str:
    a = stored.assessment
    e = html.escape
    rows = "".join(
        f"<tr><th>{e(c.label)}</th><td>{e(c.status)}</td><td>"
        f"{'' if c.score is None else f'{c.score:+.2f}'}</td><td>{c.weight}</td><td>{e(c.evidence)}</td></tr>"
        for c in a.components
    )
    levels = "".join(
        f"<tr><th>{e(level.label)}</th><td>{_fmt(level.value)}</td><td>{e(level.note)}</td></tr>"
        for level in a.levels
    )
    buckets = "".join(
        f"<tr><th>{e(b.stance)}</th><td>{b.observations}</td><td>{_fmt(b.mean_forward_return, True)}</td>"
        f"<td>{_fmt(b.share_positive, True) if b.share_positive is not None else 'brak'}</td></tr>"
        for b in a.historical_check.buckets
    )
    findings = "".join(f"<li><b>{e(f.kind)}:</b> {e(f.text)}</li>" for f in a.findings)
    limits = "".join(f"<li>{e(item)}</li>" for item in a.limitations)
    sources = "".join(
        f"<li>{e(url.split('?')[0])} <small>sha256 {e(digest)}</small></li>"
        for url, digest in zip(a.sources, a.source_sha256, strict=False)
    )
    return f"""<!DOCTYPE html><html lang="pl"><head><meta charset="utf-8">
<title>Analiza {e(a.asset.display_symbol)} — {a.data_cutoff.isoformat()}</title>
<style>body{{font:15px/1.5 system-ui,sans-serif;max-width:900px;margin:2rem auto;padding:0 1rem;color:#1c2b36}}
table{{border-collapse:collapse;width:100%;margin:1rem 0}}td,th{{border-bottom:1px solid #dde;padding:.4rem;text-align:left;vertical-align:top}}
.stance{{font-size:1.6rem;font-weight:700}}.note{{background:#f4f1e8;padding:.8rem;border-radius:6px}}</style></head><body>
<p>AlphaSense · raport rynkowy {e(a.methodology_version)} · {e(a.contract_version)}</p>
<h1>{e(a.name or a.asset.display_symbol)} ({e(a.asset.display_symbol)})</h1>
<p>Klasa: {e(a.asset_class)} · Rynek: {e(a.exchange or "n/d")} · Waluta: {e(a.currency or "n/d")} · Źródło: {e(a.asset.provider_id)}</p>
<p>Dane do: <b>{a.data_cutoff.isoformat()}</b> · wygenerowano {a.generated_at.isoformat()} · ostatnie zamknięcie {_fmt(a.last_close)}</p>
<p class="stance">Ocena badawcza: {e(a.stance)} ({a.score:+.1f}/100) · pewność {e(a.confidence)} · ryzyko {e(a.risk_level)}</p>
<p>Horyzont: {e(a.horizon)}</p>
{_svg(a)}
<h2>Ustalenia</h2><ul>{findings}</ul>
<h2>Składowe oceny</h2><table><tr><th>Składowa</th><th>Status</th><th>Wynik (−2…2)</th><th>Waga</th><th>Dowód</th></tr>{rows}</table>
<h2>Poziomy</h2><table>{levels}</table>
<h2>Sprawdzenie historyczne reguły ({a.historical_check.horizon_sessions} sesji naprzód)</h2>
<table><tr><th>Ocena</th><th>Obserwacje</th><th>Średni zwrot</th><th>Udział dodatnich</th></tr>{buckets}</table>
<p>Średnia wszystkich dni: {_fmt(a.historical_check.baseline_mean_forward_return, True)} ({a.historical_check.baseline_observations} obs.). {e(a.historical_check.note)}</p>
<h2>Źródła</h2><ul>{sources}</ul>
<h2>Ograniczenia</h2><ul>{limits}</ul>
<p class="note">{e(a.disclaimer)}</p>
<p><small>Identyfikator {stored.assessment_id} · suma kontrolna {a.checksum}</small></p>
</body></html>"""
