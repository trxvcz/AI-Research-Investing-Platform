# Analiza i rekomendacje rynkowe — dowolne aktywa

Sekcja **„Analiza i rekomendacje rynkowe”** na górze panelu (http://127.0.0.1:8082/panel/) pozwala wpisać dowolne aktywo i dostać deterministyczną ocenę badawczą z wykresami, poziomami cenowymi i sprawdzeniem reguły na historii. Lista obserwowanych tworzy ranking rekomendacji.

To wyłącznie research. Ocena jest regułowa i niespersonalizowana: nie jest poradą inwestycyjną, a aplikacja nie składa zleceń ani nie łączy się z brokerem.

## Jak używać

1. Uruchom `Otworz panel.cmd` (lub `Start-Panel.ps1`). Wymaga lokalnego PostgreSQL z migracją `0017_market_assessments`.
2. Wpisz symbol (`AAPL`, `PKN.WA`, `BTC`, `ETH-USD`, `EURPLN`, `GC=F`, `SPY`) lub nazwę (`złoto`, `ropa`, `bitcoin`, `Orlen`, `WIG20`). Kliknij **Analizuj**.
   - Jeśli tekst nie jest znanym symbolem, panel sam wyszukuje nazwę i pokazuje kandydatów do wyboru.
   - Pole „Źródło” pozwala wymusić dostawcę. W trybie `Automatycznie` routing jest stały: krypto → Binance; pary `XXX/PLN` i „złoto nbp” → NBP; zwykły ticker z USA → Tiingo, gdy jest klucz, w przeciwnym razie Yahoo; reszta → Yahoo.
   - Wybrany kandydat jest analizowany **dokładnie** jako symbol danego źródła (`exact`), bez aliasów: ticker `WTI` z wyszukiwarki to spółka W&T Offshore, a wpisane ręcznie „WTI” oznacza ropę WTI. Lista obserwowanych zapisuje dokładny symbol i dostawcę, więc odświeżenie nie zmieni instrumentu ani źródła.
   - Przy historii krótszej niż 50 sesji lub pokryciu składowych poniżej 40% ocena nie jest wystawiana (`MARKET_INSUFFICIENT_HISTORY`), zamiast powstawać z pojedynczego sygnału.
3. **Dodaj do obserwowanych**: aktywo trafia do rankingu (maks. 30 pozycji). Dodanie wymaga udanej analizy, więc nieznane symbole są odrzucane.
4. **Przelicz oceny** liczy ranking ponownie (ceny z cache, jeśli mają mniej niż 6 h). **Pobierz nowe ceny** wymusza nowe pobranie.
5. **Pobierz raport HTML/JSON**: samodzielny raport z wykresem SVG, składowymi, źródłami (URL + SHA256) i sumą kontrolną.

Opcjonalnie: dodaj `TIINGO_API_KEY=...` do `.env`, żeby akcje i ETF z USA szły przez Tiingo (ceny skorygowane, oficjalne API). Klucz jest czytany tylko po stronie serwera i nigdy nie trafia do panelu ani do raportu.

## Metodologia `market-signal-v1`

Wszystkie wskaźniki są przyczynowe, czyli liczone z danych do danego dnia. Braki pozostają brakami i nigdy nie są zerami. Progi ustalono z góry i nie optymalizowano ich na żadnym aktywie.

| Składowa | Waga | Reguła (wynik −2…+2) |
|---|---|---|
| Trend | 2 | znak(cena − SMA200) + znak(SMA50 − SMA200); przy < 200 sesjach tylko cena vs SMA50 |
| Momentum 12–1 mies. | 1,5 | > +10% → +2, > 0 → +1, < −10% → −2, < 0 → −1 (przy < 1 roku: zwrot 6 mies.) |
| Momentum 3 mies. | 1 | progi ±8% |
| MACD (12, 26, 9) | 1 | znak(histogram) + znak(linia MACD) |
| RSI 14 (Wilder) | 0,75 | ≥ 70 → −1 (wykupienie), ≤ 30 → +1, ≥ 50 → +0,5, inaczej −0,5 |
| Siła względna (6 mies.) | 1 | nadwyżka nad benchmarkiem: > 10% → +2, > 2% → +1, < −10% → −2, < −2% → −1 |
| Zmienność 60 sesji | 0,75 | > 60% → −1, > 30% → 0, inaczej +0,5 |
| Fundamenty SEC | 1,5 | tylko spółki z USA z zapisanym raportem SEC: marża netto, dynamika przychodów r/r, marża FCF |

- **Wynik** = Σ(wynik × waga) / (2 × Σ wag dostępnych składowych) × 100, w zakresie −100…+100. Ocena: ≥ +25 **pozytywna**, ≤ −25 **negatywna**, pomiędzy **neutralna**.
- Dla oceny neutralnej pewność jest ograniczona do „średniej”.
- **Pewność** jest jakościowa (wysoka/średnia/niska) i wynika z pokrycia danych oraz zgodności kierunku składowych. **Nie jest prawdopodobieństwem.**
- **Ryzyko**: zmienność 60 sesji oraz maksymalny spadek w ostatnim roku.
- **Benchmarki** są stałe: akcje i ETF w USD → SPY; GPW → ETFBW20TR.WA (przybliżenie WIG20); krypto → BTC; surowce i waluty → nie dotyczy.
- **Sprawdzenie na historii**: dla każdego dnia z co najmniej 200 sesjami historii reguła (tylko składowe techniczne) jest porównywana ze zwrotem w kolejnych 20 sesjach. Wynik pokazuje średni zwrot i udział dodatnich wyników w podziale na ocenę. To sprawdzenie w próbie, na nakładających się oknach i bez kosztów, więc nie jest testem OOS ani kalibracją.
- Ostatnia, niezamknięta sesja jest pomijana (dane EOD). Przy cenach skorygowanych wskaźniki liczone są na `adj_close`, a poziomy wsparcia, oporu i ATR na cenach nominalnych.

## Dane, integralność i cache

- `market_snapshots` przechowuje sparsowaną serię i jej SHA256. `market_snapshot_bodies` przechowuje dokładne bajty odpowiedzi, a constraint sprawdza `sha256(content)`. `market_assessments` przechowuje pełny wynik z sumą kontrolną. Te trzy tabele są niezmienne (triggery blokują UPDATE, DELETE i TRUNCATE).
- Odczyt z cache sprawdza SHA256 zapisanej serii; rekord, który nie przejdzie kontroli, nie zostanie użyty. Nieoczekiwany format odpowiedzi dostawcy daje stabilny kod `MARKET_RESPONSE_INVALID` (502), a nie błąd 500.
- Dla Tiingo wszystkie ceny (OHLC) są skorygowane, więc poziomy i ATR pozostają spójne po splitach. Dla Yahoo OHLC jest korygowane o splity, a wskaźniki liczone są na `adjclose`.
- `market_watchlist` to zwykła lista użytkownika, którą można edytować.
- Przed każdym pobraniem sprawdzany jest cache 6 h (ta sama para dostawca/symbol). Każdy GET przechodzi przez `FreeOnlyGateway`: przegląd warunków, trwały limit w PostgreSQL i brak fallbacku. Stan limitów widać w panelu: „Źródła danych, limity i warunki”.
- Dopuszczenie źródeł i ryzyka licencyjne: [MARKET_DATA_ADMISSION](sources/MARKET_DATA_ADMISSION.md).

## API

| Metoda | Ścieżka | Opis |
|---|---|---|
| POST | `/v1/panel/market-analyses` | `{query, provider?, refresh?}` → zapisana analiza (`StoredAssessment`) |
| POST | `/v1/panel/market-search` | `{query}` → kandydaci (aliasy PL/EN + wyszukiwarka Yahoo, cache 10 min) |
| POST | `/v1/panel/watchlist` | `{query, provider?, action: add\|remove}` → lista z ostatnimi ocenami |
| POST | `/v1/panel/market-overview/refresh` | `{refresh_prices?}` → przeliczenie całej listy |
| GET | `/v1/markets/watchlist`, `/v1/markets/assessments?symbol=` | ranking i historia ocen |
| GET | `/v1/markets/assessments/{id}` oraz `/html` | zapisana analiza (JSON lub raport HTML do pobrania) |
| GET | `/v1/markets/providers` | stan dostawców, limitów i ważności przeglądu |

Ścieżki POST są objęte granicą zapisu panelu: wymagają żądania same-origin z JSON i nagłówkiem `X-AlphaSense-Panel`.

## Ograniczenia

- Yahoo jest nieoficjalnym źródłem, a jego regulamin zakazuje automatycznego pobierania. Używane jest wyłącznie prywatnie, z decyzji właściciela, i może przestać działać bez ostrzeżenia.
- Brak danych intraday, dywidend jako osobnego składnika, wycen (P/E, DCF) dla spółek spoza SEC oraz fundamentów dla GPW, ETF-ów i surowców (jawnie „nie dotyczy”).
- Ocena nie była walidowana poza próbą (walk-forward/OOS) ani skalibrowana. Wyniki historyczne pokazane w panelu mają charakter ilustracyjny.
- Okno dopuszczenia źródeł wygasa 2027-01-12 i wymaga ręcznego odnowienia.

## Plan rozwoju — rozszerzone dane rynkowe

**Status: plan, nic z tej sekcji nie jest wdrożone.** Zadania są w [TASKS](../TASKS.md). Warunki źródeł opisano na podstawie wiedzy ogólnej z 2026-12-13 i nie zostały jeszcze sprawdzone. Przed pierwszym pobraniem każde źródło przechodzi przegląd regulaminu, hasha warunków, limitu i polityki danych, tak jak przy [dopuszczeniu obecnych źródeł](sources/MARKET_DATA_ADMISSION.md).

### Etap 1: z danych już pobieranych

| Informacja | Cel | Dane wejściowe |
|---|---|---|
| Beta, korelacja z benchmarkiem | Oddziela ryzyko rynkowe od specyficznego | Ceny aktywa i benchmarku |
| VaR/CVaR 95%, Sharpe, Sortino, czas wyjścia z drawdownu | Ryzyko w zrozumiałych liczbach | Szereg zwrotów |
| Średni obrót, trend wolumenu, OBV | Potwierdzenie ruchu, ostrzeżenie o płynności | Wolumen z migawek |
| P/E, P/S, EV/EBITDA, FCF yield, percentyl historyczny | Czy wyniki są już w cenie | Cena × akcje z SEC, raporty z archiwum (`available_at`) |
| Sezonowość miesięczna, korelacje listy | Kontekst i dywersyfikacja | Historia cen, zapisane migawki |
| Dywidendy i splity | Zdarzenia na wykresie, stopa dywidendy | Yahoo `events=div,split` |

### Etap 2: nowe darmowe źródła (wymagają dopuszczenia)

| Informacja | Dotyczy | Kandydat na źródło | Uwagi |
|---|---|---|---|
| Daty wyników (historyczne) | Spółki z USA | SEC EDGAR 10-Q/10-K/8-K | Host już dopuszczony; przyszłe daty zwykle płatne |
| Transakcje insiderów | Spółki z USA | SEC Form 4 | Klastry zakupów jako fakt, nie składowa v1 |
| Inwestorzy instytucjonalni | Spółki z USA | SEC 13F | Kwartalnie, opóźnienie do 45 dni, widoczne w UI |
| Short interest | Spółki z USA | FINRA | Dwa razy w miesiącu; regulamin do weryfikacji |
| Reżim makro | Wszystkie | FRED (klucz API) | Krzywa 10Y–2Y, stopy, spready, VIX, dolar |
| Makro PL i strefa euro | GPW, PLN, złoto | NBP, ECB Data Portal, GUS | NBP już dopuszczony |
| Pozycjonowanie | Surowce, waluty, indeksy | CFTC Commitments of Traders | Tygodniowo, publiczne |
| Funding rate, open interest | Krypto | Publiczne API Binance Futures | Osobny endpoint i dopuszczenie |

Nowe dane trafiają do oceny dopiero w nowej wersji metodologii (`market-signal-v2`) po walidacji poza próbą. Do tego czasu są pokazywane jako fakty i kontekst.

### Etap 3: opcjonalne lub płatne

Konsensus analityków i rewizje prognoz, zmienność implikowana, przyszłe daty wyników, fundamenty i komunikaty GPW (ESPI/EBI), a także newsy ze streszczeniem LLM wymagają decyzji właściciela o licencji i budżecie. Zgodnie z zasadą najtańszej metody LLM włącza się tylko po bramce jakości.

### Prezentacja

1. **Wkład składowych:** poziome słupki od zera, plusy w prawo i minusy w lewo, z etykietą wartości.
2. **Wycena vs historia:** wykres pociskowy, znacznik obecnej wartości na pasku zakresu 5 lat i podpis z percentylem.
3. **Zdarzenia na wykresie ceny:** znaczniki wyników, dywidend, splitów i transakcji insiderów, rozróżnione ikoną i tekstem, nie samym kolorem.
4. **Pasek reżimu makro** nad rankingiem: plakietki ze strzałką, słowem i datą danych.
5. **Kafelki ryzyka:** beta, VaR, maks. spadek, płynność, każdy z jednym zdaniem interpretacji.
6. **Heatmapa listy:** zwroty 1/3/12 mies. w rozbieżnej skali z szarym zerem oraz macierz korelacji, z widokiem tabeli.
7. **Świeżość danych:** źródło i data przy każdej sekcji, bo makro, 13F i COT mają różne opóźnienia.
8. **„Co zmieniłoby ocenę”:** deterministyczne progi, np. przecięcie SMA200 przy podanej cenie, bez porad.

Wykresy stosują te same zasady co obecne: jedna oś, legenda z etykietami na końcach serii, kursor z klawiaturą, tabela danych, zwalidowana paleta.

## Weryfikacja — 2026-12-13

- **Testy:** 1756 testów Python PASS z prawdziwym PostgreSQL (4 SKIP: 3 z braku lokalnych `pg_dump/psql` w PATH, 1 z braku symlinków na Windows). Panel: 114/114, Node: 9/9, build PASS. Ruff, format, mypy (strict), eksport schematów i kontrakt OpenAPI PASS.
- **Niezależny przegląd QA** (osobny agent) zgłosił 13 uwag. Poprawiono z testami regresyjnymi wszystkie HIGH/MEDIUM: dokładne symbole kandydatów, odmowę oceny przy zbyt małej ilości danych, stabilne kody błędów parsera, skorygowane OHLC Tiingo, sprawdzanie limitu listy przed zużyciem quota i stałego dostawcę przy odświeżaniu. Ponowny niezależny przegląd potwierdził poprawki; jego uwagi poprawiono z testami: odporne odświeżanie listy, ponowne dodanie przy pełnej liście, `&` w tickerach, próg danych liczony bez benchmarku. Poprawiono też LOW: tekst RSI, `repr` bez tokenu, pewność dla oceny neutralnej, regułę ETF, integralność cache, klucze osi i blokadę podwójnego kliknięcia.
- **Rzeczywisty odbiór** przez HTTP na lokalnej bazie (migracja 0017 po `pg_dump`) objął: AAPL (ze składnikiem SEC), MSFT, SPY, PKN.WA (benchmark ETF WIG20TR), GC=F, XAU-NBP, EURPLN (NBP), BTC i ETH (Binance), wyszukiwanie „Orlen” oraz ranking 9 pozycji. Zrzuty ekranu panelu sprawdzono na desktopie i w widoku mobilnym (390 px).
- Liczby z dostawców **nie** zostały ręcznie porównane z niezależnym źródłem (np. giełdą). To pozostaje zadaniem przed użyciem wyników poza prywatnym researchem.
