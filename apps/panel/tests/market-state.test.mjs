import test from 'node:test';
import assert from 'node:assert/strict';
import {formatPercent, formatScore, isStale, lastFinite, linePath, nearestIndex, normalizeQuery, spreadLabels, stanceMeta, yScale} from '../src/market-state.ts';

test('percent and score formatting keep sign and missing state explicit', () => {
  assert.equal(formatPercent(0.1234), '+12,3%');
  assert.equal(formatPercent(-0.05), '−5,0%');
  assert.equal(formatPercent(0.2, false), '20,0%');
  assert.equal(formatPercent(null), 'brak danych');
  assert.equal(formatScore(42.9), '+42,9');
  assert.equal(formatScore(-7), '−7');
});

test('stance metadata never relies on color alone', () => {
  for (const meta of Object.values(stanceMeta)) assert.ok(meta.icon && meta.label);
});

test('line path lifts the pen at gaps instead of interpolating', () => {
  const path = linePath([1, 2, null, 4], i => i * 10, v => v);
  assert.equal(path, 'M0.0,1.0 L10.0,2.0 M30.0,4.0');
  assert.equal(linePath([null, null], i => i, v => v), '');
});

test('scale ignores missing values and yields ordered ticks', () => {
  const scale = yScale([[10, null, 20]], 0, 100);
  assert.ok(scale);
  assert.ok(scale.y(20) < scale.y(10));
  assert.ok(scale.ticks.every((t, i, all) => i === 0 || t > all[i - 1]));
  assert.equal(yScale([[null]], 0, 100), undefined);
  const flat = yScale([[5, 5]], 0, 100);
  assert.ok(flat && flat.min < 5 && flat.max > 5);
});

test('nearest index is clamped', () => {
  assert.equal(nearestIndex(-50, 0, 100, 11), 0);
  assert.equal(nearestIndex(500, 0, 100, 11), 10);
  assert.equal(nearestIndex(52, 0, 100, 11), 5);
});

test('labels are spread without overlap and kept in bounds', () => {
  const ys = spreadLabels([50, 52, 51], 12, 0, 100);
  const sorted = [...ys].sort((a, b) => a - b);
  for (let i = 1; i < sorted.length; i++) assert.ok(sorted[i] - sorted[i - 1] >= 12 - 1e-9);
  assert.ok(Math.max(...spreadLabels([95, 96, 97], 12, 0, 100)) <= 100);
});

test('helpers for last value, staleness and query cleanup', () => {
  assert.deepEqual(lastFinite([1, 2, null]), {index: 1, value: 2});
  assert.equal(lastFinite([null]), undefined);
  assert.equal(isStale('2026-12-01', new Date('2026-12-13T12:00:00Z')), true);
  assert.equal(isStale('2026-12-11', new Date('2026-12-13T12:00:00Z')), false);
  assert.equal(normalizeQuery('  złoto   nbp '), 'złoto nbp');
});

test('ticks avoid negative zero and choose sensible decimals', async () => {
  const {tickDigits} = await import('../src/market-state.ts');
  const scale = yScale([[-0.3, 0]], 0, 100);
  assert.ok(scale.ticks.includes(0) && !scale.ticks.some(t => Object.is(t, -0)));
  assert.equal(formatPercent(-0.00001), '0,0%');
  assert.equal(tickDigits([0, 0.5, 1]), 1);
  assert.equal(tickDigits([0, 2, 4]), 0);
  assert.equal(tickDigits([0, 0.02]), 2);
});
