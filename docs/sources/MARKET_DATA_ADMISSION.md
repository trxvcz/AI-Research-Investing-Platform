# Dopuszczenie źródeł cen rynkowych — 2026-12-13

Zakres: pobieranie publicznych, dziennych notowań (EOD) dla analizy rynkowej `market-signal-v1`. Do każdego dostawcy wysyłany jest wyłącznie symbol instrumentu lub zakres dat (`data_policy: public_only`). Nie są wysyłane dokumenty, dane użytkownika ani sekrety, z wyjątkiem klucza Tiingo w nagłówku `Authorization`, który trafia tylko do Tiingo. Wszystkie wywołania przechodzą przez `FreeOnlyGateway`, czyli przegląd warunków, trwały limit PostgreSQL i brak płatnego fallbacku. Brak też automatycznego przełączania na innego dostawcę po błędzie.

Decyzję o źródłach podjął właściciel 2026-12-13, wybierając: **Yahoo (na własne ryzyko)** oraz **Tiingo + oficjalne źródła** (Binance, NBP), a także odnowienie SEC. Kopie pobranych stron warunków (dokładne bajty) leżą w ignorowanym katalogu `.local-postgres/provider-evidence/2026-12-13/`.

| provider_id | Zakres | Warunki (terms_url) | SHA256 zapisanych bajtów | Wnioski z przeglądu |
|---|---|---|---|---|
| `yahoo-chart-public-v1` | akcje, ETF, GPW (`.WA`), kontrakty surowcowe (`GC=F`…), indeksy, waluty, krypto; wyszukiwarka nazw | https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html | `d3586279…d25a` | **Regulamin zakazuje** „access or collect data … using any automated means … without our express, prior permission”. Endpoint jest nieoficjalny, bez SLA. Właściciel świadomie zaakceptował to ryzyko wyłącznie do prywatnego, niekomercyjnego użytku lokalnego. Nie wolno redystrybuować danych ani publikować raportów z tymi danymi bez osobnej zgody Yahoo. |
| `tiingo-eod-v1` | akcje i ETF z USA, ceny skorygowane | https://www.tiingo.com/about/pricing | `945aba49…28eb` | Darmowy plan wymaga klucza konta. Strona cennika i warunków renderuje się w JS; z pobranych bajtów nie dało się odczytać limitów, a `/terms` zwraca 403. **Limity planu darmowego i licencja „personal use” nie zostały potwierdzone tekstem źródłowym**: przed użyciem właściciel powinien je sprawdzić na swoim koncie. Adapter jest nieaktywny bez `TIINGO_API_KEY`. |
| `binance-market-data-v1` | kryptowaluty (pary USDT), `data-api.binance.vision` | https://raw.githubusercontent.com/binance/binance-spot-api-docs/master/faqs/market_data_only.md | `b4aa5cc3…7997` | Oficjalna dokumentacja wskazuje domenę „market data only”, bez uwierzytelnienia i klucza, z endpointem `/api/v3/klines`. Strona Terms of Use Binance blokuje automatyczny odczyt (HTTP 202 bez treści), więc jej treść nie została przejrzana. |
| `nbp-api-v1` | kursy średnie (tabela A) i cena złota w PLN | https://api.nbp.pl/en.html | `57b5c30f…3f7e` | Publiczne Web API NBP (JSON/XML) z limitem 367 dni na zapytanie, więc adapter pobiera dwie kolejne części. |

Pełne hashe są zapisane w `config/provider-policy.json`.

## Limity aplikacji

Każdy dostawca ma okno `2026-12-13T00:00Z – 2027-01-12T00:00Z` z limitem 3000 prób. Przegląd jest ważny do `2027-01-12T13:10Z`. Po tej dacie bramka blokuje nowe pobrania (`PROVIDER_TERMS_UNVERIFIED` / `PROVIDER_QUOTA_WINDOW`), a zapisane analizy pozostają czytelne. Odnowienie wymaga ponownego pobrania warunków, nowego hasha i nowego, niepokrywającego się okna. Nie ma automatycznego odnawiania.

Limity są wewnętrznym ograniczeniem aplikacji, a nie deklaracją limitów dostawcy. Cache 6 h (`market_snapshots`) ogranicza liczbę zapytań: ponowna analiza tego samego symbolu w tym czasie nie wywołuje sieci.

## Odnowienie SEC EDGAR

`sec-edgar-public-v1`: ponownie pobrano https://www.sec.gov/about/privacy-information z identyfikowanym User-Agent (92711 bajtów, SHA256 `b09dfaa3…dfcb`). Hash różni się od poprzedniego, bo strona się zmieniła. Pole i zakres pilota pozostają bez zmian. Zamiast okien dziennych po 20 prób ustawiono jedno 30-dniowe okno z limitem 600 prób. To średnio tyle samo na dzień, ale bez twardego limitu dziennego. Limit SEC (10 zapytań/s) i pacing adaptera pozostają bez zmian.

## Czego to dopuszczenie nie obejmuje

Nie obejmuje danych intraday, redystrybucji, publikacji, użytku komercyjnego ani zakupu planów płatnych. Nie obejmuje też danych point-in-time do backtestów uniwersum (brak historii składu indeksów i delistingów). Indeksy GPW w Yahoo nie mają historii, więc WIG20/mWIG40 są przybliżane jawnie oznaczonymi ETF-ami Beta (`ETFBW20TR.WA`, `ETFBM40TR.WA`).
