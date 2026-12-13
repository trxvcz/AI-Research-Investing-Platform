import {useEffect, useId, useRef, useState} from 'react';
import type {KeyboardEvent, PointerEvent} from 'react';
import type {components} from './schema';
import {
  apiError, formatNumber, formatPercent, formatScore, isStale, kindLabels, lastFinite, linePath,
  nearestIndex, normalizeQuery, tickDigits, providerLabels, spreadLabels, stanceMeta, yScale,
} from './market-state';
import type {Stance} from './market-state';

type Model = components['schemas'];
type Stored = Model['StoredAssessment'];
type Assessment = Model['MarketAssessment'];
type WatchItem = Model['WatchItem'];
type Candidate = Model['SearchCandidate'];
type Provider = 'auto' | 'yahoo' | 'tiingo' | 'binance' | 'nbp';

const QUICK = ['AAPL', 'PKN.WA', 'złoto', 'BTC', 'EURPLN', 'SPY'];
function Summary({items}: {items?: WatchItem[]}) {
  if (!items?.length) return null;
  const count = (st: string) => items.filter(i => i.latest?.stance === st).length;
  const best = items.find(i => i.latest);
  const tiles: [string, string | number, string, string][] = [
    ['Obserwowane', items.length, 'aktywów na liście', ''],
    ['Pozytywne', count('pozytywna'), 'ocena ≥ +25', 'tile-good'],
    ['Neutralne', count('neutralna'), 'od −25 do +25', ''],
    ['Negatywne', count('negatywna'), 'ocena ≤ −25', 'tile-bad'],
  ];
  return <div className="summary" role="group" aria-label="Podsumowanie listy obserwowanych">
    {tiles.map(([label, value, note, tone]) => <div key={label} className={'tile ' + tone}><small>{label}</small><strong>{value}</strong><span>{note}</span></div>)}
    {best?.latest && <div className="tile"><small>Najwyżej w rankingu</small><strong>{best.display_symbol}</strong><span>{formatScore(best.latest.score)} · {best.latest.stance}</span></div>}
  </div>;
}
const providerOf = (stored: Stored): Provider => (({'yahoo-chart-public-v1': 'yahoo', 'tiingo-eod-v1': 'tiingo', 'binance-market-data-v1': 'binance', 'nbp-api-v1': 'nbp'} as Record<string, Provider>)[stored.assessment.asset.provider_id] ?? 'auto');
const NOT_FOUND = new Set(['MARKET_HTTP_404', 'MARKET_SYMBOL_NOT_FOUND', 'MARKET_NO_DATA', 'MARKET_HTTP_400']);
const HEADERS = {'Content-Type': 'application/json', 'X-AlphaSense-Panel': '1'};
async function post<T>(url: string, body: unknown, fallback: string): Promise<T> {
  let response: Response;
  try { response = await fetch(url, {method: 'POST', headers: HEADERS, body: JSON.stringify(body), cache: 'no-store'}); }
  catch { throw new Error('Nie można połączyć się z lokalnym API.'); }
  if (!response.ok) throw await apiError(response, fallback);
  return await response.json() as T;
}
async function get<T>(url: string, fallback: string): Promise<T> {
  let response: Response;
  try { response = await fetch(url, {cache: 'no-store', headers: {Accept: 'application/json'}}); }
  catch { throw new Error('Nie można połączyć się z lokalnym API.'); }
  if (!response.ok) throw await apiError(response, fallback);
  return await response.json() as T;
}
const date = (value: string) => new Intl.DateTimeFormat('pl-PL', {dateStyle: 'medium', timeZone: 'UTC'}).format(new Date(value + (value.length === 10 ? 'T00:00:00Z' : '')));

function StanceBadge({stance, score}: {stance: Stance; score?: number}) {
  const meta = stanceMeta[stance];
  return <span className={'stance stance-' + meta.tone}><span aria-hidden="true">{meta.icon}</span> {meta.label}{score !== undefined && <> · {formatScore(score)}</>}</span>;
}

export function Markets() {
  const [query, setQuery] = useState('');
  const [provider, setProvider] = useState<Provider>('auto');
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [candidates, setCandidates] = useState<Candidate[]>();
  const [current, setCurrent] = useState<Stored>();
  const [watch, setWatch] = useState<WatchItem[]>();
  const [watchError, setWatchError] = useState('');
  const [refreshNote, setRefreshNote] = useState('');

  const loadWatch = async () => {
    try { setWatch(await get<WatchItem[]>('/v1/markets/watchlist', 'Nie udało się wczytać listy.')); setWatchError(''); }
    catch (e) { setWatchError((e as Error).message); }
  };
  useEffect(() => { void loadWatch(); }, []);

  async function run<T>(label: string, task: () => Promise<T>): Promise<T | undefined> {
    setBusy(label); setError('');
    try { return await task(); }
    catch (e) { setError((e as Error).message); return undefined; }
    finally { setBusy(''); }
  }
  const analyze = (text: string, choice: Provider = provider, refresh = false, exact = false) => run('Analizuję ' + text + '…', async () => {
    try {
      const result = await post<Stored>('/v1/panel/market-analyses', {query: text, provider: choice, refresh, exact}, 'Analiza nie powiodła się.');
      setCurrent(result); setCandidates(undefined); void loadWatch(); window.scrollTo({top: 0});
    } catch (e) {
      const code = (e as Error & {code?: string}).code ?? '';
      if (!exact && (code === 'SYMBOL_NEEDS_SEARCH' || NOT_FOUND.has(code))) {
        await search(text, false);
        if (code !== 'SYMBOL_NEEDS_SEARCH') setError('„' + text + '” nie jest symbolem znanym źródłu — wybierz aktywo z wyników wyszukiwania poniżej.');
        return;
      }
      throw e;
    }
  });
  const search = async (text: string, wrap = true) => {
    const task = async () => {
      const result = await post<Model['SearchResult']>('/v1/panel/market-search', {query: text}, 'Wyszukiwanie nie powiodło się.');
      setCandidates(result.candidates);
    };
    return wrap ? run('Szukam…', task) : task();
  };
  const changeWatch = (text: string, action: 'add' | 'remove', choice: Provider = 'auto', exact = false) => run(action === 'add' ? 'Dodaję do listy…' : 'Usuwam…', async () => {
    setWatch(await post<WatchItem[]>('/v1/panel/watchlist', {query: text, provider: choice, action, exact}, 'Nie udało się zmienić listy.'));
  });
  const refreshAll = (prices: boolean) => run(prices ? 'Pobieram nowe ceny dla listy…' : 'Przeliczam oceny…', async () => {
    const result = await post<Model['OverviewRefresh']>('/v1/panel/market-overview/refresh', {refresh_prices: prices}, 'Odświeżenie nie powiodło się.');
    setWatch(result.items);
    const failed = Object.entries(result.failed);
    setRefreshNote('Odświeżono ' + result.refreshed.length + (failed.length ? '; błędy: ' + failed.map(([s, c]) => s + ' (' + c + ')').join(', ') : '') + '.');
  });
  const openStored = (id: string) => run('Wczytuję analizę…', async () => { window.scrollTo({top: 0}); setCurrent(await get<Stored>('/v1/markets/assessments/' + encodeURIComponent(id), 'Nie znaleziono analizy.')); });

  const onWatch = current ? watch?.some(w => w.display_symbol === current.assessment.asset.display_symbol) : false;
  return <section className="markets" aria-labelledby="markets-title">
    <div className="page-head">
      <p className="eyebrow">RYNKI · DOWOLNE AKTYWA</p>
      <h1 id="markets-title">Analiza i rekomendacje rynkowe</h1>
      <p className="intro">Wpisz symbol lub nazwę aktywa. Ocena jest deterministyczna (reguła market-signal-v1): trend, momentum, MACD, RSI, siła względna, zmienność, a dla spółek z USA także fundamenty SEC.</p>
    </div>
    <form className="search-card" role="search" onSubmit={e => { e.preventDefault(); const text = normalizeQuery(query); if (text) void analyze(text); }}>
      <label htmlFor="market-query">Jakie aktywo przeanalizować?</label>
      <div className="market-row">
        <input id="market-query" type="search" maxLength={60} value={query} onChange={e => setQuery(e.target.value)} placeholder="np. AAPL, złoto, bitcoin, PKN.WA, EURPLN" autoComplete="off"/>
        <button className="primary" disabled={!!busy || !normalizeQuery(query)}>Analizuj</button>
        <button type="button" className="secondary" disabled={!!busy || !normalizeQuery(query)} onClick={() => void search(normalizeQuery(query))}>Szukaj po nazwie</button>
      </div>
      <div className="quick">
        <span>Szybki wybór:</span>
        {QUICK.map(q => <button key={q} type="button" className="chip" disabled={!!busy} onClick={() => { setQuery(q); void analyze(q); }}>{q}</button>)}
        <label className="provider-select"><span>Źródło:</span>
          <select value={provider} onChange={e => setProvider(e.target.value as Provider)}>
            {Object.entries(providerLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label>
      </div>
    </form>
    {busy && <p role="status" className="busy"><span className="spinner" aria-hidden="true"/>{busy}</p>}
    {error && <p role="alert" className="market-error">{error}</p>}
    {candidates && <div className="candidates" role="region" aria-label="Wyniki wyszukiwania">
      <div className="candidates-head"><b>Wyniki wyszukiwania</b><button type="button" className="link" onClick={() => setCandidates(undefined)}>Ukryj</button></div>
      {candidates.length === 0 ? <p>Brak wyników. Spróbuj symbolu giełdowego.</p> : candidates.map(c =>
        <button key={c.symbol} type="button" disabled={!!busy} onClick={() => { setQuery(c.symbol); void analyze(c.symbol, c.provider_hint as Provider, false, true); }}>
          <b>{c.symbol}</b> <span>{c.name ?? ''}</span> <small>{c.asset_class}{c.exchange ? ' · ' + c.exchange : ''}</small>
        </button>)}
    </div>}

    {current ? <>
      <div className="crumbs"><button type="button" className="link" onClick={() => { setCurrent(undefined); window.scrollTo({top: 0}); }}>← Ranking obserwowanych</button><span aria-hidden="true">/</span><span>{current.assessment.asset.display_symbol}</span></div>
      <AssessmentView key={current.assessment_id} stored={current} onWatch={!!onWatch} busy={!!busy}
      onAddWatch={() => void changeWatch(current.assessment.asset.display_symbol, 'add', providerOf(current), true)}
      onRefresh={() => void analyze(current.assessment.asset.display_symbol, providerOf(current), true, true)}/>
    </> : <>
      <Summary items={watch}/>
      <Overview items={watch} error={watchError} busy={!!busy} note={refreshNote} onOpen={item => item.latest ? void openStored(item.latest.assessment_id) : void analyze(item.query, item.provider_choice as Provider, false, item.provider_choice !== 'auto')} onRemove={s => void changeWatch(s, 'remove')} onRefresh={p => void refreshAll(p)}/>
      <ProviderStatus/>
    </>}
  </section>;
}

function Overview({items, error, busy, note, onOpen, onRemove, onRefresh}: {items?: WatchItem[]; error: string; busy: boolean; note: string; onOpen: (i: WatchItem) => void; onRemove: (s: string) => void; onRefresh: (prices: boolean) => void}) {
  return <div className="overview">
    <div className="title"><h2>Rekomendacje — lista obserwowanych</h2>
      <button type="button" disabled={busy || !items?.length} onClick={() => onRefresh(false)}>Przelicz oceny</button>
      <button type="button" className="secondary" disabled={busy || !items?.length} onClick={() => onRefresh(true)}>Pobierz nowe ceny</button></div>
    {note && <p role="status" className="hint">{note}</p>}
    {error && <p role="alert">{error}</p>}
    {!items ? !error && <p role="status">Wczytywanie…</p> : items.length === 0 ? <p>Lista jest pusta. Przeanalizuj aktywo i kliknij „Dodaj do obserwowanych”.</p> :
      <div className="task-table"><table>
        <caption className="sr-only">Aktywa uszeregowane od najwyższej oceny badawczej</caption>
        <thead><tr><th scope="col">Aktywo</th><th scope="col">Ocena</th><th scope="col">Pewność</th><th scope="col">Ryzyko</th><th scope="col">1 mies.</th><th scope="col">3 mies.</th><th scope="col">12 mies.</th><th scope="col">Dane do</th><th scope="col"><span className="sr-only">Akcje</span></th></tr></thead>
        <tbody>{items.map(item => { const l = item.latest; return <tr key={item.display_symbol}>
          <th scope="row"><b>{item.display_symbol}</b><small>{l?.name ?? item.query}</small></th>
          <td>{l ? <StanceBadge stance={l.stance as Stance} score={l.score}/> : 'brak oceny'}</td>
          <td>{l?.confidence ?? '—'}</td><td>{l?.risk_level ?? '—'}</td>
          <td className="num">{formatPercent(l?.return_1m)}</td><td className="num">{formatPercent(l?.return_3m)}</td><td className="num">{formatPercent(l?.return_12m)}</td>
          <td>{l ? <>{date(l.data_cutoff)}{isStale(l.data_cutoff) && <small className="warn">⚠ dane nieaktualne</small>}</> : '—'}</td>
          <td><button type="button" onClick={() => onOpen(item)}>Otwórz</button> <button type="button" className="secondary" aria-label={'Usuń ' + item.display_symbol} onClick={() => onRemove(item.display_symbol)}>Usuń</button></td>
        </tr>; })}</tbody></table></div>}
  </div>;
}

function AssessmentView({stored, onWatch, busy, onAddWatch, onRefresh}: {stored: Stored; onWatch: boolean; busy: boolean; onAddWatch: () => void; onRefresh: () => void}) {
  const a: Assessment = stored.assessment;
  const c = a.chart;
  const id = stored.assessment_id;
  return <article className="assessment" aria-labelledby="assessment-title">
    <p className="eyebrow">{a.asset_class.toUpperCase()} · {a.exchange ?? 'rynek n/d'} · {a.currency ?? ''} · źródło {a.asset.provider_id}</p>
    <h2 id="assessment-title" className="company">{a.name ?? a.asset.display_symbol} <small className="symbol">{a.asset.display_symbol}</small></h2>
    <div className="hero">
      <div><small>Ocena badawcza</small><StanceBadge stance={a.stance as Stance}/><strong className="hero-score">{formatScore(a.score)}<span>/100</span></strong></div>
      <div><small>Pewność</small><strong>{a.confidence}</strong><span>pokrycie {formatPercent(a.coverage, false)}{a.agreement != null && ', zgodność ' + formatPercent(a.agreement, false)}</span></div>
      <div><small>Ryzyko</small><strong>{a.risk_level}</strong><span>zmienność {formatPercent(a.metrics.volatility_60d, false)}</span></div>
      <div><small>Ostatnie zamknięcie</small><strong>{formatNumber(a.last_close)}</strong><span>{date(a.data_cutoff)} · {a.bars_used} sesji</span></div>
    </div>
    <p className="hint">Horyzont: {a.horizon}. {stored.prices_from_cache ? 'Ceny z lokalnej kopii (do 6 h), bez nowego zapytania.' : 'Ceny pobrane teraz i zapisane jako niezmienna migawka.'}</p>
    <div className="actions">
      {!onWatch && <button type="button" disabled={busy} onClick={onAddWatch}>Dodaj do obserwowanych</button>}
      <button type="button" className="secondary" disabled={busy} onClick={onRefresh}>Pobierz nowe ceny</button>
      <a download href={'/v1/markets/assessments/' + id + '/html'}>Pobierz raport HTML</a>
      <a download={'analiza-' + a.asset.display_symbol + '.json'} href={'/v1/markets/assessments/' + id}>Pobierz JSON</a>
    </div>
    <p className="disclaimer">{a.disclaimer}</p>

    <h3>Ustalenia</h3>
    <ul className="findings">{a.findings.map((f, i) => <li key={i}><span className={'kind kind-' + f.kind}>{kindLabels[f.kind] ?? f.kind}</span> {f.text}</li>)}</ul>

    <h3>Cena i średnie</h3>
    <LineChart title="Cena i średnie kroczące" dates={c.dates} unit={a.currency ?? ''} digits={2}
      series={[{label: 'Cena', values: c.close, color: 'var(--series-1)'}, {label: 'SMA50', values: c.sma50, color: 'var(--series-2)'}, {label: 'SMA200', values: c.sma200, color: 'var(--series-3)', dash: '5 4'}]}
      note={c.price_basis === 'adjusted_close' ? 'Ceny skorygowane o dywidendy i splity.' : 'Ceny zamknięcia.'}/>
    <div className="chart-grid">
      <LineChart title="RSI 14" dates={c.dates} digits={1} height={200} width={380} domain={[0, 100]} references={[{value: 70, label: '70 wykupienie'}, {value: 30, label: '30 wyprzedanie'}]}
        series={[{label: 'RSI', values: c.rsi14, color: 'var(--series-1)'}]}/>
      <LineChart title="Spadek od szczytu" dates={c.dates} digits={1} height={200} width={380} percent references={[{value: 0, label: 'szczyt'}]}
        series={[{label: 'Spadek', values: c.drawdown, color: 'var(--series-1)'}]}/>
      {c.benchmark_relative && <LineChart title={'Siła względna vs ' + a.benchmark_symbol} dates={c.dates} digits={3} height={200} width={380} references={[{value: 1, label: 'równo z benchmarkiem'}]}
        series={[{label: 'Relacja (start = 1)', values: c.benchmark_relative, color: 'var(--series-1)'}]}/>}
      <LineChart title="Histogram MACD" dates={c.dates} digits={4} height={200} width={380} references={[{value: 0, label: '0'}]}
        series={[{label: 'Histogram', values: c.macd_histogram, color: 'var(--series-1)'}]}/>
    </div>

    <h3>Składowe oceny</h3>
    <div className="task-table"><table>
      <thead><tr><th scope="col">Składowa</th><th scope="col">Wynik (−2…+2)</th><th scope="col">Waga</th><th scope="col">Dowód</th></tr></thead>
      <tbody>{a.components.map(comp => <tr key={comp.key}>
        <th scope="row">{comp.label}</th>
        <td>{comp.status === 'available' && comp.score != null ? <ScoreBar score={comp.score}/> : <span className="muted">{comp.status === 'missing' ? 'brak danych' : 'nie dotyczy'}</span>}</td>
        <td className="num">{comp.weight}</td><td>{comp.evidence}</td></tr>)}</tbody></table></div>

    <h3>Poziomy cenowe</h3>
    <div className="cards">{a.levels.map(l => <div className="card" key={l.key}><small>{l.label}</small><strong>{formatNumber(l.value)}</strong><p>{l.note}</p></div>)}</div>

    <h3>Sprawdzenie reguły na historii ({a.historical_check.horizon_sessions} sesji naprzód)</h3>
    {a.historical_check.status !== 'available' ? <p>{a.historical_check.note}</p> : <>
      <div className="task-table"><table><thead><tr><th scope="col">Ocena w danym dniu</th><th scope="col">Dni</th><th scope="col">Średni zwrot po 20 sesjach</th><th scope="col">Udział dodatnich</th></tr></thead>
        <tbody>{a.historical_check.buckets.map(b => <tr key={b.stance}><th scope="row"><StanceBadge stance={b.stance as Stance}/></th><td className="num">{b.observations}</td><td className="num">{formatPercent(b.mean_forward_return)}</td><td className="num">{formatPercent(b.share_positive, false)}</td></tr>)}
          <tr><th scope="row">Wszystkie dni</th><td className="num">{a.historical_check.baseline_observations}</td><td className="num">{formatPercent(a.historical_check.baseline_mean_forward_return)}</td><td/></tr></tbody></table></div>
      <p className="hint">{a.historical_check.note}</p></>}

    <details><summary>Źródła i integralność</summary><ul>{a.sources.map((s, i) => <li key={i}><code>{s.split('?')[0]}</code><small>sha256 {a.source_sha256[i]}</small></li>)}</ul>
      <p><small>Analiza {id} · migawka cen {stored.snapshot_id} · suma kontrolna {a.checksum} · metodologia {a.methodology_version}</small></p></details>
    <details><summary>Ograniczenia</summary><ul>{a.limitations.map((l, i) => <li key={i}>{l}</li>)}</ul></details>
  </article>;
}

function ScoreBar({score}: {score: number}) {
  const width = Math.abs(score) / 2 * 50;
  return <span className="scorebar" role="img" aria-label={'wynik ' + formatScore(score)}>
    <span className="scorebar-track"><span className={score >= 0 ? 'pos' : 'neg'} style={score >= 0 ? {left: '50%', width: width + '%'} : {left: (50 - width) + '%', width: width + '%'}}/></span>
    <span className="num">{formatScore(score)}</span></span>;
}

type Series = {label: string; values: (number | null)[]; color: string; dash?: string};
function LineChart({title, dates, series, unit = '', digits = 2, height = 260, width: preferred = 720, domain, references = [], percent = false, note}: {title: string; dates: string[]; series: Series[]; unit?: string; digits?: number; height?: number; width?: number; domain?: [number, number]; references?: {value: number; label: string}[]; percent?: boolean; note?: string}) {
  const [hover, setHover] = useState<number>();
  const svg = useRef<SVGSVGElement>(null);
  const figure = useRef<HTMLElement>(null);
  const [measured, setMeasured] = useState<number>();
  useEffect(() => {
    const node = figure.current;
    if (!node || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(([entry]) => setMeasured(Math.round(entry.contentRect.width)));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  // Match the viewBox to the rendered width so axis text keeps its size on every screen.
  const width = Math.max(300, Math.min(1100, measured ?? preferred));
  const tableId = useId();
  const left = width < 500 ? 48 : 56, right = series.length > 1 ? 74 : 16, top = 12, bottom = height - 24;
  const plotWidth = width - left - right;
  const scale = yScale(series.map(s => s.values), top, bottom, [...(domain ?? []), ...references.map(r => r.value)]);
  if (!scale || dates.length < 2) return <p>{title}: brak danych do wykresu.</p>;
  const x = (i: number) => left + (i / (dates.length - 1)) * plotWidth;
  const fmt = (v: number | null | undefined) => percent ? formatPercent(v) : formatNumber(v, digits);
  const ends = series.map(s => lastFinite(s.values));
  const labelY = spreadLabels(ends.map(e => e ? scale.y(e.value) : top), 13, top + 4, bottom);
  const move = (event: PointerEvent<SVGSVGElement>) => {
    const box = svg.current?.getBoundingClientRect();
    if (!box) return;
    setHover(nearestIndex((event.clientX - box.left) / box.width * width, left, plotWidth, dates.length));
  };
  const key = (event: KeyboardEvent<SVGSVGElement>) => {
    const step = event.shiftKey ? 20 : 1;
    if (event.key === 'ArrowLeft') { setHover(h => Math.max(0, (h ?? dates.length - 1) - step)); event.preventDefault(); }
    else if (event.key === 'ArrowRight') { setHover(h => Math.min(dates.length - 1, (h ?? dates.length - 1) + step)); event.preventDefault(); }
    else if (event.key === 'Escape') setHover(undefined);
  };
  const tip = hover ?? null;
  const tipX = tip === null ? 0 : x(tip);
  const xTicks = [...new Set([0, Math.floor((dates.length - 1) / 2), dates.length - 1])];
  return <figure className="chart" ref={figure}>
    <figcaption><b>{title}</b>{series.length > 1 && <span className="legend">{series.map(s => <span key={s.label}><svg width="18" height="8" aria-hidden="true"><line x1="0" y1="4" x2="18" y2="4" stroke={s.color} strokeWidth="2" strokeDasharray={s.dash}/></svg>{s.label}</span>)}</span>}</figcaption>
    <svg ref={svg} viewBox={`0 0 ${width} ${height}`} role="img" tabIndex={0} aria-describedby={tableId}
      aria-label={`${title}, ${dates[0]} – ${dates[dates.length - 1]}. Strzałki przesuwają kursor, Shift przyspiesza.`}
      onPointerMove={move} onPointerLeave={() => setHover(undefined)} onKeyDown={key} onBlur={() => setHover(undefined)}>
      {scale.ticks.map(t => <g key={t}><line className="grid" x1={left} x2={width - right} y1={scale.y(t)} y2={scale.y(t)}/><text className="axis" x={left - 6} y={scale.y(t) + 4} textAnchor="end">{percent ? formatPercent(t, t !== 0) : formatNumber(t, tickDigits(scale.ticks))}</text></g>)}
      {references.map(r => <g key={r.label}><line className="reference" x1={left} x2={width - right} y1={scale.y(r.value)} y2={scale.y(r.value)}/><text className="axis ref-label" x={width - right - 4} y={scale.y(r.value) - 4} textAnchor="end">{r.label}</text></g>)}
      {xTicks.map(i => <text key={i} className="axis" x={x(i)} y={height - 6} textAnchor={i === 0 ? 'start' : i === dates.length - 1 ? 'end' : 'middle'}>{date(dates[i])}</text>)}
      {series.map(s => <path key={s.label} d={linePath(s.values, x, scale.y)} fill="none" stroke={s.color} strokeWidth="2" strokeDasharray={s.dash} strokeLinejoin="round" strokeLinecap="round"/>)}
      {series.length > 1 && ends.map((e, k) => e && <text key={series[k].label} className="end-label" x={x(e.index) + 6} y={labelY[k] + 4}>{series[k].label}</text>)}
      {tip !== null && <g className="crosshair"><line x1={tipX} x2={tipX} y1={top} y2={bottom}/>
        {series.map(s => { const v = s.values[tip]; return v === null || v === undefined ? null : <circle key={s.label} cx={tipX} cy={scale.y(v)} r="4" fill={s.color} stroke="var(--surface-1)" strokeWidth="2"/>; })}</g>}
    </svg>
    {tip !== null && <div className="tooltip" role="status" style={{left: `clamp(0px, calc(${(tipX / width) * 100}% - 90px), calc(100% - 180px))`}}>
      <b>{date(dates[tip])}</b>{series.map(s => <span key={s.label}><i style={{background: s.color}} aria-hidden="true"/>{s.label}: {fmt(s.values[tip])} {percent ? '' : unit}</span>)}</div>}
    {note && <small className="hint">{note}</small>}
    <details><summary>Dane wykresu (tabela)</summary><div className="task-table"><table id={tableId}>
      <thead><tr><th scope="col">Data</th>{series.map(s => <th scope="col" key={s.label}>{s.label}</th>)}</tr></thead>
      <tbody>{dates.slice(-30).reverse().map((d, k) => { const i = dates.length - 1 - k; return <tr key={d}><th scope="row">{d}</th>{series.map(s => <td className="num" key={s.label}>{fmt(s.values[i])}</td>)}</tr>; })}</tbody></table>
      <small>Ostatnie 30 sesji; pełne dane w eksporcie JSON.</small></div></details>
  </figure>;
}

function ProviderStatus() {
  const [items, setItems] = useState<Model['ProviderStatus'][]>();
  const [error, setError] = useState('');
  const load = () => { get<Model['ProviderStatus'][]>('/v1/markets/providers', 'Nie udało się odczytać polityki źródeł.').then(setItems, e => setError((e as Error).message)); };
  return <details className="providers" onToggle={e => { if ((e.target as HTMLDetailsElement).open && !items) load(); }}>
    <summary>Źródła danych, limity i warunki</summary>
    {error && <p role="alert">{error}</p>}
    {items && <div className="task-table"><table><thead><tr><th scope="col">Źródło</th><th scope="col">Stan</th><th scope="col">Zużycie limitu</th><th scope="col">Przegląd ważny do</th><th scope="col">Zakres i uwagi</th></tr></thead>
      <tbody>{items.map(p => <tr key={p.provider_id}><th scope="row"><code>{p.provider_id}</code></th>
        <td>{p.enabled ? (p.configured ? '✓ aktywne' : '⚠ brak klucza') : '✕ wyłączone'}</td>
        <td className="num">{p.quota_used ?? '—'} / {p.quota_limit}</td>
        <td>{p.review_expires_at ? date(p.review_expires_at.slice(0, 10)) : '—'}</td><td>{p.note}</td></tr>)}</tbody></table></div>}
  </details>;
}
