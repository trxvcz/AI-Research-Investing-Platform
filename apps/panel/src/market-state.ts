// Pure helpers for the markets view. No DOM, no network: covered by node tests.

export type Stance = 'pozytywna' | 'neutralna' | 'negatywna';

export const stanceMeta: Record<Stance, {icon: string; label: string; tone: string}> = {
  pozytywna: {icon: '▲', label: 'Pozytywna', tone: 'good'},
  neutralna: {icon: '●', label: 'Neutralna', tone: 'neutral'},
  negatywna: {icon: '▼', label: 'Negatywna', tone: 'critical'},
};

export const providerLabels: Record<string, string> = {
  auto: 'Automatycznie',
  yahoo: 'Yahoo (wszystkie rynki)',
  tiingo: 'Tiingo (USA, klucz)',
  binance: 'Binance (krypto)',
  nbp: 'NBP (złoto, kursy PLN)',
};

export const kindLabels: Record<string, string> = {
  fakt: 'Fakt',
  obliczenie: 'Obliczenie',
  interpretacja: 'Interpretacja',
  'niepewność': 'Niepewność',
};

const plain = new Intl.NumberFormat('pl-PL', {maximumFractionDigits: 2, minimumFractionDigits: 2});

export function formatNumber(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return 'brak danych';
  if (digits === 2) return plain.format(value);
  return new Intl.NumberFormat('pl-PL', {maximumFractionDigits: digits, minimumFractionDigits: digits}).format(value);
}

export function formatPercent(value: number | null | undefined, signed = true): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return 'brak danych';
  const text = new Intl.NumberFormat('pl-PL', {maximumFractionDigits: 1, minimumFractionDigits: 1}).format(Math.abs(value * 100));
  const rounded = Math.round(value * 1000);
  const sign = !signed || rounded === 0 ? '' : value > 0 ? '+' : '−';
  return sign + text + '%';
}

export function formatScore(score: number): string {
  return (score > 0 ? '+' : score < 0 ? '−' : '') + new Intl.NumberFormat('pl-PL', {maximumFractionDigits: 1}).format(Math.abs(score));
}

export async function apiError(response: Response, fallback: string): Promise<Error> {
  try {
    const body = await response.json() as {detail?: {message?: unknown; code?: unknown}};
    const message = body?.detail?.message;
    const code = body?.detail?.code;
    const error = new Error(typeof message === 'string' ? message : fallback);
    (error as Error & {code?: string}).code = typeof code === 'string' ? code : undefined;
    return error;
  } catch {
    return new Error(response.status === 503 ? 'Baza danych lub źródło jest niedostępne.' : fallback);
  }
}

export function normalizeQuery(raw: string): string {
  return raw.replace(/\s+/g, ' ').trim().slice(0, 60);
}

export interface Scale {
  min: number;
  max: number;
  y: (value: number) => number;
  ticks: number[];
}

/** Linear y-scale with a little padding and "nice" ticks; ignores missing values. */
export function yScale(series: (number | null)[][], top: number, bottom: number, include: number[] = []): Scale | undefined {
  const values = [...series.flat(), ...include].filter((v): v is number => v !== null && Number.isFinite(v));
  if (values.length === 0) return undefined;
  let min = Math.min(...values);
  let max = Math.max(...values);
  if (min === max) { min -= 1; max += 1; }
  const pad = (max - min) * 0.06;
  min -= pad; max += pad;
  const step = niceStep((max - min) / 4);
  const ticks: number[] = [];
  for (let k = Math.ceil(min / step); k * step <= max + 1e-9; k++) ticks.push(k === 0 ? 0 : Number((k * step).toPrecision(12)));
  return {min, max, ticks, y: value => bottom - ((value - min) / (max - min)) * (bottom - top)};
}

function niceStep(raw: number): number {
  const power = 10 ** Math.floor(Math.log10(raw));
  const unit = raw / power;
  return (unit <= 1 ? 1 : unit <= 2 ? 2 : unit <= 2.5 ? 2.5 : unit <= 5 ? 5 : 10) * power;
}

/** SVG path that lifts the pen at missing values (gaps are never interpolated). */
/** Decimals needed to show ticks spaced by ``step`` without noise. */
export function tickDigits(ticks: number[]): number {
  if (ticks.length < 2) return 0;
  const step = Math.abs(ticks[1] - ticks[0]);
  return Math.max(0, Math.min(4, Math.ceil(-Math.log10(step) - 1e-9)));
}

export function linePath(values: (number | null)[], x: (index: number) => number, y: (value: number) => number): string {
  let pen = 'M';
  const parts: string[] = [];
  values.forEach((value, index) => {
    if (value === null || !Number.isFinite(value)) { pen = 'M'; return; }
    parts.push(pen + x(index).toFixed(1) + ',' + y(value).toFixed(1));
    pen = 'L';
  });
  return parts.join(' ');
}

export function nearestIndex(pointerX: number, left: number, width: number, count: number): number {
  if (count <= 1) return 0;
  const ratio = (pointerX - left) / width;
  return Math.max(0, Math.min(count - 1, Math.round(ratio * (count - 1))));
}

export function lastFinite(values: (number | null)[]): {index: number; value: number} | undefined {
  for (let index = values.length - 1; index >= 0; index--) {
    const value = values[index];
    if (value !== null && Number.isFinite(value)) return {index, value};
  }
  return undefined;
}

/** Spread end-of-line labels vertically so they never overlap (min gap in px). */
export function spreadLabels(positions: number[], gap: number, top: number, bottom: number): number[] {
  const order = positions.map((y, i) => ({y, i})).sort((a, b) => a.y - b.y);
  for (let k = 1; k < order.length; k++) if (order[k].y - order[k - 1].y < gap) order[k].y = order[k - 1].y + gap;
  const overflow = order.length ? order[order.length - 1].y - bottom : 0;
  if (overflow > 0) for (const item of order) item.y -= overflow;
  for (const item of order) item.y = Math.max(top, item.y);
  const result = new Array<number>(positions.length);
  for (const item of order) result[item.i] = item.y;
  return result;
}

export function isStale(dataCutoff: string, now: Date = new Date()): boolean {
  const cutoff = Date.parse(dataCutoff + 'T00:00:00Z');
  return Number.isFinite(cutoff) && (now.getTime() - cutoff) / 86_400_000 > 5;
}
