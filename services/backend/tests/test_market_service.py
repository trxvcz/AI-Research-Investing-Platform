"""Market service: cache-first, immutable storage, watchlist and API boundary."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from market_fixtures import RETRIEVED, closes, yahoo_chart
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from test_runs import database as database

from alphasense.db import StoreUnavailable
from alphasense.market_service import MarketError, MarketService, gateway_invoke
from alphasense.market_transport import MarketRequest, MarketResponse, MarketTransportError
from alphasense.panel_boundary import is_panel_write_path


class FakeProvider:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, provider_id: str, request: MarketRequest) -> MarketResponse:
        self.calls.append((provider_id, request.path))
        if "MISSING" in request.path:
            raise MarketTransportError("MARKET_HTTP_404")
        if "BROKEN" in request.path:
            return MarketResponse(request.url, b'{"chart":{"result":[{"meta":[]}]}}', RETRIEVED)
        drift = 0.002 if "SPY" not in request.path else 0.0005
        return yahoo_chart(closes(400, drift=drift))


def service(engine: Engine, fake: FakeProvider, now: datetime = RETRIEVED) -> MarketService:
    return MarketService(
        engine,
        fake,
        clock=lambda: now,
        fundamentals=lambda _symbol: (None, "brak raportu (test)"),
        tiingo_enabled=False,
    )


def test_non_postgresql_is_refused() -> None:
    engine = create_engine("sqlite://")
    try:
        with pytest.raises(StoreUnavailable):
            MarketService(engine)
    finally:
        engine.dispose()


def test_market_write_paths_are_guarded() -> None:
    for path in (
        "/v1/panel/market-analyses",
        "/v1/panel/market-search",
        "/v1/panel/watchlist",
        "/v1/panel/market-overview/refresh",
    ):
        assert is_panel_write_path(path)


def test_gateway_maps_denials_without_network(monkeypatch: pytest.MonkeyPatch) -> None:
    from alphasense import provider_policy
    from alphasense.provider_policy import ProviderDenied

    class Gateway:
        def invoke(self, *_args: object, **_kwargs: object) -> MarketResponse:
            raise ProviderDenied("QUOTA_EXHAUSTED")

    monkeypatch.setattr(provider_policy, "configured_gateway", lambda _adapters: Gateway())
    invoke = gateway_invoke()
    with pytest.raises(MarketError) as error:
        invoke("yahoo-chart-public-v1", MarketRequest("yahoo-chart-public-v1", "/x"))
    assert error.value.code == "PROVIDER_QUOTA_EXHAUSTED" and error.value.status == 503


@pytest.mark.postgres
def test_analysis_is_stored_immutable_and_cache_first(database: Engine) -> None:
    fake = FakeProvider()
    first = service(database, fake).analyze("AAPL")
    assert first.prices_from_cache is False
    assert first.assessment.benchmark_symbol == "SPY"
    assert first.benchmark_snapshot_id is not None
    assert len(fake.calls) == 2  # asset + benchmark
    second = service(database, fake).analyze("aapl")
    assert second.prices_from_cache is True and len(fake.calls) == 2
    assert second.snapshot_id == first.snapshot_id
    stored = service(database, fake).get(first.assessment_id)
    assert stored.assessment.checksum == first.assessment.checksum
    later = service(database, fake, RETRIEVED + timedelta(hours=7)).analyze("AAPL")
    assert later.prices_from_cache is False and len(fake.calls) == 4
    refreshed = service(database, fake).analyze("AAPL", refresh=True)
    assert refreshed.prices_from_cache is False
    history = service(database, fake).history("AAPL")
    assert len(history) == 4 and history[0].assessment_id == refreshed.assessment_id
    for statement in (
        "UPDATE market_assessments SET score=0",
        "DELETE FROM market_snapshots",
        "UPDATE market_snapshot_bodies SET url='x'",
    ):
        with pytest.raises(DBAPIError), database.begin() as connection:
            connection.execute(text(statement))


@pytest.mark.postgres
def test_watchlist_validates_ranks_and_refreshes(database: Engine) -> None:
    fake = FakeProvider()
    svc = service(database, fake)
    with pytest.raises(MarketError) as missing:
        svc.watch("MISSING", "auto", "add")
    assert missing.value.code == "MARKET_HTTP_404"
    assert svc.watchlist() == []
    svc.watch("AAPL", "auto", "add")
    items = svc.watch("SPY", "auto", "add")
    assert [i.display_symbol for i in items] == ["AAPL", "SPY"]  # ranked by score
    assert all(i.latest is not None for i in items)
    svc.watch("AAPL", "auto", "add")  # idempotent
    result = svc.refresh_watchlist()
    assert sorted(result.refreshed) == ["AAPL", "SPY"] and result.failed == {}
    assert [i.display_symbol for i in svc.watch("aapl", "auto", "remove")] == ["SPY"]


@pytest.mark.postgres
def test_api_roundtrip_and_html_export(database: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    from alphasense import market_api
    from alphasense.api import app as app_api
    from alphasense.panel_server import app

    fake = FakeProvider()
    app_api.dependency_overrides[market_api.get_market_service] = lambda: service(database, fake)
    try:
        client = TestClient(app, base_url="http://127.0.0.1")
        headers = {
            "Origin": "http://127.0.0.1",
            "X-AlphaSense-Panel": "1",
            "Content-Type": "application/json",
        }
        assert client.post("/v1/panel/market-analyses", json={"query": "AAPL"}).status_code == 403
        created = client.post("/v1/panel/market-analyses", json={"query": "AAPL"}, headers=headers)
        assert created.status_code == 200, created.text
        body = created.json()
        assert body["assessment"]["disclaimer"].startswith("Wyłącznie research")
        identifier = body["assessment_id"]
        read = client.get(f"/v1/markets/assessments/{identifier}")
        assert read.json()["assessment"]["checksum"] == body["assessment"]["checksum"]
        page = client.get(f"/v1/markets/assessments/{identifier}/html")
        assert (
            page.status_code == 200
            and "<svg" in page.text
            and "attachment" in page.headers["content-disposition"]
        )
        bad = client.post(
            "/v1/panel/market-analyses", json={"query": "Apple Inc akcje"}, headers=headers
        )
        assert bad.status_code == 422 and bad.json()["detail"]["code"] == "SYMBOL_NEEDS_SEARCH"
        unknown = client.post(
            "/v1/panel/market-analyses", json={"query": "MISSING"}, headers=headers
        )
        assert unknown.status_code == 404
        assert (
            client.get("/v1/markets/assessments/00000000-0000-4000-8000-000000000000").status_code
            == 404
        )
    finally:
        app_api.dependency_overrides.clear()


@pytest.mark.postgres
def test_malformed_payload_is_a_stable_error_and_cache_integrity_is_checked(
    database: Engine,
) -> None:
    fake = FakeProvider()
    svc = service(database, fake)
    with pytest.raises(MarketError) as broken:
        svc.analyze("BROKEN")
    assert (broken.value.code, broken.value.status) == ("MARKET_RESPONSE_INVALID", 502)
    first = svc.analyze("SPY")
    with database.begin() as connection:
        connection.execute(text("ALTER TABLE market_snapshots DISABLE TRIGGER USER"))
        connection.execute(text("UPDATE market_snapshots SET series_sha256=repeat('0',64)"))
        connection.execute(text("ALTER TABLE market_snapshots ENABLE TRIGGER USER"))
    again = svc.analyze("SPY")
    assert again.prices_from_cache is False and again.snapshot_id != first.snapshot_id


@pytest.mark.postgres
def test_watchlist_full_is_checked_before_spending_quota(
    database: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from alphasense import market_service

    monkeypatch.setattr(market_service, "WATCHLIST_LIMIT", 1)
    fake = FakeProvider()
    svc = service(database, fake)
    svc.watch("AAPL", "auto", "add")
    calls = len(fake.calls)
    with pytest.raises(MarketError) as full:
        svc.watch("SPY", "auto", "add")
    assert full.value.code == "WATCHLIST_FULL" and len(fake.calls) == calls


@pytest.mark.postgres
def test_watchlist_stores_exact_provider_symbol(database: Engine) -> None:
    fake = FakeProvider()
    svc = service(database, fake)
    items = svc.watch("złoto", "auto", "add")
    assert [(i.display_symbol, i.query, i.provider_choice) for i in items] == [
        ("GC=F", "GC=F", "yahoo")
    ]
    assert svc.refresh_watchlist().failed == {}


@pytest.mark.postgres
def test_refresh_survives_unexpected_error_and_full_list_allows_existing(
    database: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from alphasense import market_service

    monkeypatch.setattr(market_service, "WATCHLIST_LIMIT", 2)
    fake = FakeProvider()
    svc = service(database, fake)
    svc.watch("AAPL", "auto", "add")
    svc.watch("SPY", "auto", "add")
    assert [i.display_symbol for i in svc.watch("SPY", "yahoo", "add", exact=True)] != []
    original = svc.analyze

    def flaky(query: str, *args: object, **kwargs: object) -> object:
        if query == "AAPL":
            raise RuntimeError("boom")
        return original(query, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(svc, "analyze", flaky)
    result = svc.refresh_watchlist()
    assert result.failed == {"AAPL": "INTERNAL_ERROR"} and result.refreshed == ["SPY"]
