import {useEffect,useState} from 'react';
import {createRoot} from 'react-dom/client';
import type {components} from './schema';
import './style.css';
import {metricLabels, observationPeriod} from './report-display';
import {LaunchAnalysis} from './launch';
import {TaskMonitor} from './tasks';
import {SecSchedules} from './sec-schedules';
import {WorkerSessions} from './worker-sessions';
import {DocumentArchive} from './document-archive';
import {DocumentTaskMonitor} from './document-tasks';
import {ReportComparison} from './compare';
import {SourceArchive} from './source-archive';
import {AiAnalysis} from './ai-analysis';
import {FinancialHistory} from './financial-history';
import {FinancialRatios} from './financial-ratios';
import {selectReportRun} from './run-selection';
import {Markets} from './markets';
import type {StartedAnalysis} from './launch';

type Model = components['schemas'];
type Instrument = Model['InstrumentRecord'];
type Report = Model['ReportRevision'];
const status:Record<string,string>={complete:'Pełny',partial:'Częściowy',blocked:'Zablokowany',failed:'Błąd',completed:'Zakończona',running:'W toku',queued:'Oczekuje',not_applicable:'Nie dotyczy',missing:'Brak danych',available:'Dostępne'};
const metrics = metricLabels;
const date=(value:string)=>new Intl.DateTimeFormat('pl-PL',{dateStyle:'medium',timeZone:'UTC'}).format(new Date(value));
const time=(value:string)=>new Intl.DateTimeFormat('pl-PL',{dateStyle:'medium',timeStyle:'medium',timeZone:'UTC'}).format(new Date(value))+' UTC';
function useRead<T>(url:string){
 const [retry,refresh]=useState(0);
 const [result,set]=useState<{url:string;data?:T;error?:string}>({url:''});
 useEffect(()=>{const abort=new AbortController();set({url});
 fetch(url,{signal:abort.signal,headers:{Accept:'application/json'},cache:'no-store'}).then(async response=>{
 if(!response.ok)throw new Error(response.status===503?'Baza danych jest niedostępna.':response.status===404?'Nie znaleziono zapisanych danych.':'Nie udało się pobrać danych ('+response.status+').');
 return await response.json() as T;
 }).then(data=>{if(!abort.signal.aborted)set({url,data})}).catch(error=>{if(!abort.signal.aborted)set({url,error:error instanceof TypeError?'Nie można połączyć się z lokalnym API.':String(error.message)})});return ()=>abort.abort()},[url,retry]);
 return {...(result.url===url?result:{}),refresh:()=>refresh(n=>n+1)};
}
function Notice({error,retry}:{error?:string;retry:()=>void}){return error?<div role="alert"><p>{error}</p><button onClick={retry}>Spróbuj ponownie</button></div>:<p role="status">Wczytywanie…</p>}
function Pager({prev,next}:{prev?:()=>void;next?:()=>void}){return prev||next?<nav aria-label="Strony listy"><button disabled={!prev} onClick={prev}>← Wstecz</button><button disabled={!next} onClick={next}>Dalej →</button></nav>:null}
function usePages(){const [stack,set]=useState<string[]>(['']);return {after:stack.at(-1)!,prev:stack.length>1?()=>set(stack.slice(0,-1)):undefined,next:(cursor:string|number|null)=>cursor===null?undefined:()=>set([...stack,String(cursor)])}}
function Badge({value}:{value:string}){return <span className="badge">{status[value]??value}</span>}
type View='rynki'|'spolki'|'zaplecze';
const views:{id:View;label:string;hint:string}[]=[{id:'rynki',label:'Rynki',hint:'Analiza dowolnych aktywów i ranking'},{id:'spolki',label:'Spółki (SEC)',hint:'Raporty fundamentalne i analizy AI'},{id:'zaplecze',label:'Zaplecze',hint:'Zadania, harmonogramy i dokumenty'}];
const viewFromHash=():View=>{const h=window.location.hash.replace(/^#\/?/,'');return views.some(v=>v.id===h)?h as View:'rynki'};
function useView(){const [view,set]=useState<View>(viewFromHash);useEffect(()=>{const on=()=>set(viewFromHash());window.addEventListener('hashchange',on);return ()=>window.removeEventListener('hashchange',on)},[]);return view}
function App(){const view=useView(); const [filter,setFilter]=useState(''); const [query,setQuery]=useState(''); const [started,setStarted]=useState<StartedAnalysis>(); const [taskRefresh,setTaskRefresh]=useState(0); const [documentTaskRefresh,setDocumentTaskRefresh]=useState(0); const [launchOpen,setLaunchOpen]=useState(false);
useEffect(()=>{document.title=(views.find(v=>v.id===view)?.label??'')+' · AlphaSense';window.scrollTo({top:0})},[view]);
const openRun=(value:StartedAnalysis)=>{setStarted(value);setQuery(value.symbol);setFilter(value.symbol);window.location.hash='#/spolki'};
return <><a className="skip" href="#content">Przejdź do treści</a><header className="topbar"><div className="topbar-inner"><a className="brand" href="#/rynki"><span className="brand-mark" aria-hidden="true">α</span><b>AlphaSense</b><span>Pracownia badawcza</span></a><nav className="tabs" aria-label="Sekcje aplikacji">{views.map(v=><a key={v.id} href={'#/'+v.id} title={v.hint} aria-current={view===v.id?'page':undefined} className={view===v.id?'tab active-tab':'tab'}>{v.label}</a>)}</nav><span className="research-pill" title="Aplikacja nie składa zleceń i nie udziela porad inwestycyjnych.">Tylko research</span></div></header>
<main id="content" tabIndex={-1}>
<div hidden={view!=='rynki'}><Markets/></div>
<div hidden={view!=='spolki'}><section className="page-head"><p className="eyebrow">SPÓŁKI · SEC EDGAR</p><h1>Analizy fundamentalne spółek</h1><p className="intro">Wybierz spółkę z archiwum, aby przeczytać raport, analizę AI, historię wyników i wskaźniki wraz ze źródłami.</p></section>
<div className="toolbar"><form className="search-form" role="search" onSubmit={e=>{e.preventDefault();setQuery(filter.trim())}}><label htmlFor="search" className="sr-only">Znajdź spółkę w archiwum</label><input id="search" type="search" maxLength={64} value={filter} onChange={e=>setFilter(e.target.value)} placeholder="Szukaj w archiwum: symbol lub nazwa"/><button>Szukaj</button></form><button type="button" className={launchOpen?'secondary':'primary'} aria-expanded={launchOpen} aria-controls="launch-panel" onClick={()=>setLaunchOpen(o=>!o)}>{launchOpen?'Zamknij':'+ Nowa spółka / odśwież dane'}</button></div>
{launchOpen&&<div id="launch-panel" className="panel-card"><LaunchAnalysis suggestion={query} onTaskChange={()=>setTaskRefresh(n=>n+1)} onResult={value=>{setStarted(value);setQuery(value.symbol);setFilter(value.symbol)}}/></div>}
<Catalog key={query+':'+(started?.run_id??'')+':'+(started?.status??'')} query={query} started={started}/></div>
<div hidden={view!=='zaplecze'}><section className="page-head"><p className="eyebrow">ZAPLECZE</p><h1>Procesy i dokumenty</h1><p className="intro">Stan zadań w tle, harmonogramy pobierania z SEC, sesje workerów oraz archiwum dokumentów źródłowych.</p></section>
<div className="ops-grid"><div className="panel-card"><TaskMonitor refreshKey={taskRefresh} onOpen={openRun}/></div><div className="panel-card"><SecSchedules/></div><div className="panel-card"><WorkerSessions/></div><div className="panel-card"><DocumentTaskMonitor refreshKey={documentTaskRefresh}/></div><div className="panel-card wide"><DocumentArchive onTaskQueued={()=>setDocumentTaskRefresh(n=>n+1)}/></div></div></div>
</main><footer className="footer"><p>AlphaSense · wyłącznie research: bez składania zleceń i spersonalizowanych porad inwestycyjnych. Dane mają podane źródła, <i>as_of</i> i sumy kontrolne.</p></footer></>}
function Catalog({query,started}:{query:string;started?:StartedAnalysis}){const p=usePages();const [chosen,set]=useState(started?.instrument_id??'');
const req=useRead<Model['InstrumentPage']>('/v1/instruments?'+new URLSearchParams({query,...(p.after?{after_id:p.after}:{})}));if(!req.data)return <Notice error={req.error} retry={req.refresh}/>;
const {items,next_after_id}=req.data;const company=items.find(i=>i.instrument_id===chosen)??items[0];return <div className="workspace"><aside><h2>Spółki</h2>{items.map(i=><button className={company===i?'active pick':'pick'} aria-pressed={company===i} key={i.instrument_id} onClick={()=>set(i.instrument_id)}><b>{i.symbol}</b><span>{i.display_name}</span></button>)}<Pager prev={p.prev} next={p.next(next_after_id)}/></aside>{company?<Runs key={company.instrument_id} company={company} started={started?.instrument_id===company.instrument_id?started:undefined}/>:<section><h2>Brak spółek</h2><p>Tej spółki nie ma jeszcze w archiwum. Kliknij „+ Nowa spółka / odśwież dane” powyżej i wybierz spółkę z katalogu SEC.</p></section>}</div>}
function Runs({company,started}:{company:Instrument;started?:StartedAnalysis}){const p=usePages();const [id,set]=useState(started?.run_id??'');const req=useRead<Model['PanelRunPage']>('/v1/panel/runs?'+new URLSearchParams({instrument_id:company.instrument_id,...(p.after?{after_id:p.after}:{})}));const extra=started&&!req.data?.items.some(x=>x.run_id===started.run_id)?{...started,current_step:null,created_at:null}:undefined;const items=[...(extra?[extra]:[]),...(req.data?.items??[])];const run=selectReportRun(items,id);
return <article><p className="eyebrow">{company.exchange_mic} · {company.symbol}</p><h2 className="company">{company.display_name}</h2><p>{company.data_origin==='live'?'Dane rzeczywiste':'Dane syntetyczne'} · {company.currency}</p>{!req.data?<Notice error={req.error} retry={req.refresh}/>:<><label htmlFor="run">Zapisane analizy</label>{run?<><select id="run" value={run.run_id} onChange={e=>set(e.target.value)}>{items.map(x=><option key={x.run_id} value={x.run_id}>{x.created_at?time(x.created_at):'Uruchomiona z panelu'} · {status[x.status]??x.status} · {x.run_id.slice(0,8)}</option>)}</select><p><Badge value={run.status}/> {run.current_step&&'Etap '+run.current_step}</p>{run.error_reason&&<p role="alert">{run.error_reason}</p>}</>:<p>Ta spółka nie ma jeszcze zapisanej analizy.</p>}<Pager prev={p.prev} next={p.next(req.data.next_after_id)}/>{run?.report_id&&run.revision?<History key={run.run_id} id={run.report_id} initial={run.revision}/>:run&&<p>Raport dla tej analizy nie jest dostępny.</p>}</>}</article>}
function History({id,initial}:{id:string;initial:number}){const p=usePages();const [rev,set]=useState(initial);const base='/v1/reports/'+encodeURIComponent(id)+'/revisions';const req=useRead<Model['RevisionPage']>(base+(p.after?'?after_revision='+encodeURIComponent(p.after):''));return <><section className="strip"><label htmlFor="revision">Historia rewizji</label>{req.data?<><select id="revision" value={rev} onChange={e=>set(Number(e.target.value))}>{!req.data.items.some(x=>x.revision===rev)&&<option value={rev}>Rewizja {rev}</option>}{req.data.items.map(x=><option key={x.revision} value={x.revision}>Rewizja {x.revision} · {date(x.generated_at_utc)}</option>)}</select><Pager prev={p.prev} next={p.next(req.data.next_after_revision)}/></>:<Notice error={req.error} retry={req.refresh}/>}</section><ReportView key={rev} id={id} rev={rev}/></>}
function ReportView({id,rev}:{id:string;rev:number}){const url='/v1/reports/'+encodeURIComponent(id)+'/revisions/'+rev;const req=useRead<Report>(url);if(!req.data)return <Notice error={req.error} retry={req.refresh}/>;const r=req.data;
return <section><div className="title"><h2>Raport badawczy</h2><Badge value={r.status}/></div><p>Stan danych na {time(r.input.as_of)}</p><div className="actions"><a download={'raport-'+rev+'.json'} href={url}>Pobierz JSON</a><a download href={'/v1/panel/reports/'+encodeURIComponent(id)+'/'+rev+'/html'}>Pobierz HTML</a></div><p className="disclaimer">Wyłącznie research. Bez składania zleceń i spersonalizowanych porad inwestycyjnych.</p><div className="actions"><a download href={'/v1/panel/reports/'+encodeURIComponent(id)+'/'+rev+'/research-export/html'}>Eksport danych HTML bez AI</a><a download href={'/v1/panel/reports/'+encodeURIComponent(id)+'/'+rev+'/research-export'}>Eksport danych JSON bez AI</a></div><AiAnalysis key={r.checksum} report={r}/><FinancialHistory key={'history:'+r.checksum} report={r}/><FinancialRatios key={'ratios:'+r.checksum} report={r}/><h3>Dane finansowe raportu</h3><div className="cards">{r.input.observations.map((o,i)=><div className="card" key={i}><small>{metrics[o.metric]??o.metric}</small><strong>{o.status==='available'?new Intl.NumberFormat('pl-PL',{maximumSignificantDigits:15}).format(o.value):status[o.status]}</strong><span>{o.currency??o.unit} · {observationPeriod(o.period_start, o.period_end)}</span><p>{o.status==='available'?'Dostępne od '+time(o.available_at):o.reason}</p>{o.status==='available'&&<small>Źródło: {o.source_id} · {o.snapshot_id}</small>}</div>)}</div>
<details><summary>Obliczenia i moduły raportu</summary>{([['Fundamenty',r.fundamental_section],['Technika',r.technical_section],['Synteza',r.synthesis_section],['Scenariusze',r.scenario_section]] as const).map(([title,section])=><details key={title} open={title==='Fundamenty'}><summary>{title} <Badge value={section.status}/></summary>{section.findings.map((f,i)=><p key={i}>{f.text}</p>)}<p>{section.reason}</p></details>)}</details><ReportComparison instrumentId={r.input.instrument_id} currentReportId={id} currentRevision={rev}/><h3>Źródła raportu</h3>{r.sources.length===0&&<p>Brak przypisanych źródeł.</p>}{r.sources.map(s=><div className="source" key={s.snapshot_id}>{s.url&&/^https?:\/\//i.test(s.url)?<a href={s.url} target="_blank" rel="noreferrer">{s.source_id} ↗</a>:<b>{s.source_id}</b>}<p>Pobrano {time(s.retrieved_at)}</p><small>{s.license}</small><SourceArchive source={s} instrumentId={r.input.instrument_id}/></div>)}<details><summary>Ograniczenia i niepewności</summary><ul>{[...r.limitations,...r.uncertainties].map((v,i)=><li key={i}>{v}</li>)}</ul></details></section>}
createRoot(document.getElementById('root')!).render(<App/>);
