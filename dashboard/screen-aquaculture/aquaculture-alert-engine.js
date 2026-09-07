// Exhibition-only evaluator. Production events must be evaluated on the server.
const finite = Number.isFinite;

function validate(rule, now) {
  if (!finite(now) || now < 0) throw new TypeError('Invalid evaluation time');
  if (!rule || typeof rule.id !== 'string' || !rule.id.trim()
      || rule.source !== 'DEMO_ONLY' || typeof rule.unit !== 'string') {
    throw new TypeError('A scoped DEMO_ONLY rule and unit are required');
  }
  for (const key of ['min', 'max', 'criticalMin', 'criticalMax', 'idealMin', 'idealMax']) {
    if (rule[key] != null && !finite(rule[key])) throw new TypeError(`Invalid ${key}`);
  }
  if (rule.min == null && rule.max == null) throw new TypeError('A boundary is required');
  if (rule.min != null && rule.max != null && rule.min > rule.max) throw new TypeError('Reversed boundaries');
  for (const key of ['durationMs', 'recoveryMs', 'maxGapMs', 'freshnessMs', 'margin']) {
    if (!finite(rule[key]) || rule[key] < 0) throw new TypeError(`Invalid ${key}`);
  }
  if (rule.maxGapMs <= 0 || rule.freshnessMs <= 0
      || !Number.isInteger(rule.minSamples) || rule.minSamples < 2) throw new TypeError('Invalid sampling requirements');
  if (rule.min != null && rule.max != null && rule.min + rule.margin > rule.max - rule.margin) {
    throw new TypeError('Recovery interval is empty');
  }
  if (rule.criticalMin != null && (rule.min == null || rule.criticalMin >= rule.min)) throw new TypeError('Invalid low critical boundary');
  if (rule.criticalMax != null && (rule.max == null || rule.criticalMax <= rule.max)) throw new TypeError('Invalid high critical boundary');
  if (rule.idealMin != null && rule.min != null && rule.idealMin < rule.min) throw new TypeError('Ideal minimum outside boundary');
  if (rule.idealMax != null && rule.max != null && rule.idealMax > rule.max) throw new TypeError('Ideal maximum outside boundary');
  if (rule.idealMin != null && rule.max != null && rule.idealMin > rule.max) throw new TypeError('Ideal minimum exceeds maximum boundary');
  if (rule.idealMax != null && rule.min != null && rule.idealMax < rule.min) throw new TypeError('Ideal maximum below minimum boundary');
  if (rule.idealMin != null && rule.idealMax != null && rule.idealMin > rule.idealMax) throw new TypeError('Invalid ideal interval');
}

function normalize(readings, rule, now) {
  if (!Array.isArray(readings)) throw new TypeError('Readings must be an array');
  const ids = new Map(), conflicts = new Set();
  for (const row of readings) {
    if (!row || typeof row.id !== 'string' || !row.id.trim() || !finite(row.at) || row.at < 0) {
      throw new TypeError('Invalid observation identity or time');
    }
    if (row.source !== rule.source || row.unit !== rule.unit) throw new TypeError('Observation source/unit mismatch');
    // Future facts cannot replace or conflict with facts known at evaluation time.
    if (row.at > now) continue;
    const old = ids.get(row.id);
    if (old && (old.at !== row.at || !Object.is(old.value, row.value) || old.quality !== row.quality)) conflicts.add(row.id);
    if (!old) ids.set(row.id, row);
  }
  const times = new Map();
  // Include all conflicting-ID timestamps as BAD; ordering does not pick a winner.
  for (const row of readings) {
    if (row.at > now) continue;
    const rows = times.get(row.at) ?? [];
    if (!rows.some(item => item.id === row.id && Object.is(item.value, row.value) && item.quality === row.quality)) rows.push(row);
    times.set(row.at, rows);
  }
  return [...times.entries()].sort(([a], [b]) => a - b).map(([at, rows]) => {
    rows.sort((a, b) => a.id.localeCompare(b.id));
    const first = rows[0];
    const conflict = rows.some(row => conflicts.has(row.id) || !Object.is(row.value, first.value) || row.quality !== first.quality);
    return { ...first, at, value: conflict ? null : first.value, quality: conflict ? 'BAD' : first.quality, conflict };
  });
}

export function evaluate(readings, rule, now) {
  validate(rule, now);
  const rows = normalize(readings, rule, now);
  const events = [];
  let active = null, completed = null, candidate = null, recovery = null;
  let riskStatus = 'normal', last = null, latest = null, previous = null;
  const record = (type, at, event = active, extra = {}) => {
    events.push({ type, at, eventId: event?.eventId ?? null, direction: event?.direction ?? null, ...extra });
  };
  const activeStatus = () => active?.severity === 'critical' ? 'critical' : 'active';
  const interrupt = at => {
    candidate = null;
    if (recovery) record('recovery_interrupted', at);
    recovery = null;
    riskStatus = active ? activeStatus() : completed ? 'recovered' : 'normal';
  };

  for (const row of rows) {
    latest = row;
    if (previous != null && row.at - previous > rule.maxGapMs) interrupt(row.at);
    previous = row.at;
    if (row.quality !== 'GOOD' || !finite(row.value)) {
      interrupt(row.at);
      record('quality', row.at);
      continue;
    }
    last = row;
    const direction = rule.min != null && row.value < rule.min ? 'low'
      : rule.max != null && row.value > rule.max ? 'high' : null;
    const severe = direction === 'low' ? rule.criticalMin != null && row.value <= rule.criticalMin
      : direction === 'high' && rule.criticalMax != null && row.value >= rule.criticalMax;

    if (direction) {
      if (active && active.direction !== direction) {
        record('direction_changed', row.at, active, { nextDirection: direction });
        active = null; completed = null; candidate = null; recovery = null;
      }
      if (active) {
        if (recovery) record('recovery_cancelled', row.at);
        recovery = null;
        if (severe && active.severity !== 'critical') {
          active.severity = 'critical';
          record('escalated', row.at);
        }
        riskStatus = activeStatus();
        continue;
      }
      completed = null;
      if (!candidate || candidate.direction !== direction) {
        candidate = { direction, at: row.at, count: 0 };
        record('candidate', row.at, null, { direction });
      }
      candidate.count++;
      if (severe || (candidate.count >= rule.minSamples && row.at - candidate.at >= rule.durationMs)) {
        active = {
          eventId: `${rule.id}:${direction}:${candidate.at}`,
          direction, openedAt: candidate.at, triggeredAt: row.at,
          recoveredAt: null, severity: severe ? 'critical' : 'active',
        };
        candidate = null;
        record('triggered', row.at);
        riskStatus = activeStatus();
      } else riskStatus = 'candidate';
      continue;
    }

    candidate = null;
    if (active) {
      const inside = (rule.min == null || row.value >= rule.min + rule.margin)
        && (rule.max == null || row.value <= rule.max - rule.margin);
      if (!inside) {
        if (recovery) record('recovery_cancelled', row.at);
        recovery = null;
        riskStatus = activeStatus();
        continue;
      }
      if (!recovery) { recovery = { at: row.at, count: 0 }; record('recovering', row.at); }
      recovery.count++;
      riskStatus = 'recovering';
      if (recovery.count >= rule.minSamples && row.at - recovery.at >= rule.recoveryMs) {
        completed = { ...active, recoveredAt: row.at };
        record('recovered', row.at, completed);
        active = null; recovery = null;
        riskStatus = 'recovered';
      }
    } else {
      riskStatus = completed ? 'recovered'
        : (rule.idealMin != null && row.value < rule.idealMin) || (rule.idealMax != null && row.value > rule.idealMax)
          ? 'attention' : 'normal';
    }
  }

  const qualityProblem = latest && (latest.quality !== 'GOOD' || !finite(latest.value));
  const stale = !last || now - last.at > rule.freshnessMs;
  const dataStatus = qualityProblem ? 'quality' : !last ? 'missing' : stale ? 'stale' : 'fresh';
  if (stale && !qualityProblem) record('stale', now);
  const event = active ?? completed;
  return {
    status: dataStatus === 'quality' ? 'quality' : stale ? 'stale' : riskStatus,
    riskStatus, dataStatus, stale, last, latest, events,
    eventId: event?.eventId ?? null, direction: event?.direction ?? candidate?.direction ?? null,
    severity: event?.severity ?? null, openedAt: event?.openedAt ?? null,
    triggeredAt: event?.triggeredAt ?? null, recoveredAt: event?.recoveredAt ?? null,
    durationMs: event ? (event.recoveredAt ?? now) - event.openedAt : 0,
  };
}

export function ruleFor(fish) {
  const metric = fish.metrics.find(item => item.key === fish.focus);
  if (!metric) throw new TypeError('Focus metric is missing');
  return {
    id: `demo-v2:${fish.id}:${fish.focus}`, source: 'DEMO_ONLY', unit: metric.unit,
    min: metric.min, max: metric.max, idealMin: metric.idealMin, idealMax: metric.idealMax,
    criticalMin: fish.criticalMin, criticalMax: fish.criticalMax,
    durationMs: 5 * 60_000, recoveryMs: 10 * 60_000, maxGapMs: 6 * 60_000,
    freshnessMs: 7.5 * 60_000, margin: 0.1, minSamples: 2,
  };
}
