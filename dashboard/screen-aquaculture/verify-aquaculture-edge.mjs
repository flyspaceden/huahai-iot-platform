import assert from 'node:assert/strict';
import { evaluate, ruleFor } from './aquaculture-alert-engine.js';

// Independent contract regressions: synthetic fifth species, no UI fixtures.
const minute = 60_000;
const fish = {
  id: 'fifth-test-species', focus: 'ph', criticalMin: 6, criticalMax: 8.4,
  metrics: [{ key: 'ph', unit: '', min: 6.5, max: 8, idealMin: 7, idealMax: 7.5 }]
};
const rule = { ...ruleFor(fish), criticalMin: 6, criticalMax: 8.4 };
const rows = values => values.map((value, i) => ({
  id: `sample-${i}`, at: i * 5 * minute, value, quality: 'GOOD', source: 'DEMO_ONLY', unit: ''
}));
const run = (values, config = rule) => evaluate(rows(values), config, (values.length - 1) * 5 * minute);
let checks = 0;
const check = (name, fn) => { fn(); checks++; console.log(`PASS ${name}`); };

check('fifth species and explicit low/high critical thresholds', () => {
  assert.equal(run([8.4]).status, 'critical');
  assert.equal(run([6]).status, 'critical');
  assert.ok(run([8.4]).eventId.includes(fish.id));
});
check('inclusive limits and ideal attention', () => {
  assert.equal(run([7.2]).status, 'normal');
  assert.equal(run([7.7]).status, 'attention');
  for (const value of [6.5, 8]) assert.equal(run([value]).eventId, null);
});
check('ordinary trigger separates first breach and confirmation', () => {
  assert.equal(run([8.1]).status, 'candidate');
  assert.equal(run([8.1]).eventId, null);
  const result = run([8.1, 8.2]);
  assert.equal(result.status, 'active');
  assert.equal(result.openedAt, 0);
  assert.equal(result.triggeredAt, 5 * minute);
});
check('recovered event reentry gets new identity and cleared resolution', () => {
  const initial = run([8.4, 7.5, 7.5, 7.5]);
  assert.equal(initial.status, 'recovered');
  assert.equal(run([8.4, 7.5, 7.5, 7.5, 8.1]).status, 'candidate');
  const next = run([8.4, 7.5, 7.5, 7.5, 8.1, 8.2]);
  assert.equal(next.status, 'active');
  assert.notEqual(next.eventId, initial.eventId);
  assert.equal(next.openedAt, 20 * minute);
  assert.equal(next.recoveredAt, null);
  assert.equal(next.durationMs, 5 * minute);
});
check('relapse cancels recovery immediately and preserves severity', () => {
  assert.equal(run([8.4, 7.5, 8.1]).status, 'critical');
  assert.equal(run([8.1, 8.2, 7.5, 8.1]).status, 'active');
  assert.equal(run([8.4, 7.95]).status, 'critical');
  assert.equal(run([8.4, 7.5]).recoveredAt, null);
});
check('GOOD then BAD/SUSPECT/nonfinite is visible and interrupts recovery', () => {
  for (const bad of [{ quality: 'BAD' }, { quality: 'SUSPECT' }, { value: NaN }, { value: Infinity }]) {
    const input = rows([7.2, 7.2]); Object.assign(input[1], bad);
    assert.equal(evaluate(input, rule, 5 * minute).status, 'quality');
  }
  const input = rows([8.4, 7.5, 7.5, 7.5]); input[2].quality = 'BAD';
  const result = evaluate(input, rule, 15 * minute);
  assert.notEqual(result.status, 'recovered');
  assert.equal(result.recoveredAt, null);
});
check('duplicates and same instant do not advance persistence', () => {
  const input = rows([8.1]);
  assert.equal(evaluate([input[0], { ...input[0] }], rule, 0).status, 'candidate');
  assert.equal(evaluate([input[0], { ...input[0], id: 'same-time-new-id' }], rule, 0).status, 'candidate');
  const configured = { ...rule, minSamples: 3 };
  const twoTimes = rows([8.1, 8.2]);
  assert.equal(evaluate([...twoTimes, { ...twoTimes[1], id: 'dup-time' }], configured, 5 * minute).status, 'candidate');
});
check('conflicting ID or timestamp becomes quality, independent of order', () => {
  const first = rows([7.2])[0];
  for (const conflicting of [{ ...first, value: 8.2 }, { ...first, id: 'other', value: 8.2 }]) {
    assert.equal(evaluate([first, conflicting], rule, 0).status, 'quality');
    assert.equal(evaluate([conflicting, first], rule, 0).status, 'quality');
    assert.deepEqual(evaluate([first, conflicting], rule, 0), evaluate([conflicting, first], rule, 0), 'conflicting evidence must also be order invariant');
    assert.equal(evaluate([first, conflicting], rule, 0).latest.value, null, 'no arbitrary winner for conflicting values');
  }
});
check('future and absent observations cannot become healthy', () => {
  assert.equal(evaluate([], rule, 0).status, 'stale');
  assert.equal(evaluate([{ ...rows([7.2])[0], at: 5 * minute }], rule, 0).status, 'stale');
  const input = rows([8.1, 8.2]);
  const result = evaluate(input, rule, 15 * minute);
  assert.equal(result.status, 'stale');
  assert.equal(result.riskStatus, 'active');
  assert.equal(result.recoveredAt, null);
});
check('late ordering and replay preserve identity and transition history', () => {
  const input = rows([7.2, 8.1, 8.2, 8.4, 7.5, 7.5, 7.5]);
  const a = evaluate(input, rule, 30 * minute);
  const b = evaluate([...input].reverse(), rule, 30 * minute);
  assert.deepEqual(a, b);
  assert.ok(a.events.length >= 3);
  // Candidates are evidence before an alert exists; only lifecycle records require an event ID.
  assert.ok(a.events.every(event => typeof event.type === 'string' && Number.isFinite(event.at)));
  assert.ok(a.events.filter(event => ['triggered', 'escalated', 'recovering', 'recovered'].includes(event.type)).every(event => event.eventId));
  assert.deepEqual(a.events.map(event => event.at), [...a.events.map(event => event.at)].sort((x, y) => x - y));
});
check('opposite directions cannot combine debounce windows', () => {
  assert.equal(run([6.4, 8.1]).status, 'candidate');
  assert.equal(run([6.4, 8.1]).eventId, null);
  assert.equal(run([6.4, 8.1, 8.2]).status, 'active');
  assert.equal(run([6.4, 8.1, 8.2]).openedAt, 5 * minute);
});
check('long gaps reset persistence', () => {
  const input = rows([8.1, 8.2]); input[1].at = 20 * minute;
  assert.equal(evaluate(input, rule, 20 * minute).status, 'candidate');
});
check('invalid timestamps and evaluation clock throw', () => {
  for (const at of [NaN, Infinity, undefined, '0']) {
    assert.throws(() => evaluate([{ ...rows([7.2])[0], at }], rule, 0));
  }
  for (const now of [NaN, Infinity, undefined, '0']) assert.throws(() => evaluate([], rule, now));
});
check('invalid rules throw instead of reporting normal', () => {
  for (const patch of [
    { min: 9, max: 8 }, { min: NaN }, { durationMs: -1 }, { recoveryMs: -1 },
    { maxGapMs: 0 }, { freshnessMs: -1 }, { minSamples: 1.5 }, { margin: -1 },
    { criticalMax: 7 }, { criticalMin: 7 }, { idealMin: 99, idealMax: undefined }, { idealMin: undefined, idealMax: -99 }, { source: 'DEVICE' }, { unit: undefined }
  ]) assert.throws(() => evaluate(rows([7.2]), { ...rule, ...patch }, 0), JSON.stringify(patch));
});
check('wrong source/unit and missing observation ID throw', () => {
  for (const patch of [{ source: 'DEVICE' }, { source: undefined }, { unit: 'mg/L' }, { unit: undefined }, { id: undefined }, { id: '' }]) {
    assert.throws(() => evaluate([{ ...rows([7.2])[0], ...patch }], rule, 0));
  }
});
console.log(`PASS: ${checks} independent aquaculture regression groups.`);
